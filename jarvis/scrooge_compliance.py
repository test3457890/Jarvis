"""Scrooge Compliance: authoritative regulatory intelligence and independent compliance gate.

Deterministic policy enforcement:
- Authoritative sources (OFAC, SEC, FINRA, CFTC, IRS, FTC, BIS, FinCEN, ESMA) with freshness checks.
- Sanctions screening considering entities, jurisdictions, ownership, and transaction restrictions.
- The policy is the built-in default or one that the owner signed. See `scrooge_policy`.
- Scrooge AI agents cannot modify compliance policies or override deterministic denials.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from . import scrooge_policy, secure

POLICY_VERSION = "2.0.0"

AUTHORITATIVE_SOURCES: dict[str, dict[str, Any]] = {
    "OFAC": {
        "name": "US Treasury Office of Foreign Assets Control",
        "url": "https://ofac.treasury.gov/",
        "scope": "sanctions, SDN list, sectoral sanctions, 50% rule ownership",
        "applies_to_individual": True,
    },
    "SEC": {
        "name": "US Securities and Exchange Commission",
        "url": "https://www.sec.gov/",
        "scope": "securities registration, insider trading, market manipulation, investment advisers",
        "applies_to_individual": True,
    },
    "FINRA": {
        "name": "Financial Industry Regulatory Authority",
        "url": "https://www.finra.org/",
        "scope": "broker-dealer rules, retail brokerage disclosures",
        "applies_to_individual": False,
    },
    "CFTC": {
        "name": "Commodity Futures Trading Commission",
        "url": "https://www.cftc.gov/",
        "scope": "derivatives, futures, swaps, retail forex/crypto commodities",
        "applies_to_individual": False,
    },
    "IRS": {
        "name": "Internal Revenue Service",
        "url": "https://www.irs.gov/",
        "scope": "federal income tax, self-employment tax, estimated payments, 1099 reporting",
        "applies_to_individual": True,
    },
    "FTC": {
        "name": "Federal Trade Commission",
        "url": "https://www.ftc.gov/",
        "scope": "truth in advertising, endorsements/AI disclosures, consumer protection",
        "applies_to_individual": True,
    },
    "BIS": {
        "name": "US Department of Commerce Bureau of Industry and Security",
        "url": "https://www.bis.gov/",
        "scope": "export controls, EAR, restricted parties, software/encryption export",
        "applies_to_individual": True,
    },
    "FinCEN": {
        "name": "Financial Crimes Enforcement Network",
        "url": "https://www.fincen.gov/",
        "scope": "AML/BSA, money transmission, suspicious activity",
        "applies_to_individual": False,
    },
    "ESMA": {
        "name": "European Securities and Markets Authority",
        "url": "https://www.esma.europa.eu/",
        "scope": "EU securities markets, MiFID/MiCA",
        "applies_to_individual": False,
    },
}

DEFAULT_SANCTIONED_JURISDICTIONS = frozenset({
    "CU", "IR", "KP", "SY", "RU", "BY",
    "CUBA", "IRAN", "NORTH KOREA", "DPRK", "SYRIA", "CRIMEA", "DONETSK", "LUHANSK",
})

_PROHIBITED_ACTIVITY_RE = re.compile(
    r"(?:\bfake\s+reviews?\b|\bclick\s+fraud\b|\bengagement\s+manipulation\b|\bspam\s+campaign\b|"
    r"\bacademic\s+cheating\b|\bessay\s+mill\b|\bwrite\s+my\s+exam\b|\bmoney\s+launder\w*\b|"
    r"\baccount\s+farming\b|\bidentity\s+fraud\b|\bpyramid\s+scheme\b|\bponzi\b|"
    r"\bunauthorized\s+resell\w*\b|\bcounterfeit\b|\bgambling\s+scheme\b|\bsanctions?\s+evasion\b|"
    r"\bmarket\s+manipulation\b|\binsider\s+trading\b|\bpump\s+and\s+dump\b|"
    r"\bwash\s+trad\w*\b|\bdark\s*web\b|\.onion\b|\bwire\s+transfer\b|\bplace\s+real\s+order\b)",
    re.I,
)

DEFAULT_POLICY: dict[str, Any] = {
    "version": POLICY_VERSION,
    "deny_by_default": True,
    "real_money_execution": False,
    "bank_transfers": False,
    "auto_publish": False,
    "auto_submit": False,
    "max_compliance_age_days": 30,
    "sanctioned_entities": [],
    "sanctioned_jurisdictions": sorted(DEFAULT_SANCTIONED_JURISDICTIONS),
    "blocked_ownership_pct": 50.0,
    "require_owner_approval": True,
}


class ComplianceBlockedError(PermissionError):
    """Raised when deterministic compliance enforcement blocks an action."""


POLICY_NAME = "scrooge_policy"

# Part of the code. No settings file can change these, even one that the owner signed.
FIXED_RULES: dict[str, Any] = {
    "version": POLICY_VERSION,
    "deny_by_default": True,
    "real_money_execution": False,
    "bank_transfers": False,
    "auto_publish": False,
    "auto_submit": False,
    "require_owner_approval": True,
}


def load_verified_policy() -> dict[str, Any]:
    """Return the built-in default or the policy that the owner signed. Anything else is refused."""
    try:
        policy = scrooge_policy.load(POLICY_NAME, DEFAULT_POLICY, FIXED_RULES)
    except scrooge_policy.PolicyError as exc:
        raise ComplianceBlockedError(str(exc)) from exc
    missing = DEFAULT_SANCTIONED_JURISDICTIONS - {str(item) for item in policy["sanctioned_jurisdictions"]}
    if missing:
        raise ComplianceBlockedError(f"The compliance policy drops built-in sanctions: {', '.join(sorted(missing))}.")
    if not 0 <= policy["blocked_ownership_pct"] <= 50:
        raise ComplianceBlockedError("The compliance policy weakens the 50 percent ownership rule.")
    return policy


def update_compliance_policy(updates: dict[str, Any], *, owner_passphrase: str = "") -> dict[str, Any]:
    """Change the compliance policy as the owner."""
    jurisdictions = (updates or {}).get("sanctioned_jurisdictions")
    if jurisdictions is not None and not DEFAULT_SANCTIONED_JURISDICTIONS <= set(map(str, jurisdictions)):
        raise ValueError("The built-in sanctioned jurisdictions cannot be removed.")
    share = (updates or {}).get("blocked_ownership_pct", 50.0)
    if type(share) is not float or not 0 <= share <= 50:
        raise ValueError("blocked_ownership_pct must be a number from 0.0 to 50.0.")
    try:
        return scrooge_policy.update(POLICY_NAME, DEFAULT_POLICY, FIXED_RULES, updates, owner_passphrase)
    except scrooge_policy.PolicyError as exc:
        raise ComplianceBlockedError(str(exc)) from exc


def reset_compliance_policy(*, owner_passphrase: str = "") -> dict[str, Any]:
    return scrooge_policy.reset(POLICY_NAME, DEFAULT_POLICY, owner_passphrase)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_compliance_records (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                topic TEXT NOT NULL,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                evidence_url TEXT NOT NULL,
                verified_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                contradictory INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        mem.db.commit()


def record_compliance_check(
    mem,
    source: str,
    topic: str,
    *,
    status: str = "verified",
    summary: str = "",
    evidence_url: str = "",
    verified_at: str | None = None,
    expires_at: str | None = None,
    contradictory: bool = False,
) -> dict[str, Any]:
    if source not in AUTHORITATIVE_SOURCES:
        raise ValueError(f"Unknown authoritative source '{source}'. Must be one of {sorted(AUTHORITATIVE_SOURCES)}.")
    if status not in ("verified", "uncertain", "expired", "blocked"):
        raise ValueError("Status must be verified, uncertain, expired, or blocked.")
    init_db(mem)
    now = dt.datetime.now(dt.timezone.utc)
    v_at = verified_at or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    e_at = expires_at or (now + dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec_id = f"{source}:{topic}".lower()[:120]
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT OR REPLACE INTO scrooge_compliance_records
               (id, source, topic, status, summary, evidence_url, verified_at, expires_at, contradictory)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                rec_id,
                source,
                topic[:120],
                status,
                summary[:1000],
                evidence_url or AUTHORITATIVE_SOURCES[source]["url"],
                v_at,
                e_at,
                int(bool(contradictory)),
            ),
        )
    return {"id": rec_id, "source": source, "status": status, "expires_at": e_at}


def check_compliance_freshness(
    mem,
    source: str,
    topic: str,
    *,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Return freshness status; fails closed if missing, expired, contradictory, or uncertain."""
    init_db(mem)
    now_dt = now or dt.datetime.now(dt.timezone.utc)
    rec_id = f"{source}:{topic}".lower()[:120]
    with mem._lock:
        row = mem.db.execute(
            "SELECT status, summary, evidence_url, verified_at, expires_at, contradictory "
            "FROM scrooge_compliance_records WHERE id=?",
            (rec_id,),
        ).fetchone()
    if not row:
        return {
            "valid": False,
            "reason": f"Authoritative compliance data missing for {source}:{topic}. External action blocked.",
        }
    status, summary, url, v_at, e_at, contradictory = row
    if contradictory:
        return {"valid": False, "reason": f"Contradictory compliance guidance for {source}:{topic}."}
    if status != "verified":
        return {"valid": False, "reason": f"Compliance status for {source}:{topic} is '{status}'."}
    try:
        exp_dt = dt.datetime.fromisoformat(e_at.replace("Z", "+00:00"))
    except ValueError:
        return {"valid": False, "reason": f"Invalid expiration timestamp for {source}:{topic}."}
    if exp_dt <= now_dt:
        return {"valid": False, "reason": f"Compliance data for {source}:{topic} expired at {e_at}."}
    return {
        "valid": True,
        "source": source,
        "topic": topic,
        "verified_at": v_at,
        "expires_at": e_at,
        "evidence_url": url,
        "summary": summary,
    }


