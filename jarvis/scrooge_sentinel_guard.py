"""Scrooge Sentinel Guard: pre-delivery security, PII, metadata, IP, and malware sanitization."""
from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from . import memory, scrooge_fraud, secure, sentinel

_CREDENTIAL_RE = re.compile(
    r"(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
    re.I,
)
_INTERNAL_PATH_RE = re.compile(
    r"(?:/home/[A-Za-z0-9_.-]+/[^\s\"']*|[A-Za-z]:\\Users\\[^\s\"']+|%APPDATA%\\[^\s\"']+)",
    re.I,
)
_CONFIDENTIAL_RE = re.compile(
    r"(?:\bcivil\s+air\s+patrol\b|\bcapr\b|\bconfidential\s+record\b|\brestricted\s+university\b)",
    re.I,
)
_IMPERSONATION_RE = re.compile(
    r"(?:\bimpersonat\w+\s+customer\b|\bfake\s+endorsement\b|\bunauthorized\s+trademark\b)",
    re.I,
)


def inspect_and_sanitize_deliverable(
    cfg: dict[str, Any],
    *,
    text_content: str = "",
    file_path: str | Path | None = None,
    provenance_note: str = "",
) -> dict[str, Any]:
    """Run Sentinel pre-delivery checks and strip sensitive metadata/internal paths."""
    posture = sentinel.audit_posture(cfg)
    findings: list[str] = []

    if file_path is not None:
        att = scrooge_fraud.inspect_attachment(file_path)
        if att["dangerous"]:
            findings.append(f"malicious_or_macro_file: {att['reason']}")

    raw = str(text_content or "")
    if _CREDENTIAL_RE.search(raw):
        findings.append("credential_exposure_detected")
    if memory.redact(raw) != raw:
        findings.append("pii_or_secret_detected")
    if _CONFIDENTIAL_RE.search(raw):
        findings.append("confidential_or_restricted_record_detected")
    if _IMPERSONATION_RE.search(raw):
        findings.append("customer_impersonation_or_unauthorized_ip")
    if _INTERNAL_PATH_RE.search(raw):
        findings.append("internal_path_exposed")

    fraud = scrooge_fraud.scan_opportunity_fraud(raw)
    if fraud["flagged"]:
        findings.append(f"suspicious_payment_or_fraud: {[w['code'] for w in fraud['warnings']]}")

    sanitized = _INTERNAL_PATH_RE.sub("[local-path-redacted]", memory.redact(raw))
    blocked = any(
        f.startswith(("credential_exposure", "confidential_or_restricted", "malicious_or_macro", "customer_impersonation", "suspicious_payment"))
        for f in findings
    )
    if blocked:
        secure.audit("scrooge_sentinel_delivery_blocked", {"findings": findings[:5]})

    return {
        "cleared": not blocked and len(findings) == 0,
        "blocked": blocked,
        "findings": findings,
        "sanitized_text": sanitized,
        "provenance_preserved": bool(provenance_note),
        "sentinel_checks": len(posture.get("checks", [])),
    }


def strip_image_metadata(image_bytes: bytes) -> bytes:
    """Return the same picture without EXIF, text, colour profile, or other embedded data.

    Pixels, palette, transparency, and the visible orientation stay. Still PNG, JPEG, and WEBP images only.
    """
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(image_bytes)) as source:
        kind = source.format
        if kind not in ("PNG", "JPEG", "WEBP"):
            raise ValueError("Only PNG, JPEG, and WEBP images can be cleaned.")
        if getattr(source, "n_frames", 1) > 1:
            raise ValueError("Animated images cannot be cleaned. Export a still image.")
        source.load()
        # The orientation is part of the metadata, so turn the pixels before it is removed.
        img = ImageOps.exif_transpose(source)
        clean = Image.frombytes(img.mode, img.size, img.tobytes())
        options: dict[str, Any] = {} if kind == "PNG" else {"quality": 95}
        if img.mode == "P":
            clean.putpalette(img.getpalette("RGB"), "RGB")
            if img.palette.mode == "RGBA":  # Since Pillow 13.1, the palette itself holds the transparency.
                options["transparency"] = bytes(img.getpalette("RGBA")[3::4])
        if kind == "PNG" and source.info.get("transparency") is not None:
            options["transparency"] = source.info["transparency"]
        out = io.BytesIO()
        clean.save(out, format=kind, **options)
        return out.getvalue()
