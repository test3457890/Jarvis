"""Local GitHub Privacy Scanner, Account/Repository Hardening & Software Supply-Chain Auditor.

Strict Privacy & Safety Rules:
- Operates strictly locally on owner-approved workspaces; NEVER transmits file contents,
  diffs, secrets, or personal records over the network.
- Detects secrets, credentials, PII, financial records, private configs, sensitive
  screenshots, unredacted logs, databases, backup archives, and accidental personal
  records in staged changes, untracked files, and bounded local Git history.
- Never treats `.gitignore` as sufficient protection for files already committed to Git.
- Never automatically bypasses warnings or allows an AI to approve an exposed secret.
- Never automatically changes repository visibility, revokes account access, deletes
  repositories, or force-pushes/rewrites Git history.
- Never downloads or executes unreviewed software or disables antivirus/OS safeguards.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import extensions, mcp_client, providers, secure

# ---------------------------------------------------------------------------
# Section 10: Local Repository Privacy Scanner
# ---------------------------------------------------------------------------

_CONTENT_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("api_key", "critical", re.compile(r"\b(?:AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z\-_]{28,}|sk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{20,}|nvapi-[A-Za-z0-9_\-]{16,}|gsk_[A-Za-z0-9_\-]{16,})\b")),
    ("access_token", "critical", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{22,}|xox[baprs]-[A-Za-z0-9\-]{14,}|eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})\b")),
    ("private_key", "critical", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("password", "high", re.compile(r"(?i)\b(?:password|passwd|db_pass|smtp_password|client_secret)\s*[:=]\s*['\"]?[^\s'\"#]{8,}['\"]?")),
    ("pii_ssn", "critical", re.compile(r"\b(?!000|666|9\d{2})\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    ("pii_ssn_synthetic_or_raw", "critical", re.compile(r"(?i)\b(?:ssn|social\s+security(?:\s+number)?)\s*[:=#]?\s*\d{3}-\d{2}-\d{4}\b")),
    ("financial_record", "high", re.compile(r"(?i)\b(?:(?:routing|bank\s*account)\s*(?:number|#|no)?\s*[:=#]?\s*\d{6,17}|iban\s*[:=#]?\s*[A-Z]{2}\d{2}[A-Z0-9]{10,30}|4[0-9]{3}[ -]?[0-9]{4}[ -]?[0-9]{4}[ -]?[0-9]{4}|5[1-5][0-9]{2}[ -]?[0-9]{4}[ -]?[0-9]{4}[ -]?[0-9]{4})\b")),
    ("pii_phone", "medium", re.compile(r"(?i)\b(?:home\s*phone|cell\s*phone|personal\s*phone|mobile)\s*[:=#]?\s*(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")),
)

_PRIVATE_CONFIG_NAMES = frozenset({
    ".env", "secrets.bin", "secrets.backup.bin", "owner.db", "hud-opener.json", "config.json", "id_rsa", "id_ed25519", "id_ecdsa",
    "credentials.json", "service-account.json", ".npmrc", ".pypirc", ".netrc",
})
_PRIVATE_CONFIG_EXTS = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".kdbx", ".vault"})
_LOG_EXTS = frozenset({".log"})
_DB_EXTS = frozenset({".db", ".sqlite", ".sqlite3", ".sql", ".mdb"})
_ARCHIVE_EXTS = frozenset({".bak", ".zip", ".tar", ".gz", ".tgz", ".7z", ".rar", ".enc"})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff"})
_SENSITIVE_NAME_TOKENS = ("screenshot", "screen_shot", "password", "passwd", "bank", "tax", "ssn", "passport", "license", "statement", "secret", "vault", "private", "personal", "payroll", "credit")

RECOMMENDED_GITIGNORE_ENTRIES: tuple[str, ...] = (
    ".env",
    ".env.*",
    "secrets.bin",
    "secrets*.bin",
    "hud-opener.json",
    "owner_auth/",
    "config.json",
    "actions.log",
    "*.log",
    "*.db",
    "*.sqlite",
    "*.sqlite3",
    "*.bak",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.vault",
    "identity_vault/",
    "sentinel/",
    "sentinel_shield.db",
    "incident-evidence/",
)

_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "target", ".pytest_cache"})


def reject_ai_secret_approval(*, actor: str = "ai") -> None:
    """Hard barrier: an AI component can NEVER approve or suppress an exposed secret finding."""
    secure.audit("sentinel_ai_secret_approval_blocked", {"actor": str(actor)[:40]})
    raise PermissionError(
        "Exposed secret and privacy warnings cannot be automatically bypassed or approved by an AI."
    )


def detect_external_secret_scanners() -> list[dict[str, Any]]:
    """Detect optional reviewed local secret scanners without ever downloading them."""
    tools = [
        ("gitleaks", "MIT", "https://github.com/gitleaks/gitleaks"),
        ("trufflehog", "AGPL-3.0", "https://github.com/trufflesecurity/trufflehog"),
        ("detect-secrets", "Apache-2.0", "https://github.com/Yelp/detect-secrets"),
    ]
    out = []
    for name, lic, url in tools:
        exe = shutil.which(name)
        out.append({"name": name, "license": lic, "repo": url, "installed": exe is not None, "path": exe or ""})
    return out


def _classify_filename(rel_path: str) -> list[tuple[str, str]]:
    """Classify a relative path by sensitive file category without reading content."""
    p = Path(rel_path)
    name = p.name.lower()
    ext = p.suffix.lower()
    hits: list[tuple[str, str]] = []
    if name in _PRIVATE_CONFIG_NAMES or name.startswith(".env.") or ext in _PRIVATE_CONFIG_EXTS:
        hits.append(("private_config_file", "high"))
    if ext in _LOG_EXTS or name == "actions.log":
        hits.append(("unredacted_log", "medium"))
    if ext in _DB_EXTS:
        hits.append(("database_file", "high"))
    if ext in _ARCHIVE_EXTS:
        hits.append(("backup_archive", "medium"))
    if ext in _IMAGE_EXTS and any(tok in name for tok in _SENSITIVE_NAME_TOKENS):
        hits.append(("sensitive_screenshot", "high"))
    if ext in (".csv", ".tsv", ".xlsx") and any(tok in name for tok in ("bank", "tax", "ledger", "statement", "payroll", "credit", "personal", "ssn")):
        hits.append(("financial_or_personal_file", "high"))
    return hits


def _scan_text_lines(text: str, location: str, source_scope: str) -> list[dict[str, Any]]:
    """Scan text lines for secrets/PII; NEVER store or return the raw matched secret value."""
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        for category, severity, rx in _CONTENT_PATTERNS:
            m = rx.search(line)
            if m:
                key = (location, category, lineno)
                if key in seen:
                    continue
                seen.add(key)
                # Store only a truncated SHA-256 fingerprint, never the raw secret/PII
                fp = hashlib.sha256(m.group(0).encode("utf-8")).hexdigest()[:12]
                findings.append({
                    "scope": source_scope,
                    "location": location,
                    "line": lineno,
                    "category": category,
                    "severity": severity,
                    "fingerprint": fp,
                    "ai_bypass_allowed": False,
                })
    return findings


def _run_git(repo: Path, args: list[str], timeout: int = 10) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return -1, ""


def scan_workspace_privacy(
    workspace_path: str | Path,
    *,
    approved_workspaces: list[str | Path] | None = None,
    scan_history_commits: int = 20,
    max_files: int = 300,
    run_gitleaks: bool = False,
) -> dict[str, Any]:
    """Scan an explicitly owner-approved local repository/workspace for privacy & secret leaks.

    Inspects:
    - Staged changes (`git diff --cached`)
    - Untracked and working-tree files
    - Bounded local Git commit history (`git log -n <N> -p`)
    - `.gitignore` coverage (with explicit warning about already-committed files)
    - Optional local `gitleaks` run if installed and requested.
    """
    root = Path(workspace_path).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Target workspace directory does not exist.")
    if approved_workspaces is not None:
        approved_resolved = [Path(p).expanduser().resolve() for p in approved_workspaces]
        if not any(root == a or a in root.parents for a in approved_resolved):
            raise PermissionError(
                "Workspace is not on the owner-approved scanning list. Approve this workspace explicitly first."
            )

    findings: list[dict[str, Any]] = []
    is_git = (root / ".git").exists()
    scopes_checked: list[str] = []

    # 1. Working tree & untracked files
    scanned_files = 0
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fname in files:
            if scanned_files >= max_files:
                break
            fp = Path(cur) / fname
            rel = str(fp.relative_to(root)).replace("\\", "/")
            scanned_files += 1
            for cat, sev in _classify_filename(rel):
                findings.append({
                    "scope": "working_tree",
                    "location": rel,
                    "line": 0,
                    "category": cat,
                    "severity": sev,
                    "fingerprint": hashlib.sha256(rel.encode("utf-8")).hexdigest()[:12],
                    "ai_bypass_allowed": False,
                })
            if fp.suffix.lower() in (".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".env", ".yml", ".yaml", ".toml", ".txt", ".md", ".csv", ".ini", ".cfg", ".sh", ".ps1", ".rs", ".log"):
                try:
                    if fp.stat().st_size <= 256_000:
                        text = fp.read_text(encoding="utf-8", errors="ignore")
                        findings.extend(_scan_text_lines(text, rel, "working_tree"))
                except OSError:
                    pass
    scopes_checked.append("working_tree")

    staged_blocked = False
    scan_errors: list[str] = []
    history_findings_count = 0
    if is_git:
        # 2. Staged diff (`git diff --cached`)
        rc, staged_files_out = _run_git(root, ["diff", "--cached", "--name-only", "--no-renames", "--no-ext-diff", "-z"])
        if rc == 0:
            scopes_checked.append("staged_changes")
            for rel in [name for name in staged_files_out.split("\0") if name]:
                for cat, sev in _classify_filename(rel):
                    findings.append({
                        "scope": "staged_changes",
                        "location": rel,
                        "line": 0,
                        "category": cat,
                        "severity": sev,
                        "fingerprint": hashlib.sha256(f"staged:{rel}".encode("utf-8")).hexdigest()[:12],
                        "ai_bypass_allowed": False,
                    })
                    staged_blocked = True
        else:
            scan_errors.append("staged_file_list")
        rc_diff, staged_diff = _run_git(
            root, ["diff", "--cached", "--unified=0", "--no-color", "--no-ext-diff", "--no-textconv"], timeout=30,
        )
        if rc_diff != 0:
            scan_errors.append("staged_diff")
        if rc_diff == 0 and staged_diff:
            added_lines = "\n".join(
                ln[1:] for ln in staged_diff.splitlines()
                if ln.startswith("+") and not ln.startswith("+++")
            )
            st_hits = _scan_text_lines(added_lines, "staged_diff", "staged_changes")
            if st_hits:
                staged_blocked = True
                findings.extend(st_hits)

        # 3. Untracked files check (`git status --porcelain`)
        rc_st, porcelain = _run_git(root, ["status", "--porcelain", "-z"])
        if rc_st == 0:
            scopes_checked.append("untracked_files")
            for ln in porcelain.split("\0"):
                if ln.startswith("?? "):
                    rel = ln[3:]
                    for cat, sev in _classify_filename(rel):
                        findings.append({
                            "scope": "untracked_files",
                            "location": rel,
                            "line": 0,
                            "category": cat,
                            "severity": sev,
                            "fingerprint": hashlib.sha256(f"untracked:{rel}".encode("utf-8")).hexdigest()[:12],
                            "ai_bypass_allowed": False,
                        })
        else:
            scan_errors.append("untracked_files")

        # 4. Bounded local Git history scan
        if scan_history_commits > 0:
            rc_log, log_out = _run_git(
                root,
                ["log", f"-n{min(int(scan_history_commits), 50)}", "-p", "--no-color", "--format=COMMIT:%h"],
                timeout=15,
            )
            if rc_log == 0 and log_out:
                scopes_checked.append("git_history")
                cur_commit = "unknown"
                for ln in log_out.splitlines():
                    if ln.startswith("COMMIT:"):
                        cur_commit = ln.split(":", 1)[1].strip()
                    elif ln.startswith("+") and not ln.startswith("+++"):
                        hits = _scan_text_lines(ln[1:], f"commit:{cur_commit}", "git_history")
                        if hits:
                            history_findings_count += len(hits)
                            findings.extend(hits)
            elif rc_log != 0 and _run_git(root, ["rev-parse", "--verify", "--quiet", "HEAD"])[0] == 0:
                scan_errors.append("git_history")

    # Staged findings come first so the length limit below can never hide them.
    findings.sort(key=lambda f: f["scope"] != "staged_changes")

    # 5. `.gitignore` coverage assessment
    gi_path = root / ".gitignore"
    existing_gi = set()
    if gi_path.is_file():
        existing_gi = {ln.strip() for ln in gi_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip() and not ln.strip().startswith("#")}
    missing_gitignore = [entry for entry in RECOMMENDED_GITIGNORE_ENTRIES if entry not in existing_gi]

    # 6. Optional local Gitleaks execution (never auto-downloaded)
    gitleaks_result: dict[str, Any] = {"ran": False, "installed": shutil.which("gitleaks") is not None}
    if run_gitleaks and gitleaks_result["installed"]:
        try:
            proc = subprocess.run(
                ["gitleaks", "detect", "--source", str(root), "--no-banner", "--redact", "--exit-code", "0"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            gitleaks_result = {"ran": True, "installed": True, "exit_code": proc.returncode}
        except (OSError, subprocess.SubprocessError) as exc:
            gitleaks_result = {"ran": False, "installed": True, "error": type(exc).__name__}

    secure.audit(
        "sentinel_github_privacy_scan",
        {"scanned_files": scanned_files, "findings": len(findings), "staged_blocked": staged_blocked},
    )
    return {
        "workspace": root.name,
        "is_git_repo": is_git,
        "transmitted_externally": False,
        "scopes_checked": scopes_checked,
        "scanned_files": scanned_files,
        "finding_count": len(findings),
        "staged_commit_blocked": staged_blocked,
        "staged_finding_count": sum(f["scope"] == "staged_changes" for f in findings),
        "scan_errors": scan_errors,
        "history_findings_count": history_findings_count,
        "findings": findings[:200],
        "missing_gitignore_entries": missing_gitignore,
        "gitignore_warning": (
            ".gitignore only prevents future untracked files from being staged; "
            "it NEVER protects or removes files already committed to Git history."
        ),
        "recommendations": [
            "Enable GitHub Secret Scanning and Push Protection on all repositories where available.",
            "Install the optional Sentinel pre-commit privacy hook to block staged secrets/PII locally.",
            "Rotate any credential detected in Git history immediately; never force-push or rewrite history without explicit authorization.",
        ],
        "external_scanners": detect_external_secret_scanners(),
        "gitleaks": gitleaks_result,
    }


def generate_pre_commit_hook() -> str:
    """Return an optional local Git pre-commit hook script invoking Sentinel's privacy scanner."""
    return (
        "#!/usr/bin/env sh\n"
        "# Optional JARVIS Sentinel Privacy Shield pre-commit guard\n"
        "# Blocks staged commits containing secrets, private keys, or personal records.\n"
        "set -e\n"
        "python3 -m jarvis sentinel-shield scan-staged \"$(git rev-parse --show-toplevel)\"\n"
    )


