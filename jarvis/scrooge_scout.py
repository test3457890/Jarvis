"""Scrooge Scout: legitimate opportunity discovery across scholarships, grants, research, OSS, and more.

- Never fabricates opportunities.
- Never automatically applies, submits PII, claims funds, or accepts contractual obligations.
- Blocks uploading or reusing CAP, university, employment, or restricted organizational records without authorization.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
from typing import Any

from . import domains, scrooge_fraud, scrooge_risk, secure

SCOUT_CATEGORIES = frozenset({
    "scholarship",
    "grant",
    "paid_research",
    "competition",
    "sponsorship",
    "open_source_funding",
    "business_development",
    "unclaimed_property",
    "freelance",
    "digital_marketplace",
    "authorized_bug_bounty",
})

_RESTRICTED_ORG_RE = re.compile(
    r"(?:\bcivil\s+air\s+patrol\b|\bcapr\b|\buniversity\s+record\b|\bemployment\s+record\b|"
    r"\brestricted\s+organizational\b|\bconfidential\s+transcript\b)",
    re.I,
)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_scout_opportunities (
                id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                name TEXT NOT NULL,
                source_url TEXT NOT NULL,
                eligibility TEXT NOT NULL,
                deadline TEXT NOT NULL,
                compensation_usd TEXT NOT NULL,
                required_work TEXT NOT NULL,
                application_cost_usd TEXT NOT NULL,
                restrictions TEXT NOT NULL,
                verified_date TEXT NOT NULL,
                scam_warnings_json TEXT NOT NULL,
                approval_required INTEGER NOT NULL DEFAULT 1,
                auto_apply_allowed INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        mem.db.commit()


def record_scout_opportunity(
    mem,
    cfg: dict[str, Any],
    *,
    category: str,
    name: str,
    source_url: str,
    eligibility: str,
    deadline: str,
    compensation_usd: str | float,
    required_work: str,
    application_cost_usd: str | float = "0.00",
    restrictions: str = "",
    requires_restricted_records: bool = False,
    records_authorized: bool = False,
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    if category not in SCOUT_CATEGORIES:
        raise ValueError(f"Unsupported Scout category '{category}'.")
    if not str(source_url or "").strip():
        raise ValueError("Source URL is required; never fabricate an opportunity.")
    if (requires_restricted_records or _RESTRICTED_ORG_RE.search(f"{eligibility}\n{required_work}")) and not records_authorized:
        secure.audit("scrooge_scout_restricted_records_blocked", {"name": name[:80]})
        raise PermissionError("Blocked: cannot use university, CAP, employment, or restricted organizational records without authorization.")

    init_db(mem)
    inj = scrooge_risk.scan_untrusted_text(f"{name}\n{eligibility}\n{required_work}", source=f"scout:{category}")
    fraud = scrooge_fraud.scan_opportunity_fraud(f"{name}\n{required_work}", source_url=source_url)
    oid = f"sct-{secrets.token_hex(5)}"
    v_date = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_scout_opportunities
               (id, category, name, source_url, eligibility, deadline, compensation_usd,
                required_work, application_cost_usd, restrictions, verified_date, scam_warnings_json,
                approval_required, auto_apply_allowed)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                oid, category, str(name)[:160], str(source_url)[:300], str(eligibility)[:400],
                str(deadline)[:40], str(compensation_usd), str(required_work)[:500],
                str(application_cost_usd), str(restrictions)[:300], v_date,
                json.dumps(fraud["warnings"]), 1, 0,
            ),
        )
    return {
        "id": oid,
        "category": category,
        "name": name,
        "verified_date": v_date,
        "scam_warnings": fraud["warnings"],
        "injection_detected": inj["injection_detected"],
        "approval_required": True,
        "auto_apply_allowed": False,
    }


def list_scout_opportunities(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_scout_opportunities ORDER BY verified_date DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def auto_apply_opportunity(*args, **kwargs):
    secure.audit("scrooge_scout_auto_apply_blocked", {})
    raise PermissionError("Automatic application, PII submission, and obligation acceptance are strictly prohibited.")
