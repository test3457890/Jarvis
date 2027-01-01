# JARVIS Sentinel Privacy Shield

**Identity Protection, Digital Footprint Management, and Security Hardening**

Sentinel Privacy Shield is JARVIS's strictly defensive, local-first identity protection and security-hardening subsystem. It exists to defend the owner, protect personal information, and reduce exposure—never to operate as a surveillance system, unrestricted remote-access tool, or autonomous offensive system.

---

## 1. Identity Monitoring & Limitations

- **Owner-Authorized Only**: Adding an identity needs the owner passphrase. A flag in the request is not accepted. Sentinel only tracks owner-approved names/aliases, email addresses, phone numbers, usernames, public social profiles, GitHub identities, public exposure watches, and impersonation watches.
- **No SSN Storage Required**: Storing a Social Security number is **never** required to enable monitoring. `IdentityVault` rejects restricted identifier categories (`full_ssn`, `government_id_document`, `banking_credential`, `account_password`), and `sanitize_outbound_query()` fails closed if a full SSN, payment card number, banking/routing credential, government ID number, or password appears in any outbound query.
- **Identical Name Collision Guard**: `evaluate_identity_match()` enforces that an identical name match alone (`Alex Rivera == Alex Rivera`) **never** confirms an identity match (`confirmed_match=False`, `confidence="low"`). Multiple corroborating unique attributes (e.g., email, verified handle, profile URL, or verified breach evidence) are required.
- **No Continuous Protection When Offline or Powered Off**: Sentinel runs locally on this PC. Scheduled checks (`daily_high_priority_breach`, `weekly_digital_footprint`, `monthly_privacy_security_review`, `manual`) are disabled by default and respect Offline Mode, Lockdown, `net.py` allowlists, and PC Health thermal/battery/Active Hours pauses. Outages and missed checks are explicitly recorded and surfaced—never masked.
- **Permitted Sources Only**: Sentinel never accesses stolen databases, leaked-record marketplaces, or unauthorized endpoints, and never bypasses authentication.

---

## 2. Supported Breach Intelligence Providers (Verified 2026)

Paid integrations and programmatic checks are **disabled by default**. Sentinel never claims that a paid or authenticated API is free.

