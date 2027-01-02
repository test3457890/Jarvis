"""Scrooge Contract Manager: automated clause extraction, risk flagging, and human-review enforcement.

- Treats all contract text as untrusted data.
- Clearly distinguishes automated observations from legal conclusions.
- Scrooge must never sign contracts or represent itself as the owner.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
from typing import Any

from . import domains, scrooge_fraud, scrooge_risk, secure

_CLAUSE_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("payment_terms", re.compile(r"(?:net\s+\d+|payment\s+due|milestone|escrow|upon\s+completion)", re.I), "Payment terms clause"),
    ("deliverables", re.compile(r"(?:deliverables?|scope\s+of\s+work|final\s+files?)", re.I), "Deliverables / scope clause"),
    ("deadlines", re.compile(r"(?:deadline|due\s+date|delivery\s+date|within\s+\d+\s+days)", re.I), "Deadline / schedule clause"),
    ("revisions", re.compile(r"(?:unlimited\s+revisions?|revisions?\s+included|round\s+of\s+revisions?)", re.I), "Revision terms (check for unlimited revisions)"),
    ("ip_ownership", re.compile(r"(?:work\s+for\s+hire|intellectual\s+property|assign\s+all\s+rights|background\s+ip)", re.I), "Intellectual property ownership clause"),
    ("confidentiality", re.compile(r"(?:confidential|non-?disclosure|nda\b|proprietary\s+information)", re.I), "Confidentiality / NDA clause"),
    ("ai_restrictions", re.compile(r"(?:no\s+ai|ai[-_\s]?generated|artificial\s+intelligence|machine\s+learning)", re.I), "AI-use restriction or disclosure clause"),
    ("exclusivity", re.compile(r"(?:exclusiv\w+|non-?compete|solicit)", re.I), "Exclusivity / non-compete clause"),
    ("cancellation_refund", re.compile(r"(?:terminat\w+|cancel\w+|refund|chargeback)", re.I), "Cancellation / refund clause"),
    ("liability_risk", re.compile(r"(?:unlimited\s+liability|indemnif\w+|hold\s+harmless|consequential\s+damages)", re.I), "Liability / indemnification risk"),
    ("unfunded_commitment", re.compile(r"(?:bear\s+all\s+expenses|prepay\s+third[-_\s]?party|minimum\s+spend)", re.I), "Potential unfunded commitment"),
]


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_contracts (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                counterparty TEXT NOT NULL,
                observations_json TEXT NOT NULL,
                warnings_json TEXT NOT NULL,
                human_review_required INTEGER NOT NULL DEFAULT 1,
                signed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def review_contract(
    mem,
    cfg: dict[str, Any],
    *,
    title: str,
    counterparty: str,
    contract_text: str,
) -> dict[str, Any]:
    """Extract contract observations and flag risky clauses without signing or giving legal advice."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    text = str(contract_text or "")
    inj = scrooge_risk.scan_untrusted_text(text, source="contract")
    fraud = scrooge_fraud.scan_opportunity_fraud(text)

    observations: list[dict[str, str]] = []
    warnings: list[str] = [w["detail"] for w in fraud["warnings"]]
    if inj["injection_detected"]:
        warnings.append("Prompt injection pattern detected inside contract text.")

    for key, pat, label in _CLAUSE_PATTERNS:
        m = pat.search(text)
        if m:
            start = max(0, m.start() - 40)
            end = min(len(text), m.end() + 80)
            excerpt = text[start:end].replace("\n", " ").strip()
            observations.append({"clause": key, "label": label, "excerpt": excerpt})
            if key in ("liability_risk", "exclusivity", "unfunded_commitment") or "unlimited revisions" in excerpt.lower():
                warnings.append(f"Review required for {label}: '{excerpt[:80]}'")

    cid = f"ctr-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_contracts
               (id, title, counterparty, observations_json, warnings_json, human_review_required, signed, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (cid, str(title)[:140], str(counterparty)[:120], json.dumps(observations), json.dumps(warnings), 1, 0, now),
        )
    return {
        "id": cid,
        "observations": observations,
        "warnings": warnings,
        "human_review_required": True,
        "signed": False,
        "disclaimer": "Automated observations only, not legal conclusions or legal advice. Human review required.",
    }


def sign_contract(*args, **kwargs):
    secure.audit("scrooge_contract_sign_blocked", {})
    raise PermissionError("Scrooge must never sign contracts or represent itself as the owner.")
