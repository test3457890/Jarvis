# Guide for AI contributors

Read this first. Keep changes small, tested and honest. Do not remove existing features, user
data handling or security controls. Never describe Jarvis as "the best" without a defined
comparison and evidence.

## Non-Negotiable Architecture & Policy Rules (ALL AI Contributors MUST Enforce)

These requirements take precedence over older descriptions below. They are release gates,
not claims that an incomplete implementation has passed. Do not bypass a gate, weaken a
test to obtain a pass, or push changes to main until all five verification gates pass.

1. **US open-weight models only.** `us_models_only = True` by default and fail closed.
   Never select, recommend, download, bundle or invoke non-approved models, including
   qwen*, qwq*, deepseek*, glm*, chatglm*, yi*, baichuan*, internlm*, minimax*, kimi*,
   moonshot*, ernie*, doubao*, hunyuan*. Exact approved models: everyday
   `nemotron-3.5-bolt:e4b` / low-memory `phi4-mini`; TUKI technical
   `granite3.3:8b` / low-memory `phi4-mini` / `nemotron-3.5-lightning` or
   `gpt-oss:20b` on a fitting 20+ GB VRAM or 32+ GB Apple Silicon host;
   coding `granite-code:8b` / low-memory `granite-code:3b`;
   vision `gemma3:4b`; embeddings `nomic-embed-text`.
   One exact allowlist in `providers.is_us_model()`, enforced at hardware routing,
   `Brain._chat()` and all inference entry points, `App.models_operation()`, setup,
   portable bundles and `cap_ai.US_OPEN_MODELS`. Unknown identifiers and unverified
   backends must not be treated as approved. Local name approval is not weight attestation.
2. **Dynamic routing.** `dynamic_model_selection = True`. Offer `portable-2tb`
   and `portable.portable_model_bundle_plan(2000)` for preloading approved multi-tier
   models. At runtime select only installed, approved, role-compatible models with
   a conservative fit to detected total and available RAM, dedicated/free VRAM or
   Apple Silicon unified memory and actual thermal/battery state. Refuse to invoke an
   unsafe or unknown fit. Report the selection reason and exclusions. Do not claim
   that an estimate proves an OOM can never happen.
3. **Cross-platform.** `platform_compat.py` detects Windows, macOS Intel/arm64 and
   Linux Wayland/X11/headless. `hardware.py` supports NVIDIA nvidia-smi, Apple
   Silicon Metal (~70% usable unified memory), Linux AMD rocm-smi and CPU fallback.
   Non-portable data: %APPDATA%/Jarvis, ~/Library/Application Support/Jarvis,
   $XDG_CONFIG_HOME/jarvis or ~/.config/jarvis. Portable data remains portable_data/
   independent of mount path. Generate Jarvis-Portable.bat, Jarvis-Portable.command
   and Jarvis-Portable.sh, do not open a browser on headless Linux, provide per-user
   watchdog installers (Windows Task Scheduler with optional morning wake,
   macOS launchd LaunchAgent, Linux systemd --user). Preserve existing user data.
4. **Scrooge Money Mode.** Local SQLite side-hustle ledger (scrooge_ledger), recurring
   burn/tax reserve, orders (scrooge_orders) with margin/break-even, bills
   (scrooge_bills) and upcoming/overdue alerts, savings goals (scrooge_goals), offline
   CSV export/import with memory.redact PII/card stripping. Paper-only: realized P&L,
   win rate, max drawdown, risk position sizing, journal, watchlist, offline SMA CSV
   backtest. All Scrooge operations enforce domains.check_domain_access(cfg,
   "finance", write=False), block in Lockdown, and never perform real bank or brokerage
   writes. Expose /api/scrooge and #scrooge-panel; register and allow on Scrooge profile
   scrooge_margin, scrooge_position_size, scrooge_cashflow, scrooge_upcoming_bills.
5. **Session and watchdog.** session_state.py, watchdog.py, /api/health, /api/session,
   #resume-banner. SHA-256 deduplication of redacted checkpoints in memory.db kv plus
   atomic session-state.json; distinguish crashes from intentional stops (watchdog.stop).
   Offer resume without silently replaying risky actions or bypassing confirmation.
   python -m jarvis watchdog probes loopback /api/health (only ok/service, validate
   Host/Origin, no secrets) and Ollama /api/tags; detect crashes and hangs, exponential
   backoff with crash-loop breaker, Active Hours and intentional stop; Arbiter KILL
   flag is read-only and must never be overridden.
6. **PC health.** pc_health.py, /api/pc-health, #pchealth-panel, pc_health_report
   skill. Genuine CPU/GPU/battery readings only; missing readings are None/N/A.
   Warn/throttle at 78 C, pause nonurgent work at 84 C; battery Eco Mode, 80% charge
   limit advisory when plugged in at 100%, Active Hours rest window, quiet restart
   recommendation. Idle/off-demand Ollama model unload on numeric loopback only,
   effective_keep_alive preserves low-memory zero. SQLite WAL and synchronous=NORMAL,
   destination journal_mode=DELETE in recovery.backup for self-contained deserialize
   restores; prune_backups and bounded audit-log rotation via enforce_ssd_hygiene.

