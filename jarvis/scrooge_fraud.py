"""Scrooge Fraud Prevention: deterministic scam, phishing, attachment, and contract checks.

Protects the owner against:
- Fake freelance listings, advance-fee scams, fake checks, overpayment scams
- Payment redirection / off-platform payment requests, cryptocurrency scams
- Identity theft, phishing, suspicious domains, unverified payment processors
- Malicious attachments / macro-enabled documents / executable payloads
- Suspicious contracts and money mule recruitment

Never automatically opens executables or enables macros.
Never transmits client or financial data to external reputation services without authorization.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any

from . import config, secure

DANGEROUS_EXTENSIONS = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
    ".scr", ".pif", ".msi", ".msp", ".com", ".hta", ".cpl", ".dll", ".sys",
    ".docm", ".xlsm", ".pptm", ".dotm", ".xltm", ".potm", ".jar", ".lnk",
})

_SCAM_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("advance_fee", re.compile(r"\b(?:pay\s+(?:a\s+)?(?:registration|onboarding|training|deposit|verification)\s+fee|send\s+\$?\d+\s+first|upfront\s+fee\s+to\s+unlock)\b", re.I), "Advance-fee scam indicator"),
    ("fake_check", re.compile(r"\b(?:mobile\s+deposit\s+(?:a\s+)?check|e-?check\s+for\s+equipment|buy\s+supplies\s+from\s+(?:our\s+)?vendor)\b", re.I), "Fake check / equipment scam indicator"),
    ("overpayment", re.compile(r"\b(?:sent\s+too\s+much|overpaid|refund\s+the\s+difference|wire\s+back\s+the\s+excess)\b", re.I), "Overpayment scam indicator"),
    ("off_platform", re.compile(r"\b(?:pay\s+outside\s+(?:fiverr|upwork|platform)|move\s+(?:to|payment\s+to)\s+(?:telegram|whatsapp|zelle|venmo|cashapp)|off-?platform\s+payment)\b", re.I), "Off-platform payment redirection"),
    ("crypto_scam", re.compile(r"\b(?:send\s+(?:usdt|btc|eth|crypto)|wallet\s+connect\s+to\s+verify|seed\s+phrase|airdrop\s+claim|guaranteed\s+crypto\s+returns)\b", re.I), "Cryptocurrency payment/wallet scam"),
    ("money_mule", re.compile(r"\b(?:receive\s+funds\s+and\s+forward|process\s+payments\s+through\s+your\s+(?:personal\s+)?bank|keep\s+\d+%\s+commission\s+for\s+forwarding)\b", re.I), "Money mule recruitment indicator"),
    ("identity_theft", re.compile(r"\b(?:send\s+(?:your\s+)?(?:ssn|social\s+security|passport\s+scan|driver'?s\s+license|bank\s+login|routing\s+number)|verify\s+with\s+id\s+and\s+selfie\s+via\s+email)\b", re.I), "Unnecessary PII / identity theft request"),
    ("phishing", re.compile(r"\b(?:account\s+suspended\s+click\s+here|verify\s+your\s+credentials\s+immediately|urgent\s+password\s+reset\s+link)\b", re.I), "Phishing indicator"),
    ("suspicious_contract", re.compile(r"\b(?:unlimited\s+personal\s+liability|irrevocable\s+power\s+of\s+attorney|waive\s+all\s+payment\s+rights)\b", re.I), "Suspicious contract clause"),
    ("unverified_processor", re.compile(r"\b(?:western\s+union|moneygram|gift\s*card\s+payment|itunes\s+card|steam\s+card)\b", re.I), "Unverified or irreversible payment method"),
]

_URL_RE = re.compile(r"https?://([^\s/\"'<>]+)", re.I)
_SUSPICIOUS_TLDS = (".tk", ".ml", ".ga", ".cf", ".gq", ".xyz", ".top", ".zip", ".mov")
_SHORTENERS = frozenset({"bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "rb.gy", "is.gd"})


def scan_opportunity_fraud(
    text: str,
    *,
    source_url: str = "",
    payment_method: str = "",
    requested_pii: list[str] | None = None,
) -> dict[str, Any]:
    """Scan listing text, URL, payment method, and requested PII for fraud indicators."""
    combined = f"{text or ''}\n{payment_method or ''}"
    warnings: list[dict[str, str]] = []

    for code, pat, desc in _SCAM_PATTERNS:
        if pat.search(combined):
            warnings.append({"code": code, "severity": "high", "detail": desc})

    urls = _URL_RE.findall(f"{source_url or ''}\n{text or ''}")
    for host in urls:
        h = host.split(":")[0].lower()
        if h.startswith("xn--"):
            warnings.append({"code": "punycode_domain", "severity": "high", "detail": f"Punycode domain detected: {h}"})
        if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", h):
            warnings.append({"code": "ip_url", "severity": "high", "detail": f"Raw IP URL detected: {h}"})
        if any(h.endswith(tld) for tld in _SUSPICIOUS_TLDS):
            warnings.append({"code": "suspicious_tld", "severity": "medium", "detail": f"Suspicious TLD in domain: {h}"})
        if h in _SHORTENERS:
            warnings.append({"code": "url_shortener", "severity": "medium", "detail": f"Obfuscated URL shortener: {h}"})

    for pii in requested_pii or []:
        pl = str(pii).strip().lower()
        if any(tok in pl for tok in ("ssn", "social security", "passport", "bank password", "pin", "seed phrase", "routing")):
            warnings.append({"code": "excessive_pii", "severity": "high", "detail": f"Unnecessary sensitive PII requested: {pii}"})

    flagged = len(warnings) > 0
    if flagged:
        secure.audit("scrooge_fraud_flagged", {"warnings": [w["code"] for w in warnings], "url": source_url[:120]})
    return {
        "flagged": flagged,
        "risk_level": "high" if any(w["severity"] == "high" for w in warnings) else ("medium" if warnings else "low"),
        "warnings": warnings,
    }


def inspect_attachment(file_path: str | Path) -> dict[str, Any]:
    """Inspect a file path for dangerous executable or macro-enabled extensions without opening it."""
    p = Path(file_path)
    ext = p.suffix.lower()
    dangerous = ext in DANGEROUS_EXTENSIONS
    if dangerous:
        secure.audit("scrooge_dangerous_attachment", {"name": p.name[:120], "ext": ext})
    return {
        "filename": p.name,
        "extension": ext,
        "dangerous": dangerous,
        "auto_open_allowed": False,
        "macros_allowed": False,
        "reason": f"Dangerous or macro-enabled extension '{ext}' blocked." if dangerous else "Extension allowed for static inspection.",
    }


def quarantine_file(file_path: str | Path, *, reason: str = "suspicious_artifact") -> dict[str, Any]:
    """Move a suspicious file into an isolated non-executable quarantine directory."""
    src = Path(file_path).expanduser().resolve()
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(f"File not found for quarantine: {src}")
    qdir = config.APP_DIR / "quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(src.read_bytes()).hexdigest()[:16]
    dest = qdir / f"{digest}_{src.name}.quarantined"
    shutil.move(str(src), str(dest))
    if os.name == "posix":
        try:
            os.chmod(dest, stat.S_IRUSR)
        except OSError:
            pass
    secure.audit("scrooge_file_quarantined", {"original": src.name, "quarantined": dest.name, "reason": reason[:120]})
    return {"quarantined": True, "path": str(dest), "sha256_prefix": digest, "reason": reason}
