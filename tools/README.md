# Hardware profile and model benchmarks

These tools form the first infrastructure step. They do not start a server,
change system settings, or upload audio/data. Run them on each machine to
collect a hardware profile and comparable local measurements.

## 1. Install tool dependencies

Python 3.10+ is required. From the repository root:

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
latency. Use the dedicated WhisperLive streaming test below for input-to-partial
and segment commit delay.

Accuracy metrics are comparable only when the reference transcript is carefully
aligned with the test audio and normalized consistently. The report does not
include the recognized text unless `--include-transcript` is set.

## 4. Benchmark WhisperLive streaming

Start the official CPU-only WhisperLive image on the MiniPC. Keep the
model cache in a persistent Docker volume.

For a client on the same host, publish only on localhost:

```bash
docker volume create whisperlive-cache
docker run --rm --name whisperlive \
  -p 127.0.0.1:9090:9090 \
  -v whisperlive-cache:/root/.cache/whisper-live \
  ghcr.io/collabora/whisperlive-cpu:latest \
  --port 9090 --backend faster_whisper \
  --max_clients 1 --max_connection_time 3600 --omp_num_threads 2 \
  --cache_path /root/.cache/whisper-live
```

For a client on another device, bind the published port to the MiniPC's Tailscale
IPv4 address instead of localhost, for example `-p 100.x.y.z:9090:9090`. Use the
same tailnet address with `--stream-host`. Do not expose port 9090 to the public
Internet; restrict host firewall access to your tailnet. The `:latest` image is
used here only for this initial benchmark; a deployed service should pin a
specific image version or digest.

Install the Python client-side benchmark dependencies from `tools/requirements.txt`.
Prepare a WAV file in mono, 16 kHz, signed 16-bit PCM, then run this on a client
machine. The script sends 100 ms chunks at real playback cadence:

```bash
python tools/benchmark_whisperlive_stream.py \
  --host 100.x.y.z --port 9090 \
  --audio /path/to/sample-fr-16k-mono.wav \
  --model small --language fr \
  --reference /path/to/reference.txt \
  --output benchmark-results/whisperlive-small.json
```

Restart the WhisperLive server between model sizes when comparing cold model
loads. This test records server-ready time, time to first partial, time to first
committed segment, estimated commit lag, stream duration and optional WER/CER.
The client is remote-capable; when it runs on another device, the reported
latencies include that network path. Use the MiniPC LAN or Tailscale address.

## 5. Discover and benchmark Ollama models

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
tokens/second, Ollama-reported load/generation timings and (when psutil can see the Ollama process) sampled Ollama RSS and CPU percentage. The response is retained in the report for manual quality review. CPU percentage may exceed 100% because it is summed across Ollama processes/cores; metrics may be unavailable when Ollama is isolated in a PID namespace.

Run models sequentially. On a 20 GB host, do not benchmark multiple large models
in parallel: it can force swapping and distort all results. Choose models based
on the detected available memory and the ASR workload that must remain active.

## 6. One-command benchmark run

Run the profiler and selected benchmarks sequentially:

```bash
python tools/run_benchmarks.py \
  --audio /path/to/sample-fr.wav \
  --reference /path/to/reference.txt \
  --asr-models tiny,base,small \
  --asr-runs 3 \
  --stream-audio /path/to/sample-fr-16k-mono.wav \
  --stream-host 100.x.y.z --stream-model small \
  --ollama-models qwen2.5:3b \
  --ollama-runs 3
```

All reports are grouped in a timestamped directory under `benchmark-results/`.
Pass `--audio` only when you are ready to benchmark actual speech. Pass exact
model names from `ollama list` for the LLM phase.

## 7. Benchmark protocol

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

## 8. Interpretation

- **ASR RTF** measures offline processing speed, not live partial latency.
- **Time to first segment** is measured after transcription begins; it is not the
  same as browser-to-server end-to-end latency.
- **Ollama TTFT** includes model loading if that model was not already resident.
- **Peak process RSS** is measured for the benchmark process only; model/runtime
  shared memory and other containers may add further host memory use.
- The final selection must be tested under concurrent ASR + LLM load on the
  MiniPC, because the live ASR process needs predictable CPU availability.

## Next benchmark improvements

- Measure CPU/RAM on the WhisperLive server process or container during the
  streaming test (the current stream test records client-visible latency).
- Repeat the streaming test over local LAN and Tailscale, then inject latency,
  jitter and temporary disconnects to validate recovery.
- Run ASR + Ollama concurrently and record whether the live transcription falls
  behind when the LLM is generating.
- Add a small, consented French test corpus with reference transcripts covering
  accents, proper names, numbers and domain vocabulary.
- Add a recommendation report that selects a model only after balancing WER/CER,
  streaming latency, CPU, peak RAM and concurrent workload.
