#!/usr/bin/env python3
"""Measure latency and throughput of locally installed Ollama models."""
from __future__ import annotations

import argparse
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx


DEFAULT_PROMPT = (
    "Réponds en français. À partir de cette courte transcription : "
    "'Le client veut une application mobile pour suivre ses commandes. "
    "Il faut envoyer une notification quand le statut change. Le budget et "
    "la date de livraison restent à confirmer.' "
    "Produis un JSON valide avec les clés besoins, contraintes, décisions et "
    "questions_ouvertes. N'invente aucune information."
)


def list_models(client: httpx.Client, base_url: str) -> list[str]:
    response = client.get(f"{base_url.rstrip('/')}/api/tags")
    response.raise_for_status()
    payload = response.json()
    return [item["name"] for item in payload.get("models", []) if item.get("name")]


def ollama_process_metrics() -> tuple[int | None, float | None]:
    try:
        import psutil
    except ImportError:
        return None, None

    total_rss = 0
    total_cpu_percent = 0.0
    found = False
    for process in psutil.process_iter(["name", "cmdline"]):
        try:
            name = process.info.get("name") or ""
            command = " ".join(process.info.get("cmdline") or [])
            if "ollama" in name.lower() or "ollama" in command.lower():
                total_rss += process.memory_info().rss
                total_cpu_percent += process.cpu_percent(interval=None)
                found = True
        except (psutil.Error, OSError):
            continue
    return (total_rss, total_cpu_percent) if found else (None, None)


