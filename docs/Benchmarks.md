# Benchmarks

## Live Windows 11 Hardware Measurements (RTX 4060 8 GB VRAM)

Measured live via `python -m scripts.benchmark --coding --yes` on **Windows 11**, **13th Gen Intel Core i7-13650HX (14C/20T)**, **39.69 GB RAM**, **NVIDIA GeForce RTX 4060 Laptop GPU (8.0 GB VRAM, Driver 616.87)**, **Ollama 0.40.16**.

### Before vs. After (Foundational Routing & `keep_alive` Fixes)

| Measure | Baseline (`4c01544`) | After Overhaul (`feat/comprehensive-overhaul`) | Notes |
|---|---:|---:|---|
| **Jarvis Everyday (`qwen3:8b`, cold)** | `128.25s` total / `103.45s` TTFT | **`7.56s` total / `6.70s` TTFT** (`6.07s` load) | **34.89 tok/s**, 0 reasoning chars |
| **Jarvis Everyday (`qwen3:8b`, warm)** | — | **`6.48s` total / `5.20s` TTFT** | **36.71 tok/s** |
| **TUKI Technical (`qwen3:8b`, warm, `think: true`)** | `29.99s` total / `19.93s` TTFT | `43.17s` total / `29.86s` TTFT (`0.025s` load) | **44.35 tok/s**, `5,652` reasoning chars, `2,239` visible chars (`1,850` output tokens) |
| **Coding (`empty-average`, `qwen2.5-coder:7b`)** | `46.25s` (passed 2/2) | **`14.03s`** (passed 2/2) | |
| **Coding (`title-case`, `qwen2.5-coder:7b`)** | `9.38s` (passed 1/1) | `13.37s` (passed 1/1) | |
| **Coding (`two-files`, `qwen2.5-coder:7b`)** | Failed (patch mismatch) | **`7.14s`** (passed 1/1) | Fixed blank-line-tolerant unique match in `coder._apply_edits()` |
| **Coding (`dict-merge`, `qwen2.5-coder:7b`)** | — | **`7.23s`** (passed 1/1) | New expanded benchmark task |
| **Coding (`clamp-range`, `qwen2.5-coder:7b`)** | — | **`7.15s`** (passed 1/1) | New expanded benchmark task |
| **Coding Suite Overall** | 2/3 passed (66.7%) | **5/5 passed (100.0%)** | `valid_proposals: 5/5`, `tests_passed: 5/5` |

### Multi-Family Comparison (`scripts.benchmark_families`, RTX 4060 8 GB)

| Model | Everyday Rewrite | Math (`1820 - 42.5`) | Tool Call (`calculate`) | Free VRAM After | Findings |
|---|---|---|---|---:|---|
| **`qwen3:8b`** | `6.77s` cold (`41.98 tok/s`, 9 tok) | **`0.94s`** warm (`48.09 tok/s`, `1777.5 GB` correct) | `1.97s` (`["calculate"]`) | `1.87 GB` | Most concise & accurate when `think: false`; fits 8 GB VRAM |
| **`qwen3:4b`** | `10.82s` (`79.71 tok/s`, 670 tok) | `11.73s` (`79.61 tok/s`, 921 tok) | `5.76s` (`["calculate"]`) | `4.05 GB` | Fast tok/s, but emits verbose reasoning even with `think: false` (unpaired `</think>` stripped in `brain.py`) |
| **`nemotron-mini:4b`** | `5.83s` cold (**`91.99 tok/s`**, 10 tok) | `0.21s` (`95.18 tok/s`, incomplete `1820 - 42.5`) | **`1.12s`** (`["calculate"]`) | **`5.02 GB`** | Fastest tok/s & lowest VRAM; great for fast tool/chat, weaker on unassisted arithmetic |
| **`phi4-mini` (MIT)** | `10.80s` cold (`87.79 tok/s`, 9 tok); **`3.94s`** warm (`79.92 tok/s`) | — | — | `4.20 GB` | Clean, concise US MIT-licensed everyday model; zero leaked thinking |
| **`granite3.3:8b` (Apache-2.0)** | — | `18.15s` TUKI (`39.59 tok/s`, 444 tok) | — | — | Clean technical explanations, but scored **2/5 (40%)** on the 5-task `SEARCH/REPLACE` coding suite |
| **`granite-code:8b` (Apache-2.0)** | — | — | — | — | Scored **4/5 valid proposals, 3/5 tests passed (60%)** on the 5-task coding suite |
| **Concurrent Chat + Embed** | `qwen3:4b` + `nomic-embed-text` | — | — | `0.98 GB` | `10.79s` wall time, `chat_ok: true`, `embed_dims: 768` |

