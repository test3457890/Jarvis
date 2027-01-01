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
  activates subscriptions; reserves budget atomically before every paid send.
- Ordinary external notifications need a live test that the owner confirmed with the
  code sent to that destination. Changing the recipient or provider settings voids it.
- A send whose outcome is unknown is never repeated and stays charged to the budget.
- Respects Offline Mode, Lockdown, `net.py` allowlist, quiet hours, deduplication,
  and rate limits while preserving the loopback-only JARVIS HUD.
"""
from __future__ import annotations

import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import smtplib
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Callable, Iterator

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
    ("password_or_secret", re.compile(r"(?i)\b(?:password|passwd|passphrase|pwd|client_secret|smtp_password)(?:\s*[:=]\s*|\s+is\s+)\S+")),
    ("api_key_or_token", re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{12,}|AIza[A-Za-z0-9_\-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{20,}|nvapi-[A-Za-z0-9_\-]{12,}|gsk_[A-Za-z0-9_\-]{12,}|xox[abeoprs]-[A-Za-z0-9\-]{10,}|eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}|\d{6,12}:[A-Za-z0-9_\-]{30,})\b|(?i:\bBearer\s+[A-Za-z0-9._\-]{12,})|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("bank_or_card", re.compile(r"(?i:\b(?:routing\s*(?:number|#|no)?|bank\s*account|checking\s*account|savings\s*account|iban)\s*[:=#]?\s*[A-Za-z0-9\-]{6,34}\b)|\b(?:4\d{3}|5[1-5]\d{2}|3[47]\d{2}|6(?:011|5\d{2}))(?:[ -]?\d{4}){2,3}\b")),
    ("financial_balance", re.compile(r"(?i)\b(?:account\s*balance|bank\s*balance|net\s*worth|cash\s*balance|portfolio\s*value|checking\s*balance|savings\s*balance)\s*(?:[:=]|(?:is|was|of|now|is\s+now)\b)?\s*\$?\s*[0-9][0-9,]*(?:\.\d{2})?")),
    ("medical_record", re.compile(r"(?i)\b(?:medical\s*record|patient\s*id|mrn\s*[:=#]|diagnosis\s*[:=]|prescription\s*[:=]|blood\s*test\s*result|hipaa\s*phi|lab\s*result\s*[:=])\b")),
    ("confidential_org", re.compile(r"(?i)\b(?:confidential|internal\s+use\s+only|strictly\s+private|trade\s+secret|proprietary\s+internal|cap\s+personnel\s+record|student\s+id\s*[:=#]?\s*\d{4,})\b")),
    ("unredacted_security_log", re.compile(r'(?i)(?:"action"\s*:\s*"[^"]+"|"detail"\s*:\s*\{|traceback\s*\(most\s+recent\s+call\s+last\)|/etc/shadow|actions\.log\s*dump)')),
)

# Digit runs that could be a card number. A Luhn check decides, so Amex and unusual grouping are caught too.
_CARD_RUN_RE = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
# Categories removed even from text that stays on this computer.
_LOCAL_REDACT_LABELS = frozenset({"ssn", "password_or_secret", "api_key_or_token", "bank_or_card"})
_MAX_SCAN_CHARS = 20_000

LIVE_TEST_CODE_TTL_SECONDS = 1800
LIVE_TEST_MAX_CODE_ATTEMPTS = 5
# A send still marked queued after this long belongs to a process that stopped before it finished.
STALE_SEND_SECONDS = 600

# Country code +1 numbers outside the US and Canada. Messages to them cost more than the built-in estimates.
_PLUS_ONE_OTHER_AREAS = frozenset(
    "242 246 264 268 284 340 345 441 473 649 658 664 670 671 684 721 758 767 784 787 809 829 849 868 869 876 939".split()
)
# Characters that take one septet in GSM-7. Anything else can turn one SMS into several paid segments.
_GSM_SINGLE = frozenset(" \n!\"#$%&'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz")

_PHONE_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TELEGRAM_PRIVATE_CHAT_RE = re.compile(r"^\d{5,20}$")
_NTFY_TOPIC_RE = re.compile(r"^[A-Za-z0-9_\-]{16,64}$")


class NotificationError(RuntimeError):
    """Base notification gateway error."""


class SpendingLimitExceededError(PermissionError):
    """Raised when sending a paid notification would exceed the owner's configured budget."""


class LiveTestRequiredError(PermissionError):
    """Raised when a recipient has no confirmed live test for its current settings."""


