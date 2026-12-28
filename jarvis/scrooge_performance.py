"""Scrooge Financial Performance Monitoring: daily, weekly, and monthly reports & underperformance alerts."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, scrooge_accounting, scrooge_capital, scrooge_treasury


def performance_report(
    mem,
    cfg: dict[str, Any],
    *,
    period: str = "monthly",
    min_hourly_usd: str | float = "20.00",
) -> dict[str, Any]:
    """Generate daily, weekly, or monthly performance report and flag underperforming activities."""
    domains.check_domain_access(cfg, "finance", write=False)
    if period not in ("daily", "weekly", "monthly"):
        raise ValueError("Period must be daily, weekly, or monthly.")
    acc = scrooge_accounting.accounting_summary(mem, cfg)
    cap = scrooge_capital.get_capital_state(mem, cfg)
    principal = scrooge_treasury.protected_principal_total(mem, cfg)

    with mem._lock:
        time_rows = mem.db.execute(
            "SELECT project, owner_hours, net_profit_usd FROM scrooge_time_logs"
        ).fetchall() if mem.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scrooge_time_logs'"
        ).fetchone() else []

    total_hours = sum((Decimal(r[1]) for r in time_rows), Decimal("0.00"))
    net_profit = Decimal(acc["net_income_usd"])
    eff_hourly = (net_profit / total_hours).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if total_hours > 0 else Decimal("0.00")

    underperforming: list[dict[str, str]] = []
    min_hr = Decimal(str(min_hourly_usd))
    for proj, hrs_s, np_s in time_rows:
        hrs = Decimal(hrs_s)
        np_d = Decimal(np_s)
        if hrs > 0:
            hr_rate = (np_d / hrs).quantize(Decimal("0.01"))
            if hr_rate < min_hr:
                underperforming.append({
                    "project": proj,
                    "effective_hourly_usd": str(hr_rate),
                    "recommendation": "Reconsider or stop activity; effective hourly return below threshold. Do not increase spend to recover losses.",
                })

    return {
        "period": period,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verified_gross_revenue_usd": acc["verified_revenue_usd"],
        "net_profit_usd": acc["net_income_usd"],
        "estimated_tax_reserves_usd": acc["tax_reserves_usd"],
        "operating_expenses_usd": acc["operating_expenses_usd"],
        "pending_payments_usd": acc["pending_invoices_usd"],
        "owner_contributions_usd": str(principal),
        "protected_principal_usd": cap["protected_principal_usd"],
        "protected_realized_profits_usd": cap["locked_profits_usd"],
        "total_owner_hours": str(total_hours),
        "effective_hourly_earnings_usd": str(eff_hourly),
        "underperforming_activities": underperforming,
        "auto_increase_spend_allowed": False,
    }