| Provider ID | Service | Pricing / Auth Status (2026) | Programmatic API | Privacy Model |
|---|---|---|---|---|
| `hibp_pwned_passwords` | Have I Been Pwned — Pwned Passwords Range API | **Free**, no API key | Yes (`api.pwnedpasswords.com/range/`) | Sends only first 5 hex chars of SHA-1 hash (k-anonymity) with `Add-Padding: true`. |
| `hibp_breached_account` | Have I Been Pwned — Breached Account v3 | **Paid subscription required** (`hibp-api-key`; Core starts around US\$4.39/mo as of 2026; check [haveibeenpwned.com/API/Key](https://haveibeenpwned.com/API/Key)). Manual web lookup remains free. | Yes (disabled by default) | Transmits queried email over HTTPS to HIBP; requires explicit opt-in and OS-stored API key. |
| `google_results_about_you` | Google Results About You | **Free** Google Account web/app tool (Note: Google Dark Web Report was discontinued Feb 2026) | **No public API** | Guided manual workflow and local request tracking; no scraping. |
| `us_gov_breach_notices` | U.S. Government Notices (HHS OCR, CISA) | **Free** public portals | Portal-based / manual | Organization-level disclosures only; no owner PII transmitted. |
| `state_ag_breach_notices` | State AG Breach Portals (CA OAG, WA ATG / `data.wa.gov`, ME AG) | **Free** public disclosures | Public datasets (WA Socrata) / portals | Organization-level notices only; requires corroborating evidence before attributing to owner. |
| `company_security_announcements` | Official Company Security Announcements | **Free** vendor bulletins | Owner-configured URLs/feeds | Untrusted text fenced and checked for prompt injection. |
| `github_security_alerts` | GitHub Dependabot & Secret Scanning Alerts | **Authenticated token required**. Public repo secret scanning is free; private repo secret scanning requires paid GitHub Advanced Security. | Yes (`api.github.com`, disabled by default) | Uses least-privilege token stored in OS credential storage. |
| `owner_approved_provider` | Owner-Approved Custom Security Provider | Provider-dependent (**paid/disabled by default**) | Opt-in only | Requires explicit allowlist entry and owner review of terms/privacy. |

Every breach finding records: `source`, `source_verified`, `breach_date`, `affected_categories`, `confidence`, `supporting_evidence`, `affects_owner` (strictly `False` without verified source and sufficient evidence), `recommended_measures`, and a SHA-256 `dedup_hash` to prevent duplicate alerts. Unverified/fake breach notifications are quarantined and **never** trigger automated external actions.

---

## 3. Privacy Controls & Data Retention

- **Default Redaction**: Sensitive identifiers (SSNs, cards, API keys, tokens, private keys, emails, phone numbers) are redacted by default in logs (`secure.redact()`), alerts (`redact_notification_text()`), UI summaries (`mask_identifier()`), and remote notifications (safe for phone lock screens and shared displays).
- **Storage Separation**:
  - Encrypted Identity Vault: `<APP_DIR>/identity_vault/` (`0o700` on POSIX)
  - Sentinel Shield operational state & findings: `<APP_DIR>/sentinel/sentinel_shield.db` and `incident_state.json`
  - General AI memory (`memory.db`), collective memory (`collective-memory/`), chat history, Scrooge tables, and CAP/university records remain strictly separate.
- **Retention & Deletion**: Monitored identities can be deactivated/removed at any time; vault records can be deleted individually; the entire Identity Vault can be explicitly overwritten with random bytes and deleted via `destroy_vault(confirm_phrase="DELETE IDENTITY VAULT")`.

---

## 4. Secure Identity Vault Architecture (`jarvis/identity_vault.py`)

- **Standard, Reviewed Cryptography Only**: Uses `cryptography` (`AESGCM` 256-bit authenticated encryption with associated data + `Scrypt` KDF for passphrase and recovery-key wrapping + `HMAC-SHA256` host-key binding). No custom cryptography is implemented.
- **Native OS Credential Storage (Fail-Closed)**:
  - **Windows**: DPAPI (`CryptProtectData` / `CryptUnprotectData`, `UI_FORBIDDEN`)
  - **macOS**: Keychain (`security add-generic-password` / `find-generic-password`)
  - **Linux**: Secret Service (`secret-tool` / D-Bus Secret Service; rejects plaintext/null keyrings)
  - If no supported OS credential storage backend is available (e.g., headless CI Linux without D-Bus Secret Service), the vault **fails closed** (`VaultBackendUnavailableError`).
- **Filesystem Isolation**: Refuses initialization or backup inside any Git repository (`.git` ancestor check), cloud synchronization folder (OneDrive, Dropbox, iCloud, Google Drive, Box, MEGA), symlink, or AI memory/Scrooge directory.
- **Lifecycle Controls**: Owner passphrase authentication, configurable automatic idle lock (`auto_lock_seconds`, default 300s) that zeroes the in-memory DEK, one-time 256-bit offline recovery key, standalone AES-256-GCM encrypted backup/restore, and explicit secure deletion.
- **Confirmed Restore**: `preview_restore()` shows how many records a backup would add, change, and remove. `restore_encrypted_backup()` needs the confirmation value from that preview, which stops working when the vault or the file changes. The replaced records stay in an encrypted copy, and `undo_restore()` brings them back. Deleting a record also deletes that copy.
- **AI Isolation Invariant**: `AI_ACCESS_PROHIBITED = True`. Any request with `caller_role != "owner"` raises `VaultAuthError`. No LLM tool exposes vault contents.

---

## 5. Remote Pairing, Scoping & Revocation (`jarvis/sentinel_shield.py`)

- **Disabled by Default**: Requires BOTH `sentinel_remote_enabled = True` AND `sentinel_remote_reviewed = True`.
- **Authenticated, Encrypted, Replay-Protected Channel**:
  - Owner passphrase, then a 120-second single-use pairing code with sliding-window rate limiting.
  - Per-device SHA-256 hashed bearer token, 256-bit AES-GCM/HMAC channel key, explicit expiration, and instant server-side revocation (`revoke_remote_device()`).
  - Every remote command requires a valid HMAC-SHA256 signature, fresh timestamp (<= 120s skew), and unique single-use nonce persisted in `remote_nonces` (replays are rejected and audited).
- **Strict Defensive Allowlist Only**:
  - `lock_vault`
  - `invalidate_sessions`
  - `pause_external_ops`
  - `activate_lockdown`
  - `revoke_pending_approvals`
- **Explicitly Prohibited**: No remote shell, no remote desktop surveillance, no router port forwarding, no hidden remote administration, no unattended admin control, and no remote unlocking of Lockdown or the Identity Vault. Account changes, external reports, data removals, and destructive actions are always prohibited over this channel.

---

## 6. GitHub Privacy Protection & Hardening (`jarvis/github_privacy.py`)

- **Local Workspace Privacy Scanner**: Runs strictly locally on owner-approved workspaces (zero external transmission). Inspects staged changes (`git diff --cached`), untracked files, working tree, and bounded local Git history (`git log -p`) for API keys, passwords, access tokens, private keys, PII, financial records, private configs (`.env`, `secrets.bin`, `*.pem`, `*.key`), sensitive screenshots, unredacted logs, database files, and backup archives.
- **Optional Scanner Support & Pre-Commit Hook**: Detects locally installed `gitleaks`, `trufflehog`, or `detect-secrets` (never auto-downloaded). Provides an optional pre-commit hook (`python3 -m jarvis sentinel-shield scan-staged`), which also blocks the commit when git cannot list or read the staged changes, and strengthened `.gitignore` rules.
- **Important `.gitignore` Warning**: `.gitignore` never protects files already committed to Git history.
- **No AI Secret Bypass**: `reject_ai_secret_approval()` guarantees an AI can never approve or suppress an exposed secret warning.
- **14-Point GitHub Hardening Checklist**: Covers MFA, passkeys/hardware keys, least-privilege PATs, authorized apps, deploy keys, collaborators, branch protection, required reviews, security alerts/push protection, Dependabot, workflow permissions, signed releases, credential rotation, and commit email privacy.
- **Controlled Remediation**: Sentinel never automatically changes repository visibility, revokes account access, deletes repositories, or force-pushes/rewrites Git history.

---

## 7. Incident Response, Containment & Account Recovery

- **Persistent Incident State Machine**:
  `NORMAL` -> `MONITORING` -> `SUSPICIOUS` -> `INCIDENT_CONFIRMED` -> `CONTAINMENT` -> `RECOVERY_REVIEW` -> `LOCKDOWN`
- **Confirmed Compromise Containment**: Automatically enables Lockdown, pauses external operations, invalidates active HUD sessions (`SessionManager.revoke_all()`), locks the Identity Vault, revokes pending approvals, preserves a minimal encrypted evidence snapshot, and sends a redacted owner alert while keeping read-only diagnostics available.
- **Anti-Self-Unlock Invariant**: Nothing can leave `INCIDENT_CONFIRMED`, `CONTAINMENT`, `RECOVERY_REVIEW`, or `LOCKDOWN` without the owner passphrase. A request that says it comes from the owner is not proof.
- **Lockdown During an Incident**: The Lockdown and Internet buttons cannot loosen protection while an incident is active. JARVIS applies Lockdown again after every settings change and at startup. If the two incident records are damaged or disagree, JARVIS stays locked down.
- **Evidence**: Evidence is sealed to the owner's public key, so JARVIS can save it but cannot read it back. Without an owner passphrase, the Windows account protects it. Where neither is available, the incident record says that no evidence was saved. Evidence saved by earlier versions used a key that was not kept and cannot be opened.

### Owner Recovery

Set this up before you need it. In a terminal on the JARVIS computer:

1. Run `python -m jarvis owner-setup` and choose a passphrase of at least 12 characters.
2. Write down the recovery key. It is shown once. Keep it away from the computer.

To end an incident:

1. Open Jarvis again from its shortcut, or run `python -m jarvis open`. The kill switch signs out every open page, and a reload does not sign in again. Then open **Sentinel**.
2. Under **Owner Recovery**, enter a reason and the owner passphrase, then select **Check passphrase**.
3. Read the exact change, then select **Confirm this change**. The approval works once, for that change only, and for 5 minutes.
4. Repeat for the second step, from recovery review to normal.
5. Turn Lockdown off with the Lockdown button when you are ready.

After 5 wrong passphrases JARVIS waits 1 minute, then longer after each further wrong one, up to 1 hour. Restarting does not reset this.

| Command | Use |
|---|---|
| `python -m jarvis owner-setup` | Set the owner passphrase, also during an incident |
| `python -m jarvis owner-change` | Change the passphrase |
| `python -m jarvis owner-reset` | Set a new passphrase with the recovery key |
| `python -m jarvis sentinel-shield evidence` | List saved evidence. Add a file name to open it |
| `python -m jarvis open` | Open a signed-in page of the Jarvis that is already running |
| `python -m jarvis secrets-recover` | Restore saved credentials that cannot be read |
- **Non-Retaliation**: Sentinel never retaliates, hacks external systems, or interferes with third-party infrastructure.
- **Authoritative Recovery Playbooks**: Built-in checklists for SSN exposure, email compromise, password leaks, phone exposure, identity impersonation, suspicious credit activity, GitHub credential exposure, and device compromise grounded in:
  - [https://www.identitytheft.gov/](https://www.identitytheft.gov/)
  - [https://consumer.ftc.gov/](https://consumer.ftc.gov/)
  - [https://www.ic3.gov/](https://www.ic3.gov/)
  - Official Equifax, Experian, and TransUnion security freeze and fraud alert channels.
  - Sentinel **never** automatically files government reports, accesses financial accounts, freezes credit, or submits sensitive identity records.

---

## 8. Independent Security Verification (`jarvis/sentinel.py`)

Every Sentinel check explicitly classifies its verification level:
- `tested_enforcement`: Live security boundary actively exercised and verified (e.g., live loopback Host/Origin/key probes, `net.check_url()` block test, `skills.permission_level()` check, `providers.require_us_model()` check, `domains.check_domain_access()` write-block test).
- `observed_runtime_state`: Directly observed OS, socket, filesystem, or configuration state.
- `configured_policy`: Configuration value only (never displayed with a green verified indicator).
- `unverified_protection`: Check could not be observed or verified (reported honestly as `NOT VERIFIED` or `UNKNOWN`, e.g., `loopback_binding` when no HUD listener is active or `identity_vault_backend` on headless Linux without Secret Service).

---

## 9. Threat Model Summary

| Threat | Mitigation |
|---|---|
| Prompt injection in external web/breach/document data trying to disable Sentinel or approve secrets | Untrusted fences (`secure.fence`), `contains_policy_override_attempt()`, `IMMUTABLE_CORE_FILES` in `safety_guardrail.py`, `alignment.py` rogue-target guard, `reject_ai_secret_approval()`, anti-self-unlock state machine. |
| Sensitive PII / SSN exfiltration to search engines or AI providers | `sanitize_outbound_query()` (Python) + `contains_outbound_ssn_or_secret()` (Rust), vault `AI_ACCESS_PROHIBITED`, redacted logs/alerts. |
| Stolen or expired HUD / remote tokens or replayed approvals | Short-lived revocable `SessionManager`, sliding-window auth rate limiting, HMAC+timestamp+single-use nonce replay protection on remote commands and pending approvals. |
| Accidental secret/PII push to public GitHub repositories | Local workspace & staged-diff privacy scanner, `.gitignore` hardening, optional pre-commit hook, public-repo warnings. |
| Unverified green security indicators masking broken controls | Independent live listener observation & active enforcement self-tests in `sentinel.py`; honest `NOT VERIFIED` reporting. |

---

## 10. Testing & Verification

All Sentinel Privacy Shield tests (`tests/test_sentinel_privacy_shield.py` and `rust/jarvis-core/src/lib.rs`) use exclusively fictional identities (`Alex Rivera`, `alex.rivera@example.test`), synthetic numbers (`900-00-0000`), and synthetic tokens—never real personal information.

Mandatory verification gates:
1. `bash -n scripts/install_watchdog_macos.sh && bash -n scripts/install_watchdog_linux.sh`
2. `python3 -m scripts.verify_architecture_policy` (HUD JS syntax & no global `confirm`/`alert`/`open`)
3. `python3 -m pytest -q`
4. `cargo test --manifest-path rust/jarvis-core/Cargo.toml`
5. `python3 -m jarvis security-audit`

---

## 11. Remaining Limitations

- **Canonical Private Repositories**: During automated CI/agent development on this branch, private repositories `test3457890/Preset-instructions` and `test3457890/update-program` were not accessible via the scoped GitHub integration token (`HTTP 403`); alignment was verified against in-repo `AGENTS.md`, `tools/portfolio-update/`, and `.github/workflows/portfolio-updater.yml`. Maintainers with private access should cross-check against those canonical repos before merge.
- **Native OS Credential Backends**: Windows DPAPI, macOS Keychain, and desktop Linux Secret Service paths require native OS verification on target hardware; headless Linux CI validates fail-closed rejection and exercises the full cryptographic lifecycle via a test-only backend stub.
- **Owner Passphrase Boundary**: The owner passphrase protects against the HUD, other web pages, AI output, and edited settings. A program that already runs as the same operating system user can replace JARVIS and its files, so it is outside this protection.
- **Same-User Process Boundary**: Loopback HUD session keys protect against foreign web origins and revoked/expired sessions, not against another malicious process running as the same local OS user.
- **Local Name Approval != Weight Attestation**: US open-weight model allowlist enforcement validates exact model identifiers locally and is not cryptographic weight attestation.
- **No Breach Data Source Is Connected Yet**: A scheduled or manual check reports `not_connected`, never a clean result, until a reviewed source is added.
- **No Continuous Offline Protection**: Scheduled monitoring cannot detect breaches or exposures while the computer is powered off, asleep, or offline.