class NotSentError(NotificationError):
    """The provider did not take the message, so nothing was sent or charged."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class DeliveryUnknownError(NotificationError):
    """The message may have been sent. It must not be sent again or refunded."""


class InboundCommandBlockedError(PermissionError):
    """Raised whenever an inbound message attempts to trigger commands or authorizations."""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _money(value: Any) -> float:
    """Read a configured amount. Anything missing, negative, infinite, or malformed counts as zero."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return 0.0
    return amount if 0.0 < amount < 10_000.0 else 0.0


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


def _clean_text(text: str) -> str:
    """Normalize look-alike characters and drop invisible ones that could hide a secret from the filters."""
    norm = unicodedata.normalize("NFKC", str(text or "")[:_MAX_SCAN_CHARS])
    return "".join(
        c for c in norm if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co")
    ).strip()


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _is_card_run(run: str) -> bool:
    digits = re.sub(r"\D", "", run)
    return 13 <= len(digits) <= 19 and len(set(digits)) > 1 and _luhn_ok(digits)


def _sensitive_labels(text: str) -> list[str]:
    labels = [label for label, pattern in _SENSITIVE_EXTERNAL_PATTERNS if pattern.search(text)]
    if "bank_or_card" not in labels and any(_is_card_run(m.group()) for m in _CARD_RUN_RE.finditer(text)):
        labels.append("bank_or_card")
    return labels


def sanitize_local_notification(title: str, body: str) -> dict[str, Any]:
    """Remove credentials, SSNs, and card or bank numbers from text that is shown and stored locally.

    Balances and other private details stay readable, because local JARVIS is where the owner reviews them.
    """
    def scrub(text: str) -> str:
        out = secure.redact(_clean_text(text))
        for label, pattern in _SENSITIVE_EXTERNAL_PATTERNS:
            if label in _LOCAL_REDACT_LABELS:
                out = pattern.sub("[REDACTED]", out)
        return _CARD_RUN_RE.sub(lambda m: "[REDACTED]" if _is_card_run(m.group()) else m.group(), out)

    safe_title, safe_body = scrub(title), scrub(body)
    redacted = "[REDACTED]" in safe_title or "[REDACTED]" in safe_body
    return {"title": safe_title[:120], "body": safe_body[:300], "redacted": redacted, "redacted_categories": []}


def sanitize_external_notification(assistant: str, title: str, body: str) -> dict[str, Any]:
    """Ensure NO sensitive PII, credentials, balances, medical records, org secrets, or raw logs leave the PC.

    The whole text is checked before it is shortened. If sensitive content is detected, replaces the
    outbound title and body with a short, privacy-safe directive to review details locally in JARVIS.
    """
    full_title, full_body = _clean_text(title), _clean_text(body)
    triggered = _sensitive_labels(f"{full_title}\n{full_body}")

    # Also scrub via secure.redact as defense-in-depth
    safe_title = secure.redact(full_title)
    safe_body = secure.redact(full_body)

    if triggered or "[REDACTED]" in safe_title or "[REDACTED]" in safe_body:
        asst_label = str(assistant or "JARVIS").upper()
        return {
            "title": f"{asst_label} alert requires local review",
            "body": (
                f"Sensitive details were withheld for privacy. Open JARVIS locally on your computer "
                f"to review this {assistant} notification."
            ),
            "redacted": True,
            "redacted_categories": triggered or ["secret_pattern"],
        }

    return {
        "title": " ".join(safe_title.split())[:90],
        "body": " ".join(safe_body.split())[:240],
        "redacted": False,
        "redacted_categories": [],
    }


def single_segment_sms(text: str) -> str:
    """Shorten text to one SMS segment, so one message is never billed as several."""
    if all(c in _GSM_SINGLE for c in text):
        return text[:155]
    out, units = [], 0
    for c in text:
        units += 2 if ord(c) > 0xFFFF else 1
        if units > 70:
            break
        out.append(c)
    return "".join(out)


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


def _http_failure(exc: Exception, secret_values: list[str]) -> NotificationError:
    """Decide whether a failed HTTP request was certainly not sent, or may have been."""
    text = _safe_error_text(exc, secret_values)
    if isinstance(exc, urllib.error.HTTPError):
        # 4xx means the provider refused it. 408 and every 5xx can arrive after the message was taken.
        if 400 <= exc.code < 500 and exc.code != 408:
            return NotSentError(text)
        return DeliveryUnknownError(text)
    if isinstance(exc, (PermissionError, UnicodeEncodeError, http.client.InvalidURL)):
        return NotSentError(text)
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (socket.gaierror, ConnectionRefusedError)):
            return NotSentError(text, retryable=True)
        if isinstance(reason, ssl.SSLCertVerificationError):
            return NotSentError(text)
    return DeliveryUnknownError(text)


