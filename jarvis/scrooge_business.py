"""Scrooge Business: active projects, zero-default spending controls, and break-even analysis."""
from __future__ import annotations

import datetime as dt
import secrets
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from . import domains, memory, scrooge_audit, secure

SPEND_CATEGORIES = frozenset({
    "daily",
    "monthly",
    "per_project",
    "software_subscription",
    "external_api",
    "advertising",
    "cloud_computing",
    "marketplace_fee",
})


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                budget_usd TEXT NOT NULL,
                spent_usd TEXT NOT NULL DEFAULT '0.00',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_spending_limits (
                category TEXT PRIMARY KEY,
                limit_usd TEXT NOT NULL DEFAULT '0.00',
                spent_usd TEXT NOT NULL DEFAULT '0.00',
                updated_at TEXT NOT NULL
            );
            """
        )
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for cat in SPEND_CATEGORIES:
            mem.db.execute(
                "INSERT OR IGNORE INTO scrooge_spending_limits (category, limit_usd, spent_usd, updated_at) VALUES (?,?,?,?)",
                (cat, "0.00", "0.00", now),
            )
        mem.db.commit()


def _dec(val: Any) -> Decimal:
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal amount: {val!r}") from exc
    if not d.is_finite() or d < Decimal("0"):
        raise ValueError("Amount must be finite and non-negative.")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_spending_limits(mem, cfg: dict[str, Any]) -> dict[str, dict[str, str]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        rows = mem.db.execute("SELECT category, limit_usd, spent_usd, updated_at FROM scrooge_spending_limits").fetchall()
    return {
        cat: {"limit_usd": lim, "spent_usd": sp, "updated_at": upd}
        for cat, lim, sp, upd in rows
    }


def set_spending_limit(
    mem,
    cfg: dict[str, Any],
    category: str,
    limit_usd: str | float | Decimal,
    *,
    owner_approved: bool = False,
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    if category not in SPEND_CATEGORIES:
        raise ValueError(f"Unknown spending category '{category}'.")
    if not owner_approved:
        raise PermissionError("Changing spending limits requires explicit owner authorization.")
    init_db(mem)
    lim = _dec(limit_usd)
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            "UPDATE scrooge_spending_limits SET limit_usd=?, updated_at=? WHERE category=?",
            (str(lim), now, category),
        )
    scrooge_audit.record_audit(mem, "spending_limit_updated", {"category": category, "limit_usd": str(lim)})
    return {"category": category, "limit_usd": str(lim)}


def check_spending_allowed(
    mem,
    cfg: dict[str, Any],
    *,
    category: str,
    amount_usd: str | float | Decimal,
    owner_approved: bool = False,
) -> dict[str, Any]:
    """Fail-closed spending limit check. Defaults to $0.00 external spending authorization."""
    domains.check_domain_access(cfg, "finance", write=False)
    if category not in SPEND_CATEGORIES:
        raise ValueError(f"Unknown spending category '{category}'.")
    init_db(mem)
    amt = _dec(amount_usd)
    if amt <= Decimal("0.00"):
        return {"allowed": True, "category": category, "amount_usd": "0.00", "remaining_usd": "0.00"}
    if not owner_approved:
        secure.audit("scrooge_spend_blocked_no_approval", {"category": category, "amount": str(amt)})
        raise PermissionError("Spending blocked: Scrooge cannot spend money without explicit owner approval.")
    with mem._lock:
        row = mem.db.execute(
            "SELECT limit_usd, spent_usd FROM scrooge_spending_limits WHERE category=?",
            (category,),
        ).fetchone()
    lim = Decimal(row[0]) if row else Decimal("0.00")
    spent = Decimal(row[1]) if row else Decimal("0.00")
    if spent + amt > lim:
        secure.audit("scrooge_spend_limit_exceeded", {"category": category, "limit": str(lim), "requested": str(amt)})
        raise PermissionError(
            f"Spending limit exceeded for '{category}': limit=${lim}, already spent=${spent}, requested=${amt}."
        )
    return {"allowed": True, "category": category, "amount_usd": str(amt), "remaining_usd": str(lim - spent - amt)}


def break_even_analysis(
    fixed_cost: str | float | Decimal,
    unit_revenue: str | float | Decimal,
    unit_variable_cost: str | float | Decimal = "0.00",
) -> dict[str, Any]:
    """Calculate exact Decimal break-even units and revenue before recommending paid services."""
    fc = _dec(fixed_cost)
    rev = _dec(unit_revenue)
    vc = _dec(unit_variable_cost)
    contribution = rev - vc
    if contribution <= Decimal("0.00"):
        return {
            "viable": False,
            "contribution_margin": str(contribution),
            "break_even_units": None,
            "break_even_revenue": None,
            "reason": "Unit revenue does not exceed unit variable cost.",
        }
    units = (fc / contribution).to_integral_value(rounding="ROUND_CEILING")
    be_rev = (units * rev).quantize(Decimal("0.01"))
    return {
        "viable": True,
        "fixed_cost": str(fc),
        "contribution_margin": str(contribution),
        "break_even_units": int(units),
        "break_even_revenue": str(be_rev),
    }


def create_project(mem, cfg: dict[str, Any], name: str, budget_usd: str | float | Decimal = "0.00") -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    clean = memory.redact(str(name or "").strip())[:100]
    if not clean:
        raise ValueError("Project name is required.")
    pid = f"prj-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    budget = _dec(budget_usd)
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT INTO scrooge_projects (id, name, status, budget_usd, spent_usd, created_at) VALUES (?,?,?,?,?,?)",
            (pid, clean, "active", str(budget), "0.00", now),
        )
    return {"id": pid, "name": clean, "status": "active", "budget_usd": str(budget)}


def list_projects(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_projects ORDER BY created_at DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
