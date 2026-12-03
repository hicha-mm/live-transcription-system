#!/usr/bin/env python3
"""Reproducible, sequential CPU benchmark for faster-whisper model sizes.

This measures model loading, first generated segment, total transcription time,
RTF and process peak RSS. It does NOT measure WhisperLive streaming latency;
that requires a separate end-to-end streaming benchmark.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


RESULT_PREFIX = "ASR_BENCH_RESULT="


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def edit_distance(a: list[str], b: list[str]) -> int:
    """Levenshtein distance with O(min(n,m)) memory."""
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, token_a in enumerate(a, start=1):
        current = [i]
        for j, token_b in enumerate(b, start=1):
            current.append(min(
                current[j - 1] + 1,
                previous[j] + 1,
                previous[j - 1] + (token_a != token_b),
            ))
        previous = current
    return previous[-1]


def accuracy_metrics(hypothesis: str, reference: str) -> dict[str, float]:
    ref_words = normalize_text(reference).split()
    hyp_words = normalize_text(hypothesis).split()
    ref_chars = list("".join(ref_words))
    hyp_chars = list("".join(hyp_words))
    wer = edit_distance(ref_words, hyp_words) / max(1, len(ref_words))
    cer = edit_distance(ref_chars, hyp_chars) / max(1, len(ref_chars))
    return {"wer": wer, "cer": cer}


def worker(args: argparse.Namespace) -> dict[str, Any]:
    try:
        import psutil
        process = psutil.Process()
        peak_rss = process.memory_info().rss
        stop_monitor = threading.Event()

        def sample_memory() -> None:
            nonlocal peak_rss
            while not stop_monitor.wait(0.05):
                try:
                    peak_rss = max(peak_rss, process.memory_info().rss)
                except (psutil.Error, OSError):
                    break

        monitor = threading.Thread(target=sample_memory, daemon=True)
        monitor.start()
    except ImportError:
        psutil = None
        peak_rss = None
        stop_monitor = None
        monitor = None

    load_started = time.perf_counter()
    load_cpu_started = time.process_time()
    try:
        from faster_whisper import WhisperModel

        model = WhisperModel(
            args.model,
            device=args.device,
            compute_type=args.compute_type,
            cpu_threads=args.cpu_threads,
            num_workers=1,
        )
        load_seconds = time.perf_counter() - load_started
        load_cpu_seconds = time.process_time() - load_cpu_started
        inference_started = time.perf_counter()
        inference_cpu_started = time.process_time()
        segments, info = model.transcribe(
            args.audio,
            language=args.language or None,
            beam_size=1,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=args.vad,
            without_timestamps=False,
        )

        first_segment_seconds = None
        text_parts: list[str] = []
        segment_count = 0
        for segment in segments:
            if first_segment_seconds is None:
                first_segment_seconds = time.perf_counter() - inference_started
            text_parts.append(segment.text.strip())
            segment_count += 1
        inference_seconds = time.perf_counter() - inference_started
        inference_cpu_seconds = time.process_time() - inference_cpu_started
        cpu_core_equivalents = (
            inference_cpu_seconds / inference_seconds if inference_seconds > 0 else None
        )
        transcript = " ".join(part for part in text_parts if part).strip()
        audio_duration = float(getattr(info, "duration", 0.0) or 0.0)
        rtf = inference_seconds / audio_duration if audio_duration > 0 else None

        if monitor is not None:
            stop_monitor.set()
            monitor.join(timeout=1)
            try:
                peak_rss = max(peak_rss or 0, process.memory_info().rss)
            except Exception:
                pass

        result: dict[str, Any] = {
            "status": "ok",
            "model": args.model,
            "device": args.device,
            "compute_type": args.compute_type,
            "cpu_threads": args.cpu_threads,
            "language": getattr(info, "language", args.language),
            "audio_duration_seconds": audio_duration,
            "model_load_seconds": load_seconds,
            "model_load_cpu_seconds": load_cpu_seconds,
            "time_to_first_segment_seconds": first_segment_seconds,
            "transcription_seconds": inference_seconds,
            "inference_cpu_seconds": inference_cpu_seconds,
            "average_cpu_core_equivalents": cpu_core_equivalents,
            "real_time_factor": rtf,
            "segments": segment_count,
            "peak_process_rss_bytes": peak_rss,
        }
        if args.reference:
            reference = Path(args.reference).read_text(encoding="utf-8")
            result["accuracy"] = accuracy_metrics(transcript, reference)
        if args.include_transcript:
            result["transcript"] = transcript
        return result
    except Exception as exc:
        if monitor is not None:
            stop_monitor.set()
            monitor.join(timeout=1)
        return {
            "status": "error",
            "model": args.model,
            "error": f"{type(exc).__name__}: {exc}",
        }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark faster-whisper on a local audio file.")
    parser.add_argument("--audio", required=True, help="Local audio file; no upload is performed.")
    parser.add_argument("--models", default="tiny,base,small,medium", help="Comma-separated model sizes.")
    parser.add_argument("--language", default="fr", help="Language code; use empty string for auto-detection.")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda", "auto"])
    parser.add_argument("--compute-type", default="int8")
    parser.add_argument("--cpu-threads", type=int, default=0, help="0 = detect effective CPU capacity (cgroups included).")
    parser.add_argument("--vad", action="store_true", help="Enable faster-whisper VAD filtering.")
    parser.add_argument("--reference", help="UTF-8 reference transcript for WER/CER.")
    parser.add_argument("--include-transcript", action="store_true", help="Include recognized text in report.")
    parser.add_argument("--output", default="benchmark-results/asr-benchmark.json")
    parser.add_argument("--timeout", type=int, default=1800, help="Per-run timeout in seconds.")
    parser.add_argument("--runs", type=int, default=1, help="Cold-start repetitions per model.")
    parser.add_argument("--_worker-model", help=argparse.SUPPRESS)
    return parser.parse_args()


def mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def run_parent(args: argparse.Namespace) -> int:
    audio = Path(args.audio).expanduser().resolve()
    if args.cpu_threads <= 0:
        detected_cores = os.cpu_count() or 1
        try:
            from tools.hardware_profiler import build_report
            effective = build_report(str(audio.parent))["cpu"].get("effective_cpu_cores")
            if isinstance(effective, (int, float)) and effective > 0:
                detected_cores = effective
        except Exception:
            pass
        args.cpu_threads = max(1, min(4, int(detected_cores)))
    if not audio.is_file():
        print(f"Audio file not found: {audio}", file=sys.stderr)
        return 2
    if args.reference and not Path(args.reference).is_file():
        print(f"Reference file not found: {args.reference}", file=sys.stderr)
        return 2
    if args.runs < 1:
        print("--runs must be at least 1.", file=sys.stderr)
        return 2

    models = [item.strip() for item in args.models.split(",") if item.strip()]
    if not models:
        print("No model selected.", file=sys.stderr)
        return 2

    digest = hashlib.sha256()
    with audio.open("rb") as audio_stream:
        for block in iter(lambda: audio_stream.read(1024 * 1024), b""):
            digest.update(block)
    try:
        from tools.hardware_profiler import build_report
        hardware = build_report(str(audio.parent))
    except Exception as exc:
        hardware = {"profile_error": str(exc)}
    try:
        versions = {
            "faster_whisper": importlib.metadata.version("faster-whisper"),
            "ctranslate2": importlib.metadata.version("ctranslate2"),
        }
    except importlib.metadata.PackageNotFoundError:
        versions = {}

    report: dict[str, Any] = {
        "schema_version": "1.0",
        "benchmark": "faster-whisper-offline-baseline",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "audio_file": audio.name,
        "audio_sha256": digest.hexdigest(),
        "hardware": hardware,
        "versions": versions,
        "repetitions_per_model": args.runs,
        "models": [],
        "important_note": (
            "Each repetition is a fresh process and therefore includes a cold model load. "
            "This is an offline inference baseline, not WhisperLive streaming latency."
        ),
    }

    for model_name in models:
        print(f"Benchmarking {model_name} ({args.runs} cold-start run(s))…", flush=True)
        run_results: list[dict[str, Any]] = []
        for run_index in range(1, args.runs + 1):
            command = [
                sys.executable, str(Path(__file__).resolve()),
                "--audio", str(audio),
                "--models", model_name,
                "--language", args.language,
                "--device", args.device,
                "--compute-type", args.compute_type,
                "--cpu-threads", str(args.cpu_threads),
                "--output", args.output,
                "--timeout", str(args.timeout),
                "--_worker-model", model_name,
            ]
            if args.vad:
                command.append("--vad")
            if args.reference:
                command.extend(["--reference", str(Path(args.reference).resolve())])
            if args.include_transcript:
                command.append("--include-transcript")

            try:
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=args.timeout,
                    check=False,
                    env={
                        **os.environ,
                        "OMP_NUM_THREADS": str(args.cpu_threads),
                        "OPENBLAS_NUM_THREADS": "1",
                        "MKL_NUM_THREADS": "1",
                    },
                )
                marker = next(
                    (line[len(RESULT_PREFIX):] for line in reversed(completed.stdout.splitlines())
                     if line.startswith(RESULT_PREFIX)),
                    None,
                )
                if marker is None:
                    result = {
                        "status": "error",
                        "model": model_name,
                        "run": run_index,
                        "error": "No structured result returned by worker process.",
                        "return_code": completed.returncode,
                        "stderr_tail": completed.stderr[-3000:],
                    }
                else:
                    result = json.loads(marker)
                    result["run"] = run_index
            except subprocess.TimeoutExpired:
                result = {
                    "status": "timeout",
                    "model": model_name,
                    "run": run_index,
                    "error": f"Exceeded {args.timeout} seconds.",
                }

            run_results.append(result)
            if result.get("status") == "ok":
                rtf = result.get("real_time_factor")
                print(
                    f"  run {run_index}: RTF={rtf:.3f}" if rtf is not None
                    else f"  run {run_index}: completed",
                    flush=True,
                )
            else:
                print(f"  run {run_index}: {result.get('status')} — {result.get('error')}", flush=True)

        successful = [item for item in run_results if item.get("status") == "ok"]
        report["models"].append({
            "model": model_name,
            "runs": run_results,
            "summary": {
                "runs_ok": len(successful),
                "mean_model_load_seconds": mean([item["model_load_seconds"] for item in successful]),
                "mean_time_to_first_segment_seconds": mean([
                    item["time_to_first_segment_seconds"] for item in successful
                    if item.get("time_to_first_segment_seconds") is not None
                ]),
                "mean_transcription_seconds": mean([item["transcription_seconds"] for item in successful]),
                "mean_average_cpu_core_equivalents": mean([
                    item["average_cpu_core_equivalents"] for item in successful
                    if item.get("average_cpu_core_equivalents") is not None
                ]),
                "mean_real_time_factor": mean([
                    item["real_time_factor"] for item in successful
                    if item.get("real_time_factor") is not None
                ]),
                "mean_peak_process_rss_bytes": mean([
                    item["peak_process_rss_bytes"] for item in successful
                    if item.get("peak_process_rss_bytes") is not None
                ]),
                "mean_wer": mean([
                    item["accuracy"]["wer"] for item in successful if item.get("accuracy")
                ]),
                "mean_cer": mean([
                    item["accuracy"]["cer"] for item in successful if item.get("accuracy")
                ]),
            },
        })

    successful_models = [
        item for item in report["models"] if item["summary"]["runs_ok"] > 0
    ]
    report["ranking_by_mean_rtf"] = [
        item["model"] for item in sorted(
            successful_models,
            key=lambda item: (
                item["summary"]["mean_real_time_factor"]
                if item["summary"]["mean_real_time_factor"] is not None else float("inf")
            ),
        )
    ]

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nReport written to {output}")
    for item in report["models"]:
        summary = item["summary"]
        print(
            f"  {item['model']:>8}: "
            f"{summary['runs_ok']}/{args.runs} successful, "
            f"mean RTF={summary['mean_real_time_factor']}"
        )
    return 0 if successful_models else 1

def main() -> int:
    args = parse_args()
    if args._worker_model:
        args.model = args._worker_model
        result = worker(args)
        print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))
        return 0 if result.get("status") == "ok" else 1
    return run_parent(args)


if __name__ == "__main__":
    raise SystemExit(main())
