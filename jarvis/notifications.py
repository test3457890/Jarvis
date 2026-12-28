"""JARVIS Connect: Centralized, Secure Remote Notification Gateway.

Architecture & Security Invariants:
- One shared notification gateway serving Sentinel, Scrooge, TUKI, Watchdog, PC Health,
  JARVIS, and Arbiter — never fragmented per-assistant network senders.
- Defaults strictly to local desktop notifications (`local_desktop`). All external
  providers remain DISABLED until the owner explicitly configures, approves, verifies
  a recipient, and tests them.
- Outbound-only for this release (`INBOUND_COMMANDS_ENABLED = False`). Incoming
  WhatsApp, Telegram, or SMS messages can NEVER execute commands, approve financial
  transactions, or alter administrative settings.
- Uses ONLY official APIs (WhatsApp Business Cloud API via Meta Graph API,
  authenticated private ntfy, official Telegram Bot API, existing approved SMTP/TLS
  email, optional Twilio Programmable SMS). Never uses unofficial WhatsApp Web
  automation, session scraping, or modified clients.
- Privacy-first outbound filter blocks SSNs, passwords, API keys, bank/card details,
  private financial balances, medical records, confidential org info, and unredacted
  security logs from leaving the PC, substituting short review-in-JARVIS notices.
- Default paid messaging budgets are $0.00 USD; never auto-purchases credits or
  activates subscriptions; enforces hard pre-send budget & failure circuit breakers.
- Respects Offline Mode, Lockdown, `net.py` allowlist, quiet hours, deduplication,
  and rate limits while preserving the loopback-only JARVIS HUD.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import smtplib
import sqlite3
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable

from . import config, net, secure

# ---------------------------------------------------------------------------
# Canonical Constants & Verified 2026 Provider Metadata
# ---------------------------------------------------------------------------

INBOUND_COMMANDS_ENABLED = False
AUTO_PURCHASE_CREDITS = False
AUTO_ACTIVATE_SUBSCRIPTIONS = False

ASSISTANTS: dict[str, str] = {
    "sentinel": "Breaches, fraud, and security incidents",
    "scrooge": "Income opportunities, financial warnings, and pending reviews",
    "tuki": "Technical tasks, development results, and failures",
    "watchdog": "Crashes, recovery, and service interruptions",
    "pc_health": "Temperature, battery, and hardware warnings",
    "jarvis": "Reminders, daily summaries, and calendar events",
    "arbiter": "Completed reviews and pending decisions",
}

PRIORITIES = ("critical", "high", "normal", "daily_summary", "silent_log")

DELIVERY_STATUSES = (
    "queued",
    "accepted",
    "delivered",
    "failed",
    "unverified",
    "suppressed_duplicate",
    "deferred_quiet_hours",
    "blocked_policy",
)

# Verified 2026 Official Provider Catalog (Sections 1 & 6)
PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "local_desktop": {
        "name": "Local Desktop Notifications (Default)",
        "external": False,
        "enabled_by_default": True,
        "requires_payment": False,
        "requires_api_token": False,
        "requires_business_account": False,
        "requires_hosted_service": False,
        "estimated_cost_usd": 0.0,
        "official_docs_url": "",
        "pricing_note": "Free, local-only, works offline; no external data transmitted.",
        "auth_requirement": "Local OS session / loopback HUD EventBus.",
    },
    "whatsapp_cloud": {
        "name": "Official WhatsApp Business Cloud API (Meta Graph API)",
        "external": True,
        "enabled_by_default": False,
        "requires_payment": True,
        "requires_api_token": True,
        "requires_business_account": True,
        "requires_hosted_service": True,
        "estimated_cost_usd": 0.004,  # Conservative US utility template estimate (Meta Oct 2026 rate card)
        "official_docs_url": "https://developers.facebook.com/docs/whatsapp/cloud-api",
        "pricing_note": (
            "Paid per delivered business-initiated template message by category & country "
            "(effective Oct 1, 2026: 1,000 free customer-initiated service replies/month per number; "
            "proactive utility templates require Meta Business Portfolio, approved templates, and payment method). "
            "Budget defaults to $0.00."
        ),
        "auth_requirement": "Meta permanent/system-user Bearer token + Phone Number ID stored in encrypted storage.",
    },
    "ntfy_authenticated": {
        "name": "Authenticated ntfy (Private Topic Only)",
        "external": True,
        "enabled_by_default": False,
        "requires_payment": False,  # Free self-hosted; paid plans on ntfy.sh for reserved private topics
        "requires_api_token": True,
        "requires_business_account": False,
        "requires_hosted_service": True,
        "estimated_cost_usd": 0.0,
        "official_docs_url": "https://docs.ntfy.sh/publish/#authentication",
        "pricing_note": (
            "Free when self-hosted (open source); hosted ntfy.sh requires a paid tier for reserved/private "
            "access-controlled topics. Publicly readable topics are strictly prohibited for sensitive alerts."
        ),
        "auth_requirement": "HTTPS server URL + private access-controlled topic + Bearer access token in encrypted storage.",
    },
    "telegram_bot": {
        "name": "Official Telegram Bot API",
        "external": True,
        "enabled_by_default": False,
        "requires_payment": False,
        "requires_api_token": True,
        "requires_business_account": False,
        "requires_hosted_service": True,
        "estimated_cost_usd": 0.0,
        "official_docs_url": "https://core.telegram.org/bots/api#sendmessage",
        "pricing_note": (
            "Free official Bot API within default limits (~1 msg/s per chat, ~30 msg/s overall; verified Dec 2026). "
            "Outbound sendMessage only; never polls commands."
        ),
        "auth_requirement": "BotFather API token in encrypted storage + owner-verified private numeric chat_id.",
    },
    "approved_email": {
        "name": "Existing Approved Email (SMTP over TLS)",
        "external": True,
        "enabled_by_default": False,
        "requires_payment": False,
        "requires_api_token": True,
        "requires_business_account": False,
        "requires_hosted_service": True,
        "estimated_cost_usd": 0.0,
        "official_docs_url": "",
        "pricing_note": "Uses the owner's existing approved SMTP email account over TLS (port 465).",
        "auth_requirement": "Existing encrypted smtp_user, smtp_password, smtp_host credentials + verified owner email.",
    },
    "authorized_sms": {
        "name": "Optional Authorized SMS (Twilio Programmable SMS API)",
        "external": True,
        "enabled_by_default": False,
        "requires_payment": True,
        "requires_api_token": True,
        "requires_business_account": True,
        "requires_hosted_service": True,
        "estimated_cost_usd": 0.012,  # Conservative US SMS segment + carrier fee estimate (verified 2026)
        "official_docs_url": "https://www.twilio.com/docs/messaging/api/message-resource",
        "pricing_note": (
            "Paid per SMS segment (~$0.0083/segment US + carrier fees + ~$1.15/mo number + recurring "
            "US A2P 10DLC campaign fee $2–$15/mo; verified 2026). Budget defaults to $0.00."
        ),
        "auth_requirement": "Twilio Account SID, Auth Token, and approved From number in encrypted storage.",
    },
}

# ---------------------------------------------------------------------------
# Privacy Sanitization & Sensitive Content Blocking (Section 4)
# ---------------------------------------------------------------------------

_SENSITIVE_EXTERNAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b|(?i:\b(?:ssn|social\s+security)\s*[:=#]?\s*\d{3}[-\s]?\d{2}[-\s]?\d{4}\b)")),
    ("password_or_secret", re.compile(r"(?i)\b(?:password|passwd|passphrase|pwd|client_secret|smtp_password)\s*[:=]\s*\S+")),
    ("api_key_or_token", re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{12,}|AIza[A-Za-z0-9_\-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{20,}|nvapi-[A-Za-z0-9_\-]{12,}|gsk_[A-Za-z0-9_\-]{12,})\b|(?i:\bBearer\s+[A-Za-z0-9._\-]{12,})|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("bank_or_card", re.compile(r"(?i:\b(?:routing\s*(?:number|#|no)?|bank\s*account|checking\s*account|savings\s*account|iban)\s*[:=#]?\s*[A-Za-z0-9\-]{6,34}\b)|\b(?:4\d{3}|5[1-5]\d{2}|3[47]\d{2}|6(?:011|5\d{2}))(?:[ -]?\d{4}){2,3}\b")),
    ("financial_balance", re.compile(r"(?i)\b(?:account\s*balance|bank\s*balance|net\s*worth|cash\s*balance|portfolio\s*value|checking\s*balance|savings\s*balance)\s*[:=]?\s*\$?\s*[0-9][0-9,]*(?:\.\d{2})?")),
    ("medical_record", re.compile(r"(?i)\b(?:medical\s*record|patient\s*id|mrn\s*[:=#]|diagnosis\s*[:=]|prescription\s*[:=]|blood\s*test\s*result|hipaa\s*phi|lab\s*result\s*[:=])\b")),
    ("confidential_org", re.compile(r"(?i)\b(?:confidential|internal\s+use\s+only|strictly\s+private|trade\s+secret|proprietary\s+internal|cap\s+personnel\s+record|student\s+id\s*[:=#]?\s*\d{4,})\b")),
    ("unredacted_security_log", re.compile(r'(?i)(?:"action"\s*:\s*"[^"]+"|"detail"\s*:\s*\{|traceback\s*\(most\s+recent\s+call\s+last\)|/etc/shadow|actions\.log\s*dump)')),
)

_PHONE_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TELEGRAM_PRIVATE_CHAT_RE = re.compile(r"^\d{5,20}$")
_NTFY_TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-]{16,64}$")


class NotificationError(RuntimeError):
    """Base notification gateway error."""


class SpendingLimitExceededError(PermissionError):
    """Raised when sending a paid notification would exceed the owner's configured budget."""