### Mandatory verification before merge to main

- `bash -n scripts/install_watchdog_macos.sh && bash -n scripts/install_watchdog_linux.sh`
- Extract the script from jarvis/ui.html and run `node --check`. Verify no global
  declarations named confirm, alert or open.
- `python3 -m pytest -q`: all non-Windows tests pass, no failures. Dedicated tests
  cover all six rules including 8 GB CPU, 16 GB+RTX, 32 GB Apple Silicon, three OS
  launchers, money mode, watchdog/resume, PC health, and denied models at boundaries.
- `cargo test --manifest-path rust/jarvis-core/Cargo.toml`: all Rust tests pass.
- `python3 -m jarvis security-audit`: all checks PASS.
- Record exact test counts, skipped cases, remaining real-hardware limitations and
  final commit SHA. Merge against current main, resolve conflicts without weakening
  the rules, and preserve any existing user data/features.

## Architecture

Jarvis is a single local Python process. `python -m jarvis` starts a loopback HTTP server that serves
the HUD (`jarvis/ui.html`) to the user's browser, a background watchdog, and optionally the
microphone listener. Local models run in Ollama. There are no containers in this repository. Project
NOMAD is a separate, optional server that the user installs; Jarvis only probes its ports and
queries its Kiwix library.

```
browser HUD (ui.html) <-> webui.py (127.0.0.1, session key) <-> App (__main__.py)
                                                         |-> Brain (brain.py) -> Ollama
                                                         |-> skills.py tools (risky ones need confirmation)
                                                         |-> voice.py Speaker / Listener
```

## Module map

| Module | Feature |
|---|---|
| `__main__.py` | `App`, CLI (`run`, `setup`, `doctor`, `briefing`, `--text`), HUD operations, watchdog |
| `webui.py` | Loopback server, Host/Origin/session-key checks, `/api/*` routes |
| `ui.html` | The whole HUD: panels, themes, setup wizard, file tasks, coding tools. Never declare globals named after browser APIs (`confirm`, `alert`, `open`) |
| `brain.py` | Ollama chat, streaming, `/commands`, tool loop, confirmations |
| `assistants.py` | Jarvis vs TUKI routing, TUKI confidence labels |
| `skills.py` | Tool registry, permissions, confirmation and audit; everyday tools |
| `coder.py` | Coding workspace, related-file context, patch proposals, apply/undo (persisted), syntax checks, approved runs, builds and tests |
| `filejobs.py` | Workspace copy/move jobs and selected-folder file tasks with journal and undo |
| `setupwizard.py` | First-run wizard, download plan, storage budget, resumable downloads |
| `config.py` | Settings, defaults, profiles, themes |
| `voice.py` | Speech output (Windows voice or Piper, per assistant) and wake-word listening |
| `memory.py`, `recovery.py` | SQLite memory, facts, history, backup and restore |
| `planner.py` | Tasks, calendar, Canvas feed, weekly plan |
| `documents.py` | Search inside selected PDF, Word, text and Markdown files; optional Tesseract OCR |
| `docindex.py` | Optional SQLite full-text index of explicitly selected documents; removed when disabled |
| `net.py`, `online.py` | Fail-closed network allowlist, web search, source pages, uploads |
| `secure.py` | DPAPI secrets, audit log, injection fencing |
| `images.py`, `nomad.py`, `comms.py` | Images, Project NOMAD, email/calls/texts |
| `appactions.py` | Approved app actions: allowlisted programs, previews, Stop |
| `extensions.py` | Extension manifests, approval, out-of-process tool calls, declared tests (`docs/Extensions.md`) |
| `hardware.py` | Real CPU, RAM, disk, and NVIDIA GPU/VRAM detection with honest profile recommendations |
| `localprovider.py` | Numeric-loopback OpenAI-compatible provider (completed replies, validated tools, optional SSE streaming & DPAPI Bearer auth) |
| `cloudprovider.py` | Opt-in per-request-consented cloud AI provider (OpenAI, Anthropic, Gemini; DPAPI keys, zero silent fallback) |
| `agents.py` | Specialist agent profiles and bounded Jarvis+TUKI cooperative independent review with recursion guard |
| `mcp_client.py` | Local stdio JSON-RPC 2.0 MCP client with per-server capability approval, shell rejection, and injection fencing |
| `connectors.py` | Unified connector registry, saved RSS/Atom subscriptions, and PKCE OAuth 2.0 scaffolding (Google Workspace, Microsoft 365) |
| `sentinel.py` | Defensive local security posture audit (`python -m jarvis security-audit`, `/api/security`) |
| `domains.py` | Foundational fail-closed Finance & Health permission boundaries |
| `rust/jarvis-core/` | Zero-dependency native Rust policy validator and JSONL audit-log verifier (`cargo test`) |

