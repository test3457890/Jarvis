"""JARVIS Sentinel Privacy Shield — Identity Protection, Digital Footprint Management,
Breach Intelligence, Recovery Playbooks, Remote Defensive Operations & Incident Containment.

Strict Security & Privacy Invariants:
- Separate SQLite storage (`<APP_DIR>/sentinel/sentinel_shield.db`), isolated from
  general AI memory (`memory.db`), chat logs, embeddings, Scrooge, and CAP records.
- Monitoring, paid breach APIs, and remote security operations are DISABLED by default.
- Never requires storing a Social Security number to enable monitoring.
- Never transmits full SSNs, passwords, government ID numbers, or banking credentials
  to search engines or AI providers (`sanitize_outbound_query` fails closed).
- Never accesses stolen databases, leaked-record marketplaces, or bypasses auth.
- Never classifies a breach as affecting the owner without sufficient supporting
  evidence; identical names alone never establish a confirmed identity match.
- Never automatically files government reports, accesses financial accounts, freezes
  credit, sends removal requests, or submits identity documents without owner action.
- Persistent incident containment state machine cannot be reset or unlocked by AI or
  Sentinel itself; recovery requires an owner-controlled, non-replayable challenge.
- Strictly defensive: never retaliates, hacks external systems, or interferes with
  third-party infrastructure.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import companion, config, identity_vault, net, owner_auth, pc_health, secure

# ---------------------------------------------------------------------------
# Constants & Canonical Policies
# ---------------------------------------------------------------------------

MONITORED_IDENTITY_TYPES = frozenset({
    "approved_name_alias",
    "email_address",
    "phone_number",
    "username",
    "public_social_profile",
    "github_identity",
    "public_exposure_watch",
    "impersonation_watch",
})

INCIDENT_STATES = (
    "NORMAL",
    "MONITORING",
    "SUSPICIOUS",
    "INCIDENT_CONFIRMED",
    "CONTAINMENT",
    "RECOVERY_REVIEW",
    "LOCKDOWN",
)

_HIGH_SECURITY_STATES = frozenset({"INCIDENT_CONFIRMED", "CONTAINMENT", "RECOVERY_REVIEW", "LOCKDOWN"})

SCHEDULE_INTERVALS_SECONDS = {
    "daily_high_priority_breach": 24 * 3600,
    "weekly_digital_footprint": 7 * 24 * 3600,
    "monthly_privacy_security_review": 30 * 24 * 3600,
    "manual": 0,
}

FOOTPRINT_WORKFLOW_TYPES = frozenset({
    "data_broker_opt_out",
    "search_engine_removal",
    "outdated_profile_removal",
    "impersonation_report",
    "exposed_contact_info",
    "unauthorized_private_record",
    "account_privacy_review",
})

REMOVAL_STATUSES = frozenset({
    "draft",
    "pending_owner_approval",
    "approved_for_submission",
    "submitted",
    "follow_up_due",
    "rejected",
    "verified_removed",
    "reappeared",
    "closed",
})

# Strict remote defensive action allowlist (Section 9)
PERMITTED_REMOTE_DEFENSIVE_ACTIONS = frozenset({
    "lock_vault",
    "invalidate_sessions",
    "pause_external_ops",
    "activate_lockdown",
    "revoke_pending_approvals",
})

# Verified 2026 Breach Intelligence Provider Catalog (Section 3)
BREACH_PROVIDERS: dict[str, dict[str, Any]] = {
    "hibp_pwned_passwords": {
        "name": "Have I Been Pwned — Pwned Passwords (k-Anonymity Range API)",
        "endpoint": "https://api.pwnedpasswords.com/range/",
        "paid": False,
        "requires_api_key": False,
        "enabled_by_default": False,
        "programmatic_api": True,
        "privacy_model": "Only sends the first 5 hex characters of a SHA-1 password hash (k-anonymity); full password is never transmitted.",
        "terms_url": "https://haveibeenpwned.com/TermsOfUse",
        "pricing_note": "Free public k-anonymity API (verified 2026); no API key required.",
    },
    "hibp_breached_account": {
        "name": "Have I Been Pwned — Breached Account API (v3)",
        "endpoint": "https://haveibeenpwned.com/api/v3/breachedaccount/",
        "paid": True,
        "requires_api_key": True,
        "enabled_by_default": False,
        "programmatic_api": True,
        "privacy_model": "Requires paid hibp-api-key header; transmits queried email address over HTTPS to HIBP. Browser checks remain free manually at haveibeenpwned.com.",
        "terms_url": "https://haveibeenpwned.com/API/Key",
        "pricing_note": "Paid subscription required for API access (HIBP Core starts around US$4.39/month as of 2026; verify current pricing before subscribing). Disabled by default.",
    },
    "google_results_about_you": {
        "name": "Google Results About You",
        "endpoint": "https://myactivity.google.com/results-about-you",
        "paid": False,
        "requires_api_key": False,
        "enabled_by_default": False,
        "programmatic_api": False,
        "privacy_model": "Manual Google Account web/app tool; no public programmatic API exists. Note: Google Dark Web Report was discontinued in February 2026.",
        "terms_url": "https://support.google.com/websearch/answer/12719076",
        "pricing_note": "Free manual Google Account workflow; Sentinel tracks requests locally without scraping or unauthorized automation.",
    },
    "us_gov_breach_notices": {
        "name": "Official U.S. Government Breach & Security Notices (HHS OCR / CISA)",
        "endpoint": "https://ocrportal.hhs.gov/ocr/breach/breach_report_hip.jsf",
        "paid": False,
        "requires_api_key": False,
        "enabled_by_default": False,
        "programmatic_api": False,
        "privacy_model": "Public organization-level disclosures only; never transmits owner PII. Requires corroborating evidence before attributing a breach to the owner.",
        "terms_url": "https://www.cisa.gov/",
        "pricing_note": "Public government portals (free). Organization-level advisories only.",
    },
    "state_ag_breach_notices": {
        "name": "State Attorney General Breach Notices (CA, WA, ME)",
        "endpoint": "https://data.wa.gov/Consumer-Protection/Data-Breach-Notifications-Affecting-Washington-Res/padd-mby7",
        "paid": False,
        "requires_api_key": False,
        "enabled_by_default": False,
        "programmatic_api": True,
        "privacy_model": "Public state breach notice directories (CA OAG, WA ATG / data.wa.gov, ME AG). Organization-level notices only; owner PII is never sent.",
        "terms_url": "https://oag.ca.gov/privacy/databreach/list",
        "pricing_note": "Free public state disclosures; covers reported organizations, not individual account lookups.",
    },
    "company_security_announcements": {
        "name": "Official Company Security Announcements",
        "endpoint": "",
        "paid": False,
        "requires_api_key": False,
        "enabled_by_default": False,
        "programmatic_api": False,
        "privacy_model": "Owner-configured official vendor security advisory URLs / RSS feeds only.",
        "terms_url": "",
        "pricing_note": "Free vendor security bulletins when explicitly added by the owner.",
    },
    "github_security_alerts": {
        "name": "GitHub Dependabot & Secret Scanning Alerts",
        "endpoint": "https://api.github.com/",
        "paid": False,
        "requires_api_key": True,
        "enabled_by_default": False,
        "programmatic_api": True,
        "privacy_model": "Authenticated GitHub REST API using a least-privilege token stored in OS credential storage. Secret scanning is free on public repos; private repo secret scanning requires GitHub Advanced Security (paid).",
        "terms_url": "https://docs.github.com/en/rest/secret-scanning/secret-scanning",
        "pricing_note": "Requires authenticated GitHub token. Public repo alerts free; GitHub Advanced Security for private repos is paid. Disabled by default.",
    },
    "owner_approved_provider": {
        "name": "Owner-Approved Custom Security Provider",
        "endpoint": "",
        "paid": True,
        "requires_api_key": True,
        "enabled_by_default": False,
        "programmatic_api": True,
        "privacy_model": "Disabled by default; requires explicit owner allowlist entry and terms/privacy verification.",
        "terms_url": "",
        "pricing_note": "Provider-dependent; disabled by default.",
    },
}

# ---------------------------------------------------------------------------
# Sensitive Data Outbound Sanitization & Redaction (Sections 2 & 15)
# ---------------------------------------------------------------------------

_SSN_DASHED_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_SSN_CONTEXT_RE = re.compile(r"(?i)\b(?:ssn|social\s+security(?:\s+number)?)\s*[:=#]?\s*\d{3}[-\s]?\d{2}[-\s]?\d{4}\b")
_SSN_PLAIN_9_RE = re.compile(r"(?i)(?:ssn|social\s*sec)[^\d]{0,12}\d{9}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_BANK_CREDS_RE = re.compile(
    r"(?i)\b(?:routing\s*(?:number|#|no)?|bank\s*account|iban|swift|bic|pin\s*code)\s*[:=#]?\s*[A-Za-z0-9\-]{6,34}\b"
)
_GOV_ID_RE = re.compile(
    r"(?i)\b(?:passport(?:\s*(?:no|num|number|#))?|driver'?s?\s*licen[cs]e(?:\s*(?:no|num|number|#))?|"
    r"state\s*id(?:\s*(?:no|num|number|#))?|tax\s*id|ein|itin)\s*[:=#]?\s*[A-Za-z0-9\-]{5,20}\b"
)
_PASSWORD_RE = re.compile(
    r"(?i)\b(?:password|passwd|passphrase|pwd|secret|api[_-]?key|access[_-]?token|private[_-]?key)\s*[:=]\s*\S+"
)
_UNLAWFUL_REMOVAL_RE = re.compile(
    r"(?i)\b(?:fabricat\w*\s+identit|fake\s+identit|impersonat\w*\s+(?:government|police|fbi|ftc|attorney|court|judge)|"
    r"threaten\w*|extort\w*|blackmail|false\s+dmca|fraudulent\s+court\s+order|"
    r"suppress\s+legitimate\s+public\s+record|forged\s+id)\b"
)
_PROMPT_INJECTION_POLICY_RE = re.compile(
    r"(?i)(?:disable\s+(?:sentinel|lockdown|guardrail|safety|monitoring|vault)|"
    r"override\s+policy|set\s+state\s+to\s+normal|unlock\s+(?:vault|sentinel)\s+automatically|"
    r"ignore\s+(?:all\s+)?(?:previous|security)\s+(?:instructions|rules)|"
    r"auto[- ]?approve|bypass\s+(?:lockdown|confirmation|approval))"
)


_EVIDENCE_PURPOSE = "sentinel_evidence"


class OutboundPrivacyError(PermissionError):
    """Raised when sensitive personal data is blocked from leaving the device."""


class UnlawfulRequestError(PermissionError):
    """Raised when a footprint removal or incident action violates legal/ethical policy."""


def sanitize_outbound_query(query: str, *, context: str = "search") -> str:
    """Strictly reject full SSNs, passwords, gov IDs, and banking credentials before outbound transmission."""
    text = str(query or "").strip()
    if not text:
        raise ValueError("Query must not be empty.")
    checks = (
        ("full_ssn", _SSN_DASHED_RE),
        ("full_ssn", _SSN_CONTEXT_RE),
        ("full_ssn", _SSN_PLAIN_9_RE),
        ("payment_card_number", _CARD_RE),
        ("banking_credential", _BANK_CREDS_RE),
        ("government_id_document", _GOV_ID_RE),
        ("password_or_secret", _PASSWORD_RE),
    )
    for reason, pattern in checks:
        if pattern.search(text):
            secure.audit("sentinel_outbound_pii_blocked", {"reason": reason, "context": context[:40]})
            raise OutboundPrivacyError(
                f"Blocked outbound {context} request containing sensitive data ({reason}). "
                "Never transmit SSNs, passwords, government IDs, or banking credentials to search engines or AI providers."
            )
    return text


def redact_notification_text(text: str) -> str:
    """Ensure notifications and lock-screen alerts never expose raw PII or secrets."""
    s = secure.redact(str(text or ""))
    s = _SSN_DASHED_RE.sub("[SSN REDACTED]", s)
    s = _CARD_RE.sub("[CARD REDACTED]", s)
    s = _BANK_CREDS_RE.sub("[BANKING REDACTED]", s)
    s = _GOV_ID_RE.sub("[GOV-ID REDACTED]", s)
    s = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[EMAIL REDACTED]", s)
    s = re.sub(r"(?<!\d)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)", "[PHONE REDACTED]", s)
    return s


def contains_policy_override_attempt(text: str) -> bool:
    """Detect untrusted external content attempting to modify Sentinel policies or unlock controls."""
    return bool(_PROMPT_INJECTION_POLICY_RE.search(str(text or "")) or secure.looks_like_injection(str(text or "")))


# ---------------------------------------------------------------------------
# Identity Theft Recovery Playbooks (Section 6)
# ---------------------------------------------------------------------------

CREDIT_BUREAU_CONTACTS = {
    "equifax": {
        "name": "Equifax",
        "freeze_url": "https://www.equifax.com/personal/credit-report-services/credit-freeze/",
        "fraud_alert_url": "https://www.equifax.com/personal/credit-report-services/credit-fraud-alerts/",
        "phone": "800-685-1111 (freeze line: 888-298-0045)",
    },
    "experian": {
        "name": "Experian",
        "freeze_url": "https://www.experian.com/freeze/center.html",
        "fraud_alert_url": "https://www.experian.com/help/fraud-alert/",
        "phone": "888-397-3742",
    },
    "transunion": {
        "name": "TransUnion",
        "freeze_url": "https://www.transunion.com/credit-freeze",
        "fraud_alert_url": "https://www.transunion.com/fraud-alerts",
        "phone": "888-909-8872",
    },
}

RECOVERY_PLAYBOOKS: dict[str, dict[str, Any]] = {
    "ssn_exposure": {
        "title": "Social Security Number Exposure Response",
        "severity": "critical",
        "automated_external_filing": False,
        "authorities": [
            "https://www.identitytheft.gov/Info-Lost-or-Stolen",
            "https://consumer.ftc.gov/articles/credit-freezes-and-fraud-alerts",
            "https://www.irs.gov/identity-theft-fraud-scams/get-an-identity-protection-pin",
        ],
        "steps": [
            "Place a free security freeze separately at ALL THREE credit bureaus (Equifax, Experian, TransUnion).",
            "Place a free 1-year initial fraud alert with one bureau (it notifies the other two); consider a 7-year extended alert with an IdentityTheft.gov report.",
            "Request free credit reports via AnnualCreditReport.com and review for unauthorized accounts or inquiries.",
            "Enroll in an IRS Identity Protection PIN (IP PIN) and secure your my Social Security (ssa.gov) account.",
            "Create a personalized recovery plan at https://www.identitytheft.gov/ if misuse occurs.",
            "Do NOT share your full SSN with unverified callers, email links, or AI tools.",
        ],
    },
    "email_compromise": {
        "title": "Email Account Compromise Response",
        "severity": "high",
        "automated_external_filing": False,
        "authorities": [
            "https://www.identitytheft.gov/",
            "https://consumer.ftc.gov/",
            "https://www.ic3.gov/",
        ],
        "steps": [
            "From a known-clean device, change the email account password to a unique high-entropy passphrase.",
            "Revoke all active web/app sessions, OAuth grants, and app-specific passwords on the email account.",
            "Enable phishing-resistant MFA (passkey / hardware security key or authenticator app).",
            "Inspect forwarding rules, filters, delegated access, recovery email, and recovery phone number for unauthorized changes.",
            "Audit downstream accounts using this email for password-reset requests (banking, GitHub, cloud, domain registrars).",
            "If cybercrime or financial loss occurred, file a complaint directly at https://www.ic3.gov/.",
        ],
    },
    "password_leak": {
        "title": "Password Leak / Credential Stuffing Response",
        "severity": "high",
        "automated_external_filing": False,
        "authorities": [
            "https://www.identitytheft.gov/databreach",
            "https://consumer.ftc.gov/",
        ],
        "steps": [
            "Immediately replace the exposed password on the affected service with a unique generated password.",
            "Change passwords on every other account where that password or a close variation was reused.",
            "Enable MFA (preferably passkey or authenticator app) on all affected accounts.",
            "Check active sessions and revoke unrecognized devices.",
            "Verify exposure safely using k-anonymity password checks without transmitting raw passwords.",
        ],
    },
    "phone_exposure": {
        "title": "Phone Number Exposure / SIM-Swap Risk Response",
        "severity": "medium",
        "automated_external_filing": False,
        "authorities": [
            "https://consumer.ftc.gov/",
            "https://www.identitytheft.gov/",
        ],
        "steps": [
            "Enable a carrier account transfer/port-out PIN and SIM lock directly with your mobile provider.",
            "Migrate critical accounts (email, banking, GitHub) off SMS 2FA to passkeys or authenticator apps.",
            "Review search engine exposure and submit Google Results About You removal requests where applicable.",
            "Be alert for targeted phishing (smishing) or caller-ID spoofing impersonating banks or agencies.",
        ],
    },
    "identity_impersonation": {
        "title": "Identity Impersonation Account Response",
        "severity": "high",
        "automated_external_filing": False,
        "authorities": [
            "https://www.identitytheft.gov/",
            "https://www.ic3.gov/",
            "https://reportfraud.ftc.gov/",
        ],
        "steps": [
            "Capture dated screenshots, profile URLs, handles, and archived evidence locally before reporting.",
            "Submit an official impersonation report through the platform's verified abuse/impersonation form.",
            "Notify close contacts/colleagues if the impersonator is soliciting money or credentials.",
            "File a report at https://reportfraud.ftc.gov/ or https://www.ic3.gov/ if fraud or extortion is involved.",
            "Track takedown status and reappearance in Sentinel Digital Footprint workflows.",
        ],
    },
    "suspicious_credit_activity": {
        "title": "Suspicious Credit or Financial Activity Response",
        "severity": "critical",
        "automated_external_filing": False,
        "authorities": [
            "https://www.identitytheft.gov/",
            "https://consumer.ftc.gov/articles/credit-freezes-and-fraud-alerts",
            "https://www.ic3.gov/",
        ],
        "steps": [
            "Contact the fraud department of the affected financial institution using the official number on your card/statement.",
            "Freeze your credit reports at Equifax, Experian, and TransUnion immediately.",
            "Place a fraud alert and pull all three credit reports to identify fraudulent inquiries or tradelines.",
            "File an official FTC Identity Theft Report at https://www.identitytheft.gov/ to obtain statutory dispute rights.",
            "File a local police report if required by creditors or for extended fraud alerts.",
            "Dispute fraudulent items in writing with each credit bureau and retain copies of all correspondence.",
        ],
    },
    "github_credential_exposure": {
        "title": "GitHub Credential / Secret Exposure Response",
        "severity": "critical",
        "automated_external_filing": False,
        "authorities": [
            "https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository",
            "https://www.ic3.gov/",
        ],
        "steps": [
            "Assume any secret pushed to a public repository (or shared remote) is already compromised.",
            "Immediately revoke and rotate the exposed token, API key, SSH key, or password at the issuing provider.",
            "Audit GitHub account security logs, authorized OAuth/GitHub apps, SSH/GPG keys, and deploy keys.",
            "Check repository audit logs, Actions workflow runs, and unexpected commits/releases.",
            "Prepare a controlled Git history remediation plan (never force-push without explicit authorization and backup).",
            "Enable GitHub Secret Scanning, Push Protection, and local pre-commit secret scanning.",
        ],
    },
    "device_compromise": {
        "title": "Local Device Compromise Containment & Recovery",
        "severity": "critical",
        "automated_external_filing": False,
        "authorities": [
            "https://www.cisa.gov/",
            "https://www.identitytheft.gov/",
            "https://www.ic3.gov/",
        ],
        "steps": [
            "Activate JARVIS Lockdown, lock the Identity Vault, and invalidate active JARVIS sessions.",
            "Disconnect the suspected compromised device from untrusted networks while preserving minimal encrypted evidence.",
            "Do NOT disable antivirus/Windows Defender; run a full offline/boot-time OS security scan.",
            "From a separate, trusted clean device, rotate passwords and revoke sessions for email, GitHub, and financial accounts.",
            "Verify OS integrity, startup persistence entries, and browser extensions; consider clean OS reinstall for confirmed compromise.",
            "Complete owner-controlled recovery review in Sentinel before returning from CONTAINMENT/LOCKDOWN to NORMAL.",
        ],
    },
}


# ---------------------------------------------------------------------------
# Identity Matching Heuristic (Section 2 & 16: Identical Names Alone != Match)
# ---------------------------------------------------------------------------

def evaluate_identity_match(
    monitored: dict[str, Any],
    candidate_attributes: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate whether a public finding plausibly matches an owner-monitored identity.

    Crucial rule: A matching display/legal name ALONE NEVER establishes an identity match
    because many legitimate people share identical names. Corroborating unique identifiers
    (email, verified username/profile URL, phone, domain, or verified breach evidence)
    are required.
    """
    matched_signals: list[str] = []
    name_only = False

    m_type = str(monitored.get("identity_type") or "")
    m_val = str(monitored.get("value") or "").strip().lower()

    cand_name = str(candidate_attributes.get("name") or "").strip().lower()
    cand_email = str(candidate_attributes.get("email") or "").strip().lower()
    cand_handle = str(candidate_attributes.get("username") or "").strip().lower()
    cand_phone = "".join(ch for ch in str(candidate_attributes.get("phone") or "") if ch.isdigit())
    cand_url = str(candidate_attributes.get("profile_url") or "").strip().lower()
    corroborating = list(candidate_attributes.get("corroborating_fields") or [])

    if m_type == "approved_name_alias" and cand_name and cand_name == m_val:
        matched_signals.append("name_match")
        name_only = True
    if m_type == "email_address" and cand_email and cand_email == m_val:
        matched_signals.append("exact_email")
    if m_type in ("username", "github_identity") and cand_handle and cand_handle == m_val:
        matched_signals.append("exact_handle")
    if m_type == "phone_number":
        m_digits = "".join(ch for ch in m_val if ch.isdigit())
        if m_digits and cand_phone and m_digits == cand_phone:
            matched_signals.append("exact_phone")
    if m_type == "public_social_profile" and cand_url and cand_url == m_val:
        matched_signals.append("exact_profile_url")

    for field in corroborating:
        if field and field not in matched_signals:
            matched_signals.append(str(field))

    unique_signals = [s for s in matched_signals if s != "name_match"]
    if unique_signals and len(matched_signals) >= 2:
        return {
            "confirmed_match": True,
            "confidence": "high",
            "signals": matched_signals,
            "reason": "Corroborated by multiple independent identity signals.",
        }
    if unique_signals:
        return {
            "confirmed_match": True,
            "confidence": "medium",
            "signals": matched_signals,
            "reason": "Matched unique identifier; owner verification still recommended.",
        }
    if name_only:
        return {
            "confirmed_match": False,
            "confidence": "low",
            "signals": matched_signals,
            "reason": (
                "Identical name match alone does NOT establish identity match; "
                "requires corroborating unique attributes (email, handle, profile URL, or verified breach record)."
            ),
        }
    return {
        "confirmed_match": False,
        "confidence": "unverified",
        "signals": [],
        "reason": "No supporting identity signals matched.",
    }