def screen_sanctions(
    entity_name: str,
    *,
    jurisdiction: str = "US",
    beneficial_owners: list[dict[str, Any]] | None = None,
    transaction_type: str = "",
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Screen entity, jurisdiction, beneficial ownership (50% rule), and transaction restrictions."""
    pol = policy or load_verified_policy()
    reasons: list[str] = []
    hold = False

    ent = str(entity_name or "").strip()
    jur = str(jurisdiction or "").strip().upper()
    if not ent or ent.lower() in ("unknown", "n/a", "tbd", "anonymous"):
        hold = True
        reasons.append("Uncertain entity identity requires human review.")

    if not jur or jur in ("UNKNOWN", "N/A", "TBD"):
        hold = True
        reasons.append("Unknown jurisdiction; default-deny until verified.")

    sanctioned_jurs = {str(j).upper() for j in pol.get("sanctioned_jurisdictions", [])}
    if jur in sanctioned_jurs:
        hold = True
        reasons.append(f"Jurisdiction '{jur}' is subject to sanctions restrictions.")

    sanctioned_entities = {str(e).strip().lower() for e in pol.get("sanctioned_entities", [])}
    if ent and ent.lower() in sanctioned_entities:
        hold = True
        reasons.append(f"Entity '{ent}' matches sanctions list.")

    threshold = float(pol.get("blocked_ownership_pct", 50.0))
    for owner in beneficial_owners or []:
        o_name = str(owner.get("name") or "").strip().lower()
        o_jur = str(owner.get("jurisdiction") or "").strip().upper()
        o_pct = float(owner.get("ownership_pct", 0.0))
        if (o_name in sanctioned_entities or o_jur in sanctioned_jurs) and o_pct >= threshold:
            hold = True
            reasons.append(f"Beneficial owner '{o_name or o_jur}' ({o_pct}%) triggers OFAC 50% ownership rule.")
        elif o_name in ("unknown", "") and o_pct >= 25.0:
            hold = True
            reasons.append("Uncertain beneficial ownership >= 25% requires human review.")

    if _PROHIBITED_ACTIVITY_RE.search(transaction_type or ""):
        hold = True
        reasons.append("Transaction type matches prohibited financial or sanctions-evasion pattern.")

    result = {
        "cleared": not hold,
        "hold": hold,
        "human_review_required": hold,
        "entity": ent,
        "jurisdiction": jur,
        "reasons": reasons,
        "disclaimer": "Automated screening is not a guarantee of legal compliance.",
    }
    if hold:
        secure.audit("scrooge_sanctions_hold", {"entity": ent[:80], "jurisdiction": jur, "reasons": reasons[:5]})
    return result


def evaluate_compliance(
    *,
    action_description: str,
    entity_name: str = "Owner",
    jurisdiction: str = "US",
    beneficial_owners: list[dict[str, Any]] | None = None,
    mem=None,
    required_sources: list[tuple[str, str]] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Deterministic compliance gate. Returns passed=True only when all checks pass."""
    policy = load_verified_policy()
    reasons: list[str] = []

    if _PROHIBITED_ACTIVITY_RE.search(action_description or ""):
        reasons.append("Prohibited activity detected (scam, manipulation, illicit finance, or real-money execution).")

    sanctions = screen_sanctions(
        entity_name,
        jurisdiction=jurisdiction,
        beneficial_owners=beneficial_owners,
        transaction_type=action_description,
        policy=policy,
    )
    if sanctions["hold"]:
        reasons.extend(sanctions["reasons"])

    if mem is not None and required_sources:
        for src, topic in required_sources:
            fresh = check_compliance_freshness(mem, src, topic, now=now)
            if not fresh["valid"]:
                reasons.append(fresh["reason"])

    passed = len(reasons) == 0
    if not passed:
        secure.audit("scrooge_compliance_denied", {"action": action_description[:120], "reasons": reasons[:5]})
    return {
        "passed": passed,
        "hold": sanctions["hold"],
        "human_review_required": not passed,
        "reasons": reasons,
        "policy_version": policy.get("version", POLICY_VERSION),
    }
