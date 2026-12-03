# Hardware profile and model benchmarks

These tools form the first infrastructure step. They do not start a server,
change system settings, or upload audio/data. Run them on each machine to
collect a hardware profile and comparable local measurements.

## 1. Install tool dependencies

From the repository root:

```bash
python3 -m venv .venv-tools
source .venv-tools/bin/activate
pip install -r tools/requirements.txt
```

For ASR benchmarks, install faster-whisper in this environment:

```bash
pip install faster-whisper
```

The first run may download model weights. Model downloads are cached by the
underlying Hugging Face/CTranslate2 tooling. Audio and transcripts remain local.
The detected CPU budget considers cgroup CPU quotas when available.

## 2. Detect hardware

```bash
python tools/hardware_profiler.py --output benchmark-results/hardware-profile.json
```

Run it natively on Ubuntu/Fedora/Windows for host information. If run inside a
container, cgroup limits are reported, but host CPU/RAM may be masked or limited.
The tool is read-only.

Fields include CPU model, physical/logical cores where detectable, effective
CPU capacity, total and available RAM, visible cgroup memory limits, GPU devices
when detectable, disk capacity and Docker status.

## 3. Benchmark faster-whisper

Use a short representative audio file in French (ideally 3–10 minutes) with a
reference transcript if you want WER/CER accuracy metrics.

```bash
python tools/benchmark_asr.py \
  --audio /path/to/sample-fr.wav \
  --models tiny,base,small,medium \
  --language fr \
  --device cpu \
  --compute-type int8 \
  --cpu-threads 0 \
  --runs 3 \
  --reference /path/to/reference.txt \
  --output benchmark-results/asr-minipc.json
```

With `--cpu-threads 0`, the tool chooses a conservative thread count from the
available CPU budget (including cgroup constraints). Each repetition runs in a
fresh process, so model memory from one run cannot leak into the next. Use
`--runs 3` or more for a stronger comparison. Results include model load time,
time to first generated segment, total inference time, real-time factor (RTF),
segment count, peak process RSS and average CPU core-equivalents, optional WER/CER,
hardware profile, software versions and source-audio SHA-256. A first run may
include the initial model download in its load time.

RTF = transcription wall time / audio duration. Below 1.0 means the model
processed that file faster than its playback duration. This is an offline
faster-whisper baseline; it does **not** measure WhisperLive partial streaming
latency. A separate end-to-end streaming benchmark is required after the ASR
gateway protocol is fixed.

Accuracy metrics are comparable only when the reference transcript is carefully
aligned with the test audio and normalized consistently. The report does not
include the recognized text unless `--include-transcript` is set.

## 4. Discover and benchmark Ollama models

List installed models:

```bash
python tools/benchmark_ollama.py
```

Benchmark selected local models (models must already be pulled):

```bash
python tools/benchmark_ollama.py \
  --models qwen2.5:3b,mistral:7b \
  --runs 3 \
  --output benchmark-results/ollama-minipc.json
```

The fixed French prompt tests extraction into structured JSON-like content.
The script measures time to first generated token, total duration, generated
tokens/second, Ollama-reported load/generation timings and (when psutil can see the Ollama process) sampled Ollama RSS. The response is
retained in the report for manual quality review.

Run models sequentially. On a 20 GB host, do not benchmark multiple large models
in parallel: it can force swapping and distort all results. Choose models based
on the detected available memory and the ASR workload that must remain active.

## 5. One-command benchmark run

Run the profiler and selected benchmarks sequentially:

```bash
python tools/run_benchmarks.py \
  --audio /path/to/sample-fr.wav \
  --reference /path/to/reference.txt \
  --asr-models tiny,base,small \
  --asr-runs 3 \
  --ollama-models qwen2.5:3b \
  --ollama-runs 3
```

All reports are grouped in a timestamped directory under `benchmark-results/`.
Pass `--audio` only when you are ready to benchmark actual speech. Pass exact
model names from `ollama list` for the LLM phase.

## 6. Benchmark protocol

For comparable results:

1. Use the same audio file and reference transcript for every ASR model.
2. Keep CPU thread count, language, VAD and compute type fixed for a comparison.
3. Close unnecessary background applications.
4. Use repeated runs; ASR repetitions are cold-start process runs and include
   model loading. Compare load and inference times separately.
5. Record ambient CPU load and available memory before each run.
6. Benchmark ASR alone, then ASR + LLM, then the full stack with storage/background
   tasks.
7. Do not select solely on raw RTF: review WER/CER, names, numbers, acronyms and
   French technical vocabulary.
8. Keep reports together with hardware profile, software versions and source
   audio checksum.

## 7. Interpretation

- **ASR RTF** measures offline processing speed, not live partial latency.
- **Time to first segment** is measured after transcription begins; it is not the
  same as browser-to-server end-to-end latency.
- **Ollama TTFT** includes model loading if that model was not already resident.
- **Peak process RSS** is measured for the benchmark process only; model/runtime
  shared memory and other containers may add further host memory use.
- The final selection must be tested under concurrent ASR + LLM load on the
  MiniPC, because the live ASR process needs predictable CPU availability.

## Next benchmark tool

After the ASR gateway is integrated with WhisperLive, add a streaming benchmark
that sends timestamped PCM/Opus chunks at real playback cadence and measures:
input-to-first-partial, partial-to-committed delay, gaps, reconnect recovery,
CPU and RAM while Ollama is also running.