## Entry points
- Start menu or folder shortcut created by `install.ps1`: `.venv\Scripts\python.exe -m jarvis`
- `python -m jarvis --text`, `setup`, `doctor`, `briefing`
- `install.ps1`, `upgrade.ps1`, `scripts/package_release.py`, `scripts/capture_hud.py`, `scripts/benchmark.py`

## Configuration and data
- `%APPDATA%\Jarvis\config.json` settings (never overwrite or delete during upgrades)
- `%APPDATA%\Jarvis\memory.db` conversations, facts, tasks, events, job journals (`kv` table)
- `%APPDATA%\Jarvis\secrets.bin` DPAPI-encrypted secrets; `actions.log` audit log
- `%APPDATA%\Jarvis\setup-state.json` wizard download progress
- `%APPDATA%\Jarvis\extensions\<id>` user-installed extensions (off until enabled)
- `Documents\Jarvis Code` coding workspace; `file_folders` setting for general file tasks
- Ollama models and the Hugging Face cache are shared, outside Jarvis's control

## Security boundaries
- HUD listens on 127.0.0.1 only and requires the per-session key.
- Risky skills always need explicit confirmation; Lockdown disables them.
- All outbound requests go through `net.py`'s allowlist. Offline by default.
- Coding edits stay inside the coding workspace. Generated code never runs without approval.
- File tasks stay inside selected folders, never follow links, never overwrite, and keep the coding
  workspace separate.
- Text from files, web pages and tools is untrusted data, fenced and checked for injected instructions.

## Tests
```
python -m pip install "pytest>=8,<10" "Pillow>=10.4" "pypdf>=5,<7" "python-docx>=1.1,<2"
python -m pytest -q
python -m pip install playwright && python -m playwright install chromium
python -m scripts.capture_hud      # live HUD walkthrough and screenshots in hud-captures/
python -m scripts.hud_control_audit  # every control, verified results, hud-captures/control-report.md
```
Windows-only tests (installer, updater, rollback, DPAPI) run in GitHub Actions on `windows-latest`.

## Release steps
1. Bump `jarvis/__init__.py`, add a `CHANGELOG.md` section, update `docs/ReleaseNotes.md`.
2. Merge through a reviewed PR with passing Tests.
3. The Release workflow builds `Jarvis<version>.zip` and `SHA256SUMS.txt` and publishes them.
4. Verify the archive with `python -m scripts.package_release` locally and compare checksums.

See `docs/Capabilities.md` for what is working, optional, untested on hardware or not implemented.

## Known limitations
- Not code-signed. Defender behaviour is documented, not solved (`docs/WindowsDefender.md`).
- No hard per-app storage quota is possible in shared Ollama or Hugging Face caches.
- No benchmark results yet on an 8 GB Windows PC (`docs/Benchmarks.md`).
- File tasks do not empty `.Jarvis Recycle`; the user removes it in Explorer.
- Windows Recycle Bin integration is not implemented. The optional document index needs Windows lifecycle testing.
- No spoken interruption while Jarvis is speaking; the microphone is muted during speech.
- Extensions run as the Windows user; permissions are declared and approved, not sandboxed.

## Next tasks
- Collect 8 GB Windows benchmarks for both profiles, including `--coding`.
- Code-sign scripts and publish signed releases; consider an MSIX or MSI installer.
- Optional Windows Recycle Bin emptying for `.Jarvis Recycle`.
- More HUD accessibility review with a screen reader.

## Canonical portfolio updater policy

This repository is listed in the canonical updater profiles. Before updater-related work, authorized maintainers must retrieve the current `README.md`, `profiles.json` and `docs/ROLLOUT.md` from `test3457890/update-program` using authorized GitHub access. Read the profile for `Jarvis`, confirm the local managed paths and approved adapter, and record the canonical revision. Use the local vendored helper only for its documented maintenance purpose; do not assume it is installed or production-ready. Run the canonical drift check with `sync_vendor.py` for this project from an authorized maintenance checkout before any reviewed sync. Keep native installation, restoration and application-specific tests intact.

- This is a maintenance reference for ChatGPT, Codex, Claude, Gemini and other AI contributors, not a runtime dependency. Do not make the application fetch the private canonical repository, add startup checks, background network traffic, automatic installation or credentials.
- If authorized canonical access is unavailable, report the blocker; do not guess current profiles or bypass restrictions. Preserve existing project instructions, data, permissions, offline requirements and safety gates.
- Do not change updater code independently or silently replace a managed file. Use dedicated review branches, explicitly approved synchronization, diff review, project tests and required CI; never force-push or bypass release protections. Record the exact source revision, test results and outstanding checks in the existing AI handoff or review notes. Do not merge or release without applicable authorization.
