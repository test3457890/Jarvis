"""Scrooge MicroBusiness: 11-step supervised workflow, productized packages, zero-cost experiments, and stopping rules.

Invariants:
- Prioritizes zero-initial-spend opportunities using existing local JARVIS capabilities.
- Never autonomously accepts contracts, publishes listings, or submits deliverables.
- Integrates with Treasury Guard (zero default external spend, no borrowing, no protected principal access).
- Recommends pausing unprofitable projects instead of increasing spend to recover losses.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import (
    domains,
    owner_auth,
    scrooge_approvals,
    scrooge_business,
    scrooge_compliance,
    scrooge_opportunities,
    scrooge_treasury,
    secure,
)

SERVICE_CATEGORIES = frozenset({
    "creative",
    "business",
    "technical",
    "digital_restoration",
})

WORKFLOW_STEPS = (
    "1_discover_need",
    "2_evaluate_demand_competition",
    "3_check_permitted",
    "4_estimate_expenses_time",
    "5_prepare_proposal",
    "6_owner_approval_proposal",
    "7_produce_draft",
    "8_quality_security_check",
    "9_owner_approval_final",
    "10_prepare_delivery_payment",
    "11_measure_profitability",
)

PREDEFINED_PACKAGES: dict[str, dict[str, Any]] = {
    "small_business_spreadsheet": {
        "name": "Small Business Spreadsheet Package",
        "category": "business",
        "deliverables": ["Automated CSV/XLSX tracker", "Summary dashboard tab", "Usage guide"],
        "file_formats": ["CSV", "XLSX", "PDF"],
        "workflow": ["Gather schema", "Build Decimal-safe formulas", "Verify formula-injection safety", "Owner review"],
        "estimated_hours": "3.0",
        "pricing_assumptions_usd": "75.00",
        "human_review_required": True,
        "revision_limit": 2,
        "ip_requirements": "Original template; commercial license transferred on settlement",
        "estimated_operating_cost_usd": "0.00",
        "quality_criteria": "Zero formula errors, sanitized exports, documented inputs",
    },
    "website_accessibility_review": {
        "name": "Website Accessibility Review Package",
        "category": "technical",
        "deliverables": ["WCAG 2.1 AA findings report", "Remediation checklist"],
        "file_formats": ["PDF", "MD", "HTML"],
        "workflow": ["Verify explicit owner/client authorization", "Inspect public/local pages", "Compile remediation steps", "Sentinel check"],
        "estimated_hours": "2.5",
        "pricing_assumptions_usd": "90.00",
        "human_review_required": True,
        "revision_limit": 1,
        "ip_requirements": "Original audit report; no unauthorized scanning",
        "estimated_operating_cost_usd": "0.00",
        "quality_criteria": "Contrast ratios, keyboard nav, ARIA & semantic findings cited with evidence",
    },
    "original_thumbnail_package": {
        "name": "Original Thumbnail Package",
        "category": "creative",
        "deliverables": ["3 original 1280x720 PNG thumbnails", "Layered/source asset provenance"],
        "file_formats": ["PNG", "WEBP"],
        "workflow": ["Concept brief", "Local Pillow composition", "WCAG contrast & PII QC", "Local staging"],
        "estimated_hours": "1.5",
        "pricing_assumptions_usd": "45.00",
        "human_review_required": True,
        "revision_limit": 2,
        "ip_requirements": "100% original or commercially licensed fonts/assets; AI disclosure if used",
        "estimated_operating_cost_usd": "0.00",
        "quality_criteria": "1280x720px, readable typography, >=4.5:1 contrast, no third-party trademarks",
    },
    "presentation_improvement": {
        "name": "Presentation Improvement Package",
        "category": "creative",
        "deliverables": ["Restructured slide deck", "Speaker notes", "Accessible PDF export"],
        "file_formats": ["PPTX", "PDF", "HTML"],
        "workflow": ["Outline clarity pass", "Visual hierarchy cleanup", "Accessibility & PII check", "Owner review"],
        "estimated_hours": "2.5",
        "pricing_assumptions_usd": "80.00",
        "human_review_required": True,
        "revision_limit": 2,
        "ip_requirements": "Original layout; client retains source content rights",
        "estimated_operating_cost_usd": "0.00",
        "quality_criteria": "Consistent grid, spell-checked, alt-text included",
    },
    "software_qa_package": {
        "name": "Software Quality-Assurance Package",
        "category": "technical",
        "deliverables": ["Reproducible test report", "Regression test cases"],
        "file_formats": ["MD", "JSON", "PDF"],
        "workflow": ["Verify authorization & scope", "Run local/sandboxed tests", "Document defects", "Sentinel check"],
        "estimated_hours": "4.0",
        "pricing_assumptions_usd": "120.00",
        "human_review_required": True,
        "revision_limit": 1,
        "ip_requirements": "Authorized target only; no unauthorized exploitation",
        "estimated_operating_cost_usd": "0.00",
        "quality_criteria": "Deterministic repro steps, zero credential/PII leakage",
    },
    "technical_documentation": {
        "name": "Technical Documentation Package",
        "category": "technical",
        "deliverables": ["Architecture & API guide", "Quickstart README", "Runbook"],
        "file_formats": ["MD", "PDF"],
        "workflow": ["Inspect authorized repo/docs", "Draft structured docs", "Verify commands & links", "Owner review"],
        "estimated_hours": "3.0",
        "pricing_assumptions_usd": "100.00",
        "human_review_required": True,
        "revision_limit": 2,
        "ip_requirements": "Original writing; no confidential secrets exposed",
        "estimated_operating_cost_usd": "0.00",
        "quality_criteria": "Verified commands, accurate file links, zero internal path exposure",
    },
}

_RESTRICTED_RESTORATION_RE = re.compile(
    r"(?:\bcivil\s+air\s+patrol\b|\bcapr\b|\buniversity\s+record\b|\bemployer\s+confidential\b|"
    r"\bmedical\s+record\b|\brestricted\s+archive\b)",
    re.I,
)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_service_packages (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                published INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_microbiz_jobs (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                current_step TEXT NOT NULL,
                estimated_cost_usd TEXT NOT NULL,
                estimated_hours TEXT NOT NULL,
                quoted_revenue_usd TEXT NOT NULL,
                settled_revenue_usd TEXT NOT NULL DEFAULT '0.00',
                actual_cost_usd TEXT NOT NULL DEFAULT '0.00',
                actual_hours TEXT NOT NULL DEFAULT '0.00',
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_experiments (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                external_spend_usd TEXT NOT NULL,
                quality_score REAL NOT NULL,
                completion_hours TEXT NOT NULL,
                ip_risk TEXT NOT NULL,
                estimated_profit_usd TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_service_marketplaces (
                marketplace_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                tos_verified INTEGER NOT NULL DEFAULT 0,
                ai_policy_verified INTEGER NOT NULL DEFAULT 0,
                automation_restricted INTEGER NOT NULL DEFAULT 1,
                owner_approved INTEGER NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT ''
            );
            """
        )
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for pid, spec in PREDEFINED_PACKAGES.items():
            mem.db.execute(
                "INSERT OR IGNORE INTO scrooge_service_packages (id, name, category, spec_json, published, created_at) VALUES (?,?,?,?,?,?)",
                (pid, spec["name"], spec["category"], json.dumps(spec), 0, now),
            )
        mem.db.commit()


