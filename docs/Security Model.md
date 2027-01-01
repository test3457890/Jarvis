# Jarvis Defensive Security Model

Jarvis is built around a fail-closed, local-first security posture. Every capability assumes that external content (web pages, feeds, GitHub text, local documents, clipboard, and MCP/extension responses) is untrusted data.

## Core Security Controls

1. **Loopback-Only Local Service (`jarvis/webui.py`)**
   - Binds exclusively to `127.0.0.1:<port>` (never `0.0.0.0`).
   - Enforces exact `Host` allowlist (`127.0.0.1:<port>`, `localhost:<port>`) to prevent DNS rebinding.
   - Gives a session key only to a page opened with a one-time ticket that lasts 60 seconds. The plain address, a reload after sign-out, and the Command Center address give no key. Another start of Jarvis, or `python -m jarvis open`, gets a ticket with a key file that only your account can read. Signing out also ends open event streams.
   - Answers `429` after 30 wrong keys in a minute. A valid key still works, so this cannot lock you out. The protection against guessing is the length of the key.
   - Enforces `Origin` header validation and a per-session random `X-Jarvis-Key` secret (`secrets.compare_digest`) on all API calls and SSE streams.
   - Enforces `Content-Security-Policy`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, bounded `Content-Length`, request body timeouts, and rejects `Transfer-Encoding` smuggling.

2. **Fail-Closed Network Allowlist (`jarvis/net.py`)**
   - Offline by default (`allow_internet_tools = False`).
   - Every HTTP/HTTPS/TCP/SMTP call passes through `net.py`.
   - Public page, RSS/Atom, and NWS weather reads resolve DNS and verify every address is globally routable (blocking SSRF to RFC1918, link-local, or loopback metadata services), pin the resolved IP, refuse redirects, reject compressed/oversized payloads (>1 MB), and enforce strict content types.
   - Local providers (`localprovider.py`, `images.py`) require numeric `127.0.0.1:<port>` with no paths, queries, credentials, redirects, or system proxies.
   - Optional cloud providers (`cloudprovider.py`) are excluded from the allowlist unless explicitly enabled AND configured, and require per-request user confirmation.

3. **Human Confirmation & Lockdown (`jarvis/skills.py`, `jarvis/brain.py`)**
   - Risky skills (file modifications, code/test/build execution, web searches, GitHub reads/writes, cloud prompts, calls/texts/emails, power controls) ALWAYS require explicit user approval with a human-readable preview and unique confirmation ID.
   - `skill_permissions` can disable (`off`) or require confirmation (`ask`) for any tool; risky skills can NEVER be promoted to `allowed`.
   - One-click **Lockdown** immediately blocks all risky skills, settings mutations, workflows, MCP calls, and clears pending approvals.
   - Command Center desktop actions, device enrollment/removal, camera recording changes, and container kills queue exact arguments server-side. The confirmation ID is single-use and expires after 60 seconds. An `approved` field in the request does not authorize execution. Other HTTP mutations still need the same per-action audit; see `Development Tracker.md`.

4. **Prompt Injection Defense (`jarvis/secure.py`)**
   - All untrusted tool outputs are wrapped in `<<<OUTSIDE CONTENT START ... OUTSIDE CONTENT END>>>` fences and scanned for injection patterns.
   - When injection is detected, any queued pending action is cleared, action-claim sentences are scrubbed from the reply, and an `injection_blocked` audit event is recorded.

5. **Workspace & Path Isolation (`jarvis/coder.py`, `jarvis/filejobs.py`, `rust/jarvis-core`)**
   - Coding edits are restricted to the selected coding workspace, forbid `..`, drive prefixes, Windows reserved device names (`CON`, `NUL`, etc.), `.git` metadata, symlinks, and directory junctions.
   - File tasks operate strictly inside explicitly selected `file_folders` (isolated from `code_dir`), never overwrite existing files, use atomic journals, and support verified undo.

6. **Credential Storage & Redaction (`jarvis/secure.py`, `jarvis/memory.py`)**
   - API keys, tokens, calendar links, and passwords are encrypted with Windows DPAPI (`CryptProtectData`) bound to the current Windows user in `%APPDATA%\Jarvis\secrets.bin` and never written to `config.json`.
   - If that file cannot be decrypted, requests for a credential fail and the file is not changed. Saves are atomic and read back before they replace the old file. `python -m jarvis secrets-recover` restores the backup copy and keeps the unreadable file.
   - Card numbers, SSNs, and password/token patterns are redacted before writing to conversation history, remembered facts, workflow templates, or GitHub issue drafts.

