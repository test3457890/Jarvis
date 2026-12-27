# Jarvis Portable Offline AI Guide

## 1. Host Requirements (Windows, macOS, Linux)

- **Operating System:** Windows 10/11, macOS Intel or Apple Silicon, Linux X11/Wayland or headless. Live platform validation is still required.
- **Python Runtime:** Python 3.12+ (stored in `.venv` on the external SSD or host).
- **GPU Acceleration (Optional):** NVIDIA GPU with Driver 535+ / CUDA 12+ for GPU offload (`nvidia_cuda`). Apple Silicon uses a conservative unified memory budget, Linux AMD uses detected ROCm VRAM, and CPU-only hosts use available RAM.
- **Administrator Privileges:** Only required if you choose to install permanent Windows Firewall outbound-block rules (`Jarvis-Isolate-*`). Normal portable execution runs as a standard user.

## 2. Portable 1 TB / 2 TB External SSD Layout

Bootstrap an external SSD root (e.g. `E:\Jarvis`) using `jarvis.portable.bootstrap_portable_ssd(root)`:

| Directory / File | Purpose |
|---|---|
| `jarvis.portable` | Portable mode marker (auto-detected without hardcoded drive letters). |
| `Jarvis-Portable.bat` | Drive-letter-independent launcher (`%~dp0`, sets `OLLAMA_MODELS`, `OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1`, `DO_NOT_TRACK=1`). |
| `Jarvis-Portable.command`, `Jarvis-Portable.sh` | Mount-independent macOS and Linux launchers. Install dependencies on each host. |
| `portable_data/` | `config.json`, `memory.db`, `actions.log`, `notes/`, `sha256_manifest.json`, `portable_vault.enc.json`. |
| `models/` | Local GGUF/Ollama weights (`OLLAMA_MODELS`) and neural voice packs. |
| `knowledge/` | Offline collections (`wikipedia/`, `technical_docs/`, `cybersecurity/`, `reference_manuals/`, `user_documents/`). |
| `workspace/` | Isolated coding workspace (`code_dir`). |
| `backups/` | Online SQLite backups + SHA-256 `backup_manifest.json` for crash/unclean-removal recovery. |

## 3. Supported Local Model Families & Storage Estimates

| Model | Family | Approx. Disk | Min VRAM (GPU) | Min RAM |
|---|---|---:|---:|---:|
| `nemotron-3.5-bolt:e4b` | NVIDIA | 7.9 GB | 10 GiB | 16 GiB |
| `phi4-mini` | Microsoft | 2.5 GB | 3.5 GiB | 8 GiB |
| `granite3.3:8b` | IBM | 4.9 GB | 6.5 GiB | 16 GiB |
| `granite-code:8b` | IBM | 4.6 GB | 6.5 GiB | 16 GiB |
| `granite-code:3b` | IBM | 2.0 GB | 3.5 GiB | 8 GiB |
| `nemotron-3.5-lightning` | NVIDIA | 20 GB | 22 GiB | 32 GiB |
| `gpt-oss:20b` | OpenAI | 13.8 GB | 18 GiB | 32 GiB |
| `gemma3:4b` | Google | 3.3 GB | 5 GiB | 8 GiB |
| `nomic-embed-text` | Nomic | 0.27 GB | 0.8 GiB | 4 GiB |

These are planning estimates, not measured allocations. Setup's portable-2tb profile
plans all approved tiers; downloads require explicit approval. The runtime must use
installed approved models that fit observed host budgets, not blindly load all tiers.

## 4. Network Isolation & Security Controls

- **Process Environment Isolation (`jarvis/isolation.py`):** Strips `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`, enforces `127.0.0.1` loopback-only endpoints, and disables Ollama/HuggingFace telemetry and cloud pulls (`OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1`).
- **Windows Firewall Preview & Audit:** `isolation.firewall_rule_specs()` generates non-mutating `netsh advfirewall firewall` outbound-block rules for inference binaries; `isolation.audit_windows_firewall()` inspects active rules read-only. Permanent firewall rules are **never** applied without explicit administrator approval.
- **Canvas LMS:** Strictly read-only (`canvas_feed_url` ICS calendar feed only).
- **Safe Eject & Recovery:** Use `portable.safe_shutdown_and_prepare_eject()` to flush SQLite WAL, create a SHA-256-verified backup, and lock `PortableVault` before unplugging the SSD.

## 5. Unresolved Limitations & Hardware Verification Gates

- Multi-PC portability (including non-NVIDIA CPU-only systems), OS firewall packet-capture verification, and Quadro RTX 5000 (16 GB VRAM) live benchmarks remain **pending hardware verification** until tested on those target machines.
- Historical benchmarks predate the US-only model policy and are not current recommendations. Run fresh live benchmarks for the approved models on each target host.