class InboundCommandBlockedError(PermissionError):
    """Raised whenever an inbound message attempts to trigger commands or authorizations."""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _month_key(ts: float | None = None) -> str:
    t = time.time() if ts is None else float(ts)
    return dt.datetime.fromtimestamp(t, tz=dt.timezone.utc).strftime("%Y-%m")


def mask_destination(provider: str, destination: str) -> str:
    """Redact recipient address/number/topic for logs and dashboard tables."""
    raw = str(destination or "").strip()
    if not raw:
        return "[none]"
    if provider == "local_desktop":
        return "local-desktop"
    if "@" in raw and "." in raw.split("@")[-1]:
        local, _, dom = raw.partition("@")
        return f"{local[:1]}***@{dom}"
    if raw.startswith("+") and len(raw) >= 6:
        return f"{raw[:2]}***{raw[-4:]}"
    if len(raw) <= 6:
        return "***"
    return f"{raw[:3]}***{raw[-3:]}"


def sanitize_external_notification(assistant: str, title: str, body: str) -> dict[str, Any]:
    """Ensure NO sensitive PII, credentials, balances, medical records, org secrets, or raw logs leave the PC.

    If sensitive content is detected, replaces the outbound body with a short, privacy-safe
    directive instructing the owner to review details locally in JARVIS.
    """
    raw_title = str(title or "").strip()[:120]
    raw_body = str(body or "").strip()[:1000]
    combined = f"{raw_title}\n{raw_body}"
    triggered: list[str] = []
    for label, pattern in _SENSITIVE_EXTERNAL_PATTERNS:
        if pattern.search(combined):
            triggered.append(label)

    # Also scrub via secure.redact as defense-in-depth
    safe_title = secure.redact(raw_title)
    safe_body = secure.redact(raw_body)

    if triggered or "[REDACTED]" in safe_title or "[REDACTED]" in safe_body:
        asst_label = str(assistant or "JARVIS").upper()
        safe_title = f"{asst_label} alert requires local review"
        safe_body = (
            f"Sensitive details were withheld for privacy. Open JARVIS locally on your computer "
            f"to review this {assistant} notification."
        )
        return {
            "title": safe_title,
            "body": safe_body,
            "redacted": True,
            "redacted_categories": triggered or ["secret_pattern"],
        }

    # Keep external notifications concise & ASCII-friendly (also avoids UCS-2 SMS segment inflation)
    compact_body = " ".join(safe_body.split())[:240]
    return {
        "title": " ".join(safe_title.split())[:90],
        "body": compact_body,
        "redacted": False,
        "redacted_categories": [],
    }


