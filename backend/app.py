from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import datetime, timezone
from typing import Literal

import httpx
import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

load_dotenv()

SAMPLE_RATE = 16_000
WHISPER_MODEL_NAME = os.getenv("WHISPER_MODEL", "base")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
WHISPER_COMPUTE_TYPE = os.getenv(
    "WHISPER_COMPUTE_TYPE",
    "int8" if WHISPER_DEVICE == "cpu" else "float16",
)
WHISPER_LANGUAGE = os.getenv("WHISPER_LANGUAGE", "fr").strip() or None
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")

# The server intentionally binds to loopback (see README / launch command).
# These parameters trade a little latency for more stable partial transcripts.
VOICE_RMS_THRESHOLD = int(os.getenv("VOICE_RMS_THRESHOLD", "180"))
PARTIAL_INTERVAL_SECONDS = 1.5
MIN_PARTIAL_SECONDS = 1.2
SILENCE_SECONDS = 0.75
MAX_SEGMENT_SECONDS = 22

app = FastAPI(title="Local Course Assistant", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:8000", "http://localhost:8000"],
    allow_origin_regex=r"chrome-extension://[a-p]{32}",
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

_model = None
_model_lock = threading.Lock()
_transcription_lock = threading.Lock()


def get_whisper_model():
    """Load Whisper once, lazily, so the API can start before model download."""
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from faster_whisper import WhisperModel

                print(
                    f"Loading faster-whisper model={WHISPER_MODEL_NAME}, "
                    f"device={WHISPER_DEVICE}, compute_type={WHISPER_COMPUTE_TYPE}"
                )
                _model = WhisperModel(
                    WHISPER_MODEL_NAME,
                    device=WHISPER_DEVICE,
                    compute_type=WHISPER_COMPUTE_TYPE,
                )
    return _model


def transcribe_pcm16(samples: np.ndarray) -> str:
    """Transcribe 16 kHz mono PCM16 samples. Called in a worker thread."""
    if samples.size < int(SAMPLE_RATE * 0.35):
        return ""

    audio = samples.astype(np.float32) / 32768.0
    model = get_whisper_model()

    # faster-whisper returns a lazy segment iterator; consume it while holding
    # the lock so concurrent WebSocket sessions do not use the model at once.
    with _transcription_lock:
        segments, _info = model.transcribe(
            audio,
            language=WHISPER_LANGUAGE,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,
            without_timestamps=True,
        )
        text = " ".join(segment.text.strip() for segment in segments).strip()
    return " ".join(text.split())


class AssistRequest(BaseModel):
    action: Literal["explain", "question"]
    transcript: str = Field(default="", max_length=12_000)
    selected_excerpt: str = Field(default="", max_length=4_000)


def build_assistant_prompt(request: AssistRequest) -> tuple[str, str]:
    context = request.transcript.strip()[-12_000:]
    excerpt = request.selected_excerpt.strip()

    system = (
        "Tu es un assistant pédagogique qui accompagne un étudiant pendant un cours. "
        "Réponds toujours en français, clairement et sans jargon inutile. "
        "Base-toi d'abord sur le contexte fourni. Distingue explicitement ce que "
        "l'enseignant a dit de tes propres explications. N'invente pas de contenu "
        "absent du cours ; signale les incertitudes."
    )

    if request.action == "explain":
        instruction = (
            "Explique simplement le passage ciblé. Commence par une reformulation "
            "en une ou deux phrases, puis détaille les étapes et donne un exemple "
            "concret. Termine par une courte vérification de compréhension."
        )
    else:
        instruction = (
            "Propose trois questions pertinentes et naturelles que l'étudiant "
            "pourrait poser à l'enseignant à propos du passage. Les questions doivent "
            "révéler un vrai point à clarifier, éviter les questions artificielles "
            "et rester directement liées au cours. Ajoute en une phrase pourquoi "
            "chaque question est utile."
        )

    user = (
        f"CONTEXTE DU COURS (transcription récente) :\n{context or '[aucun contexte fourni]'}"
        f"\n\nPASSAGE CIBLÉ :\n{excerpt or '[utilise le dernier passage du contexte]'}"
        f"\n\nTÂCHE : {instruction}"
    )
    return system, user


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "local-course-assistant",
        "whisper_model": WHISPER_MODEL_NAME,
        "whisper_device": WHISPER_DEVICE,
        "whisper_loaded": _model is not None,
        "ollama_model": OLLAMA_MODEL,
    }


