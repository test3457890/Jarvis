"""Scrooge Intelligence Verification: source validation, syndication deduplication, fake news & SSRF defense."""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import re
import secrets
import urllib.parse
from typing import Any

from . import secure

PRIMARY_SOURCE_TYPES = frozenset({
    "regulatory_filing",
    "official_company_announcement",
    "government_release",
    "exchange_notice",
    "audited_financial_statement",
})

_FAKE_NEWS_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("pump_and_dump", re.compile(r"\b(?:100x\s+guaranteed|buy\s+now\s+before\s+halt|secret\s+insider\s+buyout)\b", re.I), "Pump-and-dump / manipulation language"),
    ("sponsored_undisclosed", re.compile(r"\b(?:paid\s+promotion|sponsored\s+article\s+not\s+disclosed|compensated\s+to\s+publish)\b", re.I), "Undisclosed sponsored content"),
    ("unverified_rumor", re.compile(r"\b(?:unverified\s+acquisition\s+rumor|anonymous\s+sources\s+claim\s+bankruptcy)\b", re.I), "Unverified acquisition or bankruptcy rumor"),
    ("deepfake_or_spoof", re.compile(r"\b(?:deepfake\s+ceo|spoofed\s+investor\s+relations|fake\s+sec\s+filing)\b", re.I), "Spoofed/deepfake announcement indicator"),
]


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_verified_claims (
                id TEXT PRIMARY KEY,
                claim_text TEXT NOT NULL,
                upstream_hash TEXT NOT NULL,
                original_source TEXT NOT NULL,
                author_or_issuer TEXT NOT NULL,
                source_type TEXT NOT NULL,
                publication_date TEXT NOT NULL,
                event_date TEXT NOT NULL,
                retrieval_date TEXT NOT NULL,
                canonical_url TEXT NOT NULL,
                corroborating_sources_count INTEGER NOT NULL DEFAULT 1,
                retracted INTEGER NOT NULL DEFAULT 0,
                conflict_of_interest TEXT NOT NULL DEFAULT '',
                verification_status TEXT NOT NULL,
                flags_json TEXT NOT NULL DEFAULT '[]'
            );
            """
        )
        mem.db.commit()


def validate_external_research_url(url: str) -> dict[str, Any]:
    """Enforce HTTPS, block loopback/private/link-local/SSRF targets, and reject embedded credentials."""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except ValueError as exc:
        raise PermissionError("Malformed URL.") from exc
    if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise PermissionError("External research URLs must use HTTPS without embedded credentials.")
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local") or host.endswith(".internal"):
        raise PermissionError(f"SSRF protection blocked internal host '{host}'.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise PermissionError(f"SSRF protection blocked non-public IP '{host}'.")
    except ValueError:
        pass
    return {"valid": True, "host": host, "url": parsed.geturl()}


def verify_financial_claim(
    mem,
    *,
    claim_text: str,
    original_source: str,
    author_or_issuer: str,
    source_type: str,
    publication_date: str,
    event_date: str,
    canonical_url: str,
    upstream_source: str = "",
    corroborating_sources: list[dict[str, str]] | None = None,
    retracted: bool = False,
    conflict_of_interest: str = "",
    contradictory: bool = False,
    is_ai_summary_only: bool = False,
) -> dict[str, Any]:
    """Independently verify external financial claims, deduplicating syndicated copies."""
    init_db(mem)
    validate_external_research_url(canonical_url)

    flags: list[str] = []
    for code, pat, desc in _FAKE_NEWS_PATTERNS:
        if pat.search(claim_text or ""):
            flags.append(f"{code}: {desc}")

    if is_ai_summary_only:
        flags.append("ai_summary_not_primary_evidence")
    if retracted:
        flags.append("source_retracted")
    if contradictory:
        flags.append("contradictory_sources_require_review")
    if conflict_of_interest:
        flags.append(f"conflict_of_interest: {conflict_of_interest[:80]}")

    # Deduplicate syndicated articles by upstream source + normalized claim
    norm_upstream = (upstream_source or original_source).strip().lower()
    upstream_hash = hashlib.sha256(f"{norm_upstream}|{claim_text.strip().lower()[:200]}".encode("utf-8")).hexdigest()[:24]

    unique_upstreams = {norm_upstream}
    for c in corroborating_sources or []:
        up = str(c.get("upstream_source") or c.get("source") or "").strip().lower()
        if up:
            unique_upstreams.add(up)

    is_primary = source_type in PRIMARY_SOURCE_TYPES
    independent_count = len(unique_upstreams)

    if retracted or any("pump_and_dump" in f or "deepfake" in f for f in flags):
        status = "manipulated"
    elif contradictory:
        status = "disputed"
    elif is_ai_summary_only or flags or (not is_primary and independent_count < 2):
        status = "unverified"
    else:
        status = "verified"

    cid = f"clm-{secrets.token_hex(5)}"
    ret_date = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    import json
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_verified_claims
               (id, claim_text, upstream_hash, original_source, author_or_issuer, source_type,
                publication_date, event_date, retrieval_date, canonical_url,
                corroborating_sources_count, retracted, conflict_of_interest, verification_status, flags_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                cid,
                claim_text[:600],
                upstream_hash,
                original_source[:120],
                author_or_issuer[:120],
                source_type[:60],
                publication_date[:30],
                event_date[:30],
                ret_date,
                canonical_url[:300],
                independent_count,
                int(bool(retracted)),
                conflict_of_interest[:160],
                status,
                json.dumps(flags),
            ),
        )
    if status != "verified":
        secure.audit("scrooge_claim_not_verified", {"id": cid, "status": status, "flags": flags[:4]})
    return {
        "id": cid,
        "verification_status": status,
        "independent_sources": independent_count,
        "is_primary_source": is_primary,
        "flags": flags,
        "action_permitted": status == "verified",
    }