7. **Sentinel Privacy Shield & Independent Verification (`jarvis/sentinel.py`, `jarvis/sentinel_shield.py`, `jarvis/identity_vault.py`, `jarvis/github_privacy.py`)**
   - Run `python -m jarvis security-audit`, `python -m jarvis sentinel-shield`, or open **Sentinel Privacy Shield & MCP** in the HUD to inspect evidence-backed security checks (`tested_enforcement`, `observed_runtime_state`, `configured_policy`, `unverified_protection`), isolated encrypted Identity Vault status, monitoring coverage, GitHub privacy scan findings, and the persistent incident containment state machine.
   - Strictly defensive and local-only. Never disables Windows Defender, adds AV exclusions, auto-unlocks containment, or targets unauthorized systems. See [Sentinel Privacy Shield.md](Sentinel%20Privacy%20Shield.md).

8. **Owner Sign-In (`jarvis/owner_auth.py`)**
   - Ending an incident, enabling an outside notification provider, adding an outside recipient, and opening evidence need the owner passphrase. Flags such as `owner_authenticated` in a request are ignored.
   - The passphrase is set in a terminal, not in the HUD. Only an encrypted copy of the owner's keys is stored, and wrong guesses are limited on disk.

## Where Private Data Is Stored

| Data | File in `%APPDATA%\Jarvis` | Protection |
|---|---|---|
| Provider credentials | `secrets.bin`, `secrets.backup.bin` | Windows DPAPI |
| Owner keys | `owner_auth\owner.db` | Owner passphrase and recovery key |
| Identity vault | `identity_vault\` | Owner vault passphrase and Windows DPAPI |
| Notification recipients | `sentinel\notifications.db` | Address encrypted with Windows DPAPI. Labels, masked addresses, and local alert text are not encrypted |
| Incident evidence | `sentinel\encrypted_evidence\` | Owner key, or Windows DPAPI without an owner |
| Paired remote devices | `sentinel\sentinel_shield.db` | Channel key encrypted with Windows DPAPI, token stored as a hash |
| Conversations, facts, and activity log | `memory.db`, `actions.log`, `backups\` | Not encrypted. Protected only by the Windows account |

## Known Security Boundaries & Limitations

- The loopback session key and browser origin checks protect against foreign web pages. They are not an isolation boundary against a different process running as the same Windows user. The Command Center action confirmation must be clicked in the HUD, but a same-user process that obtains its session key can submit that confirmation. OS-level separation remains future work.
- Accessibility click/type actions currently refuse execution because the UIA implementation has no verified control operation. Window focus/state and hotkeys use their own action paths.
- Extensions and local stdio MCP servers run as the current Windows user without an OS AppContainer/VM sandbox. Only enable extensions and MCP servers you trust.
- Release packages and PowerShell scripts are not Authenticode code-signed yet; verify downloads via `SHA256SUMS.txt`. See [WindowsDefender.md](WindowsDefender.md).
- SQLite backups in `%APPDATA%\Jarvis\backups\` are local unencrypted files; keep them private.

## Spatial canvas and local browser camera preview (development branch)

- Intelligence Canvas accepts only bounded, validated text/source/table/progress event data and renders it through fixed React components. Model-supplied `visual` SSE events are marked placeholders; events never authorize actions, execute HTML/JS or start media capture. HTTPS source links require a user click. Canvas cards stay in memory by default; users may explicitly opt into one-day or seven-day browser localStorage retention. This storage is not encrypted or suitable for confidential content.
- The optional local camera preview requests browser permission only after an explicit Start click. It uses `getUserMedia({audio:false})` and does not connect to a provider. Video and captured stills remain in browser memory unless the user explicitly chooses local OCR, which transfers one bounded frame to the authenticated loopback backend. Stop, workspace unmount and Lockdown stop media tracks; a pending permission grant is also invalidated on Stop. Three-second authenticated state-read timeouts stop the camera on backend loss or a stalled response. Physical camera shutoff and browser permissions remain under user control.
- This first preview has no object recognition, face identification, background recording or arbitrary network-camera access. A synthetic browser track verifies the UI lifecycle; real camera hardware and multi-camera scheduling are not yet verified. Browser-local permissions are a convenience layer, not a substitute for the application's device authorization system for future server-side camera controls.

- Local OCR accepts only one authenticated JPEG/PNG request at a time, with a 1 MB byte limit, two-million-pixel limit, no external network calls, no persistent image storage and an eight-second subprocess limit. Application Stop cancels the running subprocess. Extracted image text is untrusted machine observation; it is rendered as text and never used as an instruction to tools or assistants. Tesseract is optional and must be enabled and installed by the user.

- Detached canvas cards are static text snapshots in separate browser windows with no opener reference. They do not execute event HTML or scripts. Clear canvas and browser-retention changes do not close already detached windows or delete manually exported files; close windows and remove exports separately. Synthetic browser tests exercise detachment and provenance, not independent source verification.
