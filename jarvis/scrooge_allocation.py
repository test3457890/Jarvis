"""Scrooge Opportunity Allocation Engine: deterministic surplus comparison integrated with Treasury Guard."""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from . import domains, scrooge_treasury


def recommend_surplus_allocation(
    cfg: dict[str, Any],
    *,
    settled_cash_usd: str | float | Decimal,
    outstanding_liabilities_usd: str | float | Decimal = "0.00",
    protected_principal_usd: str | float | Decimal = "0.00",
    tax_reserves_usd: str | float | Decimal = "0.00",
    safety_buffer_usd: str | float | Decimal = "0.00",
    candidate_options: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare surplus allocation options; 'take_no_action' / 'retain_cash' is always available."""
    domains.check_domain_access(cfg, "finance", write=False)
    wf = scrooge_treasury.compute_waterfall(
        settled_cash=settled_cash_usd,
        outstanding_liabilities=outstanding_liabilities_usd,
        protected_principal=protected_principal_usd,
        tax_reserves=tax_reserves_usd,
        safety_buffer=safety_buffer_usd,
    )
    deployable = Decimal(wf["potentially_deployable_cash_usd"])

    options: list[dict[str, Any]] = [
        {
            "option": "take_no_action",
            "category": "retain_cash",
            "required_usd": "0.00",
            "feasible": True,
            "risk": "none",
            "note": "Retain settled cash in regulated custody; zero spend.",
        },
        {
            "option": "strengthen_reserves",
            "category": "reserve_buffer",
            "required_usd": str(deployable),
            "feasible": True,
            "risk": "none",
            "note": "Move surplus into protected realized profits or safety buffer.",
        },
    ]

    for opt in candidate_options or []:
        req = Decimal(str(opt.get("required_usd", "0.00")))
        options.append({
            "option": str(opt.get("name", "candidate"))[:80],
            "category": str(opt.get("category", "business_project")),
            "required_usd": str(req),
            "feasible": req <= deployable,
            "risk": str(opt.get("risk", "medium")),
            "note": "Requires explicit owner approval; zero automatic transaction authority.",
        })

    return {
        "potentially_deployable_cash_usd": str(deployable),
        "recommended_default": "take_no_action" if deployable <= Decimal("0.00") else "strengthen_reserves",
        "options": options,
        "automatic_transaction_authority": False,
        "waterfall": wf,
    }