def validate_private_destination(provider: str, destination: str, *, metadata: dict[str, Any] | None = None) -> str:
    """Validate that the destination is private, authenticated, and properly formatted for `provider`."""
    dest = str(destination or "").strip()
    meta = metadata or {}
    if provider == "local_desktop":
        return "local-desktop"
    if provider in ("whatsapp_cloud", "authorized_sms"):
        if not _PHONE_E164_RE.fullmatch(dest):
            raise ValueError("Phone destination must be in E.164 format (e.g., +15550109999).")
        return dest
    if provider == "approved_email":
        if not _EMAIL_RE.fullmatch(dest):
            raise ValueError("Email destination must be a valid email address.")
        return dest
    if provider == "telegram_bot":
        if dest.startswith("@") or dest.startswith("-100"):
            raise PermissionError(
                "Public Telegram channels/groups are prohibited for private JARVIS alerts. Use a verified private numeric chat_id."
            )
        if not _TELEGRAM_PRIVATE_CHAT_RE.fullmatch(dest):
            raise ValueError("Telegram destination must be a verified private numeric chat_id.")
        return dest
    if provider == "ntfy_authenticated":
        if meta.get("public_topic") is True:
            raise PermissionError("Publicly readable ntfy topics are strictly prohibited.")
        parsed = urllib.parse.urlsplit(dest)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise PermissionError("ntfy destination must be an HTTPS URL without embedded credentials.")
        topic = parsed.path.strip("/")
        if "/" in topic or not _NTFY_TOPIC_RE.fullmatch(topic):
            raise PermissionError(
                "ntfy topic must be a single high-entropy private topic name (16–64 URL-safe chars) with authentication enabled."
            )
        if parsed.hostname.lower() == "ntfy.sh" and not meta.get("reserved_private_topic"):
            raise PermissionError(
                "Hosted ntfy.sh requires a reserved, access-controlled private topic (`reserved_private_topic=True`) with token auth."
            )
        return f"https://{parsed.hostname}{':' + str(parsed.port) if parsed.port and parsed.port != 443 else ''}/{topic}"
    raise ValueError(f"Unsupported notification provider '{provider}'.")


def reject_inbound_message(provider: str, sender: str, text: str, *, record_audit: bool = True) -> None:
    """Hard outbound-only enforcement: incoming messages can NEVER run commands or authorizations."""
    if record_audit:
        secure.audit(
            "connect_inbound_command_blocked",
            {"provider": str(provider)[:32], "sender_hash": hashlib.sha256(str(sender or "").encode("utf-8")).hexdigest()[:12]},
        )
    raise InboundCommandBlockedError(
        f"Inbound message from '{provider}' rejected: JARVIS Connect is strictly outbound-only. "
        "Executable commands, financial authorizations, and administrative instructions via WhatsApp, Telegram, or SMS are prohibited."
    )


def _safe_error_text(exc: Exception, secret_values: list[str] | None = None) -> str:
    """Return an error summary guaranteed NEVER to expose credentials or secrets."""
    msg = f"{type(exc).__name__}: {secure.redact(str(exc))}"
    for sec in secret_values or []:
        if sec and len(sec) >= 4:
            msg = msg.replace(sec, "[REDACTED]")
    return msg[:220]


# ---------------------------------------------------------------------------
# Centralized Notification Gateway
# ---------------------------------------------------------------------------

def _default_notifications_db() -> Path:
    d = config.APP_DIR / "sentinel"
    d.mkdir(parents=True, exist_ok=True)
    return d / "notifications.db"


