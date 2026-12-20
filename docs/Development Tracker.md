# Jarvis Next Generation — Master Development Tracker

**Updated:** November 28, 2026  
**Active Branch:** `feature/jarvis-command-center` (base `4a48f4c`; current verification and remediation recorded below)
**Stable Release Preserved:** `v1.4.1` (remains stable until Next-Gen PRs are independently reviewed and merged)  
**Reference Inventory:** See [Reference Comparison and Inventory](Reference%20Comparison%20and%20Inventory.md), [Third Party Attribution](Third%20Party%20Attribution.md), and [Mobile Companion Architecture](Mobile%20Companion%20Architecture.md).

---

## Command Center continuation — November 28, 2026

This section supersedes older branch and test-count statements below. Earlier phase entries describe the previous agent's reported results; they do not establish current end-to-end verification.

| Capability | Current classification | Evidence and next gate |
|---|---|---|
| Local HTTP and 19-workspace HUD | Implemented but only partially verified | React build succeeds; 19 navigation targets and API routes exist. Functional controls and real integrations still need a workspace-by-workspace browser audit. The modern approval event mismatch was fixed in this slice. |
| Windows desktop control | Partially implemented | Window focus/state and approved hotkeys have execution paths; accessibility tree inspection exists. Click/type control actions were placeholders returning false success and are now explicitly blocked. Real Windows UI execution and multi-monitor workflows remain unverified. |
| Sensitive action approval | Partially implemented | Desktop, device enrollment/removal, camera recording, and container-kill API requests now create an exact-action, one-use, 60-second server-side confirmation instead of accepting a caller-supplied `approved` boolean. Other sensitive routes still require a full authorization audit. This is an application-level gate; local processes running as the same OS user are not isolated from the loopback session. |
| Agent plans and automation | Partially implemented | Cooperative plan and automation persistence have tests; the visual builder does not establish unattended, verified multi-app execution. |
| Local model routing and neural voice | Implemented but only partially verified | Model/voice adapters and fixtures exist. Live hardware concurrency, licensing review, physical microphone and speaker behavior still need verification. |
| Docker execution | Partially implemented; requires additional software on other hosts | The HTTP workspace offers preview and kill, but no actual run action. Docker Desktop daemon and a local `python:3.12-slim` image were present on this host; an actual network-disabled, non-root, read-only-rootfs run exited 0 and reported Python 3.12.16. The argument builder now forbids automatic pulls and network access pending destination allowlists. |
| Smart home and cameras | Requires external credentials and physical hardware | Registry and local event records exist. Device connectivity, real camera previews, and actual recording control are not verified. |
| Cloud providers and productivity connectors | Requires external credentials | Provider and connector registries exist; live OAuth/API workflows are not established by fixtures. |
| Mobile companion | Requires physical hardware and another operating system for iOS | Pairing code and architecture exist. The Android debug APK CI build passes; device communication and an iOS build remain outstanding. |
| Covert tracking, authentication bypass, retaliatory cyber actions | Inappropriate or unsupported | Explicitly outside product scope. |

**Priority continuation:** P0 finish the authorization audit across all HTTP actions, fix remaining regression and watchdog lifecycle defects, and run all 19 HUD workspaces against the live server. P1 implement actual accessibility click/type only with control identity verification and cancellation; run container jobs only after Docker daemon verification; test real model and voice paths. P2 complete connector and workflow execution with credentials and device-specific grants. P3 mobile builds, clean installation, performance and release checks.

