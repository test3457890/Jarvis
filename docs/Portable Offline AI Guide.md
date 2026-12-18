# Jarvis Portable Offline AI Guide

## 1. Host Requirements (Windows 10 / 11)

- **Operating System:** Windows 10 (19045+) or Windows 11 x64.
- **Python Runtime:** Python 3.12+ (stored in `.venv` on the external SSD or host).
- **GPU Acceleration (Optional):** NVIDIA GPU with Driver 535+ / CUDA 12+ for GPU offload (`nvidia_cuda`). Systems without an NVIDIA GPU automatically fall back to `cpu_only`.
- **Administrator Privileges:** Only required if you choose to install permanent Windows Firewall outbound-block rules (`Jarvis-Isolate-*`). Normal portable execution runs as a standard user.

## 2. Portable 1 TB / 2 TB External SSD Layout

Bootstrap an external SSD root (e.g. `E:\Jarvis`) using `jarvis.portable.bootstrap_portable_ssd(root)`:

| Directory / File | Purpose |
|---|---|
| `jarvis.portable` | Portable mode marker (auto-detected without hardcoded drive letters). |
| `Jarvis-Portable.bat` | Drive-letter-independent launcher (`%~dp0`, sets `OLLAMA_MODELS`, `OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1`, `DO_NOT_TRACK=1`). |
| `portable_data/` | `config.json`, `memory.db`, `actions.log`, `notes/`, `sha256_manifest.json`, `portable_vault.enc.json`. |
| `models/` | Local GGUF/Ollama weights (`OLLAMA_MODELS`) and neural voice packs. |
| `knowledge/` | Offline collections (`wikipedia/`, `technical_docs/`, `cybersecurity/`, `reference_manuals/`, `user_documents/`). |
| `workspace/` | Isolated coding workspace (`code_dir`). |
| `backups/` | Online SQLite backups + SHA-256 `backup_manifest.json` for crash/unclean-removal recovery. |

## 3. Supported Local Model Families & Storage Estimates

| Model | Family | Approx. Disk | Min VRAM (GPU) | Min RAM |
|---|---|---:|---:|---:|
| `qwen3:4b` | Alibaba Qwen | 2.6 GB | 3.5 GB | 8 GB |
| `qwen3:8b` | Alibaba Qwen | 5.2 GB | 6.5 GB | 16 GB |
| `qwen3:14b` | Alibaba Qwen | 9.3 GB | 12.0 GB | 24 GB |
| `qwen2.5-coder:7b` | Alibaba Qwen | 4.7 GB | 6.0 GB | 16 GB |
| `qwen2.5-coder:14b` | Alibaba Qwen | 9.0 GB | 12.0 GB | 24 GB |
| `nemotron-mini:4b` | NVIDIA Nemotron | 2.7 GB | 3.6 GB | 8 GB |
| `nemotron-3-nano` | NVIDIA Nemotron | 4.5 GB | 6.0 GB | 16 GB |
| `gpt-oss:20b` | OpenAI `gpt-oss` | 13.8 GB | 15.0 GB | 32 GB |

## 4. Network Isolation & Security Controls

- **Process Environment Isolation (`jarvis/isolation.py`):** Strips `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`, enforces `127.0.0.1` loopback-only endpoints, and disables Ollama/HuggingFace telemetry and cloud pulls (`OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1`).
- **Windows Firewall Preview & Audit:** `isolation.firewall_rule_specs()` generates non-mutating `netsh advfirewall firewall` outbound-block rules for inference binaries; `isolation.audit_windows_firewall()` inspects active rules read-only. Permanent firewall rules are **never** applied without explicit administrator approval.
- **Canvas LMS:** Strictly read-only (`canvas_feed_url` ICS calendar feed only).
- **Safe Eject & Recovery:** Use `portable.safe_shutdown_and_prepare_eject()` to flush SQLite WAL, create a SHA-256-verified backup, and lock `PortableVault` before unplugging the SSD.

## 5. Unresolved Limitations & Hardware Verification Gates

- Multi-PC portability (including non-NVIDIA CPU-only systems), OS firewall packet-capture verification, and Quadro RTX 5000 (16 GB VRAM) live benchmarks remain **pending hardware verification** until tested on those target machines.
- `nemotron` and `gpt-oss` models are cataloged and routed in `jarvis/providers.py`, but live timing/accuracy benchmarks on this host currently cover only the locally installed Qwen models (`qwen3:8b`, `qwen2.5-coder:7b`).