### Live Voice Pipeline (Windows 11, CPU STT + Kokoro-82M + SAPI5 TTS)

Measured live on `docs/measurements/voice-samples/kokoro_jarvis_george.wav` (`8.917s` reference audio) and live `kokoro_onnx` synthesis:

| Component | Engine / Model | Cold Load / TTFA | Synthesis / Transcribe | RTF | Notes |
|---|---|---:|---:|---:|---|
| **STT** | `faster-whisper` (`small.en`, CPU `int8`) | `7.23s` | **`3.03s`** | `0.34` | `local_files_only=True` enforced offline; 19/20 words exact (~10% WER: `SQLite` → `Sequel light`); `scripts/benchmark.py --audio` now decodes `.wav` via `wave`+`numpy` to avoid `av==19.0.2` `metadata_errors` crash |
| **Neural TTS** | `kokoro_onnx` (`kokoro-v1.0.onnx` FP32, `bm_george`) | **`1.80s` TTFA** | `4.97s` (`4.693s` audio) | `1.059` | Provisioned via `uv 0.14.0` in Python 3.12 runtime; SHA-256 verified (`CPUExecutionProvider` fallback during concurrent GPU load) |
| **TTS Baseline** | `windows_sapi` (`Microsoft David Desktop`) | — | **`0.602s`** (`8.973s` audio) | `0.067` | Pronounced `SQLite` as `Sequel-light` via `apply_pronunciation()` |

### Pending Target Hardware Measurements
- **Quadro RTX 5000 (16 GB VRAM) & 32 GB RAM**: Not yet measured on target workstation.
- **CPU-only Windows host (no NVIDIA GPU)**: Not yet measured.
- **`nemotron-3-nano` & OpenAI `gpt-oss:20b` live comparisons**: Cataloged and routed in `jarvis/providers.py`; awaiting local model weights for live timing on 16 GB VRAM.
- **Live voice/Kokoro + packet-capture isolation audit**: Pending hardware/admin test pass.

## What the benchmark measures (since increment 2)

| Measure | How |
|---|---|
| Reply time | Wall time for one Jarvis and one TUKI prompt |
| First text and first sentence | Time to the first streamed token, and to the first complete sentence. Talk mode starts speaking at the first sentence, so this approximates the first spoken response. Audio playback time is not included. |
| Peak memory | Sampled every 0.2 s: the Jarvis process and all Ollama processes |
| Coding success (`--coding`) | Three small projects: valid proposal, applied, tests passed. The script asks before running generated code unless `--yes` is given |

`tests/test_benchmark_harness.py` checks the harness with stubbed models. Those are not results.

## How to record results on the target PC

From the Jarvis folder, after the setup wizard finishes:

```powershell
& .\.venv\Scripts\python.exe -m scripts.benchmark
& .\.venv\Scripts\python.exe -m scripts.benchmark --coding
& .\.venv\Scripts\python.exe -m scripts.benchmark --audio sample.wav --expected "Jarvis read my briefing"
```

The report is saved in the local Jarvis benchmarks folder with the hardware details. Record, for both
the Standard and the 8 GB low-memory profile:

| Measure | Standard | Low memory |
|---|---|---|
| Time to first text, Jarvis everyday question | not measured | not measured |
| Time to first text, TUKI technical question | not measured | not measured |
| Time to first complete sentence | not measured | not measured |
| Coding proposal time for a small fix | not measured | not measured |
| Coding suite: valid proposals / tests passed (of 3) | not measured | not measured |
| Peak memory during a reply | not measured | not measured |
| Speech word error rate on the labelled sample | not measured | not measured |

## Known limitations
- Model quality depends on the installed Ollama models. Smaller low-memory models produce weaker
  patches and are more likely to return a SEARCH block that does not match. Jarvis then saves nothing.
- Unloading models after each reply (low-memory profile) saves memory and adds load time.

## Document search (measured in the development container, not on Windows)

`python -m scripts.measure_document_search --ocr` on 2 CPUs, Linux, Python 3.13, local disk:
The [sample measurement output](measurements/document-search-development.json) records one run.

| Measure | Result |
|---|---|
| Search 200 text files and 20 text PDFs (search stops at 200 documents) | 0.07 to 0.16 s per query |
| OCR of 5 scanned PDF pages, first search | 0.59 s |
| Same OCR search again (session cache) | 0.003 s |

A persistent index was not added in this historical measurement: searches at the current 200-document limit already finish in
well under a second here. Re-measure on the Windows PC. If searches there take more than a
second, or the limit is raised, an index becomes worth adding.