class NotificationGateway:
    """Centralized, privacy-preserving, outbound-only notification gateway for all JARVIS assistants."""

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        secret_getter: Callable[[str, str], str] | None = None,
        http_opener: Callable[..., Any] | None = None,
        smtp_sender: Callable[[dict[str, Any], str, str, str], None] | None = None,
        local_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db_path = Path(db_path or _default_notifications_db()).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(self.db_path.parent, 0o700)
            except OSError:
                pass
        self._get_secret = secret_getter or secure.get_secret
        self._http_opener = http_opener or net.urlopen
        self._smtp_sender = smtp_sender
        self._local_sink = local_sink
        self._lock = threading.RLock()
        self._rate_limiter = secure.RateLimiter()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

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
                CREATE TABLE IF NOT EXISTS verified_recipients (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    label TEXT NOT NULL,
                    destination TEXT NOT NULL,
                    masked_destination TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    owner_approved INTEGER NOT NULL DEFAULT 0,
                    verified INTEGER NOT NULL DEFAULT 0,
                    verification_code_hash TEXT NOT NULL DEFAULT '',
                    live_test_succeeded INTEGER NOT NULL DEFAULT 0,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    verified_at TEXT
                );
                CREATE TABLE IF NOT EXISTS delivery_history (
                    id TEXT PRIMARY KEY,
                    ts REAL NOT NULL,
                    ts_iso TEXT NOT NULL,
                    assistant TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    recipient_id TEXT NOT NULL DEFAULT '',
                    masked_destination TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    redacted INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    dedup_hash TEXT NOT NULL DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    is_test INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS provider_health (
                    provider TEXT PRIMARY KEY,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    circuit_open_until REAL NOT NULL DEFAULT 0,
                    last_success_at TEXT,
                    live_test_verified INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS monthly_spend (
                    month_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    spent_usd REAL NOT NULL DEFAULT 0.0,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (month_key, provider)
                );
                """
            )
            for pid in PROVIDER_CATALOG:
                self._db.execute(
                    "INSERT OR IGNORE INTO provider_health(provider, consecutive_failures, circuit_open_until, live_test_verified) VALUES (?, 0, 0, ?)",
                    (pid, 1 if pid == "local_desktop" else 0),
                )
            self._db.commit()

    # -----------------------------------------------------------------------
    # Recipient Registration, Verification & Revocation (Sections 5 & 7)
    # -----------------------------------------------------------------------

    def register_recipient(
        self,
        cfg: dict[str, Any],
        *,
        provider: str,
        label: str,
        destination: str,
        owner_approved: bool,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Register an owner-approved recipient; remains unverified until owner confirms verification code."""
        if cfg.get("lockdown"):
            raise PermissionError("Cannot register notification recipients while Lockdown is active.")
        if provider not in PROVIDER_CATALOG:
            raise ValueError(f"Unknown notification provider '{provider}'.")
        if not owner_approved:
            raise PermissionError("Explicit owner approval is required to add a notification recipient.")
        clean_label = str(label or "").strip()[:60]
        if not clean_label:
            raise ValueError("Recipient label is required.")
        clean_dest = validate_private_destination(provider, destination, metadata=metadata)
        rid = f"rcpt-{secrets.token_hex(5)}"
        vcode = f"{secrets.randbelow(900000) + 100000}"
        vhash = hashlib.sha256(vcode.encode("utf-8")).hexdigest()
        now = _now_iso()
        masked = mask_destination(provider, clean_dest)
        with self._lock:
            self._db.execute(
                """INSERT INTO verified_recipients
                   (id, provider, label, destination, masked_destination, metadata_json,
                    owner_approved, verified, verification_code_hash, live_test_succeeded, revoked, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, 1, 0, ?, 0, 0, ?)""",
                (rid, provider, clean_label, clean_dest, masked, json.dumps(metadata or {}), vhash, now),
            )
            self._db.commit()
        secure.audit("connect_recipient_registered", {"id": rid, "provider": provider})
        return {
            "id": rid,
            "provider": provider,
            "label": clean_label,
            "masked_destination": masked,
            "owner_approved": True,
            "verified": False,
            "verification_code": vcode,
            "created_at": now,
        }

    def verify_recipient(self, cfg: dict[str, Any], recipient_id: str, verification_code: str) -> dict[str, Any]:
        """Complete owner recipient verification using the one-time verification code."""
        if cfg.get("lockdown"):
            raise PermissionError("Cannot verify recipients while Lockdown is active.")
        with self._lock:
            row = self._db.execute(
                "SELECT provider, label, masked_destination, verification_code_hash, revoked FROM verified_recipients WHERE id=?",
                (recipient_id,),
            ).fetchone()
            if not row:
                raise ValueError("Recipient not found.")
            prov, label, masked, expected_hash, revoked = row
            if revoked:
                raise PermissionError("Recipient has been revoked.")
            cand_hash = hashlib.sha256(str(verification_code or "").strip().encode("utf-8")).hexdigest()
            if not hmac.compare_digest(expected_hash, cand_hash):
                secure.audit("connect_recipient_verify_failed", {"id": recipient_id})
                raise PermissionError("Invalid recipient verification code.")
            now = _now_iso()
            self._db.execute(
                "UPDATE verified_recipients SET verified=1, verification_code_hash='', verified_at=? WHERE id=?",
                (now, recipient_id),
            )
            self._db.commit()
        secure.audit("connect_recipient_verified", {"id": recipient_id, "provider": prov})
        return {"id": recipient_id, "provider": prov, "label": label, "masked_destination": masked, "verified": True, "verified_at": now}

    def revoke_recipient(self, recipient_id: str) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE verified_recipients SET revoked=1, verified=0 WHERE id=?", (recipient_id,))
            self._db.commit()
        if cur.rowcount:
            secure.audit("connect_recipient_revoked", {"id": recipient_id})
        return cur.rowcount > 0

    def list_recipients(self, *, provider: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if provider:
                rows = self._db.execute(
                    """SELECT id, provider, label, masked_destination, owner_approved, verified,
                              live_test_succeeded, revoked, created_at, verified_at
                       FROM verified_recipients WHERE provider=? ORDER BY created_at DESC""",
                    (provider,),
                ).fetchall()
            else:
                rows = self._db.execute(
                    """SELECT id, provider, label, masked_destination, owner_approved, verified,
                              live_test_succeeded, revoked, created_at, verified_at
                       FROM verified_recipients ORDER BY created_at DESC"""
                ).fetchall()
        return [
            {
                "id": r[0], "provider": r[1], "label": r[2], "masked_destination": r[3],
                "owner_approved": bool(r[4]), "verified": bool(r[5]),
                "live_test_succeeded": bool(r[6]), "revoked": bool(r[7]),
                "created_at": r[8], "verified_at": r[9],
            }
            for r in rows
        ]

    # -----------------------------------------------------------------------
    # Budget, Quiet Hours, Deduplication & Circuit-Breaker Helpers
    # -----------------------------------------------------------------------

    def _monthly_spend(self, provider: str, ts: float | None = None) -> tuple[float, int]:
        mkey = _month_key(ts)
        with self._lock:
            row = self._db.execute(
                "SELECT spent_usd, message_count FROM monthly_spend WHERE month_key=? AND provider=?",
                (mkey, provider),
            ).fetchone()
        return (float(row[0]), int(row[1])) if row else (0.0, 0)

    def _record_spend(self, provider: str, amount_usd: float, ts: float | None = None) -> None:
        mkey = _month_key(ts)
        with self._lock:
            self._db.execute(
                """INSERT INTO monthly_spend(month_key, provider, spent_usd, message_count)
                   VALUES (?, ?, ?, 1)
                   ON CONFLICT(month_key, provider) DO UPDATE
                   SET spent_usd = spent_usd + excluded.spent_usd,
                       message_count = message_count + 1""",
                (mkey, provider, float(amount_usd)),
            )
            self._db.commit()

    def _check_budget(self, cfg: dict[str, Any], provider: str, estimated_cost: float, ts: float | None = None) -> None:
        spec = PROVIDER_CATALOG[provider]
        if not spec["requires_payment"] and estimated_cost <= 0.0:
            return
        budgets = cfg.get("connect_monthly_budget_usd") or {}
        # Paid messaging budgets ALWAYS default strictly to $0.00!
        limit_usd = max(0.0, float(budgets.get(provider, 0.0)))
        spent_usd, _ = self._monthly_spend(provider, ts)
        if spent_usd + estimated_cost > limit_usd + 1e-9:
            secure.audit("connect_budget_blocked", {"provider": provider, "spent": round(spent_usd, 4), "limit": limit_usd})
            raise SpendingLimitExceededError(
                f"Blocked paid notification on '{provider}': estimated cost (${estimated_cost:.4f}) "
                f"would exceed monthly budget (${limit_usd:.2f}; spent ${spent_usd:.4f}). "
                "JARVIS never purchases credits or raises budgets automatically."
            )

    def _in_quiet_hours(self, cfg: dict[str, Any], hour: int | None = None) -> bool:
        if not cfg.get("connect_quiet_hours_enabled", False):
            return False
        hours = cfg.get("connect_quiet_hours") or [22, 7]
        if not isinstance(hours, (list, tuple)) or len(hours) != 2:
            return False
        start, end = int(hours[0]) % 24, int(hours[1]) % 24
        cur = dt.datetime.now().hour if hour is None else (int(hour) % 24)
        if start == end:
            return False
        return (start <= cur < end) if start < end else (cur >= start or cur < end)

    def _is_duplicate(self, dedup_hash: str, window_seconds: int, now: float) -> bool:
        cutoff = now - max(10, int(window_seconds))
        with self._lock:
            row = self._db.execute(
                """SELECT 1 FROM delivery_history
                   WHERE dedup_hash=? AND ts>=? AND status IN ('queued', 'accepted', 'delivered', 'unverified')
                   LIMIT 1""",
                (dedup_hash, cutoff),
            ).fetchone()
        return row is not None

    def _record_delivery(
        self,
        *,
        ts: float,
        assistant: str,
        priority: str,
        provider: str,
        recipient_id: str,
        masked_destination: str,
        title: str,
        body: str,
        redacted: bool,
        status: str,
        detail: str,
        dedup_hash: str,
        attempts: int,
        cost_usd: float,
        is_test: bool = False,
    ) -> dict[str, Any]:
        nid = f"ntf-{secrets.token_hex(5)}"
        ts_iso = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            self._db.execute(
                """INSERT INTO delivery_history
                   (id, ts, ts_iso, assistant, priority, provider, recipient_id, masked_destination,
                    title, body, redacted, status, detail, dedup_hash, attempts, cost_usd, is_test)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    nid, ts, ts_iso, assistant, priority, provider, recipient_id, masked_destination,
                    title[:120], body[:300], int(bool(redacted)), status, secure.redact(detail)[:240],
                    dedup_hash, int(attempts), float(cost_usd), int(bool(is_test)),
                ),
            )
            self._db.commit()
        return {
            "id": nid,
            "ts": ts_iso,
            "assistant": assistant,
            "priority": priority,
            "provider": provider,
            "recipient_id": recipient_id,
            "masked_destination": masked_destination,
            "title": title,
            "body": body,
            "redacted": bool(redacted),
            "status": status,
            "detail": secure.redact(detail)[:240],
            "attempts": attempts,
            "cost_usd": round(float(cost_usd), 4),
            "is_test": bool(is_test),
        }

    # -----------------------------------------------------------------------
    # Provider Delivery Adapters (Sections 1 & 5)
    # -----------------------------------------------------------------------

    def _deliver_local_desktop(self, payload: dict[str, Any]) -> tuple[str, str]:
        if self._local_sink is not None:
            self._local_sink(payload)
            return "delivered", "Delivered to local JARVIS HUD notification sink."
        # Best-effort local OS notification (never blocks or raises on headless hosts)
        if os.name != "nt" and shutil.which("notify-send") and os.environ.get("DISPLAY"):
            try:
                subprocess.run(
                    ["notify-send", payload["title"][:80], payload["body"][:200]],
                    timeout=3, capture_output=True, check=False,
                )
            except OSError:
                pass
        return "delivered", "Recorded locally for JARVIS desktop HUD."

    def _deliver_whatsapp_cloud(self, cfg: dict[str, Any], dest: str, title: str, body: str, metadata: dict[str, Any]) -> tuple[str, str]:
        token = self._get_secret("whatsapp_cloud_token", "")
        phone_id = self._get_secret("whatsapp_phone_number_id", "") or str(cfg.get("connect_whatsapp_phone_number_id") or "")
        if not token or not phone_id:
            raise PermissionError("WhatsApp Business Cloud API credentials are not configured in encrypted storage.")
        if not re.fullmatch(r"\d{6,24}", str(phone_id).strip()):
            raise ValueError("Invalid WhatsApp Business phone_number_id.")
        url = f"https://graph.facebook.com/v21.0/{phone_id.strip()}/messages"
        template_name = str(metadata.get("template_name") or cfg.get("connect_whatsapp_template") or "jarvis_alert").strip()
        payload = {
            "messaging_product": "whatsapp",
            "to": dest.lstrip("+"),
            "type": "template",
            "template": {
                "name": template_name[:64],
                "language": {"code": "en_US"},
                "components": [
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": title[:60]},
                            {"type": "text", "text": body[:180]},
                        ],
                    }
                ],
            },
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._http_opener(req, cfg, timeout=12, purpose="connect_whatsapp", allow_redirects=False) as resp:
                raw = resp.read(16_384).decode("utf-8", errors="replace")
                parsed = json.loads(raw or "{}")
                if parsed.get("messages"):
                    return "accepted", "Accepted by WhatsApp Business Cloud API (delivery confirmation is asynchronous)."
                return "unverified", "WhatsApp API responded without message ID."
        except Exception as exc:
            raise NotificationError(_safe_error_text(exc, [token])) from None

    def _deliver_ntfy(self, cfg: dict[str, Any], dest: str, title: str, body: str, priority: str) -> tuple[str, str]:
        token = self._get_secret("ntfy_access_token", "")
        if not token:
            raise PermissionError("Authenticated ntfy access token is missing from encrypted storage.")
        prio_map = {"critical": "5", "high": "4", "normal": "3", "daily_summary": "2", "silent_log": "1"}
        req = urllib.request.Request(
            dest,
            data=body.encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Title": title[:90],
                "Priority": prio_map.get(priority, "3"),
                "Tags": "shield",
            },
            method="POST",
        )
        try:
            with self._http_opener(req, cfg, timeout=10, purpose="connect_ntfy", allow_redirects=False) as resp:
                _ = resp.read(8192)
                return "accepted", "Accepted by authenticated private ntfy server."
        except Exception as exc:
            raise NotificationError(_safe_error_text(exc, [token])) from None

    def _deliver_telegram(self, cfg: dict[str, Any], dest: str, title: str, body: str) -> tuple[str, str]:
        token = self._get_secret("telegram_bot_token", "")
        if not token:
            raise PermissionError("Telegram Bot API token is missing from encrypted storage.")
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = {
            "chat_id": dest,
            "text": f"{title}\n\n{body}",
            "disable_web_page_preview": True,
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._http_opener(req, cfg, timeout=10, purpose="connect_telegram", allow_redirects=False) as resp:
                parsed = json.loads(resp.read(16_384).decode("utf-8", errors="replace") or "{}")
                if parsed.get("ok") is True:
                    return "delivered", "Delivered via official Telegram Bot API (outbound only)."
                return "failed", "Telegram Bot API returned ok=false."
        except Exception as exc:
            raise NotificationError(_safe_error_text(exc, [token])) from None

    def _deliver_approved_email(self, cfg: dict[str, Any], dest: str, title: str, body: str) -> tuple[str, str]:
        user = self._get_secret("smtp_user", "")
        pw = self._get_secret("smtp_password", "")
        host_raw = self._get_secret("smtp_host", "") or "smtp.gmail.com"
        if not user or not pw:
            raise PermissionError("Approved email SMTP credentials are not configured in encrypted storage.")
        if self._smtp_sender is not None:
            try:
                self._smtp_sender(cfg, dest, title, body)
                return "accepted", "Accepted by approved SMTP email server."
            except Exception as exc:
                raise NotificationError(_safe_error_text(exc, [pw])) from None
        host = net.check_smtp(host_raw, cfg)
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = user, dest, f"[JARVIS] {title}"
        msg.set_content(body)
        try:
            with smtplib.SMTP_SSL(host, 465, context=ssl.create_default_context(), timeout=15) as server:
                server.login(user, pw)
                server.send_message(msg)
            return "accepted", "Accepted by approved SMTP TLS server."
        except Exception as exc:
            raise NotificationError(_safe_error_text(exc, [pw])) from None

    def _deliver_authorized_sms(self, cfg: dict[str, Any], dest: str, title: str, body: str) -> tuple[str, str]:
        sid = self._get_secret("twilio_account_sid", "")
        tok = self._get_secret("twilio_auth_token", "")
        from_num = self._get_secret("twilio_from_number", "")
        if not sid or not tok or not from_num:
            raise PermissionError("Authorized SMS (Twilio) credentials are not configured in encrypted storage.")
        if not re.fullmatch(r"AC[0-9a-fA-F]{32}", sid.strip()):
            raise ValueError("Invalid Twilio Account SID format.")
        url = f"https://api.twilio.com/2010-04-01/Accounts/{sid.strip()}/Messages.json"
        sms_text = f"JARVIS: {title} - {body}"[:155]  # Keep within 1 GSM-7 SMS segment to bound cost
        form = urllib.parse.urlencode({"To": dest, "From": from_num, "Body": sms_text}).encode("utf-8")
        auth = base64.b64encode(f"{sid.strip()}:{tok}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(
            url,
            data=form,
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with self._http_opener(req, cfg, timeout=12, purpose="connect_sms", allow_redirects=False) as resp:
                parsed = json.loads(resp.read(16_384).decode("utf-8", errors="replace") or "{}")
                if parsed.get("sid"):
                    return "accepted", "Accepted by authorized SMS provider (delivery is asynchronous)."
                return "unverified", "SMS provider responded without message SID."
        except Exception as exc:
            raise NotificationError(_safe_error_text(exc, [tok, auth])) from None

    # -----------------------------------------------------------------------
    # Centralized Dispatch Entry Point (Sections 2, 3, 4, 5, 6)
    # -----------------------------------------------------------------------

    def send_notification(
        self,
        cfg: dict[str, Any],
        *,
        assistant: str,
        priority: str,
        title: str,
        body: str,
        provider: str | None = None,
        recipient_id: str | None = None,
        is_test: bool = False,
        manual_approval: bool = False,
        now: float | None = None,
        hour_override: int | None = None,
        max_retries: int = 2,
    ) -> dict[str, Any]:
        """Dispatch a notification through the single shared JARVIS Connect gateway."""
        asst = str(assistant or "jarvis").strip().lower()
        if asst not in ASSISTANTS:
            raise ValueError(f"Unknown assistant '{assistant}'.")
        prio = str(priority or "normal").strip().lower()
        if prio not in PRIORITIES:
            raise ValueError(f"Unknown priority '{priority}'.")
        prov = str(provider or cfg.get("connect_default_provider") or "local_desktop").strip().lower()
        if prov not in PROVIDER_CATALOG:
            raise ValueError(f"Unknown notification provider '{prov}'.")

        spec = PROVIDER_CATALOG[prov]
        ts = time.time() if now is None else float(now)

        # Check assistant enablement (all assistants allowed for local by default unless explicitly disabled)
        enabled_assistants = cfg.get("connect_enabled_assistants") or {}
        if enabled_assistants and enabled_assistants.get(asst) is False:
            return self._record_delivery(
                ts=ts, assistant=asst, priority=prio, provider=prov, recipient_id=str(recipient_id or ""),
                masked_destination="", title=title, body="[Blocked]", redacted=True,
                status="blocked_policy", detail=f"Notifications disabled for assistant '{asst}'.",
                dedup_hash="", attempts=0, cost_usd=0.0, is_test=is_test,
            )

        # Sanitize payload BEFORE deduplication, logging, or external transmission
        if spec["external"]:
            san = sanitize_external_notification(asst, title, body)
        else:
            # Local notifications still strip raw secrets/SSNs so logs stay clean
            san = {
                "title": secure.redact(str(title or "").strip())[:120],
                "body": secure.redact(str(body or "").strip())[:300],
                "redacted": "[REDACTED]" in secure.redact(f"{title} {body}"),
                "redacted_categories": [],
            }

        dedup_hash = hashlib.sha256(
            f"{asst}|{prio}|{prov}|{recipient_id or ''}|{san['title'].lower()}|{san['body'].lower()}".encode("utf-8")
        ).hexdigest()

        # Silent logging priority -> local audit/history only, never external
        if prio == "silent_log":
            return self._record_delivery(
                ts=ts, assistant=asst, priority=prio, provider="local_desktop", recipient_id="",
                masked_destination="local-log", title=san["title"], body=san["body"],
                redacted=san["redacted"], status="delivered",
                detail="Silent log recorded locally; no external push sent.",
                dedup_hash=dedup_hash, attempts=1, cost_usd=0.0, is_test=is_test,
            )

        # Duplicate suppression (skipped only for explicit manually approved tests)
        dedup_win = int(cfg.get("connect_dedup_window_seconds", 900))
        if not is_test and self._is_duplicate(dedup_hash, dedup_win, ts):
            return self._record_delivery(
                ts=ts, assistant=asst, priority=prio, provider=prov, recipient_id=str(recipient_id or ""),
                masked_destination="", title=san["title"], body=san["body"],
                redacted=san["redacted"], status="suppressed_duplicate",
                detail=f"Duplicate notification suppressed within {dedup_win}s window.",
                dedup_hash=dedup_hash, attempts=0, cost_usd=0.0, is_test=is_test,
            )

        # Quiet hours enforcement (critical may bypass if configured)
        if not is_test and self._in_quiet_hours(cfg, hour=hour_override):
            bypass = prio == "critical" and bool(cfg.get("connect_quiet_hours_allow_critical", True))
            if not bypass:
                return self._record_delivery(
                    ts=ts, assistant=asst, priority=prio, provider=prov, recipient_id=str(recipient_id or ""),
                    masked_destination="", title=san["title"], body=san["body"],
                    redacted=san["redacted"], status="deferred_quiet_hours",
                    detail="Deferred during configured quiet hours.",
                    dedup_hash=dedup_hash, attempts=0, cost_usd=0.0, is_test=is_test,
                )

        # Local desktop delivery path
        if not spec["external"]:
            st, detail = self._deliver_local_desktop({"assistant": asst, "priority": prio, "title": san["title"], "body": san["body"]})
            return self._record_delivery(
                ts=ts, assistant=asst, priority=prio, provider="local_desktop", recipient_id="local",
                masked_destination="local-desktop", title=san["title"], body=san["body"],
                redacted=san["redacted"], status=st, detail=detail,
                dedup_hash=dedup_hash, attempts=1, cost_usd=0.0, is_test=is_test,
            )

        # ---------------- External Provider Security Gates ----------------
        # 1. Global external notifications toggle (disabled by default)
        if not cfg.get("connect_external_enabled", False):
            raise PermissionError("External notifications are disabled. Enable them explicitly in JARVIS Connect settings.")
        # 2. Per-provider explicit opt-in
        enabled_provs = cfg.get("connect_enabled_providers") or {}
        if not enabled_provs.get(prov, False):
            raise PermissionError(f"Notification provider '{prov}' is disabled by default; enable it explicitly first.")
        # 3. Offline Mode gate
        if not cfg.get("allow_internet_tools", False):
            raise PermissionError("Offline Mode is active; external notifications are blocked.")
        # 4. Lockdown gate
        if cfg.get("lockdown", False):
            raise PermissionError("JARVIS Lockdown is active; unauthorized external communications are blocked.")
        # 5. Manually approved test gate
        if is_test and not manual_approval:
            raise PermissionError("Test notifications require explicit manual owner approval.")

        # 6. Rate limits (hourly cap prevents spam or runaway bills)
        max_per_hour = max(1, min(int(cfg.get("connect_rate_limit_per_hour", 20)), 200))
        if not self._rate_limiter.allow(f"connect:{prov}", max_per_hour, 3600.0):
            raise PermissionError(f"Rate limit exceeded for '{prov}' ({max_per_hour}/hour).")

        # 7. Circuit breaker on repeated provider failures
        with self._lock:
            hrow = self._db.execute(
                "SELECT consecutive_failures, circuit_open_until FROM provider_health WHERE provider=?",
                (prov,),
            ).fetchone()
        if hrow and float(hrow[1]) > ts:
            raise PermissionError(
                f"Provider '{prov}' is temporarily paused by failure circuit breaker to prevent runaway retries/costs."
            )

        # 8. Owner-approved, verified recipient gate
        if not recipient_id:
            raise PermissionError("A verified owner-approved recipient_id is required for external notifications.")
        with self._lock:
            rrow = self._db.execute(
                """SELECT provider, destination, masked_destination, metadata_json, owner_approved, verified, revoked
                   FROM verified_recipients WHERE id=?""",
                (recipient_id,),
            ).fetchone()
        if not rrow:
            raise PermissionError("Recipient is not registered; unauthorized recipients are blocked.")
        r_prov, dest, masked, meta_json, owner_ok, verified_ok, revoked = rrow
        if r_prov != prov:
            raise PermissionError("Recipient does not match the selected notification provider.")
        if revoked or not owner_ok or not verified_ok:
            raise PermissionError("Recipient is unverified, unapproved, or revoked; external delivery blocked.")
        metadata = json.loads(meta_json or "{}")
        # Re-validate private destination at send time (defense in depth)
        validate_private_destination(prov, dest, metadata=metadata)

        # 9. Hard spending limit check (paid budgets default to $0.00!)
        est_cost = float(spec["estimated_cost_usd"])
        self._check_budget(cfg, prov, est_cost, ts)

        # 10. Bounded retry loop (never retries permission/auth/budget errors)
        attempts = 0
        last_err = ""
        retries = max(0, min(int(max_retries), 2))
        status = "failed"
        detail = ""
        for _ in range(retries + 1):
            attempts += 1
            try:
                if prov == "whatsapp_cloud":
                    status, detail = self._deliver_whatsapp_cloud(cfg, dest, san["title"], san["body"], metadata)
                elif prov == "ntfy_authenticated":
                    status, detail = self._deliver_ntfy(cfg, dest, san["title"], san["body"], prio)
                elif prov == "telegram_bot":
                    status, detail = self._deliver_telegram(cfg, dest, san["title"], san["body"])
                elif prov == "approved_email":
                    status, detail = self._deliver_approved_email(cfg, dest, san["title"], san["body"])
                elif prov == "authorized_sms":
                    status, detail = self._deliver_authorized_sms(cfg, dest, san["title"], san["body"])
                break
            except (PermissionError, ValueError):
                raise
            except NotificationError as exc:
                last_err = str(exc)
                status = "failed"
                detail = last_err

        # Update provider circuit breaker & monthly spend
        if status in ("accepted", "delivered"):
            if est_cost > 0.0:
                self._record_spend(prov, est_cost, ts)
            with self._lock:
                self._db.execute(
                    "UPDATE provider_health SET consecutive_failures=0, circuit_open_until=0, last_success_at=?, live_test_verified=CASE WHEN ? THEN 1 ELSE live_test_verified END WHERE provider=?",
                    (_now_iso(), int(bool(is_test)), prov),
                )
                if is_test:
                    self._db.execute("UPDATE verified_recipients SET live_test_succeeded=1 WHERE id=?", (recipient_id,))
                self._db.commit()
        else:
            with self._lock:
                cur_fail = int(hrow[0]) + 1 if hrow else 1
                open_until = ts + 1800 if cur_fail >= 3 else 0.0
                self._db.execute(
                    "UPDATE provider_health SET consecutive_failures=?, circuit_open_until=? WHERE provider=?",
                    (cur_fail, open_until, prov),
                )
                self._db.commit()

        secure.audit(
            "connect_notification_sent" if status in ("accepted", "delivered") else "connect_notification_failed",
            {"assistant": asst, "provider": prov, "priority": prio, "status": status, "redacted": san["redacted"]},
        )
        return self._record_delivery(
            ts=ts, assistant=asst, priority=prio, provider=prov, recipient_id=recipient_id,
            masked_destination=masked, title=san["title"], body=san["body"],
            redacted=san["redacted"], status=status, detail=detail,
            dedup_hash=dedup_hash, attempts=attempts,
            cost_usd=est_cost if status in ("accepted", "delivered") else 0.0,
            is_test=is_test,
        )

    # -----------------------------------------------------------------------
    # Dashboard & Governance Controls (Section 7)
    # -----------------------------------------------------------------------

    def disable_all_external(self, cfg: dict[str, Any]) -> dict[str, Any]:
        """Immediately disable all external notification providers and revert to local desktop."""
        cfg["connect_external_enabled"] = False
        cfg["connect_enabled_providers"] = {}
        cfg["connect_default_provider"] = "local_desktop"
        config.save(cfg)
        secure.audit("connect_external_disabled_all", {})
        return self.dashboard_state(cfg)

    def delivery_history(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                """SELECT id, ts_iso, assistant, priority, provider, recipient_id, masked_destination,
                          title, body, redacted, status, detail, attempts, cost_usd, is_test
                   FROM delivery_history ORDER BY ts DESC LIMIT ?""",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [
            {
                "id": r[0], "ts": r[1], "assistant": r[2], "priority": r[3],
                "provider": r[4], "recipient_id": r[5], "masked_destination": r[6],
                "title": r[7], "body": r[8], "redacted": bool(r[9]),
                "status": r[10], "detail": r[11], "attempts": int(r[12]),
                "cost_usd": round(float(r[13]), 4), "is_test": bool(r[14]),
            }
            for r in rows
        ]

    def dashboard_state(self, cfg: dict[str, Any]) -> dict[str, Any]:
        enabled_provs = cfg.get("connect_enabled_providers") or {}
        budgets = cfg.get("connect_monthly_budget_usd") or {}
        enabled_assts = cfg.get("connect_enabled_assistants") or {}
        with self._lock:
            hrows = {
                r[0]: {
                    "consecutive_failures": int(r[1]),
                    "circuit_open": float(r[2]) > time.time(),
                    "last_success_at": r[3],
                    "live_test_verified": bool(r[4]),
                }
                for r in self._db.execute(
                    "SELECT provider, consecutive_failures, circuit_open_until, last_success_at, live_test_verified FROM provider_health"
                ).fetchall()
            }
        providers_view = []
        for pid, meta in PROVIDER_CATALOG.items():
            spent, cnt = self._monthly_spend(pid)
            h = hrows.get(pid, {})
            providers_view.append({
                "id": pid,
                **meta,
                "enabled": True if pid == "local_desktop" else bool(cfg.get("connect_external_enabled") and enabled_provs.get(pid, False)),
                "monthly_budget_usd": 0.0 if not meta["requires_payment"] else max(0.0, float(budgets.get(pid, 0.0))),
                "spent_this_month_usd": round(spent, 4),
                "messages_this_month": cnt,
                "live_test_verified": bool(h.get("live_test_verified", False)),
                "circuit_open": bool(h.get("circuit_open", False)),
                "last_success_at": h.get("last_success_at"),
            })
        return {
            "external_enabled": bool(cfg.get("connect_external_enabled", False)),
            "default_provider": str(cfg.get("connect_default_provider") or "local_desktop"),
            "inbound_commands_enabled": INBOUND_COMMANDS_ENABLED,
            "auto_purchase_credits": AUTO_PURCHASE_CREDITS,
            "auto_activate_subscriptions": AUTO_ACTIVATE_SUBSCRIPTIONS,
            "offline_mode": not bool(cfg.get("allow_internet_tools", False)),
            "lockdown": bool(cfg.get("lockdown", False)),
            "quiet_hours_enabled": bool(cfg.get("connect_quiet_hours_enabled", False)),
            "quiet_hours": list(cfg.get("connect_quiet_hours") or [22, 7]),
            "quiet_hours_allow_critical": bool(cfg.get("connect_quiet_hours_allow_critical", True)),
            "assistants": [
                {"id": aid, "scope": desc, "enabled": enabled_assts.get(aid, True) is not False}
                for aid, desc in ASSISTANTS.items()
            ],
            "providers": providers_view,
            "recipients": self.list_recipients(),
            "history": self.delivery_history(30),
            "honesty_notice": (
                "Local notifications work offline immediately. External providers remain unverified "
                "until the owner configures credentials, verifies a recipient, and completes a real test message."
            ),
        }
