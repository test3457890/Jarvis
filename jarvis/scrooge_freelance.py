"""Scrooge Freelance: candidate platform verification and authorized opportunity ingestion.

- Candidate platforms (Fiverr, Upwork, Freelancer, PeoplePerHour, Contra, 99designs, DesignCrowd)
  are NOT automatically approved; ToS/automation/AI/IP policies must be verified first.
- Never bypasses CAPTCHAs, anti-bot systems, authentication, or rate limits.
- Never invents clients, listings, compensation, or available jobs.
"""
from __future__ import annotations

import datetime as dt
import json
import secrets
from typing import Any

from . import domains, scrooge_compliance, scrooge_fraud, scrooge_opportunities, scrooge_risk

CANDIDATE_PLATFORMS: dict[str, dict[str, Any]] = {
    "fiverr": {"name": "Fiverr", "status": "candidate_unverified", "automation_allowed": False},
    "upwork": {"name": "Upwork", "status": "candidate_unverified", "automation_allowed": False},
    "freelancer": {"name": "Freelancer", "status": "candidate_unverified", "automation_allowed": False},
    "peopleperhour": {"name": "PeoplePerHour", "status": "candidate_unverified", "automation_allowed": False},
    "contra": {"name": "Contra", "status": "candidate_unverified", "automation_allowed": False},
    "99designs": {"name": "99designs", "status": "candidate_unverified", "automation_allowed": False},
    "designcrowd": {"name": "DesignCrowd", "status": "candidate_unverified", "automation_allowed": False},
}


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_freelance_platforms (
                platform_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                tos_url TEXT NOT NULL DEFAULT '',
                automation_policy TEXT NOT NULL DEFAULT 'unverified',
                ai_content_policy TEXT NOT NULL DEFAULT 'unverified',
                ip_requirements TEXT NOT NULL DEFAULT 'unverified',
                eligibility_notes TEXT NOT NULL DEFAULT '',
                verified_at TEXT NOT NULL DEFAULT '',
                owner_approved INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS scrooge_freelance_listings (
                id TEXT PRIMARY KEY,
                platform TEXT NOT NULL,
                source_url TEXT NOT NULL,
                title TEXT NOT NULL,
                requirements TEXT NOT NULL,
                compensation_usd TEXT NOT NULL,
                deadline TEXT NOT NULL,
                estimated_hours TEXT NOT NULL,
                platform_fee_usd TEXT NOT NULL,
                payment_terms TEXT NOT NULL,
                required_skills TEXT NOT NULL,
                ai_restrictions TEXT NOT NULL,
                licensing_reqs TEXT NOT NULL,
                scam_warnings_json TEXT NOT NULL,
                net_profit_usd TEXT NOT NULL,
                effective_hourly_usd TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                score REAL NOT NULL,
                disqualified INTEGER NOT NULL,
                approval_required INTEGER NOT NULL DEFAULT 1,
                evidence_ts TEXT NOT NULL
            );
            """
        )
        for pid, info in CANDIDATE_PLATFORMS.items():
            mem.db.execute(
                "INSERT OR IGNORE INTO scrooge_freelance_platforms (platform_id, name, status) VALUES (?,?,?)",
                (pid, info["name"], info["status"]),
            )
        mem.db.commit()


def list_platforms(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_freelance_platforms ORDER BY platform_id")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def ingest_opportunity(
    mem,
    cfg: dict[str, Any],
    *,
    platform: str,
    source_url: str,
    title: str,
    requirements: str,
    compensation_usd: str | float,
    deadline: str = "",
    estimated_hours: str | float = "2.0",
    platform_fee_usd: str | float = "0.00",
    estimated_expenses_usd: str | float = "0.00",
    payment_terms: str = "platform_escrow",
    required_skills: str = "",
    ai_restrictions: str = "disclose_if_required",
    licensing_reqs: str = "commercial_work_for_hire",
    client_name: str = "Verified Client",
    jurisdiction: str = "US",
) -> dict[str, Any]:
    """Evaluate and record an owner-provided or authorized freelance opportunity with evidence."""
    domains.check_domain_access(cfg, "finance", write=False)
    if not str(source_url or "").strip():
        raise ValueError("Evidence source_url is required; never invent listings.")
    init_db(mem)

    inj = scrooge_risk.scan_untrusted_text(f"{title}\n{requirements}", source=f"freelance:{platform}")
    fraud = scrooge_fraud.scan_opportunity_fraud(f"{title}\n{requirements}", source_url=source_url, payment_method=payment_terms)
    comp = scrooge_compliance.evaluate_compliance(
        action_description=f"{title} {requirements}",
        entity_name=client_name,
        jurisdiction=jurisdiction,
    )
    scored = scrooge_opportunities.score_opportunity(
        title=title,
        category="local_freelance",
        revenue_usd=compensation_usd,
        platform_fee_usd=platform_fee_usd,
        production_cost_usd=estimated_expenses_usd,
        total_hours=estimated_hours,
        compliance_passed=comp["passed"] and not inj["injection_detected"],
        fraud_flagged=fraud["flagged"],
    )
    lid = f"job-{secrets.token_hex(5)}"
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    risk_level = "critical" if (fraud["flagged"] or not comp["passed"] or inj["injection_detected"]) else "low"

    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_freelance_listings
               (id, platform, source_url, title, requirements, compensation_usd, deadline,
                estimated_hours, platform_fee_usd, payment_terms, required_skills, ai_restrictions,
                licensing_reqs, scam_warnings_json, net_profit_usd, effective_hourly_usd,
                risk_level, score, disqualified, approval_required, evidence_ts)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                lid,
                str(platform)[:60],
                str(source_url)[:300],
                str(title)[:160],
                str(requirements)[:1000],
                str(compensation_usd),
                str(deadline)[:40],
                str(estimated_hours),
                str(platform_fee_usd),
                str(payment_terms)[:80],
                str(required_skills)[:200],
                str(ai_restrictions)[:200],
                str(licensing_reqs)[:200],
                json.dumps(fraud["warnings"]),
                scored["net_profit_usd"],
                scored["effective_hourly_income_usd"],
                risk_level,
                scored["score"],
                int(scored["disqualified"]),
                1,
                now_iso,
            ),
        )
    return {
        "id": lid,
        "platform": platform,
        "source_url": source_url,
        "evidence_ts": now_iso,
        "fraud_warnings": fraud["warnings"],
        "injection_detected": inj["injection_detected"],
        "compliance_passed": comp["passed"],
        "scoring": scored,
        "approval_required": True,
    }


def list_opportunities(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_freelance_listings ORDER BY score DESC, evidence_ts DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
