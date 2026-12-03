#!/usr/bin/env python3
"""Run the hardware profile and selected local model benchmarks sequentially."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def run_step(command: list[str], label: str) -> dict[str, Any]:
    print(f"\n=== {label} ===", flush=True)
    completed = subprocess.run(command, check=False)
    return {
        "label": label,
        "command": command,
        "return_code": completed.returncode,
        "status": "ok" if completed.returncode == 0 else "error",
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect hardware information and benchmark local ASR/LLM models."
    )
    parser.add_argument("--audio", help="Representative local audio file for ASR benchmark.")
    parser.add_argument("--reference", help="Reference transcript file for WER/CER; requires --audio.")
    parser.add_argument("--asr-models", default="tiny,base,small")
    parser.add_argument("--asr-runs", type=int, default=2)
    parser.add_argument("--language", default="fr")
    parser.add_argument("--compute-type", default="int8")
    parser.add_argument("--cpu-threads", type=int, default=0)
    parser.add_argument("--vad", action="store_true")
    parser.add_argument("--stream-audio", help="16 kHz mono PCM WAV for the WhisperLive real-time test.")
    parser.add_argument("--stream-host", default="127.0.0.1")
    parser.add_argument("--stream-port", type=int, default=9090)
    parser.add_argument("--stream-model", default="small")
    parser.add_argument("--stream-chunk-ms", type=int, default=100)
    parser.add_argument("--stream-reference", help="Reference transcript for the WhisperLive stream test.")
    parser.add_argument("--stream-no-vad", action="store_true")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--ollama-models", help="Comma-separated installed Ollama models to benchmark.")
    parser.add_argument("--ollama-runs", type=int, default=2)
    parser.add_argument("--output-dir", default="benchmark-results")
    parser.add_argument("--include-transcript", action="store_true")
    args = parser.parse_args()

    if args.reference and not args.audio:
        parser.error("--reference requires --audio")
    if args.stream_reference and not args.stream_audio:
        parser.error("--stream-reference requires --stream-audio")
    if args.asr_runs < 1 or args.ollama_runs < 1:
        parser.error("run counts must be at least 1")

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_dir = Path(args.output_dir) / run_id
    output_dir.mkdir(parents=True, exist_ok=True)
    script_dir = Path(__file__).resolve().parent

    results: list[dict[str, Any]] = []

    results.append(run_step(
        [
            sys.executable,
            str(script_dir / "hardware_profiler.py"),
            "--output",
            str(output_dir / "hardware-profile.json"),
        ],
        "Hardware profile",
    ))

    if args.audio:
        command = [
            sys.executable,
            str(script_dir / "benchmark_asr.py"),
            "--audio",
            str(Path(args.audio).expanduser().resolve()),
            "--models",
            args.asr_models,
            "--language",
            args.language,
            "--device",
            "cpu",
            "--compute-type",
            args.compute_type,
            "--cpu-threads",
            str(args.cpu_threads),
            "--runs",
            str(args.asr_runs),
            "--output",
            str(output_dir / "asr-benchmark.json"),
        ]
        if args.reference:
            command.extend(["--reference", str(Path(args.reference).expanduser().resolve())])
        if args.vad:
            command.append("--vad")
        if args.include_transcript:
            command.append("--include-transcript")
        results.append(run_step(command, "faster-whisper ASR benchmark"))
    else:
        results.append({
            "label": "faster-whisper ASR benchmark",
            "status": "skipped",
            "reason": "Pass --audio to run the ASR benchmark.",
        })

    if args.stream_audio:
        command = [
            sys.executable,
            str(script_dir / "benchmark_whisperlive_stream.py"),
            "--audio",
            str(Path(args.stream_audio).expanduser().resolve()),
            "--host",
            args.stream_host,
            "--port",
            str(args.stream_port),
            "--model",
            args.stream_model,
            "--chunk-ms",
            str(args.stream_chunk_ms),
            "--output",
            str(output_dir / "whisperlive-stream.json"),
        ]
        if args.stream_reference:
            command.extend([
                "--reference",
                str(Path(args.stream_reference).expanduser().resolve()),
            ])
        if args.stream_no_vad:
            command.append("--no-vad")
        results.append(run_step(command, "WhisperLive real-time streaming benchmark"))
    else:
        results.append({
            "label": "WhisperLive real-time streaming benchmark",
            "status": "skipped",
            "reason": "Pass --stream-audio and start WhisperLive to measure live streaming latency.",
        })

    if args.ollama_models:
        command = [
            sys.executable,
            str(script_dir / "benchmark_ollama.py"),
            "--url",
            args.ollama_url,
            "--models",
            args.ollama_models,
            "--runs",
            str(args.ollama_runs),
            "--output",
            str(output_dir / "ollama-benchmark.json"),
        ]
        results.append(run_step(command, "Ollama LLM benchmark"))
    else:
        results.append({
            "label": "Ollama LLM benchmark",
            "status": "skipped",
            "reason": "Pass --ollama-models with exact installed model names to benchmark.",
        })

    summary = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "output_directory": str(output_dir),
        "steps": results,
        "overall_status": (
            "ok" if all(item.get("status") in {"ok", "skipped"} for item in results) else "error"
        ),
    }
    summary_path = output_dir / "run-summary.json"
    summary_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"\nBenchmark run summary: {summary_path}")
    return 0 if summary["overall_status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