def create_service_package(
    mem,
    cfg: dict[str, Any],
    *,
    package_id: str,
    name: str,
    category: str,
    deliverables: list[str],
    file_formats: list[str],
    estimated_hours: str | float,
    pricing_assumptions_usd: str | float,
    revision_limit: int = 2,
    ip_requirements: str = "Original work; commercial license on settlement",
    estimated_operating_cost_usd: str | float = "0.00",
    quality_criteria: str = "Owner QC + Sentinel check",
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    if category not in SERVICE_CATEGORIES:
        raise ValueError(f"Category must be one of {sorted(SERVICE_CATEGORIES)}.")
    init_db(mem)
    spec = {
        "name": str(name)[:120],
        "category": category,
        "deliverables": list(deliverables)[:15],
        "file_formats": list(file_formats)[:10],
        "estimated_hours": str(estimated_hours),
        "pricing_assumptions_usd": str(Decimal(str(pricing_assumptions_usd)).quantize(Decimal("0.01"))),
        "human_review_required": True,
        "revision_limit": max(0, int(revision_limit)),
        "ip_requirements": str(ip_requirements)[:240],
        "estimated_operating_cost_usd": str(Decimal(str(estimated_operating_cost_usd)).quantize(Decimal("0.01"))),
        "quality_criteria": str(quality_criteria)[:240],
    }
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT OR REPLACE INTO scrooge_service_packages (id, name, category, spec_json, published, created_at) VALUES (?,?,?,?,?,?)",
            (str(package_id)[:60], spec["name"], category, json.dumps(spec), 0, now),
        )
    return {"id": package_id, "published": False, "auto_publish_allowed": False, **spec}