**Repository audit:** Remote branches fetched; specified commits `c05f335`, `4a48f4c`, and `028d133` exist. Draft PR [#45](https://github.com/test3457890/Jarvis/pull/45) is open against `main`; the most recent merged PR is #44 for v1.4.1. The earlier reference comparison is preserved in `Reference Comparison and Inventory.md`. No external code was copied in this slice.

**Current verification:** The initial system Python 3.15 run yielded 400 passed, 5 failed, 7 skipped before dependencies and fixes. After fixing watchdog lifecycle and intermittent Windows HTTP rejection resets, the clean `.venv` combined suite completed with **409 passed, 7 skipped in 113.07 seconds**. Ten repeated malformed HTTP framing sets passed (50 cases). Rust: **6 passed**. React/TypeScript production build: passed. Legacy HUD browser audit: **73/73**. Modern Command Center browser audit: **31/31**, including authenticated backend reads for all 19 workspaces; this does not assert full feature completion.

**PR verification:** Commit `d95083b` passed every reported PR check: Python 3.12 on Windows and Ubuntu, Rust policy tests, HUD capture/audit, Windows install and first launch, Android debug APK, CodeQL analysis for Actions/Python/Rust, and the CodeQL PR alert gate. The Windows runner could not produce SAPI audio frames; the production synthesizer now errors on empty output, while the CI-only live SAPI assertion skips on that exact condition. Local targeted tests for the final fix: **21 passed**.

---

## 1. Phased Implementation Roadmap (Manageable PR Slices)

| Phase | Scope | Key Modules & Tests | Status |
|---|---|---|---|
| **Phase 0 (Prep)** | Sync `main` (`v1.4.1`) & `feature/jarvis-next-phase`, baseline tests (342 Py + 4 Rust), full AST/code inventory of `ankitjha67/JARVIS` (64 modules / 231 tools / 8 providers / 84+24 ideas) & `OpenJarvis`, license audit, Master Tracker | `docs/Reference Comparison and Inventory.md`, `docs/Third Party Attribution.md`, `docs/Development Tracker.md` | **Completed** |
| **Phase 1 (Foundation & HUD)** | Live System Vitals (`psutil` + `nvidia-smi` + SVG sparklines + top processes), 9+ AI Provider Registry (Ollama, LM Studio, Local OpenAI-compat, OpenAI, Anthropic, Gemini, NVIDIA NIM, OpenRouter, Groq, Custom HTTPS OpenAI-compat) with `privacy_mode` (`local`/`hybrid`/`cloud`), complexity tiering, USD cost estimation, **policy-enforced audited Fast-Path**, T0–T3 risk tiers, `dry_run()` inspector, stale-target `stat()` guard, Undo Journal, secret redaction, and HUD Vitals/Providers/Audit panels | `jarvis/telemetry.py`, `jarvis/providers.py`, `jarvis/fastpath.py`, `jarvis/undo.py`, `jarvis/cloudprovider.py`, `jarvis/skills.py`, `jarvis/secure.py`, `jarvis/ui.html`, `tests/test_nextgen_phase1.py` | **Completed & Verified** |
| **Phase 2 (Agents, Tasks & Memory)** | Persistent Background Task Engine with SQLite checkpoints, crash recovery (`recovered`), cancellation, parallel T0 execution & wired outcome verification; telemetry Condition Monitors; Workflow/Macro recorder & policy-enforced playback; Reviewable Memory Extraction & Daily Summary; HUD Runs/Monitors panel | `jarvis/bgtasks.py`, `jarvis/monitors.py`, `jarvis/macros.py`, `jarvis/memextract.py`, `jarvis/ui.html`, `tests/test_nextgen_phase2.py` | **Completed & Verified** |
| **Phase 3 (Computer Automation & Rust Policy)** | Redacted Clipboard History with pinning & search; Windows desktop window enumeration & confirmed focus; Screenshot organizer & tagging; Safe project scaffolding inside `code_dir`; Fail-closed Playwright public-HTTPS inspector; Rust `jarvis-core` sensitive-path & shell command risk verifier | `jarvis/clipboard.py`, `jarvis/desktop.py`, `jarvis/browser_auto.py`, `rust/jarvis-core/src/lib.rs`, `tests/test_nextgen_phase3.py` | **Completed & Verified** |
| **Phase 4 (Native Shell & Hotkeys)** | Windows global hotkeys (`Ctrl+Alt+J` summon, `Ctrl+Alt+Backspace` Emergency Kill Switch); Optional `pywebview` native desktop & compact floating window launcher (loopback-only); Opt-in HKCU start-at-login | `jarvis/hotkeys.py`, `jarvis/native_shell.py`, `tests/test_nextgen_phase4.py` | **Completed & Verified** |
| **Phase 5 (Voice & Standing Instructions)** | Non-authentication voice enrollment (numeric features only, never raw audio, `can_authorize_sensitive_action() == False`), custom wake word validation, response styles (`concise`/`balanced`/`detailed`/`executive`), multilingual preference & injection-screened standing instructions | `jarvis/voice_profile.py`, `jarvis/brain.py`, `jarvis/config.py`, `tests/test_nextgen_phase5.py` | **Completed & Verified** |
| **Phase 6 (Connectors & MCP Catalogue)** | Official API connector registry (Google Workspace, M365, Teams, Discord, Slack, GitHub, Telegram, Home Assistant, Music, Weather, Flights) with honest credential/offline/Lockdown status; fail-closed Telegram & Home Assistant guards; 10-entry curated MCP reference catalogue (never auto-enabled) | `jarvis/service_adapters.py`, `tests/test_nextgen_phase6.py` | **Completed & Verified** |
| **Phase 7 (Professional & Finance Workspace)** | CSV spreadsheet reconciliation & Markdown variance reports; Document revision unified diff; Requirements & UAT evidence tracker; Redacted Case management; Private local financial/budget summary strictly gated by `domains.check_domain_access("finance")` | `jarvis/pro_workspace.py`, `jarvis/ui.html`, `tests/test_nextgen_phase7.py` | **Completed & Verified** |
| **Phase 8 (Mobile Companion & Geospatial)** | Opt-in mobile companion pairing (`remote_companion_enabled=False` default, 120s single-use code, SHA-256 hashed tokens, instant revocation, Lockdown block); Android & iOS companion architecture spec; Offline geodesy & SAR parallel-track search-grid generator + fail-closed USGS/NASA/OpenSky/CelesTrak public feeds + HUD SVG plot | `jarvis/companion.py`, `jarvis/geospatial.py`, `docs/Mobile Companion Architecture.md`, `jarvis/ui.html`, `tests/test_nextgen_phase8.py` | **Completed & Verified** |

---

## 2. Authentic Hardware & Verification Evidence (Windows 10)
- **Host:** Windows 10 Home (10.0.19045), Intel Core i7-10875H (8C/16T), 31.86 GB RAM, NVIDIA Quadro RTX 5000 (16.0 GB VRAM, Driver 621.24).
- **Live System Vitals Verified:** `31.86 GB` RAM (`54.8%` used), `Quadro RTX 5000` `16.0 GB` VRAM @ `63.5°C`, `718.8 GB` free disk, `8` real top processes.
- **Authentic HUD Screenshots Captured:**
  - `docs/screenshots/nextgen-phase1-vitals.png`
  - `docs/screenshots/nextgen-phase8-pro-geo.png`
- **Automated Verification Suites:**
  - Python `pytest -q`: full regression + Phases 1–8 (`tests/test_nextgen_phase1.py` through `tests/test_nextgen_phase8.py`).
  - Rust `cargo test --manifest-path rust/jarvis-core/Cargo.toml`: **5 passed, 0 failed**.
  - Live Chrome HUD Control Audit (`scripts/hud_control_audit.py`): **72/72 checks** (including 390 px phone layout with 0 px overflow).
  - `compileall` and `node --check` on extracted `jarvis/ui.html` JavaScript: exit 0.

---

## 3. Features Requiring External Credentials, Hardware, or Future Owner Action
- **Live Cloud AI Providers:** User-owned API keys for OpenAI, Anthropic, Gemini, NVIDIA NIM, OpenRouter, Groq, or Custom HTTPS endpoints (DPAPI Vault).
- **Live External Connectors:** Google Cloud & Azure OAuth Client IDs, Discord/Slack/Telegram Bot tokens, GitHub PAT, Home Assistant URL + token, Brave Search API key.
- **Physical Audio / Local Inference Hardware:** Ollama + local models for live 8 GB & RTX GPU benchmarks; physical microphone/speaker `voice-check` + optional British SAPI/Piper voice pack; optional `pywebview` install for native desktop window mode; Authenticode code-signing certificate for signed Windows releases.
- **GitHub Push / PR Creation:** Local commits are cleanly staged on `feature/jarvis-next-phase`; `gh` CLI is not authenticated in this environment so pushing and opening PRs requires GitHub authentication.

---

## 4. Backend Completion & Claude On-Device Handoff (December 2026)

### Completed & Automated-Test Verified
- **Arbiter Command Center Bridge (`jarvis/arbiter_bridge.py`, `/api/arbiter`, `#arbiter-panel`):** Integrated into `main` (PR #49). Connects Jarvis HUD to Arbiter's enrolled nodes, SHA-256 hash-chained audit logs, approval queue, `KILL` switch, and `arbiter-video-mcp` registration.
- **Hardened Docker Run (`jarvis/containers.py`, `/api/containers` `action: "run"`):** Added `run_hardened_container()` enforcing `--rm`, `--pull=never`, `--read-only`, `--user 65534:65534`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--network=none`, bounded output, Lockdown block, and 60-second server-side confirmation via `_queue_sensitive_action()`.
- **Native Jarvis Opensky Integration (`jarvis/uia_control.py`, `/api/uia` `opensky_preview` / `opensky_execute`):** Added bounded, paced Opensky desktop automation support for allowlisted apps (`Wondershare Filmora`, `Adobe Premiere Pro`, `DaVinci Resolve`, `OpenShot`, `Kdenlive`, `GNS3`) with sensitive-control/hotkey blocking, `dry_run=True` default, minimum 250 ms pacing, mid-run `cancel_active()` halt, Lockdown block, and 60-second server-side confirmation (`tests/test_jarvis_hardening_opensky.py`).

### Remaining On-Device Verification for Claude
1. **Visual 19-Workspace HUD Audit:** Launch Jarvis live on Windows and click through all 19 Command Center workspaces plus `#arbiter-panel` to verify live rendering, 200% zoom, and keyboard/screen-reader navigation.
2. **Physical Audio, Voice & Local Ollama Benchmarks:** Run `python -m jarvis voice-check`, verify real mic/speaker I/O, and capture 8 GB RAM + GPU timings for standard and `--coding` profiles.
3. **Live Desktop Opensky & Docker Daemon Check:** With `opensky` installed on `PATH` and Docker Desktop running, verify one live dry-run + live approved Opensky step on Filmora/Premiere/OpenShot and one live approved `python:3.12-slim` container run.
4. **Live External Credentials & Release Signing:** Test real OAuth/API keys (Google Workspace, M365, GitHub, Home Assistant), Android companion live pairing, and Authenticode code signing / MSIX packaging.

---

## 5. Portable Offline AI Initiative (Foundational Priority — Pending Hardware Verification)

**Objective:** Make Jarvis a portable, offline-first, privacy-first AI platform running from a 1 TB or 2 TB external SSD across heterogeneous Windows PCs (with or without NVIDIA GPUs), without paid AI APIs or permanent internet connectivity, while preserving all existing security controls and keeping **Canvas LMS strictly read-only**.

> **Verification Policy:** Network isolation, cross-machine portability, and performance improvements are **not** claimed until verified on actual target hardware with disconnected networks, OS firewall rules, packet captures, and real workload benchmarks.

| Foundational Phase | Scope & Requirements | Verification Gate |
|---|---|---|
| **F1. Network Isolation, Permissions & Security Controls** | OS-level outbound network blocking for AI inference processes; disable telemetry, automatic downloads, automatic updates, and cloud fallback during normal operation; separate restricted process for explicitly authorized web research; deterministic enforcement of assistant tool permissions and memory boundaries outside the LLM; fail-closed behavior if required security controls cannot be established. | Disconnected-network tests, Windows Firewall rule audits, packet captures confirming zero unexpected outbound traffic, and deterministic permission tests. |
| **F2. Portable External SSD Architecture (1 TB / 2 TB)** | Store application files, dependencies, model weights, knowledge libraries, configurations, and encrypted user data on the external SSD; eliminate hardcoded drive letters and machine-specific paths; auto-detect host CPU, RAM, GPU, VRAM, and inference backends (NVIDIA GPU + CPU-only fallback); prefer portable inference runtime where practical; implement encrypted storage, SHA-256 integrity verification, backup, database recovery, and safe drive removal; document host OS, driver, and admin requirements. | Cold-boot and run across multiple Windows PCs (including systems without NVIDIA GPUs) under changing drive letters; hash/encryption/recovery/eject tests. |
| **F3. Multi-Family Local Model Routing & Benchmarks** | Support **Alibaba Qwen**, **NVIDIA Nemotron**, and evaluate **OpenAI gpt-oss** and other compatible open-weight American models against Jarvis's actual workloads; fix model routing and `keep_alive` unloading thrashing; benchmark cold vs warm inference, reasoning vs visible tokens, GPU VRAM, RAM, expanded coding tasks, and concurrent voice + inference + embedding workloads on both **RTX 4060 8 GB** and **Quadro RTX 5000 16 GB**. | Live workload benchmarks on both GPUs + CPU-only fallback; zero silent cloud fallback. |
| **F4. Offline Knowledge & Hybrid Memory** | Searchable local knowledge library supporting offline Wikipedia, technical docs, cybersecurity resources, user documents, and reference manuals; local embeddings + hybrid retrieval; incremental offline imports/updates; untrusted-data isolation from system instructions; fix memory null-embedding recall penalty and enforce assistant memory boundaries. | Offline retrieval accuracy benchmarks, injection-fencing tests, and zero-network import tests. |
| **F5. Security, Release & Read-Only Preservation** | Preserve `v1.4.1` stable release; work in isolated branches with incremental reviewable commits (never merge to `main` without owner approval); preserve Lockdown, T0–T3 confirmation gates, Rust `jarvis-core` checks, and keep **Canvas LMS strictly read-only**; document all unresolved limitations and security risks. | Full `pytest` + `cargo test` + frontend tests pass without hangs or skipped assertions. |

---

## 6. Comprehensive Overhaul Progress — December 20, 2026 (`feat/comprehensive-overhaul`)

### Implemented & Verified on Windows 11 (`i7-13650HX`, `39.69 GB` RAM, `RTX 4060 8 GB`)
- **Portable SSD & Offline Architecture (`jarvis/config.py`, `jarvis/portable.py`, `jarvis/isolation.py`):** Drive-letter-independent `JARVIS_PORTABLE_ROOT` / `Jarvis-Portable.bat` layout, SHA-256 manifest verification, cross-PC `scrypt`+`HMAC-SHA256` `PortableVault` with lock/unlock, online SQLite backup + corrupt-DB recovery + safe eject, process-level telemetry/proxy suppression, and non-mutating Windows Firewall rule generator + admin helper (`scripts/apply_isolation_firewall.ps1`).
- **Deterministic Alignment & 4-Assistant Enforcement (`jarvis/alignment.py`, `jarvis/assistants.py`, `jarvis/agents.py`, `jarvis/brain.py`, `jarvis/safety_guardrail.py`):** Formalized `Jarvis`, `TUKI`, `Safety`, and `Scrooge` (strictly read-only finance/paper-trading via `jarvis/scrooge.py`, gated by `domains.py`); enforced `allowed_tools`, `memory_scope`, `max_steps`, per-turn loop/budget circuit breakers, and rogue-pattern blocking outside the LLM; added `jarvis/alignment.py` to `IMMUTABLE_CORE_FILES`.
- **Offline Knowledge, Keyless Search & Media (`jarvis/knowledge.py`, `jarvis/online.py`, `jarvis/images.py`, `jarvis/memory.py`):** SQLite FTS5 + embedding hybrid `OfflineKnowledgeLibrary` with injection filtering, `Memory.recall()` null-embedding fix + backfill, keyless DuckDuckGo HTML search fallback, offline Pillow `create_thumbnail`, and `FFmpeg 9.1` installed on host.
- **Model Routing, Coding & Voice (`jarvis/providers.py`, `jarvis/coder.py`, `jarvis/voice.py`):** Wired `select_local_model()` + `MODEL_CATALOG` (Qwen, NVIDIA Nemotron, `gpt-oss`, IBM Granite, Microsoft Phi-4-mini, AllenAI OLMo 2), fixed `coder._apply_edits()` blank-line matching (**5/5** live coding pass with `qwen2.5-coder:7b`; **3/5** with Apache-2.0 `granite-code:8b`), enforced offline `local_files_only=True` in `load_whisper()`, and provisioned the isolated Python 3.12 **Kokoro-82M** (`kokoro-v1.0.onnx` FP32) runtime (`1.80s` cold TTFA).

### Remaining Gates (Pending Target Hardware or Owner Approval)
1. **Owner Approval to Merge:** Merge `feat/comprehensive-overhaul` into `main` (preserving `v1.4.1` tag).
2. **Admin-Elevated Firewall & Packet Capture:** Run `scripts/apply_isolation_firewall.ps1` as Administrator and verify zero unexpected outbound traffic via packet capture.
3. **Target Hardware Verification:** Live benchmarks on **Quadro RTX 5000 (16 GB VRAM)** (including `gpt-oss:20b` / `qwen3:14b`) and multi-PC **CPU-only** external SSD portability tests.