def benchmark_one(
    client: httpx.Client,
    base_url: str,
    model: str,
    prompt: str,
    run_index: int,
    keep_alive: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    first_token_at: float | None = None
    response_text = ""
    last_payload: dict[str, Any] = {}
    rss_before, _cpu_before = ollama_process_metrics()
    rss_peak = rss_before
    cpu_percent_peak: float | None = None
    try:
        import psutil
        stop_monitor = threading.Event()
        def sample_process_metrics() -> None:
            nonlocal rss_peak, cpu_percent_peak
            while not stop_monitor.wait(0.05):
                current_rss, current_cpu = ollama_process_metrics()
                if current_rss is not None:
                    rss_peak = max(rss_peak or 0, current_rss)
                if current_cpu is not None:
                    cpu_percent_peak = max(cpu_percent_peak or 0.0, current_cpu)
        monitor = threading.Thread(target=sample_process_metrics, daemon=True)
        monitor.start()
    except ImportError:
        stop_monitor = None
        monitor = None

    try:
        with client.stream(
            "POST",
            f"{base_url.rstrip('/')}/api/generate",
            json={
                "model": model,
                "prompt": prompt,
                "stream": True,
                "keep_alive": keep_alive,
                "options": {"temperature": 0.0},
            },
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if not line:
                    continue
                payload = json.loads(line)
                token = payload.get("response", "")
                if token and first_token_at is None:
                    first_token_at = time.perf_counter()
                response_text += token
                last_payload = payload
    finally:
        if monitor is not None:
            stop_monitor.set()
            monitor.join(timeout=1)

    total_seconds = time.perf_counter() - started
    rss_after, cpu_after = ollama_process_metrics()
    if rss_after is not None:
        rss_peak = max(rss_peak or 0, rss_after)
    if cpu_after is not None:
        cpu_percent_peak = max(cpu_percent_peak or 0.0, cpu_after)
    eval_count = last_payload.get("eval_count")
    eval_duration_ns = last_payload.get("eval_duration")
    tokens_per_second = None
    if isinstance(eval_count, int) and isinstance(eval_duration_ns, (int, float)) and eval_duration_ns > 0:
        tokens_per_second = eval_count / (eval_duration_ns / 1_000_000_000)

    return {
        "run": run_index,
        "status": "ok",
        "model": model,
        "time_to_first_token_seconds": (
            first_token_at - started if first_token_at is not None else None
        ),
        "total_seconds": total_seconds,
        "prompt_tokens": last_payload.get("prompt_eval_count"),
        "generated_tokens": eval_count,
        "tokens_per_second": tokens_per_second,
        "load_seconds": (
            last_payload.get("load_duration") / 1_000_000_000
            if isinstance(last_payload.get("load_duration"), (int, float)) else None
        ),
        "ollama_total_seconds": (
            last_payload.get("total_duration") / 1_000_000_000
            if isinstance(last_payload.get("total_duration"), (int, float)) else None
        ),
        "ollama_process_rss_before_bytes": rss_before,
        "ollama_process_rss_peak_bytes": rss_peak,
        "ollama_process_rss_delta_bytes": (
            max(0, rss_peak - rss_before)
            if rss_peak is not None and rss_before is not None else None
        ),
        "ollama_process_rss_after_bytes": rss_after,
        "ollama_cpu_percent_peak": cpu_percent_peak,
        "response": response_text,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark locally installed Ollama models.")
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--models", help="Comma-separated exact model names; omit to list installed models only.")
    parser.add_argument("--prompt", help="UTF-8 prompt file; otherwise a fixed French extraction prompt is used.")
    parser.add_argument("--runs", type=int, default=2, help="Number of sequential runs per model.")
    parser.add_argument("--keep-alive", default="5m")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--output", default="benchmark-results/ollama-benchmark.json")
    args = parser.parse_args()

    if args.runs < 1:
        parser.error("--runs must be at least 1")
    prompt = Path(args.prompt).read_text(encoding="utf-8") if args.prompt else DEFAULT_PROMPT

    try:
        with httpx.Client(timeout=args.timeout) as client:
            installed = list_models(client, args.url)
            if not args.models:
                print("Installed Ollama models:")
                for name in installed:
                    print(f"  - {name}")
                print("\nPass --models with exact model names to run benchmarks.")
                return 0

            selected = [item.strip() for item in args.models.split(",") if item.strip()]
            missing = [item for item in selected if item not in installed]
            if missing:
                print(f"Models not installed: {', '.join(missing)}")
                return 2

            report: dict[str, Any] = {
                "schema_version": "1.0",
                "benchmark": "ollama-generate-latency",
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "ollama_url": args.url,
                "prompt_description": "Fixed French extraction prompt; response text retained for quality review.",
                "runs": [],
            }

            for model in selected:
                print(f"Benchmarking {model}…", flush=True)
                for run_index in range(1, args.runs + 1):
                    try:
                        result = benchmark_one(
                            client, args.url, model, prompt, run_index, args.keep_alive
                        )
                    except (httpx.HTTPError, json.JSONDecodeError) as exc:
                        result = {
                            "run": run_index,
                            "status": "error",
                            "model": model,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    report["runs"].append(result)
                    if result.get("status") == "ok":
                        tps = result.get("tokens_per_second")
                        print(
                            f"  run {run_index}: TTFT={result.get('time_to_first_token_seconds')}s, "
                            f"speed={tps} tokens/s"
                        )
                    else:
                        print(f"  run {run_index}: {result.get('error')}")

            summaries = []
            for model in selected:
                rows = [
                    row for row in report["runs"]
                    if row.get("model") == model and row.get("status") == "ok"
                ]
                if not rows:
                    continue
                ttfts = [row["time_to_first_token_seconds"] for row in rows
                         if row.get("time_to_first_token_seconds") is not None]
                speeds = [row["tokens_per_second"] for row in rows
                          if row.get("tokens_per_second") is not None]
                summaries.append({
                    "model": model,
                    "runs_ok": len(rows),
                    "mean_ttft_seconds": sum(ttfts) / len(ttfts) if ttfts else None,
                    "mean_tokens_per_second": sum(speeds) / len(speeds) if speeds else None,
                    "mean_ollama_process_rss_peak_bytes": (
                        sum(row["ollama_process_rss_peak_bytes"] for row in rows
                            if row.get("ollama_process_rss_peak_bytes") is not None)
                        / len([row for row in rows if row.get("ollama_process_rss_peak_bytes") is not None])
                        if any(row.get("ollama_process_rss_peak_bytes") is not None for row in rows)
                        else None
                    ),
                    "mean_ollama_cpu_percent_peak": (
                        sum(row["ollama_cpu_percent_peak"] for row in rows
                            if row.get("ollama_cpu_percent_peak") is not None)
                        / len([row for row in rows if row.get("ollama_cpu_percent_peak") is not None])
                        if any(row.get("ollama_cpu_percent_peak") is not None for row in rows)
                        else None
                    ),
                })
            report["summary"] = summaries

            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"\nReport written to {output}")
            return 0
    except httpx.ConnectError:
        print(f"Cannot connect to Ollama at {args.url}. Is Ollama running?")
        return 3
    except httpx.HTTPError as exc:
        print(f"Ollama API error: {exc}")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
