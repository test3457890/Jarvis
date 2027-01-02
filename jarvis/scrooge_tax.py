"""Scrooge Tax Assistant: local-only tax research, obligation tracking, and reserve estimation.

Does NOT automatically file tax returns or make tax payments.
Does NOT invent statutory thresholds or tax rates.
"""
from __future__ import annotations

import datetime as dt
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, scrooge_accounting, secure


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_tax_obligations (
                id TEXT PRIMARY KEY,
                jurisdiction TEXT NOT NULL,
                tax_type TEXT NOT NULL,
                applicable INTEGER NOT NULL,
                source TEXT NOT NULL,
                notes TEXT NOT NULL,
                verified_at TEXT NOT NULL,
                expires_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def record_tax_obligation(
    mem,
    cfg: dict[str, Any],
    *,
    jurisdiction: str,
    tax_type: str,
    applicable: bool,
    source: str = "IRS",
    notes: str = "",
    expires_days: int = 90,
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    if tax_type not in ("self_employment", "estimated_quarterly", "sales_tax", "vat", "income_tax", "capital_gains", "information_return"):
        raise ValueError("Unsupported tax_type.")
    init_db(mem)
    now = dt.datetime.now(dt.timezone.utc)
    oid = f"tax-{secrets.token_hex(5)}"
    v_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    e_at = (now + dt.timedelta(days=max(1, min(365, int(expires_days))))).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_tax_obligations
               (id, jurisdiction, tax_type, applicable, source, notes, verified_at, expires_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (oid, str(jurisdiction)[:40], tax_type, int(bool(applicable)), str(source)[:40], str(notes)[:500], v_at, e_at),
        )
    return {"id": oid, "jurisdiction": jurisdiction, "tax_type": tax_type, "applicable": bool(applicable)}


def list_tax_obligations(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_tax_obligations ORDER BY verified_at DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def estimate_tax_reserve(mem, cfg: dict[str, Any], *, reserve_pct: str | float = "25.00") -> dict[str, Any]:
    """Compute conservative tax reserve estimate from verified/received net income."""
    domains.check_domain_access(cfg, "finance", write=False)
    pct = Decimal(str(reserve_pct))
    if pct < Decimal("0") or pct > Decimal("60"):
        raise ValueError("Reserve percentage must be between 0 and 60.")
    summary = scrooge_accounting.accounting_summary(mem, cfg)
    net = max(Decimal("0.00"), Decimal(summary["net_income_usd"]))
    recommended = (net * pct / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    recorded = Decimal(summary["tax_reserves_usd"])
    shortfall = max(Decimal("0.00"), (recommended - recorded).quantize(Decimal("0.01")))
    return {
        "net_income_usd": str(net),
        "reserve_pct": str(pct.quantize(Decimal("0.01"))),
        "recommended_reserve_usd": str(recommended),
        "recorded_reserve_usd": str(recorded),
        "shortfall_usd": str(shortfall),
        "auto_file_enabled": False,
        "auto_pay_enabled": False,
        "disclaimer": "Estimate only for owner planning. Consult a qualified tax professional; no returns are filed automatically.",
    }


def file_tax_return(*args, **kwargs):
    secure.audit("scrooge_tax_auto_file_blocked", {})
    raise PermissionError("Automatic tax filing is strictly prohibited.")


def pay_taxes(*args, **kwargs):
    secure.audit("scrooge_tax_auto_pay_blocked", {})
    raise PermissionError("Automatic tax payments are strictly prohibited.")