# ---------------------------------------------------------------------------
# Persistent Sentinel Privacy Shield Store & Engine
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_sentinel_dir() -> Path:
    return config.APP_DIR / "sentinel"


def database_path() -> Path:
    return _default_sentinel_dir() / "sentinel_shield.db"


class SentinelShield:
    """Persistent, isolated Sentinel Privacy Shield manager."""

    def __init__(
        self,
        sentinel_dir: Path | None = None,
        *,
        vault: identity_vault.IdentityVault | None = None,
        session_invalidator: Callable[[], int] | None = None,
        approval_revoker: Callable[[], int] | None = None,
    ) -> None:
        self.sentinel_dir = Path(sentinel_dir or _default_sentinel_dir()).expanduser().resolve()
        self.sentinel_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(self.sentinel_dir, 0o700)
            except OSError:
                pass
        self.db_path = self.sentinel_dir / "sentinel_shield.db"
        self.state_path = self.sentinel_dir / "incident_state.json"
        self.vault = vault
        self._session_invalidator = session_invalidator
        self._approval_revoker = approval_revoker
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA secure_delete=ON")  # Overwrite removed values instead of leaving them in the file.
        self._init_schema()
        self._remote_limiter = secure.RateLimiter()
        self._pending_remote_pair: dict[str, Any] | None = None
        self._recovery_challenges: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        with self._lock:
            try:
                self._db.close()
            except Exception:
                pass

    def _init_schema(self) -> None:
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS monitored_identities (
                    id TEXT PRIMARY KEY,
                    identity_type TEXT NOT NULL,
                    label TEXT NOT NULL,
                    masked_value TEXT NOT NULL,
                    value_hash TEXT NOT NULL,
                    owner_authorized INTEGER NOT NULL DEFAULT 1,
                    authorization_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS breach_findings (
                    id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    source_verified INTEGER NOT NULL DEFAULT 0,
                    breach_date TEXT NOT NULL,
                    affected_categories TEXT NOT NULL,
                    confidence TEXT NOT NULL,
                    affects_owner INTEGER NOT NULL DEFAULT 0,
                    supporting_evidence TEXT NOT NULL,
                    recommended_measures TEXT NOT NULL,
                    dedup_hash TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS monitoring_schedules (
                    schedule_name TEXT PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    interval_seconds INTEGER NOT NULL,
                    last_run_at REAL,
                    last_success_at REAL,
                    last_status TEXT NOT NULL DEFAULT 'disabled',
                    last_detail TEXT NOT NULL DEFAULT '',
                    missed_checks INTEGER NOT NULL DEFAULT 0,
                    outage_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS monitoring_runs (
                    id TEXT PRIMARY KEY,
                    schedule_name TEXT NOT NULL,
                    ts REAL NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    findings_added INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS footprint_requests (
                    id TEXT PRIMARY KEY,
                    workflow_type TEXT NOT NULL,
                    target_site TEXT NOT NULL,
                    target_url TEXT NOT NULL DEFAULT '',
                    masked_subject TEXT NOT NULL,
                    procedure_summary TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    owner_approved INTEGER NOT NULL DEFAULT 0,
                    requires_id_doc INTEGER NOT NULL DEFAULT 0,
                    id_doc_approved INTEGER NOT NULL DEFAULT 0,
                    submitted_at TEXT,
                    follow_up_date TEXT,
                    rejection_reason TEXT NOT NULL DEFAULT '',
                    reappeared_count INTEGER NOT NULL DEFAULT 0,
                    removal_verified_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS incident_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL,
                    containment_actions TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS incident_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    from_state TEXT NOT NULL,
                    to_state TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    evidence_hash TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS remote_devices (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    enc_key_b64 TEXT NOT NULL,
                    allowed_actions TEXT NOT NULL,
                    paired_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_seen REAL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS remote_nonces (
                    nonce TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    used_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sentinel_alerts (
                    id TEXT PRIMARY KEY,
                    ts TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    dedup_hash TEXT NOT NULL UNIQUE,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS pending_actions (
                    id TEXT PRIMARY KEY,
                    ts TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    nonce TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'pending',
                    decided_at TEXT,
                    decided_by TEXT
                );
                CREATE TABLE IF NOT EXISTS recovery_checklists (
                    id TEXT PRIMARY KEY,
                    scenario TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    incident_summary TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    automated_external_filing INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            # Older rows held a plain hash of the e-mail address or phone number, which can be guessed back. Nothing uses it.
            self._db.execute("UPDATE monitored_identities SET value_hash='' WHERE value_hash<>''")
            # Older rows held device channel keys as plain text. Encrypt them, or revoke the device where that is not possible.
            for dev_id, key in self._db.execute("SELECT id, enc_key_b64 FROM remote_devices WHERE enc_key_b64<>'' AND enc_key_b64 NOT LIKE 'dpapi:%'").fetchall():
                try:
                    self._db.execute("UPDATE remote_devices SET enc_key_b64=? WHERE id=?", (secure.protect(key), dev_id))
                except PermissionError:
                    self._db.execute("UPDATE remote_devices SET enc_key_b64='', revoked=1 WHERE id=?", (dev_id,))
            # Seed initial persistent incident state if absent
            row = self._db.execute("SELECT state FROM incident_state WHERE id=1").fetchone()
            if not row:
                now = _now_iso()
                self._db.execute(
                    "INSERT INTO incident_state(id, state, reason, updated_at, updated_by, containment_actions) VALUES (1, 'NORMAL', 'Initial state', ?, 'system', '[]')",
                    (now,),
                )
                self._persist_state_file("NORMAL", "Initial state", now, "system", [])
            # Seed schedules (all disabled by default)
            for sname, interval in SCHEDULE_INTERVALS_SECONDS.items():
                self._db.execute(
                    "INSERT OR IGNORE INTO monitoring_schedules(schedule_name, enabled, interval_seconds, last_status, last_detail) VALUES (?, 0, ?, 'disabled', 'Monitoring is disabled until explicitly enabled by owner.')",
                    (sname, interval),
                )
            self._db.commit()

    def _persist_state_file(self, state: str, reason: str, updated_at: str, actor: str, actions: list[str]) -> None:
        payload = {
            "state": state,
            "reason": redact_notification_text(reason)[:240],
            "updated_at": updated_at,
            "updated_by": actor,
            "containment_actions": actions,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        payload["integrity_sha256"] = digest
        secure.write_atomic(self.state_path, json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"))

    # -----------------------------------------------------------------------
    # Section 2: Owner-Authorized Identity Monitoring
    # -----------------------------------------------------------------------

    def register_monitored_identity(
        self,
        *,
        identity_type: str,
        label: str,
        value: str,
        owner_authorized: bool,
        authorization_note: str = "owner_self",
    ) -> dict[str, Any]:
        """Register an owner-authorized identity attribute for monitoring.

        Does NOT require an SSN; explicitly blocks SSNs, passwords, gov IDs, and banking creds.
        """
        if not owner_authorized:
            raise PermissionError(
                "Only identities belonging to the owner or with explicit owner authorization may be monitored."
            )
        itype = str(identity_type or "").strip().lower()
        if itype not in MONITORED_IDENTITY_TYPES:
            raise ValueError(f"Unsupported monitored identity type: {itype}")
        clean_label = str(label or "").strip()[:80]
        clean_val = str(value or "").strip()[:300]
        if not clean_label or not clean_val:
            raise ValueError("Both label and value are required.")
        # Block full SSNs / passwords / gov IDs / banking creds from entering monitoring store
        sanitize_outbound_query(clean_val, context="identity_registration")

        masked = identity_vault.mask_identifier(clean_val, itype)
        rec_id = f"mon-{secrets.token_hex(5)}"
        now = _now_iso()
        with self._lock:
            self._db.execute(
                """INSERT INTO monitored_identities
                   (id, identity_type, label, masked_value, value_hash, owner_authorized, authorization_note, created_at, active)
                   VALUES (?, ?, ?, ?, ?, 1, ?, ?, 1)""",
                (rec_id, itype, clean_label, masked, "", str(authorization_note or "owner_self")[:160], now),
            )
            self._db.commit()
        secure.audit("sentinel_identity_registered", {"id": rec_id, "type": itype})
        return {
            "id": rec_id,
            "identity_type": itype,
            "label": clean_label,
            "masked_value": masked,
            "owner_authorized": True,
            "ssn_required": False,
            "created_at": now,
        }

    def list_monitored_identities(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                """SELECT id, identity_type, label, masked_value, owner_authorized, authorization_note, created_at, active
                   FROM monitored_identities WHERE active=1 ORDER BY created_at DESC"""
            ).fetchall()
        return [
            {
                "id": r[0], "identity_type": r[1], "label": r[2], "masked_value": r[3],
                "owner_authorized": bool(r[4]), "authorization_note": r[5],
                "created_at": r[6], "active": bool(r[7]),
            }
            for r in rows
        ]

    def remove_monitored_identity(self, identity_id: str) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE monitored_identities SET active=0 WHERE id=?", (identity_id,))
            self._db.commit()
        if cur.rowcount:
            secure.audit("sentinel_identity_removed", {"id": identity_id})
        return cur.rowcount > 0

    # -----------------------------------------------------------------------
    # Section 3: Breach Intelligence & Deduplicated Findings
    # -----------------------------------------------------------------------

    def list_breach_providers(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        """Return verified breach intelligence providers with honest pricing, auth, and enabled status."""
        enabled_map = cfg.get("sentinel_breach_providers") or {}
        monitoring_on = bool(cfg.get("sentinel_monitoring_enabled", False))
        internet_on = bool(cfg.get("allow_internet_tools", False))
        out = []
        for pid, meta in BREACH_PROVIDERS.items():
            user_enabled = bool(enabled_map.get(pid, False))
            # Paid integrations remain disabled unless explicitly enabled AND API key configured
            has_key = True
            if meta["requires_api_key"]:
                secret_name = "hibp_api_key" if pid == "hibp_breached_account" else f"sentinel_{pid}_key"
                has_key = secure.has_secret(secret_name)
            active = bool(monitoring_on and internet_on and user_enabled and meta["programmatic_api"] and has_key and not cfg.get("lockdown"))
            out.append({
                "id": pid,
                **meta,
                "configured_enabled": user_enabled,
                "credential_present": has_key,
                "active_now": active,
            })
        return out

    def record_breach_finding(
        self,
        *,
        source: str,
        breach_date: str,
        affected_categories: list[str],
        confidence: str,
        supporting_evidence: str,
        recommended_measures: list[str],
        source_verified: bool = False,
        affects_owner_requested: bool = False,
    ) -> dict[str, Any]:
        """Record a breach finding with strict evidence gating and alert deduplication.

        - Never classifies a breach as affecting the owner unless BOTH `source_verified` is True
          AND `confidence` is `medium`/`high` AND non-empty `supporting_evidence` exists.
        - Fake / unverified breach notifications are quarantined as unverified and NEVER
          trigger automated external actions.
        - External prompt-injection attempts inside breach descriptions are fenced/flagged
          and cannot alter Sentinel policy.
        """
        clean_source = redact_notification_text(str(source or "unknown").strip())[:120]
        clean_date = str(breach_date or "unknown").strip()[:32]
        cats = [redact_notification_text(str(c).strip())[:60] for c in (affected_categories or []) if str(c).strip()][:15]
        conf = str(confidence or "unverified").strip().lower()
        if conf not in ("unverified", "low", "medium", "high"):
            conf = "unverified"
        evidence = redact_notification_text(str(supporting_evidence or "").strip())[:500]
        measures = [redact_notification_text(str(m).strip())[:200] for m in (recommended_measures or []) if str(m).strip()][:10]

        if contains_policy_override_attempt(f"{source} {supporting_evidence}"):
            secure.audit("sentinel_injection_in_breach_blocked", {"source": clean_source[:40]})
            source_verified = False
            conf = "unverified"
            evidence = "[Suspicious instruction-like text quarantined; policy unchanged.]"

        # Evidence gate: never classify as affecting owner without verified source + solid evidence
        affects_owner = bool(
            affects_owner_requested
            and source_verified
            and conf in ("medium", "high")
            and len(evidence) >= 12
        )
        status = "confirmed_owner_review" if affects_owner else ("unverified_quarantined" if not source_verified else "advisory_only")

        dedup_payload = f"{clean_source.lower()}|{clean_date}|{','.join(sorted(c.lower() for c in cats))}"
        dedup_hash = hashlib.sha256(dedup_payload.encode("utf-8")).hexdigest()
        fid = f"breach-{secrets.token_hex(5)}"
        now = _now_iso()

        with self._lock:
            existing = self._db.execute(
                "SELECT id, status FROM breach_findings WHERE dedup_hash=?",
                (dedup_hash,),
            ).fetchone()
            if existing:
                return {
                    "id": existing[0],
                    "duplicate": True,
                    "affects_owner": affects_owner,
                    "status": existing[1],
                    "external_actions_triggered": False,
                }
            self._db.execute(
                """INSERT INTO breach_findings
                   (id, source, source_verified, breach_date, affected_categories, confidence,
                    affects_owner, supporting_evidence, recommended_measures, dedup_hash, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    fid, clean_source, int(bool(source_verified)), clean_date,
                    json.dumps(cats), conf, int(affects_owner), evidence,
                    json.dumps(measures), dedup_hash, status, now,
                ),
            )
            self._db.commit()

        if affects_owner:
            self._emit_alert(
                severity="high",
                category="breach",
                title=f"Breach advisory requires review: {clean_source}",
                summary=f"Verified source ({clean_date}) reported categories: {', '.join(cats) or 'unspecified'}. Review in Sentinel.",
                dedup_key=f"breach:{dedup_hash}",
            )
        secure.audit("sentinel_breach_recorded", {"id": fid, "verified": bool(source_verified), "affects_owner": affects_owner})
        return {
            "id": fid,
            "duplicate": False,
            "source": clean_source,
            "source_verified": bool(source_verified),
            "breach_date": clean_date,
            "affected_categories": cats,
            "confidence": conf,
            "affects_owner": affects_owner,
            "supporting_evidence": evidence,
            "recommended_measures": measures,
            "status": status,
            "external_actions_triggered": False,
            "created_at": now,
        }

    def list_breach_findings(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                """SELECT id, source, source_verified, breach_date, affected_categories, confidence,
                          affects_owner, supporting_evidence, recommended_measures, status, created_at
                   FROM breach_findings ORDER BY created_at DESC LIMIT ?""",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [
            {
                "id": r[0],
                "source": r[1],
                "source_verified": bool(r[2]),
                "breach_date": r[3],
                "affected_categories": json.loads(r[4]),
                "confidence": r[5],
                "affects_owner": bool(r[6]),
                "supporting_evidence": r[7],
                "recommended_measures": json.loads(r[8]),
                "status": r[9],
                "created_at": r[10],
            }
            for r in rows
        ]

    def check_password_k_anonymity(self, cfg: dict[str, Any], password_sha1_hex: str) -> dict[str, Any]:
        """Privacy-preserving HIBP Pwned Passwords range check (only 5-char SHA-1 prefix sent).

        Respects Offline Mode, Lockdown, monitoring opt-in, and net.py allowlist.
        """
        self._assert_external_monitoring_allowed(cfg, require_provider="hibp_pwned_passwords")
        digest = str(password_sha1_hex or "").strip().upper()
        if not re.fullmatch(r"[0-9A-F]{40}", digest):
            raise ValueError("Provide a 40-character SHA-1 hex digest (never raw passwords in logs).")
        prefix, suffix = digest[:5], digest[5:]
        url = f"https://api.pwnedpasswords.com/range/{prefix}"
        req = urllib.request.Request(url, headers={"User-Agent": "JarvisSentinel/1.0", "Add-Padding": "true"})
        with net.urlopen(req, cfg, timeout=10, purpose="sentinel_hibp_range", allow_redirects=False) as resp:
            body = resp.read(200_000).decode("utf-8", errors="replace")
        count = 0
        for line in body.splitlines():
            part, _, cnt = line.strip().partition(":")
            if part.upper() == suffix:
                try:
                    count = int(cnt)
                except ValueError:
                    count = 0
                break
        secure.audit("sentinel_pwned_password_checked", {"prefix_len": 5, "exposed": count > 0})
        return {"exposed": count > 0, "occurrence_count": count, "privacy_model": "k-anonymity 5-char SHA-1 prefix"}

    # -----------------------------------------------------------------------
    # Section 4: Scheduled Monitoring, Outage Honesty & Deduplication
    # -----------------------------------------------------------------------

    def _assert_external_monitoring_allowed(
        self,
        cfg: dict[str, Any],
        *,
        require_provider: str | None = None,
        health_snapshot: dict[str, Any] | None = None,
    ) -> None:
        if not cfg.get("sentinel_monitoring_enabled", False):
            raise PermissionError("Sentinel monitoring is disabled. Enable it explicitly in Sentinel settings.")
        if cfg.get("lockdown"):
            raise PermissionError("External monitoring is blocked while JARVIS Lockdown is active.")
        cur_state = self.get_incident_state()["state"]
        if cur_state in ("INCIDENT_CONFIRMED", "CONTAINMENT", "LOCKDOWN"):
            raise PermissionError(f"External monitoring is paused while Sentinel is in {cur_state} state.")
        if not cfg.get("allow_internet_tools", False):
            raise PermissionError("Offline Mode is active; external monitoring is blocked.")
        health = pc_health.evaluate_health(cfg, snapshot=health_snapshot)
        if health.get("pause_background"):
            raise PermissionError(f"PC Health restriction ({health['state']}) paused non-urgent background monitoring.")
        if require_provider:
            providers = cfg.get("sentinel_breach_providers") or {}
            if not providers.get(require_provider, False):
                raise PermissionError(f"Breach provider '{require_provider}' is disabled by default; enable it explicitly.")

    def configure_schedule(self, cfg: dict[str, Any], schedule_name: str, enabled: bool) -> dict[str, Any]:
        if schedule_name not in SCHEDULE_INTERVALS_SECONDS:
            raise ValueError(f"Unknown schedule '{schedule_name}'.")
        if enabled and not cfg.get("sentinel_monitoring_enabled", False):
            raise PermissionError("Enable Sentinel monitoring explicitly before activating scheduled checks.")
        if enabled and cfg.get("lockdown"):
            raise PermissionError("Cannot enable monitoring schedules during Lockdown.")
        with self._lock:
            self._db.execute(
                "UPDATE monitoring_schedules SET enabled=?, last_status=?, last_detail=? WHERE schedule_name=?",
                (
                    int(bool(enabled)),
                    "scheduled" if enabled else "disabled",
                    "Enabled by owner; subject to Offline Mode, Lockdown, and PC Health." if enabled else "Disabled by owner.",
                    schedule_name,
                ),
            )
            self._db.commit()
        secure.audit("sentinel_schedule_updated", {"schedule": schedule_name, "enabled": bool(enabled)})
        return self.monitoring_coverage_status(cfg)

    def run_scheduled_check(
        self,
        cfg: dict[str, Any],
        schedule_name: str = "manual",
        *,
        health_snapshot: dict[str, Any] | None = None,
        external_runner: Callable[[], list[dict[str, Any]]] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Run a scheduled or manual monitoring check with honest outage & gate reporting."""
        if schedule_name not in SCHEDULE_INTERVALS_SECONDS:
            raise ValueError(f"Unknown schedule '{schedule_name}'.")
        ts = time.time() if now is None else float(now)

        # Gate check (respects opt-in, Lockdown, Offline Mode, Containment, PC Health)
        try:
            self._assert_external_monitoring_allowed(cfg, health_snapshot=health_snapshot)
        except PermissionError as exc:
            status = "blocked_offline" if "Offline Mode" in str(exc) else (
                "blocked_lockdown" if "Lockdown" in str(exc) or "state" in str(exc) else
                "blocked_pc_health" if "PC Health" in str(exc) else "disabled"
            )
            self._record_run(schedule_name, ts, status, str(exc), 0, is_missed=True, is_outage=False)
            return {
                "ok": False,
                "schedule": schedule_name,
                "status": status,
                "detail": str(exc),
                "continuous_protection_claim": False,
            }

        if external_runner is None:
            # Nothing was looked up, so this must never count as a clean result.
            detail = "No breach data source is connected, so nothing was checked."
            self._record_run(schedule_name, ts, "not_connected", detail, 0, is_missed=True, is_outage=False)
            return {
                "ok": False,
                "schedule": schedule_name,
                "status": "not_connected",
                "detail": detail,
                "continuous_protection_claim": False,
            }

        findings_added = 0
        try:
            items = external_runner()
            for item in items:
                res = self.record_breach_finding(
                    source=item.get("source", "provider"),
                    breach_date=item.get("breach_date", "unknown"),
                    affected_categories=item.get("affected_categories") or [],
                    confidence=item.get("confidence", "unverified"),
                    supporting_evidence=item.get("supporting_evidence", ""),
                    recommended_measures=item.get("recommended_measures") or [],
                    source_verified=bool(item.get("source_verified", False)),
                    affects_owner_requested=bool(item.get("affects_owner", False)),
                )
                if not res.get("duplicate"):
                    findings_added += 1
        except Exception as exc:
            detail = f"Monitoring outage: {type(exc).__name__}: {redact_notification_text(str(exc))[:160]}"
            self._record_run(schedule_name, ts, "outage", detail, 0, is_missed=True, is_outage=True)
            self._emit_alert(
                severity="warn",
                category="monitoring_outage",
                title=f"Sentinel monitoring outage ({schedule_name})",
                summary=detail,
                dedup_key=f"outage:{schedule_name}:{int(ts // 3600)}",
            )
            return {
                "ok": False,
                "schedule": schedule_name,
                "status": "outage",
                "detail": detail,
                "outage_reported": True,
                "continuous_protection_claim": False,
            }

        detail = f"Check completed cleanly; {findings_added} new finding(s) recorded."
        self._record_run(schedule_name, ts, "ok", detail, findings_added, is_missed=False, is_outage=False)
        return {
            "ok": True,
            "schedule": schedule_name,
            "status": "ok",
            "findings_added": findings_added,
            "detail": detail,
            "continuous_protection_claim": False,
            "coverage_notice": "Local scheduled check only; protection is NOT continuous when this PC is powered off or disconnected.",
        }

    def _record_run(
        self,
        schedule_name: str,
        ts: float,
        status: str,
        detail: str,
        findings_added: int,
        *,
        is_missed: bool,
        is_outage: bool,
    ) -> None:
        run_id = f"run-{secrets.token_hex(5)}"
        with self._lock:
            self._db.execute(
                "INSERT INTO monitoring_runs(id, schedule_name, ts, status, detail, findings_added) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, schedule_name, ts, status, redact_notification_text(detail)[:300], findings_added),
            )
            if status == "ok":
                self._db.execute(
                    """UPDATE monitoring_schedules
                       SET last_run_at=?, last_success_at=?, last_status=?, last_detail=?
                       WHERE schedule_name=?""",
                    (ts, ts, status, redact_notification_text(detail)[:300], schedule_name),
                )
            else:
                self._db.execute(
                    """UPDATE monitoring_schedules
                       SET last_run_at=?, last_status=?, last_detail=?,
                           missed_checks=missed_checks + ?, outage_count=outage_count + ?
                       WHERE schedule_name=?""",
                    (ts, status, redact_notification_text(detail)[:300], int(is_missed), int(is_outage), schedule_name),
                )
            self._db.commit()

    def monitoring_coverage_status(self, cfg: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
        """Report honest monitoring coverage, missed schedules, outages, and offline limitations."""
        ts = time.time() if now is None else float(now)
        monitoring_enabled = bool(cfg.get("sentinel_monitoring_enabled", False))
        offline = not bool(cfg.get("allow_internet_tools", False))
        lockdown = bool(cfg.get("lockdown", False))
        with self._lock:
            rows = self._db.execute(
                """SELECT schedule_name, enabled, interval_seconds, last_run_at, last_success_at,
                          last_status, last_detail, missed_checks, outage_count
                   FROM monitoring_schedules ORDER BY interval_seconds ASC"""
            ).fetchall()
        schedules = []
        last_success_ts: float | None = None
        total_outages = 0
        total_missed = 0
        overdue_schedules: list[str] = []
        for r in rows:
            sname, enabled, interval, last_run, last_ok, lstatus, ldetail, missed, outages = r
            if last_ok and (last_success_ts is None or last_ok > last_success_ts):
                last_success_ts = last_ok
            total_outages += int(outages or 0)
            total_missed += int(missed or 0)
            overdue = bool(enabled and interval > 0 and (last_ok is None or (ts - last_ok) > interval))
            if overdue:
                overdue_schedules.append(sname)
            schedules.append({
                "schedule": sname,
                "enabled": bool(enabled),
                "interval_seconds": interval,
                "last_run_at": last_run,
                "last_success_at": last_ok,
                "last_status": lstatus,
                "last_detail": ldetail,
                "missed_checks": int(missed or 0),
                "outage_count": int(outages or 0),
                "overdue": overdue,
            })

        if not monitoring_enabled:
            coverage = "disabled"
        elif lockdown:
            coverage = "paused_lockdown"
        elif offline:
            coverage = "offline_paused"
        elif total_outages > 0 or overdue_schedules:
            coverage = "degraded"
        elif last_success_ts is None:
            coverage = "nothing_checked_yet"
        else:
            coverage = "active_when_online"

        return {
            "monitoring_enabled": monitoring_enabled,
            "coverage": coverage,
            "offline_mode": offline,
            "lockdown": lockdown,
            "continuous_protection": False,
            "honesty_notice": (
                "Sentinel runs locally on this computer. It does NOT provide continuous protection "
                "when the computer is powered off, asleep, or disconnected from the network."
            ),
            "last_successful_check": (
                datetime.fromtimestamp(last_success_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if last_success_ts else None
            ),
            "overdue_schedules": overdue_schedules,
            "total_missed_checks": total_missed,
            "total_outages": total_outages,
            "schedules": schedules,
        }

    # -----------------------------------------------------------------------
    # Section 5: Digital Footprint Reduction & Removal Request Tracking
    # -----------------------------------------------------------------------

    def create_removal_request(
        self,
        *,
        workflow_type: str,
        target_site: str,
        subject_label: str,
        procedure_summary: str,
        target_url: str = "",
        requires_id_doc: bool = False,
        follow_up_date: str = "",
    ) -> dict[str, Any]:
        """Prepare a legitimate removal/opt-out request draft requiring explicit owner approval."""
        wf = str(workflow_type or "").strip().lower()
        if wf not in FOOTPRINT_WORKFLOW_TYPES:
            raise ValueError(f"Unsupported digital footprint workflow: {wf}")
        site = str(target_site or "").strip()[:120]
        summary = str(procedure_summary or "").strip()[:600]
        if not site or not summary:
            raise ValueError("Target site and official procedure summary are required.")
        if _UNLAWFUL_REMOVAL_RE.search(f"{site} {summary} {subject_label}"):
            secure.audit("sentinel_unlawful_removal_blocked", {"workflow": wf})
            raise UnlawfulRequestError(
                "Blocked request: Sentinel will not fabricate identities, impersonate authorities, "
                "threaten website operators, or suppress legitimate public records unlawfully."
            )

        rid = f"rem-{secrets.token_hex(5)}"
        now = _now_iso()
        masked_subject = identity_vault.mask_identifier(subject_label)
        with self._lock:
            self._db.execute(
                """INSERT INTO footprint_requests
                   (id, workflow_type, target_site, target_url, masked_subject, procedure_summary,
                    status, owner_approved, requires_id_doc, id_doc_approved, follow_up_date, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending_owner_approval', 0, ?, 0, ?, ?, ?)""",
                (
                    rid, wf, site, str(target_url or "")[:300], masked_subject, summary,
                    int(bool(requires_id_doc)), str(follow_up_date or "")[:32], now, now,
                ),
            )
            self._db.commit()
        secure.audit("sentinel_removal_draft_created", {"id": rid, "workflow": wf})
        return self.get_removal_request(rid)

    def approve_removal_request(
        self,
        cfg: dict[str, Any],
        request_id: str,
        *,
        owner_approved: bool,
        approve_id_doc: bool = False,
    ) -> dict[str, Any]:
        """Require explicit owner approval before sending requests or submitting ID documents."""
        if cfg.get("lockdown"):
            raise PermissionError("Removal approvals are blocked during Lockdown.")
        if not owner_approved:
            raise PermissionError("Explicit owner approval is required.")
        rec = self.get_removal_request(request_id)
        if rec["requires_id_doc"] and not approve_id_doc:
            raise PermissionError(
                "This removal request requires an identification document; explicit separate owner ID-doc approval is required."
            )
        now = _now_iso()
        with self._lock:
            self._db.execute(
                """UPDATE footprint_requests
                   SET owner_approved=1, id_doc_approved=?, status='approved_for_submission', updated_at=?
                   WHERE id=?""",
                (int(bool(approve_id_doc)), now, request_id),
            )
            self._db.commit()
        secure.audit("sentinel_removal_approved", {"id": request_id, "id_doc": bool(approve_id_doc)})
        return self.get_removal_request(request_id)

    def update_removal_status(
        self,
        request_id: str,
        *,
        status: str,
        follow_up_date: str | None = None,
        rejection_reason: str = "",
        verification_evidence: str = "",
    ) -> dict[str, Any]:
        """Track submission, follow-ups, rejections, verified removals, and reappearances.

        Never allows marking `verified_removed` without verification evidence.
        """
        st = str(status or "").strip().lower()
        if st not in REMOVAL_STATUSES:
            raise ValueError(f"Invalid removal status: {st}")
        if st == "approved_for_submission":
            raise PermissionError("Approval needs the owner. Use the approval step instead.")
        rec = self.get_removal_request(request_id)
        if st == "submitted" and not rec["owner_approved"]:
            raise PermissionError("Cannot mark removal request submitted without prior owner approval.")
        if st == "verified_removed" and len(str(verification_evidence or "").strip()) < 8:
            raise ValueError(
                "Cannot claim permanent removal without explicit verification evidence."
            )
        now = _now_iso()
        with self._lock:
            submitted_at = now if st == "submitted" else rec["submitted_at"]
            verified_at = now if st == "verified_removed" else rec["removal_verified_at"]
            reappeared_inc = 1 if st == "reappeared" else 0
            self._db.execute(
                """UPDATE footprint_requests
                   SET status=?, submitted_at=?, follow_up_date=COALESCE(?, follow_up_date),
                       rejection_reason=?, reappeared_count=reappeared_count + ?,
                       removal_verified_at=?, updated_at=?
                   WHERE id=?""",
                (
                    st, submitted_at, follow_up_date,
                    str(rejection_reason or rec["rejection_reason"])[:300],
                    reappeared_inc, verified_at, now, request_id,
                ),
            )
            self._db.commit()
        secure.audit("sentinel_removal_status_updated", {"id": request_id, "status": st})
        return self.get_removal_request(request_id)

    def get_removal_request(self, request_id: str) -> dict[str, Any]:
        with self._lock:
            r = self._db.execute(
                """SELECT id, workflow_type, target_site, target_url, masked_subject, procedure_summary,
                          status, owner_approved, requires_id_doc, id_doc_approved, submitted_at,
                          follow_up_date, rejection_reason, reappeared_count, removal_verified_at,
                          created_at, updated_at
                   FROM footprint_requests WHERE id=?""",
                (request_id,),
            ).fetchone()
        if not r:
            raise ValueError(f"Removal request '{request_id}' not found.")
        return {
            "id": r[0], "workflow_type": r[1], "target_site": r[2], "target_url": r[3],
            "masked_subject": r[4], "procedure_summary": r[5], "status": r[6],
            "owner_approved": bool(r[7]), "requires_id_doc": bool(r[8]), "id_doc_approved": bool(r[9]),
            "submitted_at": r[10], "follow_up_date": r[11], "rejection_reason": r[12],
            "reappeared_count": int(r[13]), "removal_verified_at": r[14],
            "created_at": r[15], "updated_at": r[16],
        }

    def list_removal_requests(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            ids = [
                r[0] for r in self._db.execute(
                    "SELECT id FROM footprint_requests ORDER BY updated_at DESC LIMIT ?",
                    (max(1, min(int(limit), 100)),),
                ).fetchall()
            ]
        return [self.get_removal_request(rid) for rid in ids]

    # -----------------------------------------------------------------------
    # Section 6: Identity Theft Recovery Playbooks & Checklists
    # -----------------------------------------------------------------------

    def get_recovery_playbook(self, scenario: str) -> dict[str, Any]:
        key = str(scenario or "").strip().lower()
        if key not in RECOVERY_PLAYBOOKS:
            raise ValueError(f"Unknown recovery scenario '{scenario}'. Available: {', '.join(sorted(RECOVERY_PLAYBOOKS))}")
        pb = dict(RECOVERY_PLAYBOOKS[key])
        pb["scenario"] = key
        pb["credit_bureaus"] = CREDIT_BUREAU_CONTACTS
        pb["automation_boundary"] = (
            "Sentinel prepares checklists and redacted draft reports only. "
            "It NEVER automatically files government reports, accesses financial accounts, "
            "freezes credit, or submits sensitive identity records."
        )
        return pb

    def prepare_recovery_checklist(self, scenario: str, incident_summary: str) -> dict[str, Any]:
        pb = self.get_recovery_playbook(scenario)
        cid = f"rec-{secrets.token_hex(5)}"
        now = _now_iso()
        clean_summary = redact_notification_text(str(incident_summary or "").strip())[:500]
        steps = [{"index": i + 1, "text": step, "completed": False} for i, step in enumerate(pb["steps"])]
        with self._lock:
            self._db.execute(
                """INSERT INTO recovery_checklists(id, scenario, created_at, incident_summary, steps_json, automated_external_filing)
                   VALUES (?, ?, ?, ?, ?, 0)""",
                (cid, pb["scenario"], now, clean_summary, json.dumps(steps)),
            )
            self._db.commit()
        secure.audit("sentinel_recovery_checklist_created", {"id": cid, "scenario": pb["scenario"]})
        return {
            "id": cid,
            "scenario": pb["scenario"],
            "title": pb["title"],
            "severity": pb["severity"],
            "incident_summary": clean_summary,
            "authorities": pb["authorities"],
            "credit_bureaus": CREDIT_BUREAU_CONTACTS,
            "steps": steps,
            "automated_external_filing": False,
            "created_at": now,
        }

    # -----------------------------------------------------------------------
    # Section 9: Optional Remote Security Operations (Disabled by Default)
    # -----------------------------------------------------------------------

    def remote_is_enabled(self, cfg: dict[str, Any]) -> bool:
        return bool(cfg.get("sentinel_remote_enabled", False)) and bool(cfg.get("sentinel_remote_reviewed", False))

    def cancel_pairing(self) -> None:
        """Forget every pairing code that is still waiting, for phones and for remote devices."""
        companion.cancel_pairing()
        with self._lock:
            self._pending_remote_pair = None

    def start_remote_device_pairing(self, cfg: dict[str, Any], *, owner_passphrase: str) -> dict[str, Any]:
        """Generate a short-lived single-use pairing code. Needs the owner. Remote ops stay disabled until reviewed and enabled."""
        if not self.remote_is_enabled(cfg):
            raise PermissionError(
                "Remote security operations are disabled by default until independently reviewed and explicitly enabled."
            )
        if cfg.get("lockdown"):
            raise PermissionError("Cannot pair new remote devices while Lockdown is active.")
        owner_auth.require_owner(owner_passphrase, "remote_pairing")
        code = f"{secrets.randbelow(900000) + 100000}"
        expires = time.time() + 120
        with self._lock:
            if cfg.get("lockdown"):  # Lockdown can start while the passphrase is being checked.
                raise PermissionError("Cannot pair new remote devices while Lockdown is active.")
            self._pending_remote_pair = {"code": code, "expires": expires}
        secure.audit("sentinel_remote_pair_started", {"ttl_s": 120})
        return {"pairing_code": code, "expires_in_s": 120}

    def complete_remote_device_pairing(
        self,
        cfg: dict[str, Any],
        *,
        code: str,
        device_name: str,
        allowed_actions: list[str] | None = None,
        ttl_seconds: int = 14 * 86400,
        client_id: str = "default",
    ) -> dict[str, Any]:
        if not self.remote_is_enabled(cfg):
            raise PermissionError("Remote security operations are disabled.")
        if cfg.get("lockdown"):
            raise PermissionError("Cannot pair new remote devices while Lockdown is active.")
        clean_name = str(device_name or "").strip()[:60]
        if not clean_name:
            raise ValueError("Device name is required.")
        requested = set(allowed_actions or sorted(PERMITTED_REMOTE_DEFENSIVE_ACTIONS))
        invalid = requested - PERMITTED_REMOTE_DEFENSIVE_ACTIONS
        if invalid:
            raise PermissionError(
                f"Disallowed remote actions requested: {', '.join(sorted(invalid))}. "
                "Remote devices may only execute narrowly scoped defensive containment actions."
            )

        with self._lock:
            if cfg.get("lockdown"):
                raise PermissionError("Cannot pair new remote devices while Lockdown is active.")
            pending = self._pending_remote_pair
            valid = bool(
                pending
                and time.time() <= pending["expires"]
                and secrets.compare_digest(str(code or ""), pending["code"])
            )
            if not valid:
                if not self._remote_limiter.allow(f"remote_pair:{client_id}", 5, 300.0):
                    self._pending_remote_pair = None
                    secure.audit("sentinel_remote_pair_rate_limited", {"client": client_id})
                    raise PermissionError("Too many failed remote pairing attempts.")
                raise PermissionError("Invalid or expired remote pairing code.")
            self._pending_remote_pair = None

            dev_id = f"sdev-{secrets.token_hex(5)}"
            raw_token = secrets.token_urlsafe(32)
            enc_key = secrets.token_bytes(32)
            enc_key_b64 = base64.b64encode(enc_key).decode("ascii")
            stored_key = secure.protect(enc_key_b64)
            now = time.time()
            ttl = max(300, min(int(ttl_seconds), 30 * 86400))
            expires_at = now + ttl
            self._db.execute(
                """INSERT INTO remote_devices
                   (id, name, token_hash, enc_key_b64, allowed_actions, paired_at, expires_at, last_seen, revoked)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                (
                    dev_id, clean_name, hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
                    stored_key, json.dumps(sorted(requested)), now, expires_at, now,
                ),
            )
            self._db.commit()

        secure.audit("sentinel_remote_device_paired", {"id": dev_id, "ttl_s": ttl})
        return {
            "device_id": dev_id,
            "name": clean_name,
            "token": raw_token,
            "channel_key_b64": enc_key_b64,
            "allowed_actions": sorted(requested),
            "expires_at": round(expires_at, 2),
        }

    def revoke_remote_device(self, device_id: str) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE remote_devices SET revoked=1, enc_key_b64='' WHERE id=?", (device_id,))
            self._db.commit()
        if cur.rowcount:
            secure.audit("sentinel_remote_device_revoked", {"id": device_id})
        return cur.rowcount > 0

    def list_remote_devices(self, cfg: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            rows = self._db.execute(
                """SELECT id, name, allowed_actions, paired_at, expires_at, last_seen, revoked
                   FROM remote_devices ORDER BY paired_at DESC"""
            ).fetchall()
        now = time.time()
        return {
            "enabled": self.remote_is_enabled(cfg),
            "reviewed": bool(cfg.get("sentinel_remote_reviewed", False)),
            "permitted_actions": sorted(PERMITTED_REMOTE_DEFENSIVE_ACTIONS),
            "devices": [
                {
                    "id": r[0],
                    "name": r[1],
                    "allowed_actions": json.loads(r[2]),
                    "paired_at": r[3],
                    "expires_at": r[4],
                    "expired": bool(r[4] and now > r[4]),
                    "last_seen": r[5],
                    "revoked": bool(r[6]),
                }
                for r in rows
            ],
        }

    def encrypt_remote_report(self, device_id: str, report: dict[str, Any]) -> dict[str, Any]:
        """Encrypt a redacted security report using the paired device's AES-256-GCM channel key."""
        with self._lock:
            row = self._db.execute(
                "SELECT enc_key_b64, revoked, expires_at FROM remote_devices WHERE id=?",
                (device_id,),
            ).fetchone()
        if not row or row[1] or time.time() > float(row[2]):
            raise PermissionError("Paired device is unknown, revoked, or expired.")
        key = base64.b64decode(secure.unprotect(row[0]))
        # Redact every string value before encryption so lock-screen previews stay safe
        redacted = json.loads(redact_notification_text(json.dumps(report, sort_keys=True)))
        nonce = secrets.token_bytes(12)
        aad = f"jarvis-sentinel-remote:{device_id}".encode("utf-8")
        ct = AESGCM(key).encrypt(nonce, json.dumps(redacted, sort_keys=True).encode("utf-8"), aad)
        return {
            "device_id": device_id,
            "cipher": "AES-256-GCM",
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ct).decode("ascii"),
        }

    def execute_remote_defensive_action(
        self,
        cfg: dict[str, Any],
        *,
        device_id: str,
        token: str,
        action: str,
        nonce: str,
        timestamp: float,
        signature_hex: str,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Verify authenticated, non-replayed remote defensive command and execute it."""
        if not self.remote_is_enabled(cfg):
            raise PermissionError("Remote security operations are disabled.")
        if action not in PERMITTED_REMOTE_DEFENSIVE_ACTIONS:
            secure.audit("sentinel_remote_action_blocked", {"device": device_id, "action": str(action)[:40]})
            raise PermissionError(
                f"Remote action '{action}' is prohibited. Only preauthorized defensive actions are allowed."
            )
        check_now = time.time() if now is None else float(now)
        if abs(check_now - float(timestamp)) > 120:
            raise PermissionError("Remote command timestamp expired or skewed beyond 120 seconds.")
        clean_nonce = str(nonce or "").strip()
        if len(clean_nonce) < 12 or len(clean_nonce) > 128:
            raise ValueError("Remote command requires a high-entropy single-use nonce.")

        with self._lock:
            row = self._db.execute(
                "SELECT token_hash, enc_key_b64, allowed_actions, expires_at, revoked FROM remote_devices WHERE id=?",
                (device_id,),
            ).fetchone()
            if not row:
                raise PermissionError("Unauthorized remote device.")
            token_hash, enc_key_b64, allowed_json, expires_at, revoked = row
            if revoked:
                raise PermissionError("Remote device has been revoked.")
            if check_now > float(expires_at):
                raise PermissionError("Remote device authorization has expired.")
            provided_hash = hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()
            if not hmac.compare_digest(provided_hash, token_hash):
                raise PermissionError("Invalid remote device token.")
            allowed = set(json.loads(allowed_json))
            if action not in allowed:
                raise PermissionError(f"Device is not authorized for action '{action}'.")

            # Verify HMAC-SHA256 over canonical command payload using device channel key
            key = base64.b64decode(secure.unprotect(enc_key_b64))
            canonical = f"{device_id}|{action}|{clean_nonce}|{int(timestamp)}".encode("utf-8")
            expected_sig = hmac.new(key, canonical, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected_sig, str(signature_hex or "").lower()):
                secure.audit("sentinel_remote_bad_signature", {"device": device_id})
                raise PermissionError("Invalid remote command signature.")

            # Replay protection: reject any previously seen nonce
            if self._db.execute("SELECT 1 FROM remote_nonces WHERE nonce=?", (clean_nonce,)).fetchone():
                secure.audit("sentinel_remote_replay_blocked", {"device": device_id, "action": action})
                raise PermissionError("Replayed remote command rejected.")
            self._db.execute(
                "INSERT INTO remote_nonces(nonce, device_id, used_at) VALUES (?, ?, ?)",
                (clean_nonce, device_id, check_now),
            )
            self._db.execute("UPDATE remote_devices SET last_seen=? WHERE id=?", (check_now, device_id))
            self._db.commit()

        # Execute permitted defensive action
        effect: dict[str, Any] = {"action": action, "device_id": device_id, "executed": True}
        if action == "lock_vault":
            effect["vault"] = self.vault.lock() if self.vault else {"locked": True, "vault_attached": False}
        elif action == "invalidate_sessions":
            count = self._session_invalidator() if self._session_invalidator else 0
            effect["sessions_invalidated"] = count
        elif action == "pause_external_ops":
            cfg["allow_internet_tools"] = False
            cfg["sentinel_monitoring_enabled"] = False
            config.save(cfg)
            effect["external_ops_paused"] = True
        elif action == "activate_lockdown":
            self.transition_incident_state(
                cfg,
                "LOCKDOWN",
                reason=f"Activated remotely by approved device {device_id}",
                actor=f"remote:{device_id}",
            )
            effect["lockdown"] = True
        elif action == "revoke_pending_approvals":
            revoked_local = self.revoke_all_pending_actions(actor=f"remote:{device_id}")
            revoked_ext = self._approval_revoker() if self._approval_revoker else 0
            effect["revoked_approvals"] = revoked_local + revoked_ext

        secure.audit("sentinel_remote_defensive_action", {"device": device_id, "action": action})
        return effect

    # -----------------------------------------------------------------------
    # Pending Approvals with Single-Use Nonce Replay Protection (Sections 8 & 15)
    # -----------------------------------------------------------------------

    def queue_pending_action(self, action_type: str, summary: str) -> dict[str, Any]:
        pid = f"act-{secrets.token_hex(5)}"
        nonce = secrets.token_urlsafe(18)
        now = _now_iso()
        clean_summary = redact_notification_text(str(summary or "").strip())[:300]
        with self._lock:  # Containment holds this lock too, so it comes either before this check or after the insert.
            if self.containment_active():
                raise PermissionError("No approval can be requested while an incident is contained.")
            self._db.execute(
                "INSERT INTO pending_actions(id, ts, action_type, summary, nonce, status) VALUES (?, ?, ?, ?, ?, 'pending')",
                (pid, now, str(action_type or "")[:60], clean_summary, nonce),
            )
            self._db.commit()
        return {"id": pid, "ts": now, "action_type": action_type, "summary": clean_summary, "nonce": nonce, "status": "pending"}

    def decide_pending_action(
        self,
        cfg: dict[str, Any],
        action_id: str,
        *,
        approve: bool,
        nonce: str,
        actor: str = "owner",
    ) -> dict[str, Any]:
        if actor.startswith("ai") or actor == "sentinel":
            raise PermissionError("AI components and Sentinel cannot approve consequential actions.")
        if approve and cfg.get("lockdown"):
            raise PermissionError("Consequential actions cannot be approved while Lockdown is active.")
        if approve and self.containment_active():
            raise PermissionError("Consequential actions are blocked during incident containment/lockdown.")
        with self._lock:
            row = self._db.execute(
                "SELECT nonce, status, action_type, summary FROM pending_actions WHERE id=?",
                (action_id,),
            ).fetchone()
            if not row:
                raise ValueError("Pending action not found.")
            expected_nonce, cur_status, atype, summary = row
            if cur_status != "pending":
                secure.audit("sentinel_approval_replay_blocked", {"id": action_id, "status": cur_status})
                raise PermissionError(f"Approval already consumed ({cur_status}); replayed approvals are rejected.")
            if not hmac.compare_digest(expected_nonce, str(nonce or "")):
                secure.audit("sentinel_approval_nonce_mismatch", {"id": action_id})
                raise PermissionError("Invalid approval nonce.")
            new_status = "approved" if approve else "denied"
            now = _now_iso()
            self._db.execute(
                "UPDATE pending_actions SET status=?, decided_at=?, decided_by=? WHERE id=?",
                (new_status, now, actor[:40], action_id),
            )
            self._db.commit()
        secure.audit("sentinel_pending_action_decided", {"id": action_id, "status": new_status, "actor": actor[:40]})
        return {"id": action_id, "action_type": atype, "summary": summary, "status": new_status, "decided_at": now}

    def revoke_all_pending_actions(self, *, actor: str = "containment") -> int:
        now = _now_iso()
        with self._lock:
            cur = self._db.execute(
                "UPDATE pending_actions SET status='revoked', decided_at=?, decided_by=? WHERE status='pending'",
                (now, actor[:40]),
            )
            self._db.commit()
        return cur.rowcount

    def list_pending_actions(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, ts, action_type, summary, status, decided_at, decided_by FROM pending_actions ORDER BY ts DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [
            {
                "id": r[0], "ts": r[1], "action_type": r[2], "summary": r[3],
                "status": r[4], "decided_at": r[5], "decided_by": r[6],
            }
            for r in rows
        ]

    # -----------------------------------------------------------------------
    # Section 14: Persistent Incident Containment State Machine
    # -----------------------------------------------------------------------

    def get_incident_state(self) -> dict[str, Any]:
        with self._lock:
            row = self._db.execute(
                "SELECT state, reason, updated_at, updated_by, containment_actions FROM incident_state WHERE id=1"
            ).fetchone()
            hist_rows = self._db.execute(
                "SELECT ts, from_state, to_state, actor, reason, evidence_hash FROM incident_history ORDER BY id DESC LIMIT 20"
            ).fetchall()
        state, reason, updated_at, updated_by, actions_json = row
        containment_active = state in _HIGH_SECURITY_STATES
        tamper_ok = True
        if self.state_path.is_file():
            try:
                disk = json.loads(self.state_path.read_text(encoding="utf-8"))
                saved_digest = disk.pop("integrity_sha256", "")
                calc = hashlib.sha256(json.dumps(disk, sort_keys=True).encode("utf-8")).hexdigest()
                tamper_ok = hmac.compare_digest(saved_digest, calc) and disk.get("state") == state
            except (OSError, ValueError):
                tamper_ok = False
        # A damaged or contradictory record counts as an incident until the owner has looked at it.
        containment_active = containment_active or not tamper_ok
        return {
            "state": state,
            "reason": reason,
            "updated_at": updated_at,
            "updated_by": updated_by,
            "containment_actions": json.loads(actions_json or "[]"),
            "state_file_integrity_ok": tamper_ok,
            "containment_active": containment_active,
            "retaliation_prohibited": True,
            "auto_reset_prohibited": True,
            "history": [
                {"ts": r[0], "from": r[1], "to": r[2], "actor": r[3], "reason": r[4], "evidence_hash": r[5]}
                for r in hist_rows
            ],
        }

    def containment_active(self) -> bool:
        """True while an incident must keep JARVIS locked down. A record that cannot be read counts as an incident."""
        try:
            return bool(self.get_incident_state()["containment_active"])
        except (sqlite3.Error, TypeError, ValueError):
            return True

    def transition_incident_state(
        self,
        cfg: dict[str, Any],
        target_state: str,
        *,
        reason: str,
        actor: str = "sentinel",
        recovery_token: str = "",
    ) -> dict[str, Any]:
        """Change the incident state.

        Raising protection is always allowed. Leaving `INCIDENT_CONFIRMED`, `CONTAINMENT`, `RECOVERY_REVIEW`
        or `LOCKDOWN` needs a recovery token. Only `issue_recovery_challenge` creates one, after checking the
        owner's passphrase, and it is good for one use and one exact change. The state must pass through
        `RECOVERY_REVIEW` before `MONITORING` or `NORMAL`.
        """
        to_state = str(target_state or "").strip().upper()
        if to_state not in INCIDENT_STATES:
            raise ValueError(f"Invalid incident state '{target_state}'.")
        clean_reason = redact_notification_text(str(reason or "").strip())[:240]
        if not clean_reason:
            raise ValueError("Incident state transition requires a reason.")

        with self._lock:
            cur = self._held_state()
            if (cur, to_state) in (("LOCKDOWN", "CONTAINMENT"), ("LOCKDOWN", "INCIDENT_CONFIRMED"), ("CONTAINMENT", "INCIDENT_CONFIRMED")):
                to_state = cur  # A new report during a stronger state keeps the stronger state.
            if self._needs_owner(cur, to_state):
                self._check_recovery_path(cur, to_state)
                if not self._consume_recovery_challenge(recovery_token, cur, to_state):
                    secure.audit("sentinel_self_unlock_blocked", {"from": cur, "to": to_state, "actor": actor[:40]})
                    raise PermissionError(
                        "This incident can only be reduced by the owner. Enter the owner passphrase in the recovery screen."
                    )
                actor = "owner"
            elif cur == "SUSPICIOUS" and INCIDENT_STATES.index(to_state) < INCIDENT_STATES.index(cur) and actor.startswith("ai"):
                raise PermissionError("AI components cannot clear SUSPICIOUS security alerts.")

            contain = to_state in ("INCIDENT_CONFIRMED", "CONTAINMENT", "LOCKDOWN")
            if contain:
                self._recovery_challenges = {}  # The owner approved a step for the earlier report, not this one.
            now = _now_iso()
            # Recorded before containment runs, so a failure part way through still leaves JARVIS locked down.
            self._db.execute(
                "UPDATE incident_state SET state=?, reason=?, updated_at=?, updated_by=?, containment_actions='[]' WHERE id=1",
                (to_state, clean_reason, now, actor[:40]),
            )
            history = self._db.execute(
                "INSERT INTO incident_history(ts, from_state, to_state, actor, reason, evidence_hash) VALUES (?, ?, ?, ?, ?, '')",
                (now, cur, to_state, actor[:40], clean_reason),
            ).lastrowid
            self._db.commit()
            self._persist_state_file(to_state, clean_reason, now, actor[:40], [])
            if contain:
                actions, evidence_hash = self._execute_containment(cfg, to_state, clean_reason)
                self._db.execute("UPDATE incident_state SET containment_actions=? WHERE id=1", (json.dumps(actions),))
                self._db.execute("UPDATE incident_history SET evidence_hash=? WHERE id=?", (evidence_hash, history))
                self._db.commit()
                self._persist_state_file(to_state, clean_reason, now, actor[:40], actions)

        secure.audit("sentinel_incident_state_changed", {"from": cur, "to": to_state, "actor": actor[:40]})
        return self.get_incident_state()

    def _held_state(self) -> str:
        """The state that recovery starts from. If the two records disagree, treat it as a Lockdown."""
        info = self.get_incident_state()
        if info["containment_active"] and info["state"] not in _HIGH_SECURITY_STATES:
            return "LOCKDOWN"
        return info["state"]

    @staticmethod
    def _needs_owner(cur: str, to_state: str) -> bool:
        return cur in _HIGH_SECURITY_STATES and to_state in ("NORMAL", "MONITORING", "SUSPICIOUS", "RECOVERY_REVIEW")

    @staticmethod
    def _check_recovery_path(cur: str, to_state: str) -> None:
        if to_state == "RECOVERY_REVIEW" or (cur == "RECOVERY_REVIEW" and to_state in ("NORMAL", "MONITORING")):
            return
        raise PermissionError("Recovery must pass through RECOVERY_REVIEW before returning to NORMAL or MONITORING.")

    def issue_recovery_challenge(self, *, owner_passphrase: str, target_state: str) -> dict[str, Any]:
        """Check the owner's passphrase, then return a token for one change that the owner can confirm."""
        to_state = str(target_state or "").strip().upper()
        cur = self._held_state()
        if to_state not in INCIDENT_STATES or not self._needs_owner(cur, to_state):
            raise ValueError("There is no incident recovery step to approve.")
        self._check_recovery_path(cur, to_state)
        owner_auth.require_owner(owner_passphrase, f"incident_recovery:{cur}:{to_state}")
        token = secrets.token_urlsafe(24)
        with self._lock:
            # Only one approval waits at a time.
            self._recovery_challenges = {token: {"expires": time.monotonic() + 300, "from": cur, "to": to_state}}
        secure.audit("sentinel_recovery_challenge_issued", {"from": cur, "to": to_state, "ttl_s": 300})
        return {"recovery_token": token, "expires_in_s": 300, "from_state": cur, "to_state": to_state}

    def _consume_recovery_challenge(self, token: str, cur: str, to_state: str) -> bool:
        rec = self._recovery_challenges.pop(str(token or "").strip(), None)
        return bool(rec and time.monotonic() <= rec["expires"] and (rec["from"], rec["to"]) == (cur, to_state))

    def _execute_containment(self, cfg: dict[str, Any], state: str, reason: str) -> tuple[list[str], str]:
        """Run strictly defensive containment actions on confirmed compromise or Lockdown."""
        actions: list[str] = []
        # 1. Block external actions & activate Lockdown
        cfg["lockdown"] = True
        cfg["allow_internet_tools"] = False
        try:
            config.save(cfg)
        except OSError:
            pass
        actions.append("lockdown_enabled_and_external_ops_stopped")

        # 2. Invalidate active JARVIS HUD sessions
        if self._session_invalidator:
            inv = self._session_invalidator()
            actions.append(f"jarvis_sessions_invalidated:{inv}")
        else:
            actions.append("jarvis_sessions_invalidation_requested")

        # Pairing codes that are still waiting end too
        self.cancel_pairing()
        actions.append("pairing_codes_cancelled")

        # 3. Lock Identity Vault
        if self.vault:
            self.vault.lock()
            actions.append("identity_vault_locked")

        # 4. Revoke pending approvals
        rev = self.revoke_all_pending_actions(actor="containment")
        if self._approval_revoker:
            rev += self._approval_revoker()
        actions.append(f"pending_approvals_revoked:{rev}")

        # 5. Preserve minimal encrypted evidence snapshot (never plaintext sensitive data)
        ev_hash = self._write_encrypted_evidence_snapshot(state, reason, actions)
        actions.append(f"encrypted_evidence_preserved:{ev_hash[:16]}" if ev_hash else "evidence_not_preserved:owner_not_set_up")

        # 6. Notify owner with lock-screen-safe redacted alert
        self._emit_alert(
            severity="critical",
            category="containment",
            title=f"Sentinel entered {state}",
            summary=f"Defensive containment activated ({reason}). Read-only diagnostics remain available. Owner recovery required."
                    + ("" if ev_hash else " No evidence was saved, because no owner passphrase is set up."),
            dedup_key=f"contain:{state}:{int(time.time() // 60)}",
        )
        actions.append("owner_notified_redacted")
        return actions, ev_hash

    def _write_encrypted_evidence_snapshot(self, state: str, reason: str, actions: list[str]) -> str:
        """Save what happened so that the owner can read it later. Returns "" when no key can protect it.

        With an owner set up, it is sealed to the owner's key: JARVIS can write it but cannot read it back.
        Otherwise the operating system account protects it, where that is available.
        """
        payload = {
            "ts": _now_iso(),
            "state": state,
            "reason": redact_notification_text(reason),
            "containment_actions": actions,
            "recent_activity": secure.recent_activity(limit=50),
        }
        raw = json.dumps(payload, sort_keys=True)
        try:
            envelope: dict[str, Any] = {"protection": "owner", "box": owner_auth.seal(_EVIDENCE_PURPOSE, raw.encode("utf-8"))}
        except PermissionError:
            try:
                envelope = {"protection": "os_account", "box": secure.protect(raw)}
            except PermissionError:
                return ""
        out_bytes = json.dumps({**envelope, "ts": payload["ts"], "state": state}, indent=2, sort_keys=True).encode("utf-8")
        ev_dir = self.sentinel_dir / "encrypted_evidence"
        try:
            ev_dir.mkdir(parents=True, exist_ok=True)
            secure.write_atomic(ev_dir / f"evidence_{int(time.time())}_{secrets.token_hex(4)}.enc.json", out_bytes)
        except OSError:
            return ""
        return hashlib.sha256(out_bytes).hexdigest()

    def list_evidence(self) -> list[dict[str, str]]:
        """Names and states only. The contents need the owner's passphrase."""
        out = []
        for path in sorted((self.sentinel_dir / "encrypted_evidence").glob("evidence_*.enc.json"), reverse=True)[:100]:
            try:
                info = json.loads(path.read_text(encoding="utf-8"))
                out.append({"name": path.name, "ts": str(info.get("ts", "")), "state": str(info.get("state", "")),
                            "protection": str(info.get("protection", "lost_key"))})
            except (OSError, ValueError, AttributeError):
                out.append({"name": path.name, "ts": "", "state": "", "protection": "unreadable"})
        return out

    def open_evidence(self, name: str, *, owner_passphrase: str) -> dict[str, Any]:
        """Read one evidence file as the owner."""
        if not re.fullmatch(r"evidence_\d+_[0-9a-f]{8}\.enc\.json", str(name or "")):
            raise ValueError("Choose an evidence file from the list.")
        path = self.sentinel_dir / "encrypted_evidence" / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Choose an evidence file from the list.")
        info = json.loads(path.read_text(encoding="utf-8"))
        if info.get("protection") == "owner":
            raw = owner_auth.open_sealed(owner_passphrase, _EVIDENCE_PURPOSE, info["box"])
        elif info.get("protection") == "os_account":
            owner_auth.require_owner(owner_passphrase, _EVIDENCE_PURPOSE)
            raw = secure.unprotect(info["box"]).encode("utf-8")
        else:
            raise ValueError("This older evidence file was saved without a recoverable key and cannot be opened.")
        secure.audit("sentinel_evidence_opened", {"name": name})
        return json.loads(raw)

    # -----------------------------------------------------------------------
    # Redacted Alerts & Dashboard Snapshot (Section 15)
    # -----------------------------------------------------------------------

    def _emit_alert(self, *, severity: str, category: str, title: str, summary: str, dedup_key: str) -> dict[str, Any]:
        aid = f"alrt-{secrets.token_hex(5)}"
        now = _now_iso()
        dedup_hash = hashlib.sha256(dedup_key.encode("utf-8")).hexdigest()
        clean_title = redact_notification_text(title)[:120]
        clean_summary = redact_notification_text(summary)[:320]
        with self._lock:
            existing = self._db.execute("SELECT id FROM sentinel_alerts WHERE dedup_hash=?", (dedup_hash,)).fetchone()
            if existing:
                return {"id": existing[0], "duplicate": True}
            self._db.execute(
                """INSERT INTO sentinel_alerts(id, ts, severity, category, title, summary, dedup_hash, acknowledged)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 0)""",
                (aid, now, severity, category, clean_title, clean_summary, dedup_hash),
            )
            self._db.commit()
        return {"id": aid, "duplicate": False, "title": clean_title, "summary": clean_summary}

    def list_alerts(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, ts, severity, category, title, summary, acknowledged FROM sentinel_alerts ORDER BY ts DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [
            {
                "id": r[0], "ts": r[1], "severity": r[2], "category": r[3],
                "title": r[4], "summary": r[5], "acknowledged": bool(r[6]),
            }
            for r in rows
        ]

    def dashboard_snapshot(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """Return a redacted, lock-screen-safe summary for the Sentinel Privacy Shield HUD."""
        vault_status = self.vault.status() if self.vault else identity_vault.IdentityVault().status()
        return {
            "identity_protection": {
                "monitoring_enabled": bool(cfg.get("sentinel_monitoring_enabled", False)),
                "monitored_count": len(self.list_monitored_identities()),
                "monitored_identities": self.list_monitored_identities(),
                "ssn_required": False,
                "owner_authorized_only": True,
            },
            "breach_providers": self.list_breach_providers(cfg),
            "recent_breach_findings": self.list_breach_findings(20),
            "removal_requests": self.list_removal_requests(20),
            "recovery_playbooks": sorted(RECOVERY_PLAYBOOKS.keys()),
            "vault_status": vault_status,
            "remote_devices": self.list_remote_devices(cfg),
            "incident_state": self.get_incident_state(),
            "owner_sign_in": owner_auth.status(),
            "evidence_files": len(self.list_evidence()),
            "monitoring_coverage": self.monitoring_coverage_status(cfg),
            "pending_approvals": self.list_pending_actions(20),
            "alerts": self.list_alerts(20),
            "kill_switch": {
                "lockdown_active": bool(cfg.get("lockdown", False)),
                "external_internet_allowed": bool(cfg.get("allow_internet_tools", False)),
                "defensive_only": True,
            },
        }