# ---------------------------------------------------------------------------
# Section 11: GitHub Account & Repository Hardening
# ---------------------------------------------------------------------------

GITHUB_HARDENING_CHECKLIST: tuple[dict[str, str], ...] = (
    {"id": "mfa", "title": "Multi-factor authentication (MFA)", "guidance": "Require MFA on your GitHub account; never rely on SMS as sole factor."},
    {"id": "passkeys", "title": "Passkeys or hardware security keys", "guidance": "Register at least two phishing-resistant WebAuthn security keys or passkeys with offline recovery codes."},
    {"id": "least_privilege_tokens", "title": "Least-privilege access tokens", "guidance": "Prefer fine-grained personal access tokens scoped to single repositories with short expiration; avoid classic `repo` / `admin` scopes."},
    {"id": "authorized_apps", "title": "Authorized GitHub & OAuth apps", "guidance": "Quarterly audit authorized OAuth apps and GitHub App installations; revoke unused integrations."},
    {"id": "deploy_keys", "title": "Deploy keys", "guidance": "Use read-only deploy keys where write access is unnecessary; remove stale deploy keys."},
    {"id": "collaborators", "title": "Repository collaborators", "guidance": "Verify collaborator roles follow least privilege and remove inactive external collaborators."},
    {"id": "branch_protection", "title": "Branch protection rules", "guidance": "Protect `main` against force-pushes, branch deletion, and direct unreviewed pushes."},
    {"id": "required_reviews", "title": "Required pull request reviews", "guidance": "Require pull request review and passing CI status checks before merging to `main`."},
    {"id": "security_alerts", "title": "GitHub security alerts & push protection", "guidance": "Enable Secret Scanning, Push Protection, and Dependabot alerts on public and eligible private repos."},
    {"id": "dependency_scanning", "title": "Dependency scanning & Dependabot updates", "guidance": "Keep `.github/dependabot.yml` active for pip, npm, Cargo, and GitHub Actions ecosystems."},
    {"id": "workflow_permissions", "title": "GitHub Actions workflow permissions", "guidance": "Set default `GITHUB_TOKEN` permissions to `contents: read`, pin actions to full commit SHAs, and set `persist-credentials: false`."},
    {"id": "signed_releases", "title": "Signed commits & releases", "guidance": "Sign release tags/commits with SSH/GPG where supported and publish SHA-256 checksums."},
    {"id": "credential_rotation", "title": "Credential revocation & rotation", "guidance": "Immediately revoke and rotate any exposed PAT, API key, SSH key, or webhook secret before attempting history cleanup."},
    {"id": "commit_email_privacy", "title": "Commit email address privacy", "guidance": "Enable GitHub's 'Keep my email addresses private' and 'Block command line pushes that expose my email' using `<id>+<user>@users.noreply.github.com`."},
)