@app.post("/api/assist")
async def assist(request: AssistRequest):
    if not request.transcript.strip() and not request.selected_excerpt.strip():
        raise HTTPException(status_code=400, detail="Aucune transcription à analyser.")

    system, user = build_assistant_prompt(request)
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.post(
                f"{OLLAMA_URL.rstrip('/')}/api/chat",
                json={
                    "model": OLLAMA_MODEL,
                    "stream": False,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "options": {"temperature": 0.2},
                },
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.ConnectError as exc:
        raise HTTPException(
            status_code=503,
            detail=(
                "Ollama n'est pas joignable. Démarre Ollama puis exécute "
                f"« ollama pull {OLLAMA_MODEL} »."
            ),
        ) from exc
    except httpx.HTTPStatusError as exc:
        detail = exc.response.text[:500] or "Erreur renvoyée par Ollama."
        raise HTTPException(status_code=502, detail=detail) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Erreur Ollama : {exc}") from exc

    answer = payload.get("message", {}).get("content", "").strip()
    if not answer:
        raise HTTPException(status_code=502, detail="Le modèle local n'a renvoyé aucune réponse.")
    return {"answer": answer, "model": OLLAMA_MODEL}


@app.websocket("/ws/transcribe")
async def transcribe_stream(websocket: WebSocket):
    origin = websocket.headers.get("origin", "")
    if origin and not (
        origin.startswith("chrome-extension://")
        or origin.startswith("http://127.0.0.1")
        or origin.startswith("http://localhost")
    ):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    await websocket.send_json(
        {"type": "status", "message": "Chargement du modèle de transcription local…"}
    )

    try:
        await asyncio.to_thread(get_whisper_model)
        await websocket.send_json(
            {
                "type": "status",
                "message": f"Whisper {WHISPER_MODEL_NAME} prêt — écoute en cours.",
            }
        )
    except Exception as exc:
        await websocket.send_json({"type": "error", "message": f"Impossible de charger Whisper : {exc}"})
        await websocket.close(code=1011)
        return

    parts: list[np.ndarray] = []
    buffered_samples = 0
    last_voice_at: float | None = None
    last_partial_at = time.monotonic()
    last_partial_text = ""

    async def emit_final() -> None:
        nonlocal parts, buffered_samples, last_voice_at, last_partial_text, last_partial_at
        if not parts:
            return
        audio = np.concatenate(parts)
        try:
            text = await asyncio.to_thread(transcribe_pcm16, audio)
            if text:
                await websocket.send_json(
                    {
                        "type": "final",
                        "text": text,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
        except Exception as exc:
            await websocket.send_json({"type": "error", "message": f"Erreur de transcription : {exc}"})
        parts = []
        buffered_samples = 0
        last_voice_at = None
        last_partial_text = ""
        last_partial_at = time.monotonic()

    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break

            raw = message.get("bytes")
            if not raw:
                text_message = message.get("text")
                if text_message == "STOP":
                    await emit_final()
                    await websocket.send_json({"type": "stopped", "message": "Capture arrêtée."})
                    break
                continue

            # Audio arrives as little-endian mono PCM16 at exactly 16 kHz.
            usable_bytes = len(raw) - (len(raw) % 2)
            if usable_bytes == 0:
                continue
            chunk = np.frombuffer(raw[:usable_bytes], dtype="<i2").copy()
            if chunk.size == 0:
                continue

            now = time.monotonic()
            rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))

            if rms >= VOICE_RMS_THRESHOLD:
                parts.append(chunk)
                buffered_samples += chunk.size
                last_voice_at = now
            elif parts:
                # Keep the trailing silence so Whisper can recognize the end of a phrase.
                parts.append(chunk)
                buffered_samples += chunk.size

            if not parts:
                continue

            segment_seconds = buffered_samples / SAMPLE_RATE
            silence_elapsed = (
                now - last_voice_at if last_voice_at is not None else SILENCE_SECONDS
            )

            if silence_elapsed >= SILENCE_SECONDS or segment_seconds >= MAX_SEGMENT_SECONDS:
                await emit_final()
                continue

            if (
                segment_seconds >= MIN_PARTIAL_SECONDS
                and now - last_partial_at >= PARTIAL_INTERVAL_SECONDS
            ):
                audio = np.concatenate(parts)
                # A rolling window bounds inference time during long explanations.
                audio = audio[-int(SAMPLE_RATE * 10) :]
                try:
                    text = await asyncio.to_thread(transcribe_pcm16, audio)
                    if text and text != last_partial_text:
                        await websocket.send_json(
                            {
                                "type": "partial",
                                "text": text,
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                            }
                        )
                        last_partial_text = text
                except Exception as exc:
                    await websocket.send_json(
                        {"type": "error", "message": f"Erreur de transcription partielle : {exc}"}
                    )
                last_partial_at = time.monotonic()

    except WebSocketDisconnect:
        pass
    finally:
        # Do not silently drop the last spoken phrase when the user stops capture.
        if parts:
            try:
                await emit_final()
            except Exception:
                pass
