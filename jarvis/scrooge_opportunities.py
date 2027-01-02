"""Scrooge Opportunity Intelligence: Decimal-precision scoring engine and lawful opportunity framework."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from . import scrooge_compliance, scrooge_fraud, secure

LAWFUL_OPPORTUNITY_CATEGORIES = frozenset({
    "website_development",
    "software_troubleshooting",
    "technical_consulting",
    "spreadsheet_automation",
    "data_visualization",
    "document_conversion",
    "transcription",
    "original_content",
    "software_testing",
    "authorized_bug_bounty",
    "open_source_sponsorship",
    "paid_research",
    "local_freelance",
    "legitimate_affiliate",
    "digital_product",
    "freelance_design",
})


def _dec(val: Any, default: str = "0.00") -> Decimal:
    try:
        d = Decimal(str(default if val is None else val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal value: {val!r}") from exc
    if not d.is_finite():
        raise ValueError("Value must be finite.")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def validate_bug_bounty_scope(
    *,
    target: str,
    program_scope_url: str,
    explicitly_authorized: bool,
    activity_description: str,
) -> dict[str, Any]:
    """Enforce strict authorization and scope limits on bug bounty activities."""
    if not explicitly_authorized or not str(target or "").strip() or not str(program_scope_url or "").strip():
        secure.audit("scrooge_bug_bounty_blocked", {"reason": "missing_authorization_or_scope"})
        raise PermissionError(
            "Bug bounty activity requires explicit target authorization and a published program scope URL."
        )
    if re.search(r"\b(?:credential\s+harvest|exfiltrat|ransom|dos\b|ddos|out[-_\s]?of[-_\s]?scope)\b", activity_description or "", re.I):
        secure.audit("scrooge_bug_bounty_blocked", {"reason": "prohibited_testing_method"})
        raise PermissionError("Prohibited security testing method blocked.")
    return {"authorized": True, "target": target, "program_scope_url": program_scope_url}


def score_opportunity(
    *,
    title: str,
    category: str,
    revenue_usd: str | float | Decimal,
    platform_fee_usd: str | float | Decimal = "0.00",
    production_cost_usd: str | float | Decimal = "0.00",
    other_expenses_usd: str | float | Decimal = "0.00",
    startup_expenses_usd: str | float | Decimal = "0.00",
    recurring_expenses_usd: str | float | Decimal = "0.00",
    total_hours: str | float | Decimal = "1.0",
    tax_reserve_pct: str | float | Decimal = "25.0",
    completion_probability: float = 0.7,
    human_involvement: str = "medium",
    payment_reliability: float = 0.8,
    competition_level: float = 0.5,
    scalability: float = 0.5,
    legal_risk: float = 0.0,
    reputational_risk: float = 0.0,
    privacy_risk: float = 0.0,
    ip_risk: float = 0.0,
    compliance_passed: bool = True,
    fraud_flagged: bool = False,
    revenue_stage: str = "projected",
) -> dict[str, Any]:
    """Score an opportunity transparently. Any compliance failure disqualifies it regardless of profit."""
    rev = _dec(revenue_usd)
    fee = _dec(platform_fee_usd)
    prod = _dec(production_cost_usd)
    other = _dec(other_expenses_usd)
    startup = _dec(startup_expenses_usd)
    recurring = _dec(recurring_expenses_usd)
    hours = Decimal(str(total_hours))
    if hours <= Decimal("0"):
        raise ValueError("total_hours must be positive.")

    net_profit = (rev - fee - prod - other).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    tax_pct = Decimal(str(tax_reserve_pct))
    tax_reserve = (max(Decimal("0.00"), net_profit) * tax_pct / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    effective_hourly = (net_profit / hours).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    if revenue_stage not in ("projected", "pending", "received", "verified"):
        revenue_stage = "projected"

    # Compliance or fraud failure disqualifies regardless of profitability
    disqualified = (not compliance_passed) or fraud_flagged or (legal_risk >= 0.8)
    disqualify_reasons: list[str] = []
    if not compliance_passed:
        disqualify_reasons.append("Compliance check failed.")
    if fraud_flagged:
        disqualify_reasons.append("Fraud indicators detected.")
    if legal_risk >= 0.8:
        disqualify_reasons.append("Unacceptable legal risk.")

    if disqualified:
        final_score = 0.0
    else:
        prob = max(0.0, min(1.0, float(completion_probability)))
        rel = max(0.0, min(1.0, float(payment_reliability)))
        comp = max(0.0, min(1.0, float(competition_level)))
        scal = max(0.0, min(1.0, float(scalability)))
        risk_penalty = (
            max(0.0, min(1.0, float(legal_risk))) * 35.0
            + max(0.0, min(1.0, float(reputational_risk))) * 20.0
            + max(0.0, min(1.0, float(privacy_risk))) * 25.0
            + max(0.0, min(1.0, float(ip_risk))) * 25.0
        )
        hourly_pts = min(40.0, max(0.0, float(effective_hourly) * 0.6))
        raw_score = hourly_pts + (prob * 25.0) + (rel * 20.0) + (scal * 15.0) - (comp * 10.0) - risk_penalty
        final_score = round(max(0.0, min(100.0, raw_score)), 2)

    return {
        "title": str(title)[:140],
        "category": category if category in LAWFUL_OPPORTUNITY_CATEGORIES else "other_lawful",
        "revenue_stage": revenue_stage,
        "projected_revenue_usd": str(rev) if revenue_stage == "projected" else "0.00",
        "pending_payment_usd": str(rev) if revenue_stage == "pending" else "0.00",
        "received_payment_usd": str(rev) if revenue_stage in ("received", "verified") else "0.00",
        "verified_profit_usd": str(net_profit) if revenue_stage == "verified" else "0.00",
        "net_profit_usd": str(net_profit),
        "estimated_tax_reserve_usd": str(tax_reserve),
        "effective_hourly_income_usd": str(effective_hourly),
        "startup_expenses_usd": str(startup),
        "recurring_expenses_usd": str(recurring),
        "human_involvement": human_involvement,
        "disqualified": disqualified,
        "disqualify_reasons": disqualify_reasons,
        "score": final_score,
        "scored_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