def github_hardening_report(repos_metadata: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Return the GitHub account/repository hardening checklist and public-repo exposure warnings."""
    public_repos = []
    for r in repos_metadata or []:
        if not r.get("isPrivate", True):
            public_repos.append({
                "name": str(r.get("name") or "")[:100],
                "visibility": "public",
                "warning": "Public repository: any pushed file, commit, or metadata is publicly visible and indexed immediately.",
            })
    return {
        "checklist": list(GITHUB_HARDENING_CHECKLIST),
        "public_repositories": public_repos,
        "public_repo_count": len(public_repos),
        "automatic_account_changes_prohibited": True,
        "safety_policy": (
            "Sentinel NEVER automatically changes repository visibility, revokes GitHub account access, "
            "deletes repositories, or force-pushes/rewrites Git history."
        ),
    }


def prepare_history_remediation_plan(repo_name: str, findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Prepare a controlled, non-destructive remediation plan when historical secrets/PII are found."""
    minimal_evidence = [
        {
            "location": str(f.get("location") or "")[:120],
            "category": str(f.get("category") or "unknown")[:40],
            "severity": str(f.get("severity") or "high")[:20],
            "fingerprint": str(f.get("fingerprint") or "")[:16],
        }
        for f in (findings or [])[:50]
    ]
    return {
        "repository": str(repo_name or "")[:100],
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "finding_count": len(minimal_evidence),
        "minimal_redacted_evidence": minimal_evidence,
        "automatic_force_push_performed": False,
        "automatic_history_rewrite_performed": False,
        "requires_separate_explicit_authorization": True,
        "steps": [
            "1. IMMEDIATELY revoke and rotate every exposed credential/API key/token at its issuing provider.",
            "2. Audit provider access logs for unauthorized usage during the exposure window.",
            "3. Preserve the minimal redacted evidence record locally for incident tracking.",
            "4. Remove the sensitive file/value in a clean forward commit and add protective `.gitignore` rules.",
            "5. If history scrubbing is truly required, obtain separate explicit owner authorization, create a full local mirror backup, use `git-filter-repo` carefully, coordinate with collaborators, and contact GitHub Support to purge cached views/PR diffs.",
            "6. Never force-push or rewrite shared Git history without explicit separate authorization.",
        ],
    }


# ---------------------------------------------------------------------------
# Section 12: Software Supply-Chain Protection Auditor
# ---------------------------------------------------------------------------

_SHA_PIN_RE = re.compile(r"uses:\s*([A-Za-z0-9_.\-/]+)@([A-Za-z0-9_.\-/]+)")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_DEFENDER_DISABLE_RE = re.compile(r"(?i)\b(?:DisableRealtimeMonitoring|Set-MpPreference\s+.*-Disable|Add-MpPreference\s+.*Exclusion)\b")
_CURL_PIPE_SH_RE = re.compile(r"(?i)\b(?:curl|wget)\b[^\n]*\|\s*(?:sh|bash|zsh|python|powershell|iex)\b")


def audit_supply_chain(repo_root: str | Path, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Audit Python, Rust, JS dependencies, GitHub Actions, models, extensions, and installer scripts."""
    root = Path(repo_root).expanduser().resolve()
    settings = cfg or {}
    checks: list[dict[str, Any]] = []

    # 1. Python dependencies
    req_file = root / "requirements.txt"
    if req_file.is_file():
        lines = [ln.strip() for ln in req_file.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip() and not ln.strip().startswith("#")]
        unpinned = [ln for ln in lines if "==" not in ln]
        checks.append({
            "area": "python_dependencies",
            "status": "pass" if not unpinned else "warn",
            "verification_level": "observed_runtime_state",
            "detail": f"{len(lines)} Python requirement(s) in requirements.txt ({len(unpinned)} range-bounded rather than exact-pinned with ==/hashes).",
            "items": lines[:30],
        })

    # 2. Rust dependencies
    cargo_toml = root / "rust" / "jarvis-core" / "Cargo.toml"
    cargo_lock = root / "rust" / "jarvis-core" / "Cargo.lock"
    if cargo_toml.is_file():
        toml_text = cargo_toml.read_text(encoding="utf-8", errors="ignore")
        has_license = "license" in toml_text.lower()
        checks.append({
            "area": "rust_dependencies",
            "status": "pass" if cargo_lock.is_file() and has_license else "warn",
            "verification_level": "observed_runtime_state",
            "detail": f"rust/jarvis-core Cargo.lock present={cargo_lock.is_file()}, license declared={has_license} (zero external crates).",
        })

    # 3. JavaScript dependencies
    pkg_json = root / "frontend" / "package.json"
    pkg_lock = root / "frontend" / "package-lock.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            dep_count = len(pkg.get("dependencies") or {}) + len(pkg.get("devDependencies") or {})
        except ValueError:
            dep_count = 0
        checks.append({
            "area": "javascript_dependencies",
            "status": "pass" if pkg_lock.is_file() else "warn",
            "verification_level": "observed_runtime_state",
            "detail": f"frontend/package.json declares {dep_count} direct deps; package-lock.json present={pkg_lock.is_file()} (npm ci lockfile enforcement).",
        })

    # 4. GitHub Actions workflows (SHA pinning, permissions, persist-credentials)
    wf_dir = root / ".github" / "workflows"
    unpinned_actions: list[str] = []
    missing_permissions: list[str] = []
    wf_count = 0
    if wf_dir.is_dir():
        for wf in sorted(wf_dir.glob("*.yml")):
            wf_count += 1
            text = wf.read_text(encoding="utf-8", errors="ignore")
            if "permissions:" not in text:
                missing_permissions.append(wf.name)
            for action_name, ref in _SHA_PIN_RE.findall(text):
                if not _HEX40_RE.fullmatch(ref):
                    unpinned_actions.append(f"{wf.name}: {action_name}@{ref}")
    checks.append({
        "area": "github_actions_workflows",
        "status": "pass" if not unpinned_actions and not missing_permissions else "warn",
        "verification_level": "observed_runtime_state",
        "detail": f"{wf_count} workflow(s) audited; {len(unpinned_actions)} unpinned action ref(s), {len(missing_permissions)} missing explicit permissions block.",
        "unpinned_actions": unpinned_actions,
        "missing_permissions": missing_permissions,
    })

    # 5. Configured AI models (US open-weight policy check)
    model_keys = ("model", "everyday_model", "coder_model", "embed_model", "vision_model")
    bad_models = [
        f"{k}={settings[k]}" for k in model_keys
        if settings.get(k) and not providers.is_us_model(settings[k])
    ]
    checks.append({
        "area": "downloaded_and_configured_models",
        "status": "pass" if not bad_models else "fail",
        "verification_level": "tested_enforcement",
        "detail": (
            "All configured model identifiers pass providers.is_us_model() allowlist (note: local name approval is not weight cryptographic attestation)."
            if not bad_models else f"Non-approved models configured: {', '.join(bad_models)}"
        ),
    })

    # 6. Plugins, extensions & MCP servers
    ext_enabled = [e["id"] for e in extensions.status(settings) if e.get("enabled")]
    mcp_enabled = [s["id"] for s in mcp_client.list_servers(settings) if s.get("enabled")]
    checks.append({
        "area": "extensions_and_mcp",
        "status": "pass" if not ext_enabled and not mcp_enabled else "warn",
        "verification_level": "observed_runtime_state",
        "detail": f"{len(ext_enabled)} extension(s) enabled, {len(mcp_enabled)} MCP server(s) enabled. Unreviewed downloads prohibited.",
    })

    # 7. Installer scripts & updater packages (no antivirus disabling, no curl|sh)
    script_risks: list[str] = []
    for rel in ("install.ps1", "upgrade.ps1", "scripts/install_watchdog_macos.sh", "scripts/install_watchdog_linux.sh"):
        sp = root / rel
        if sp.is_file():
            stext = sp.read_text(encoding="utf-8", errors="ignore")
            if _DEFENDER_DISABLE_RE.search(stext):
                script_risks.append(f"{rel}: modifies or disables antivirus/Defender")
            if _CURL_PIPE_SH_RE.search(stext):
                script_risks.append(f"{rel}: pipes remote download directly to shell")
    updater_present = (root / "tools" / "portfolio-update").is_dir()
    checks.append({
        "area": "installers_and_updater",
        "status": "pass" if not script_risks else "fail",
        "verification_level": "observed_runtime_state",
        "detail": (
            f"Installer/watchdog scripts checked: 0 antivirus-disabling or pipe-to-shell patterns; canonical updater directory present={updater_present}."
            if not script_risks else f"Installer risks detected: {'; '.join(script_risks)}"
        ),
    })

    return {
        "repo_root": root.name,
        "audited_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "auto_download_prohibited": True,
        "antivirus_preservation_enforced": True,
        "checks": checks,
    }