def _smtp_failure(exc: Exception, secret_values: list[str], *, submitted: bool) -> NotificationError:
    text = _safe_error_text(exc, secret_values)
    refused = (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError,
               smtplib.SMTPAuthenticationError, smtplib.SMTPNotSupportedError)
    if not submitted or isinstance(exc, refused):
        retryable = not submitted and isinstance(exc, (socket.gaierror, ConnectionRefusedError))
        return NotSentError(text, retryable=retryable)
    return DeliveryUnknownError(text)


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
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        if os.name != "nt":
            try:
                os.chmod(self.db_path, 0o600)
            except OSError:
                pass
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
            have = {row[1] for row in self._db.execute("PRAGMA table_info(verified_recipients)")}
            for column in (
                "approval_salt TEXT NOT NULL DEFAULT ''",
                "approval_fingerprint TEXT NOT NULL DEFAULT ''",
                "test_code_hash TEXT NOT NULL DEFAULT ''",
                "test_code_expires REAL NOT NULL DEFAULT 0",
                "test_code_attempts INTEGER NOT NULL DEFAULT 0",
                "test_salt TEXT NOT NULL DEFAULT ''",
                "test_fingerprint TEXT NOT NULL DEFAULT ''",
            ):
                if column.split()[0] not in have:
                    self._db.execute(f"ALTER TABLE verified_recipients ADD COLUMN {column}")
            # The app stopped during these sends. They may have gone out, so they stay charged.
            self._db.execute(
                """UPDATE delivery_history SET status='unverified',
                          detail='JARVIS stopped before the result was known. It may have been delivered.'
                   WHERE status='queued' AND ts<?""",
                (time.time() - STALE_SEND_SECONDS,),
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
        clean_label = sanitize_local_notification(label, "")["title"][:60]
        # Only known, non-secret options are stored.
        metadata = {k: v for k, v in (metadata or {}).items() if k in ("template_name", "reserved_private_topic", "public_topic")}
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
            cur = self._db.execute("""UPDATE verified_recipients SET revoked=1, verified=0, live_test_succeeded=0,
                          approval_fingerprint='', test_code_hash='', test_fingerprint='' WHERE id=?""",
                (recipient_id,),
            )
            self._db.commit()
        if cur.rowcount:
            secure.audit("connect_recipient_revoked", {"id": recipient_id})
        return cur.rowcount > 0

    def list_recipients(self, cfg: dict[str, Any], *, provider: str | None = None) -> list[dict[str, Any]]:
        """List recipients. live_test_succeeded is true only while the tested settings are still in use."""
        with self._lock:
            rows = self._db.execute(
                """SELECT id, provider, label, masked_destination, owner_approved, verified,
                          live_test_succeeded, revoked, created_at, verified_at,
                          destination, metadata_json, approval_salt, approval_fingerprint, test_code_hash
                   FROM verified_recipients WHERE ? IS NULL OR provider=? ORDER BY created_at DESC""",
                (provider, provider),
            ).fetchall()

        def approved(r: tuple) -> bool:
            if r[7] or not r[6]:
                return False
            try:
                settings = self._provider_settings(cfg, r[1], json.loads(r[11] or "{}"))
            except (PermissionError, ValueError):
                return False
            return self._approval_is_current((r[1], r[10], r[11], r[6], r[12], r[13]), settings)

        return [
            {
                "id": r[0], "provider": r[1], "label": r[2], "masked_destination": r[3],
                "owner_approved": bool(r[4]), "verified": bool(r[5]),
                "live_test_succeeded": approved(r), "live_test_waiting": bool(r[14]), "revoked": bool(r[7]),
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

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[None]:
        """Hold the database write lock, so a check and the change that depends on it cannot be split.

        The lock also covers a second JARVIS process using the same file.
        """
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.rollback()
                raise
            self._db.commit()

    def _message_cost(self, cfg: dict[str, Any], provider: str, destination: str) -> float:
        """Highest known cost of one message. Unknown prices are refused, not guessed."""
        spec = PROVIDER_CATALOG[provider]
        base = float(spec["estimated_cost_usd"])
        if not spec["requires_payment"]:
            return base
        override = _money((cfg.get("connect_cost_per_message_usd") or {}).get(provider))
        home = destination.startswith("+1") and destination[2:5] not in _PLUS_ONE_OTHER_AREAS
        if not home and override <= 0.0:
            raise PermissionError(
                f"The price of '{provider}' messages to this country is not known. "
                "Set a cost per message before sending, so the budget can be enforced."
            )
        return max(base, override)

    def _reserve_spend(self, cfg: dict[str, Any], provider: str, cost: float, ts: float) -> None:
        """Charge the budget before sending. Call inside _transaction."""
        if cost <= 0.0:
            return
        limit_usd = _money((cfg.get("connect_monthly_budget_usd") or {}).get(provider))
        spent_usd, _ = self._monthly_spend(provider, ts)
        if spent_usd + cost > limit_usd + 1e-9:
            raise SpendingLimitExceededError(
                f"Blocked paid notification on '{provider}': estimated cost (${cost:.4f}) "
                f"would exceed monthly budget (${limit_usd:.2f}; spent ${spent_usd:.4f}). "
                "JARVIS never purchases credits or raises budgets automatically."
            )
        self._db.execute(
            """INSERT INTO monthly_spend(month_key, provider, spent_usd, message_count)
               VALUES (?, ?, ?, 1)
               ON CONFLICT(month_key, provider) DO UPDATE
               SET spent_usd = spent_usd + excluded.spent_usd,
                   message_count = message_count + 1""",
            (_month_key(ts), provider, cost),
        )

    def _finish_send(self, sent: dict[str, Any], provider: str, status: str, detail: str, attempts: int, cost: float, ts: float) -> dict[str, Any]:
        """Record the result. The reservation is returned only when the message was certainly not sent."""
        ok = status in ("accepted", "delivered")
        kept = cost if status != "failed" else 0.0
        detail = secure.redact(detail)[:240]
        with self._transaction():
            if cost > 0.0 and not kept:
                self._db.execute(
                    """UPDATE monthly_spend SET spent_usd = MAX(0.0, spent_usd - ?),
                              message_count = MAX(0, message_count - 1)
                       WHERE month_key=? AND provider=?""",
                    (cost, _month_key(ts), provider),
                )
            self._db.execute(
                "UPDATE delivery_history SET status=?, detail=?, attempts=?, cost_usd=? WHERE id=?",
                (status, detail, attempts, kept, sent["id"]),
            )
            if ok:
                self._db.execute(
                    "UPDATE provider_health SET consecutive_failures=0, circuit_open_until=0, last_success_at=? WHERE provider=?",
                    (_now_iso(), provider),
                )
            else:
                self._db.execute(
                    """UPDATE provider_health SET consecutive_failures = consecutive_failures + 1,
                              circuit_open_until = CASE WHEN consecutive_failures + 1 >= 3 THEN ? ELSE 0 END
                       WHERE provider=?""",
                    (ts + 1800, provider),
                )
        return {**sent, "status": status, "detail": detail, "attempts": attempts, "cost_usd": round(kept, 4)}

    # -----------------------------------------------------------------------
    # Live Test Approval
    # -----------------------------------------------------------------------

    def _provider_settings(self, cfg: dict[str, Any], provider: str, metadata: dict[str, Any]) -> dict[str, str]:
        """Read every setting that decides where a message goes and who sends it."""
        def need(names: dict[str, str], message: str) -> dict[str, str]:
            values = {k: str(self._get_secret(v, "") or "").strip() for k, v in names.items()}
            if not all(values.values()):
                raise PermissionError(message)
            return values

        if provider == "whatsapp_cloud":
            out = need({"token": "whatsapp_cloud_token"}, "WhatsApp Business Cloud API credentials are not configured in encrypted storage.")
            out["phone_id"] = str(self._get_secret("whatsapp_phone_number_id", "") or cfg.get("connect_whatsapp_phone_number_id") or "").strip()
            if not out["phone_id"]:
                raise PermissionError("WhatsApp Business Cloud API credentials are not configured in encrypted storage.")
            if not re.fullmatch(r"\d{6,24}", out["phone_id"]):
                raise ValueError("Invalid WhatsApp Business phone_number_id.")
            out["template"] = str(metadata.get("template_name") or cfg.get("connect_whatsapp_template") or "jarvis_alert").strip()[:64]
            return out
        if provider == "ntfy_authenticated":
            out = need({"token": "ntfy_access_token"}, "Authenticated ntfy access token is missing from encrypted storage.")
            out["server"] = str(cfg.get("connect_ntfy_server_url") or "").strip()
            return out
        if provider == "telegram_bot":
            return need({"token": "telegram_bot_token"}, "Telegram Bot API token is missing from encrypted storage.")
        if provider == "approved_email":
            out = need({"user": "smtp_user", "password": "smtp_password"}, "Approved email SMTP credentials are not configured in encrypted storage.")
            out["host"] = str(self._get_secret("smtp_host", "") or "smtp.gmail.com").strip()
            return out
        if provider == "authorized_sms":
            out = need({"sid": "twilio_account_sid", "token": "twilio_auth_token", "from": "twilio_from_number"},
                       "Authorized SMS (Twilio) credentials are not configured in encrypted storage.")
            if not re.fullmatch(r"AC[0-9a-fA-F]{32}", out["sid"]):
                raise ValueError("Invalid Twilio Account SID format.")
            return out
        raise ValueError(f"Unsupported notification provider '{provider}'.")

    @staticmethod
    def _approval_fingerprint(salt: str, provider: str, destination: str, metadata: dict[str, Any], settings: dict[str, str]) -> str:
        """Identify the exact recipient and provider setup. Scrypt keeps stored values from exposing a password."""
        data = json.dumps([provider, destination, metadata, settings], sort_keys=True).encode("utf-8")
        return hashlib.scrypt(data, salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32).hex()

    def _approval_is_current(self, row: tuple, settings: dict[str, str]) -> bool:
        """row is (provider, destination, metadata_json, live_test_succeeded, approval_salt, approval_fingerprint)."""
        provider, dest, meta_json, tested, salt, stored = row
        if not tested or not salt or not stored:
            return False
        return hmac.compare_digest(
            stored, self._approval_fingerprint(salt, provider, dest, json.loads(meta_json or "{}"), settings)
        )

    def confirm_live_test(self, cfg: dict[str, Any], recipient_id: str, code: str, *, now: float | None = None) -> dict[str, Any]:
        """Approve a recipient after the owner types the code that arrived at that destination."""
        if cfg.get("lockdown"):
            raise PermissionError("Cannot confirm a live test while Lockdown is active.")
        ts = time.time() if now is None else float(now)
        error = ""
        with self._transaction():
            row = self._db.execute(
                """SELECT provider, destination, metadata_json, verified, revoked, test_code_hash, test_code_expires,
                          test_code_attempts, test_salt, test_fingerprint
                   FROM verified_recipients WHERE id=?""",
                (recipient_id,),
            ).fetchone()
            if not row:
                raise ValueError("Recipient not found.")
            prov, dest, meta_json, verified, revoked, code_hash, expires, tries, salt, fingerprint = row
            if revoked or not verified:
                raise PermissionError("Recipient is unverified or revoked.")
            if not code_hash or ts > float(expires) or int(tries) >= LIVE_TEST_MAX_CODE_ATTEMPTS:
                raise PermissionError("No live test is waiting for a code. Send a new live test.")
            metadata = json.loads(meta_json or "{}")
            settings = self._provider_settings(cfg, prov, metadata)
            if not hmac.compare_digest(fingerprint, self._approval_fingerprint(salt, prov, dest, metadata, settings)):
                raise PermissionError("Settings changed after the live test was sent. Send a new live test.")
            given = hashlib.sha256(f"{salt}:{str(code or '').strip()}".encode("utf-8")).hexdigest()
            if not hmac.compare_digest(code_hash, given):
                # Saved before raising, so wrong guesses are always counted.
                self._db.execute("UPDATE verified_recipients SET test_code_attempts=test_code_attempts+1 WHERE id=?", (recipient_id,))
                error = "That code does not match the live test message."
            else:
                self._db.execute(
                    """UPDATE verified_recipients SET live_test_succeeded=1, approval_salt=test_salt,
                              approval_fingerprint=test_fingerprint, test_code_hash='', test_fingerprint='' WHERE id=?""",
                    (recipient_id,),
                )
        if error:
            secure.audit("connect_live_test_code_failed", {"id": recipient_id})
            raise PermissionError(error)
        secure.audit("connect_live_test_confirmed", {"id": recipient_id, "provider": prov})
        return {"id": recipient_id, "provider": prov, "live_test_succeeded": True}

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
        commit: bool = True,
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
            if commit:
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
                    ["notify-send", "--", payload["title"][:80], payload["body"][:200]],
                    timeout=3, capture_output=True, check=False,
                )
            except OSError:
                pass
        return "delivered", "Recorded locally for JARVIS desktop HUD."

    def _post(self, req: urllib.request.Request, cfg: dict[str, Any], purpose: str, secret_values: list[str]) -> bytes:
        """Make one request. Errors say whether the message was certainly not sent, or may have been."""
        try:
            with self._http_opener(req, cfg, timeout=12, purpose=purpose, allow_redirects=False) as resp:
                return resp.read(16_384)
        except Exception as exc:
            raise _http_failure(exc, secret_values) from None

    def _post_json(self, req: urllib.request.Request, cfg: dict[str, Any], purpose: str, secret_values: list[str]) -> dict[str, Any]:
        raw = self._post(req, cfg, purpose, secret_values)
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            raise DeliveryUnknownError("The provider sent an unreadable reply. The message may have been sent.")
        return parsed

    def _deliver_whatsapp_cloud(self, cfg: dict[str, Any], settings: dict[str, str], dest: str, title: str, body: str) -> tuple[str, str]:
        token = settings["token"]
        payload = {
            "messaging_product": "whatsapp",
            "to": dest.lstrip("+"),
            "type": "template",
            "template": {
                "name": settings["template"],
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
            f"https://graph.facebook.com/v21.0/{settings['phone_id']}/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        if self._post_json(req, cfg, "connect_whatsapp", [token]).get("messages"):
            return "accepted", "Accepted by WhatsApp Business Cloud API (delivery confirmation is asynchronous)."
        raise DeliveryUnknownError("WhatsApp replied without a message ID. The message may have been sent.")

    def _deliver_ntfy(self, cfg: dict[str, Any], settings: dict[str, str], dest: str, title: str, body: str, priority: str) -> tuple[str, str]:
        token = settings["token"]
        prio_map = {"critical": "5", "high": "4", "normal": "3", "daily_summary": "2", "silent_log": "1"}
        header_title = title[:90]
        if not header_title.isascii():
            # HTTP headers are not UTF-8. ntfy reads this standard encoding.
            header_title = f"=?UTF-8?B?{base64.b64encode(header_title.encode('utf-8')).decode('ascii')}?="
        req = urllib.request.Request(
            dest,
            data=body.encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Title": header_title,
                "Priority": prio_map.get(priority, "3"),
                "Tags": "shield",
            },
            method="POST",
        )
        self._post(req, cfg, "connect_ntfy", [token])
        return "accepted", "Accepted by authenticated private ntfy server."

    def _deliver_telegram(self, cfg: dict[str, Any], settings: dict[str, str], dest: str, title: str, body: str) -> tuple[str, str]:
        token = settings["token"]
        payload = {
            "chat_id": dest,
            "text": f"{title}\n\n{body}",
            "disable_web_page_preview": True,
        }
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        reply = self._post_json(req, cfg, "connect_telegram", [token])
        if reply.get("ok") is True:
            return "delivered", "Delivered via official Telegram Bot API (outbound only)."
        if reply.get("ok") is False:
            raise NotSentError("Telegram Bot API refused the message (ok=false).")
        raise DeliveryUnknownError("Telegram sent an unexpected reply. The message may have been sent.")

    def _deliver_approved_email(self, cfg: dict[str, Any], settings: dict[str, str], dest: str, title: str, body: str) -> tuple[str, str]:
        user, pw = settings["user"], settings["password"]
        submitted = False
        try:
            if self._smtp_sender is not None:
                submitted = True
                self._smtp_sender(cfg, dest, title, body)
                return "accepted", "Accepted by approved SMTP email server."
            host = net.check_smtp(settings["host"], cfg)
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = user, dest, f"[JARVIS] {title}"
            msg.set_content(body)
            with smtplib.SMTP_SSL(host, 465, context=ssl.create_default_context(), timeout=15) as server:
                server.login(user, pw)
                submitted = True
                server.send_message(msg)
            return "accepted", "Accepted by approved SMTP TLS server."
        except Exception as exc:
            raise _smtp_failure(exc, [pw], submitted=submitted) from None

    def _deliver_authorized_sms(self, cfg: dict[str, Any], settings: dict[str, str], dest: str, title: str, body: str) -> tuple[str, str]:
        sid, tok = settings["sid"], settings["token"]
        form = urllib.parse.urlencode(
            {"To": dest, "From": settings["from"], "Body": single_segment_sms(f"JARVIS: {title} - {body}")}
        ).encode("utf-8")
        auth = base64.b64encode(f"{sid}:{tok}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            data=form,
            headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        if self._post_json(req, cfg, "connect_sms", [tok, auth]).get("sid"):
            return "accepted", "Accepted by authorized SMS provider (delivery is asynchronous)."
        raise DeliveryUnknownError("The SMS provider replied without a message ID. The message may have been sent.")

    def _deliver(self, prov: str, cfg: dict[str, Any], settings: dict[str, str], dest: str, title: str, body: str, priority: str) -> tuple[str, str]:
        if prov == "whatsapp_cloud":
            return self._deliver_whatsapp_cloud(cfg, settings, dest, title, body)
        if prov == "ntfy_authenticated":
            return self._deliver_ntfy(cfg, settings, dest, title, body, priority)
        if prov == "telegram_bot":
            return self._deliver_telegram(cfg, settings, dest, title, body)
        if prov == "approved_email":
            return self._deliver_approved_email(cfg, settings, dest, title, body)
        if prov == "authorized_sms":
            return self._deliver_authorized_sms(cfg, settings, dest, title, body)
        raise NotSentError(f"Unsupported notification provider '{prov}'.")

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

        recipient_id = str(recipient_id or "")[:64]

        # Clean the text before anything can store, log, return, or send it
        san = (
            sanitize_external_notification(asst, title, body)
            if spec["external"]
            else sanitize_local_notification(title, body)
        )
        dedup_hash = hashlib.sha256(
            f"{asst}|{prio}|{prov}|{recipient_id}|{san['title'].lower()}|{san['body'].lower()}".encode("utf-8")
        ).hexdigest()

        def record(status: str, detail: str, *, attempts: int = 0, commit: bool = True, **changes: Any) -> dict[str, Any]:
            row = {
                "ts": ts, "assistant": asst, "priority": prio, "provider": prov, "recipient_id": recipient_id,
                "masked_destination": "", "title": san["title"], "body": san["body"], "redacted": san["redacted"],
                "dedup_hash": dedup_hash, "cost_usd": 0.0, "is_test": is_test, **changes,
            }
            return self._record_delivery(status=status, detail=detail, attempts=attempts, commit=commit, **row)

        # Assistant permission (allowed unless the owner muted it)
        if (cfg.get("connect_enabled_assistants") or {}).get(asst) is False:
            return record("blocked_policy", f"Notifications disabled for assistant '{asst}'.",
                          body="[Blocked]", redacted=True, dedup_hash="")

        # Silent logging priority -> local history only, never external
        if prio == "silent_log":
            return record("delivered", "Silent log recorded locally; no external push sent.", attempts=1,
                          provider="local_desktop", recipient_id="", masked_destination="local-log")

        dedup_win = int(cfg.get("connect_dedup_window_seconds", 900))
        duplicate = f"Duplicate notification suppressed within {dedup_win}s window."
        quiet = (
            not is_test
            and self._in_quiet_hours(cfg, hour=hour_override)
            and not (prio == "critical" and bool(cfg.get("connect_quiet_hours_allow_critical", True)))
        )
        quiet_detail = "Held during quiet hours. It stays in the delivery history and is not sent later."

        # Local desktop delivery path
        if not spec["external"]:
            if not is_test and self._is_duplicate(dedup_hash, dedup_win, ts):
                return record("suppressed_duplicate", duplicate)
            if quiet:
                return record("deferred_quiet_hours", quiet_detail)
            st, detail = self._deliver_local_desktop({"assistant": asst, "priority": prio, "title": san["title"], "body": san["body"]})
            return record(st, detail, attempts=1, recipient_id="local", masked_destination="local-desktop")

        # ---------------- External Provider Security Gates ----------------
        # 1. Global external notifications toggle (disabled by default)
        if not cfg.get("connect_external_enabled", False):
            raise PermissionError("External notifications are disabled. Enable them explicitly in JARVIS Connect settings.")
        # 2. Per-provider explicit opt-in
        if not (cfg.get("connect_enabled_providers") or {}).get(prov, False):
            raise PermissionError(f"Notification provider '{prov}' is disabled by default; enable it explicitly first.")
        # 3. Offline Mode gate
        if not cfg.get("allow_internet_tools", False):
            raise PermissionError("Offline Mode is active; external notifications are blocked.")
        # 4. Lockdown gate
        if cfg.get("lockdown", False):
            raise PermissionError("JARVIS Lockdown is active; unauthorized external communications are blocked.")
        # 5. Manually approved test gate
        if is_test and manual_approval is not True:
            raise PermissionError("Test notifications require explicit manual owner approval.")

        # 6. Owner-approved, verified recipient gate
        if not recipient_id:
            raise PermissionError("A verified owner-approved recipient_id is required for external notifications.")
        recipient_sql = """SELECT provider, destination, masked_destination, metadata_json, owner_approved, verified, revoked,
                                  live_test_succeeded, approval_salt, approval_fingerprint
                           FROM verified_recipients WHERE id=?"""
        with self._lock:
            rrow = self._db.execute(recipient_sql, (recipient_id,)).fetchone()
        if not rrow:
            raise PermissionError("Recipient is not registered; unauthorized recipients are blocked.")
        r_prov, dest, masked, meta_json, owner_ok, verified_ok, revoked, tested, salt, fingerprint = rrow
        if r_prov != prov:
            raise PermissionError("Recipient does not match the selected notification provider.")
        if revoked or not owner_ok or not verified_ok:
            raise PermissionError("Recipient is unverified, unapproved, or revoked; external delivery blocked.")
        metadata = json.loads(meta_json or "{}")
        # Re-validate private destination at send time (defense in depth)
        validate_private_destination(prov, dest, metadata=metadata)

        # 7. Confirmed live test gate. These settings are also the ones used to send, so they cannot change in between.
        settings = self._provider_settings(cfg, prov, metadata)
        out_title, out_body = san["title"], san["body"]
        if is_test:
            code = f"{secrets.randbelow(900000) + 100000}"
            test_salt = secrets.token_hex(16)
            test_fingerprint = self._approval_fingerprint(test_salt, prov, dest, metadata, settings)
            out_title, out_body = f"Test code {code}", "Enter this code in JARVIS Connect to approve this destination."
            # The code is never stored or returned, so only someone who received the message can confirm it.
            san = {**san, "title": "JARVIS Connect live test", "body": "Live test sent with a one-time code."}
        elif not self._approval_is_current((prov, dest, meta_json, tested, salt, fingerprint), settings):
            raise LiveTestRequiredError(
                "This recipient has no confirmed live test for its current settings. "
                "Send a live test and enter the code it delivers."
            )

        if quiet:
            return record("deferred_quiet_hours", quiet_detail)

        est_cost = self._message_cost(cfg, prov, dest)
        max_per_hour = max(1, min(int(cfg.get("connect_rate_limit_per_hour", 20)), 200))

        # 8. One transaction checks every limit and claims this send, so simultaneous sends cannot pass together.
        try:
            with self._transaction():
                if self._db.execute(recipient_sql, (recipient_id,)).fetchone() != rrow:
                    raise PermissionError("Recipient changed while this notification was being prepared; external delivery blocked.")
                paused = self._db.execute(
                    "SELECT 1 FROM provider_health WHERE provider=? AND circuit_open_until>?", (prov, ts)
                ).fetchone()
                if paused:
                    raise PermissionError(
                        f"Provider '{prov}' is temporarily paused by failure circuit breaker to prevent runaway retries/costs."
                    )
                if not is_test and self._is_duplicate(dedup_hash, dedup_win, ts):
                    return record("suppressed_duplicate", duplicate, commit=False)
                recent = self._db.execute(
                    """SELECT COUNT(*) FROM delivery_history WHERE provider=? AND ts>?
                       AND status IN ('queued', 'accepted', 'delivered', 'failed', 'unverified')""",
                    (prov, ts - 3600),
                ).fetchone()[0]
                if recent >= max_per_hour:
                    raise PermissionError(f"Rate limit exceeded for '{prov}' ({max_per_hour}/hour).")
                self._reserve_spend(cfg, prov, est_cost, ts)
                if is_test:
                    self._db.execute(
                        """UPDATE verified_recipients SET test_code_hash=?, test_code_expires=?, test_code_attempts=0,
                                  test_salt=?, test_fingerprint=? WHERE id=?""",
                        (hashlib.sha256(f"{test_salt}:{code}".encode("utf-8")).hexdigest(),
                         ts + LIVE_TEST_CODE_TTL_SECONDS, test_salt, test_fingerprint, recipient_id),
                    )
                sent = record("queued", "Sending.", masked_destination=masked, cost_usd=est_cost, commit=False)
        except SpendingLimitExceededError:
            secure.audit("connect_budget_blocked", {"provider": prov, "assistant": asst})
            raise

        # 9. Retry only when the connection was never made. Repeating anything else could send and charge twice.
        attempts = 0
        retries = max(0, min(int(max_retries), 2))
        while True:
            attempts += 1
            try:
                status, detail = self._deliver(prov, cfg, settings, dest, out_title, out_body, prio)
            except NotSentError as exc:
                if exc.retryable and attempts <= retries:
                    continue
                status, detail = "failed", str(exc)
            except DeliveryUnknownError as exc:
                status, detail = "unverified", str(exc)
            except Exception as exc:
                status, detail = "unverified", _safe_error_text(exc, list(settings.values()))
            break

        result = self._finish_send(sent, prov, status, detail, attempts, est_cost, ts)
        secure.audit(
            "connect_notification_sent" if status in ("accepted", "delivered") else "connect_notification_failed",
            {"assistant": asst, "provider": prov, "priority": prio, "status": status, "redacted": san["redacted"]},
        )
        return result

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
                                    }
                for r in self._db.execute(
                    "SELECT provider, consecutive_failures, circuit_open_until, last_success_at FROM provider_health"
                ).fetchall()
            }
        recipients = self.list_recipients(cfg)
        tested = {"local_desktop"} | {r["provider"] for r in recipients if r["live_test_succeeded"]}
        providers_view = []
        for pid, meta in PROVIDER_CATALOG.items():
            spent, cnt = self._monthly_spend(pid)
            h = hrows.get(pid, {})
            providers_view.append({
                "id": pid,
                **meta,
                "enabled": True if pid == "local_desktop" else bool(cfg.get("connect_external_enabled") and enabled_provs.get(pid, False)),
                "monthly_budget_usd": 0.0 if not meta["requires_payment"] else _money(budgets.get(pid)),
                "spent_this_month_usd": round(spent, 4),
                "messages_this_month": cnt,
                "live_test_verified": pid in tested,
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
            "recipients": recipients,
            "history": self.delivery_history(30),
            "honesty_notice": (
                "Local notifications work offline immediately. External providers remain unverified "
                "until the owner configures credentials, verifies a recipient, and confirms the code from a real test message."
            ),
        }
