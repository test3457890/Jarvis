"""Scrooge Savings: subscription, duplicate-expense, billing-error, and FOSS-alternative analysis.

- Separates verified savings from estimated savings.
- Identifies dependencies before recommending subscription cancellations.
- Never automatically cancels services, switches providers, requests refunds, or makes purchases.
"""
from __future__ import annotations

import datetime as dt
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, secure


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_subscriptions (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                monthly_cost_usd TEXT NOT NULL,
                last_used_days_ago INTEGER NOT NULL DEFAULT 0,
                dependencies TEXT NOT NULL DEFAULT '',
                foss_alternative TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS scrooge_savings_findings (
                id TEXT PRIMARY KEY,
                finding_type TEXT NOT NULL,
                target TEXT NOT NULL,
                monthly_savings_usd TEXT NOT NULL,
                savings_basis TEXT NOT NULL,
                dependencies TEXT NOT NULL,
                recommendation TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def register_subscription(
    mem,
    cfg: dict[str, Any],
    *,
    name: str,
    monthly_cost_usd: str | float | Decimal,
    last_used_days_ago: int = 0,
    dependencies: str = "",
    foss_alternative: str = "",
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    sid = f"sub-{secrets.token_hex(5)}"
    cost = Decimal(str(monthly_cost_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT INTO scrooge_subscriptions (id, name, monthly_cost_usd, last_used_days_ago, dependencies, foss_alternative) VALUES (?,?,?,?,?,?)",
            (sid, str(name)[:100], str(cost), int(last_used_days_ago), str(dependencies)[:240], str(foss_alternative)[:160]),
        )
    return {"id": sid, "name": name, "monthly_cost_usd": str(cost)}


def analyze_savings(mem, cfg: dict[str, Any], *, unused_threshold_days: int = 30) -> dict[str, Any]:
    """Identify duplicate expenses, unused subscriptions, and FOSS alternatives without auto-canceling."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        subs = mem.db.execute("SELECT id, name, monthly_cost_usd, last_used_days_ago, dependencies, foss_alternative FROM scrooge_subscriptions").fetchall()
        has_ledger = mem.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scrooge_ledger'").fetchone()
        ledger = mem.db.execute("SELECT id, kind, amount, category, month, note FROM scrooge_ledger WHERE kind='expense'").fetchall() if has_ledger else []

    findings: list[dict[str, Any]] = []
    estimated_monthly = Decimal("0.00")
    verified_monthly = Decimal("0.00")

    seen_names: dict[str, str] = {}
    for sid, name, cost_str, unused_days, deps, foss in subs:
        cost = Decimal(cost_str)
        nl = name.strip().lower()
        if nl in seen_names:
            findings.append({
                "type": "duplicate_subscription",
                "target": name,
                "monthly_savings_usd": str(cost),
                "basis": "estimated",
                "dependencies": deps or "none_recorded",
                "action": "Owner review recommended; verify duplicate billing before canceling.",
            })
            estimated_monthly += cost
        seen_names[nl] = sid

        if unused_days >= unused_threshold_days:
            findings.append({
                "type": "unused_subscription",
                "target": name,
                "monthly_savings_usd": str(cost),
                "basis": "estimated",
                "dependencies": deps or "Check dependent workflows before cancellation",
                "foss_alternative": foss,
                "action": "Owner review recommended; no automatic cancellation performed.",
            })
            estimated_monthly += cost

    # Detect exact duplicate expenses in same month/category
    seen_exp: dict[tuple[str, str, str], int] = {}
    for _id, _k, amt, cat, month, _note in ledger:
        key = (str(month), str(cat).lower(), str(amt))
        seen_exp[key] = seen_exp.get(key, 0) + 1
        if seen_exp[key] == 2:
            d_amt = Decimal(str(amt)).quantize(Decimal("0.01"))
            findings.append({
                "type": "potential_duplicate_expense",
                "target": f"{cat} ({month})",
                "monthly_savings_usd": str(d_amt),
                "basis": "estimated",
                "dependencies": "none",
                "action": "Verify whether duplicate charge or legitimate identical transaction.",
            })

    return {
        "verified_monthly_savings_usd": str(verified_monthly),
        "estimated_monthly_savings_usd": str(estimated_monthly.quantize(Decimal("0.01"))),
        "findings": findings,
        "auto_cancel_enabled": False,
    }


def auto_cancel_subscription(*args, **kwargs):
    secure.audit("scrooge_auto_cancel_blocked", {})
    raise PermissionError("Automatic subscription cancellation and provider switching are prohibited.")