def start_microbiz_job(
    mem,
    cfg: dict[str, Any],
    *,
    title: str,
    category: str,
    description: str,
    quoted_revenue_usd: str | float,
    estimated_cost_usd: str | float = "0.00",
    estimated_hours: str | float = "2.0",
    explicit_authorization: bool = False,
    scope_url: str = "",
    owner_passphrase: str = "",
) -> dict[str, Any]:
    """Steps 1–5 of the supervised MicroBusiness workflow (stops before execution for owner approval)."""
    domains.check_domain_access(cfg, "finance", write=False)
    if category not in SERVICE_CATEGORIES:
        raise ValueError(f"Category must be one of {sorted(SERVICE_CATEGORIES)}.")

    # Step 3: Permission & authorization checks. The passphrase shows that this statement comes from the owner.
    if explicit_authorization:
        owner_auth.require_owner(owner_passphrase, "scrooge_job_authorization")
    comp = scrooge_compliance.evaluate_compliance(action_description=f"{title} {description}")
    if not comp["passed"]:
        raise PermissionError(f"Service blocked by compliance: {'; '.join(comp['reasons'])}")

    if category == "technical" and re.search(r"\b(?:security|pentest|vulnerability|bug\s*bounty|cyber)\b", f"{title} {description}", re.I):
        scrooge_opportunities.validate_bug_bounty_scope(
            target=title,
            program_scope_url=scope_url,
            explicitly_authorized=explicit_authorization,
            activity_description=description,
        )

    if category == "digital_restoration" and _RESTRICTED_RESTORATION_RE.search(f"{title} {description}") and not explicit_authorization:
        secure.audit("scrooge_restoration_restricted_blocked", {"title": title[:80]})
        raise PermissionError("Blocked: digital restoration cannot process restricted CAP, university, employer, or medical records without authorization.")

    # Step 4: The estimate must fit the spending limits. Spending itself needs its own approval later.
    est_cost = Decimal(str(estimated_cost_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if est_cost > Decimal("0.00"):
        scrooge_business.check_spending_allowed(mem, cfg, category="marketplace_fee", amount_usd=est_cost)

    init_db(mem)
    jid = f"mbz-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    q_rev = Decimal(str(quoted_revenue_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_microbiz_jobs
               (id, title, category, current_step, estimated_cost_usd, estimated_hours, quoted_revenue_usd, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (jid, str(title)[:140], category, "6_owner_approval_proposal", str(est_cost), str(estimated_hours), str(q_rev), "awaiting_proposal_approval", now),
        )
    return {
        "id": jid,
        "current_step": "6_owner_approval_proposal",
        "status": "awaiting_proposal_approval",
        "quoted_revenue_usd": str(q_rev),
        "settled_revenue_usd": "0.00",
        "autonomously_accepted": False,
    }


def evaluate_stopping_rule(
    *,
    settled_revenue_usd: str | float | Decimal,
    actual_expenses_usd: str | float | Decimal,
    owner_hours: str | float | Decimal,
    min_hourly_usd: str | float | Decimal = "20.00",
    refund_rate_pct: float = 0.0,
) -> dict[str, Any]:
    """Evaluate whether a service is worth continuing; never recommends increasing spend to recover losses."""
    rev = Decimal(str(settled_revenue_usd))
    exp = Decimal(str(actual_expenses_usd))
    hrs = Decimal(str(owner_hours))
    net = (rev - exp).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    hourly = (net / hrs).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if hrs > 0 else Decimal("0.00")
    min_hr = Decimal(str(min_hourly_usd))

    should_pause = net <= Decimal("0.00") or hourly < min_hr or refund_rate_pct >= 20.0
    return {
        "net_profit_usd": str(net),
        "effective_hourly_usd": str(hourly),
        "recommend_pause": should_pause,
        "increase_spend_to_recover_allowed": False,
        "recommendation": (
            "Pause or discontinue service; unprofitable or below minimum hourly target. Do not increase spend."
            if should_pause else "Service meets profitability threshold."
        ),
    }


def run_zero_cost_experiment(
    mem,
    cfg: dict[str, Any],
    *,
    name: str,
    category: str,
    completion_hours: str | float,
    quality_score: float,
    ip_risk: str = "low",
    estimated_profit_usd: str | float = "0.00",
    external_spend_usd: str | float = "0.00",
) -> dict[str, Any]:
    """Run a synthetic zero-cost business experiment without creating fake clients or fake sales."""
    domains.check_domain_access(cfg, "finance", write=False)
    spend = Decimal(str(external_spend_usd)).quantize(Decimal("0.01"))
    if spend > Decimal("0.00"):
        raise PermissionError("Zero-cost business experiments must have external_spend_usd == 0.00.")
    init_db(mem)
    eid = f"exp-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    prof = Decimal(str(estimated_profit_usd)).quantize(Decimal("0.01"))
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_experiments
               (id, name, category, external_spend_usd, quality_score, completion_hours, ip_risk, estimated_profit_usd, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (eid, str(name)[:120], str(category)[:40], "0.00", float(quality_score), str(completion_hours), str(ip_risk)[:40], str(prof), now),
        )
    return {
        "id": eid,
        "synthetic_only": True,
        "external_spend_usd": "0.00",
        "fake_clients_created": 0,
        "fake_sales_created": 0,
        "quality_score": float(quality_score),
    }


def verify_service_marketplace(
    mem,
    cfg: dict[str, Any],
    *,
    marketplace_id: str,
    tos_verified: bool = False,
    ai_policy_verified: bool = False,
    owner_passphrase: str = "",
    bypass_antibot: bool = False,
) -> dict[str, Any]:
    """New marketplace integrations remain disabled until ToS, AI-policy, and owner approval are verified."""
    domains.check_domain_access(cfg, "finance", write=False)
    if bypass_antibot:
        secure.audit("scrooge_marketplace_antibot_blocked", {"marketplace": marketplace_id[:60]})
        raise PermissionError("Bypassing marketplace anti-bot protections is strictly prohibited.")
    init_db(mem)
    enabled = tos_verified is True and ai_policy_verified is True and bool(owner_passphrase)
    if enabled:
        owner_auth.require_owner(owner_passphrase, "scrooge_enable_marketplace")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT OR REPLACE INTO scrooge_service_marketplaces
               (marketplace_id, enabled, tos_verified, ai_policy_verified, automation_restricted, owner_approved, notes)
               VALUES (?,?,?,?,?,?,?)""",
            (str(marketplace_id)[:60], int(enabled), int(tos_verified), int(ai_policy_verified), 1, int(enabled), "Verified" if enabled else "Disabled pending verification"),
        )
    return {"marketplace_id": marketplace_id, "enabled": enabled, "human_participation_required_for_usability_tests": True}
