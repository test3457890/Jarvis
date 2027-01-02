"""Scrooge Business Laboratory: zero-authority simulated scenario modeling for business ideas."""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, scrooge_business


def simulate_business_idea(
    cfg: dict[str, Any],
    *,
    idea_name: str,
    price_usd: str | float | Decimal,
    variable_cost_usd: str | float | Decimal,
    startup_cost_usd: str | float | Decimal,
    monthly_operating_cost_usd: str | float | Decimal,
    cac_usd: str | float | Decimal = "0.00",
    expected_monthly_units: int = 10,
    best_case_units: int = 20,
    worst_case_units: int = 2,
    refund_chargeback_rate_pct: float = 5.0,
) -> dict[str, Any]:
    """Model best/expected/worst/refund scenarios with visible editable assumptions and zero real spend."""
    domains.check_domain_access(cfg, "finance", write=False)
    price = Decimal(str(price_usd))
    vc = Decimal(str(variable_cost_usd))
    startup = Decimal(str(startup_cost_usd))
    op_cost = Decimal(str(monthly_operating_cost_usd))
    cac = Decimal(str(cac_usd))
    ref_rate = Decimal(str(max(0.0, min(100.0, refund_chargeback_rate_pct)))) / Decimal("100")

    def _case(units: int) -> dict[str, str]:
        u = Decimal(str(max(0, units)))
        gross = (u * price).quantize(Decimal("0.01"))
        refunds = (gross * ref_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        net_rev = gross - refunds
        costs = op_cost + (u * (vc + cac))
        monthly_profit = (net_rev - costs).quantize(Decimal("0.01"))
        return {
            "units": str(units),
            "projected_gross_usd": str(gross),
            "projected_refunds_chargebacks_usd": str(refunds),
            "projected_monthly_profit_usd": str(monthly_profit),
        }

    be = scrooge_business.break_even_analysis(startup + op_cost, price, vc + cac)
    return {
        "simulated": True,
        "real_financial_authority": False,
        "idea_name": idea_name,
        "assumptions": {
            "price_usd": str(price),
            "variable_cost_usd": str(vc),
            "startup_cost_usd": str(startup),
            "monthly_operating_cost_usd": str(op_cost),
            "cac_usd": str(cac),
            "refund_chargeback_rate_pct": refund_chargeback_rate_pct,
        },
        "break_even": be,
        "scenarios": {
            "best_case": _case(best_case_units),
            "expected_case": _case(expected_monthly_units),
            "worst_case": _case(worst_case_units),
        },
        "disclaimer": "Simulated projections only; never represent forecasts as actual revenue.",
    }
