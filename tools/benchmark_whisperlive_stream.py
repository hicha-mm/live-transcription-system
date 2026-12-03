#!/usr/bin/env python3
"""Measure real-time WhisperLive streaming latency from a 16 kHz mono PCM WAV.

This deliberately streams at playback cadence. It uses the public WhisperLive
WebSocket handshake and float32 audio frames, without requiring PyAudio.
"""
from __future__ import annotations

import argparse
import json
import threading
import time
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import websocket


def parse_segment_time(segment: dict[str, Any], key: str) -> float | None:
    try:
        return float(segment[key])
    except (KeyError, TypeError, ValueError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Stream a 16 kHz mono PCM16 WAV file to WhisperLive at real playback speed."
    )
    parser.add_argument("--audio", required=True, help="16 kHz mono 16-bit PCM WAV file.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--model", default="small", choices=["tiny", "base", "small", "medium", "large-v2", "large-v3", "large-v3-turbo"])
    parser.add_argument("--language", default="fr")
    parser.add_argument("--chunk-ms", type=int, default=100)
    parser.add_argument("--no-vad", action="store_true", help="Disable server-side VAD when supported.")
    parser.add_argument("--ready-timeout", type=float, default=180.0)
    parser.add_argument("--finish-timeout", type=float, default=90.0)
    parser.add_argument("--reference", help="UTF-8 reference transcript for WER/CER.")
    parser.add_argument("--output", default="benchmark-results/whisperlive-stream.json")
    args = parser.parse_args()

    audio_path = Path(args.audio).expanduser().resolve()
    if not audio_path.is_file():
        parser.error(f"Audio file not found: {audio_path}")
    if args.chunk_ms < 20 or args.chunk_ms > 1000:
        parser.error("--chunk-ms must be between 20 and 1000")
    if args.reference and not Path(args.reference).is_file():
        parser.error(f"Reference file not found: {args.reference}")

    with wave.open(str(audio_path), "rb") as wav:
        channels = wav.getnchannels()
        sample_rate = wav.getframerate()
        sample_width = wav.getsampwidth()
        frame_count = wav.getnframes()
        if channels != 1 or sample_rate != 16000 or sample_width != 2:
            parser.error(
                "Audio must be WAV, mono, 16 kHz, signed 16-bit PCM. "
                "Convert with: ffmpeg -i input -ac 1 -ar 16000 -sample_fmt s16 output.wav"
            )
        audio_duration = frame_count / sample_rate

    uid = str(uuid.uuid4())
    ready_event = threading.Event()
    closed_event = threading.Event()
    server_done_event = threading.Event()
    state_lock = threading.Lock()
    state: dict[str, Any] = {
        "ready_at": None,
        "error": None,
        "status": None,
        "backend": None,
        "stream_started_at": None,
        "first_partial_at": None,
        "first_committed_at": None,
        "partial_text": "",
        "committed": {},
        "commit_lags": [],
    }

    def on_open(ws) -> None:
        options = {
            "uid": uid,
            "language": args.language or None,
            "task": "transcribe",
            "model": args.model,
            "use_vad": not bool(args.no_vad),
            "send_last_n_segments": 10,
            "no_speech_thresh": 0.45,
            "clip_audio": False,
            "same_output_threshold": 5,
            "enable_translation": False,
            "target_language": "fr",
            "hotwords": None,
            "enable_diarization": False,
            "max_speakers": 1,
            "word_timestamps": False,
        }
        ws.send(json.dumps(options))

    def on_message(ws, message: str) -> None:
        try:
            payload = json.loads(message)
        except (TypeError, ValueError):
            return
        now = time.monotonic()

        if payload.get("status") == "ERROR":
            with state_lock:
                state["error"] = payload.get("message", "WhisperLive returned an error.")
            ready_event.set()
            return
        if payload.get("status") == "WAIT":
            with state_lock:
                state["error"] = f"WhisperLive server is full (estimated wait: {payload.get('message')})."
            ready_event.set()
            return
        if payload.get("message") == "SERVER_READY":
            with state_lock:
                state["ready_at"] = now
                state["status"] = "ready"
                state["backend"] = payload.get("backend")
            ready_event.set()
            return
        if payload.get("message") == "DISCONNECT":
            server_done_event.set()
            return
        if payload.get("message") == "TRANSCRIPT_RESET":
            return

        segments = payload.get("segments")
        if not isinstance(segments, list):
            return

        with state_lock:
            stream_start = state["stream_started_at"]
            for segment in segments:
                if not isinstance(segment, dict):
                    continue
                text = str(segment.get("text", "")).strip()
                if not text:
                    continue
                start = parse_segment_time(segment, "start")
                end = parse_segment_time(segment, "end")
                if segment.get("completed", False):
                    key = (start, end, text)
                    if key not in state["committed"]:
                        state["committed"][key] = {
                            "start": start,
                            "end": end,
                            "text": text,
                        }
                        if state["first_committed_at"] is None:
                            state["first_committed_at"] = now
                        if stream_start is not None and end is not None:
                            state["commit_lags"].append(now - (stream_start + end))
                else:
                    state["partial_text"] = text
                    if state["first_partial_at"] is None:
                        state["first_partial_at"] = now

    def on_error(ws, error) -> None:
        with state_lock:
            state["error"] = f"{type(error).__name__}: {error}"
        ready_event.set()
        closed_event.set()

    def on_close(ws, close_status_code, close_msg) -> None:
        closed_event.set()

    ws_url = f"ws://{args.host}:{args.port}"
    app = websocket.WebSocketApp(
        ws_url,
        on_open=on_open,
        on_message=on_message,
        on_error=on_error,
        on_close=on_close,
    )
    socket_thread = threading.Thread(
        target=lambda: app.run_forever(ping_interval=20, ping_timeout=10),
        daemon=True,
    )
    connect_started = time.monotonic()
    socket_thread.start()

    if not ready_event.wait(args.ready_timeout):
        app.close()
        parser.exit(3, f"Timed out waiting for WhisperLive at {ws_url}.\n")
    with state_lock:
        startup_seconds = (
            state["ready_at"] - connect_started if state["ready_at"] is not None else None
        )
        startup_error = state["error"]
    if startup_error:
        app.close()
        parser.exit(3, f"WhisperLive connection failed: {startup_error}\n")

    chunk_samples = max(1, int(16000 * args.chunk_ms / 1000))
    stream_started = time.monotonic()
    with state_lock:
        state["stream_started_at"] = stream_started

    samples_sent = 0
    send_error = None
    with wave.open(str(audio_path), "rb") as wav:
        while True:
            raw = wav.readframes(chunk_samples)
            if not raw:
                break
            pcm16 = np.frombuffer(raw, dtype="<i2")
            float_audio = pcm16.astype(np.float32) / 32768.0
            try:
                app.send(float_audio.tobytes(), opcode=websocket.ABNF.OPCODE_BINARY)
            except Exception as exc:
                send_error = f"{type(exc).__name__}: {exc}"
                break

            samples_sent += len(pcm16)
            next_deadline = stream_started + (samples_sent / sample_rate)
            sleep_for = next_deadline - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)

    audio_sent_at = time.monotonic()
    try:
        app.send(b"END_OF_AUDIO", opcode=websocket.ABNF.OPCODE_BINARY)
    except Exception as exc:
        send_error = send_error or f"{type(exc).__name__}: {exc}"

    finish_deadline = time.monotonic() + args.finish_timeout
    while time.monotonic() < finish_deadline:
        if closed_event.is_set() or server_done_event.is_set():
            break
        time.sleep(0.05)
    server_closed_cleanly = closed_event.is_set() or server_done_event.is_set()
    app.close()
    socket_thread.join(timeout=3)
    finished_at = time.monotonic()

    with state_lock:
        committed_segments = sorted(
            state["committed"].values(),
            key=lambda item: (
                item["start"] if item["start"] is not None else float("inf")
            ),
        )
        partial_at = state["first_partial_at"]
        committed_at = state["first_committed_at"]
        commit_lags = list(state["commit_lags"])
        last_partial = state["partial_text"]
        server_error = state["error"]

    transcript = " ".join(item["text"] for item in committed_segments).strip()
    if not transcript and last_partial:
        transcript = last_partial
    streamed_seconds = samples_sent / sample_rate
    report: dict[str, Any] = {
        "schema_version": "1.0",
        "benchmark": "whisperlive-real-time-stream",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "server": ws_url,
        "model": args.model,
        "backend": state["backend"],
        "language": args.language,
        "audio_file": audio_path.name,
        "audio_duration_seconds": audio_duration,
        "chunk_ms": args.chunk_ms,
        "startup_seconds": startup_seconds,
        "time_to_first_partial_seconds": (
            partial_at - stream_started if partial_at is not None else None
        ),
        "time_to_first_committed_seconds": (
            committed_at - stream_started if committed_at is not None else None
        ),
        "mean_commit_lag_seconds": (
            sum(commit_lags) / len(commit_lags) if commit_lags else None
        ),
        "max_commit_lag_seconds": max(commit_lags) if commit_lags else None,
        "streamed_audio_seconds": streamed_seconds,
        "audio_send_wall_seconds": audio_sent_at - stream_started,
        "end_of_stream_flush_seconds": finished_at - audio_sent_at,
        "server_closed_cleanly": server_closed_cleanly,
        "total_session_seconds": finished_at - connect_started,
        "committed_segments": len(committed_segments),
        "server_error": server_error,
        "send_error": send_error,
        "transcript": transcript,
        "notes": [
            "The audio is sent at playback cadence in chunks of the configured duration.",
            "Time to first partial includes the time required for the first spoken phrase to arrive.",
            "Commit lag is estimated from WhisperLive segment end timestamps and local monotonic time.",
            "This test measures client-to-server streaming behavior, but network latency depends on the test client's location.",
        ],
    }

    if args.reference:
        from benchmark_asr import accuracy_metrics
        reference = Path(args.reference).read_text(encoding="utf-8")
        report["accuracy"] = accuracy_metrics(transcript, reference)

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"WhisperLive stream report written to {output}")
    print(
        f"Model={args.model} audio={audio_duration:.1f}s "
        f"first_partial={report['time_to_first_partial_seconds']}s "
        f"mean_commit_lag={report['mean_commit_lag_seconds']}s "
        f"segments={len(committed_segments)}"
    )

    return 0 if committed_segments and server_closed_cleanly and not server_error and not send_error else 1


if __name__ == "__main__":
    raise SystemExit(main())
