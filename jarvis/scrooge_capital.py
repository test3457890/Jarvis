"""Scrooge Capital Protection Engine: principal protection, high-water mark, profit locking, and atomic reservations."""
from __future__ import annotations

import datetime as dt
import re
import secrets
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from . import domains, owner_auth, scrooge_audit, scrooge_circuit_breaker, scrooge_treasury, secure

CAPITAL_POLICIES = ("strict_principal_protection", "limited_risk_capital")

_MARTINGALE_RE = re.compile(
    r"(?:\bmartingale\b|\bdouble\s+(?:down|position)\s+to\s+recover\b|\buncontrolled\s+averaging\s+down\b|"
    r"\breplenish\s+from\s+protected\s+capital\b|\bcredit[-_\s]?card\s+loss\b)",
    re.I,
)

DEFAULT_RISK_LIMITS: dict[str, str] = {
    "max_position_size_usd": "100.00",
    "max_total_market_exposure_usd": "250.00",
    "max_issuer_exposure_usd": "100.00",
    "max_sector_concentration_pct": "35.00",
    "max_foreign_exposure_usd": "0.00",
    "max_daily_loss_usd": "25.00",
    "max_weekly_loss_usd": "50.00",
    "max_monthly_loss_usd": "100.00",
    "max_portfolio_drawdown_pct": "15.00",
    "max_pending_commitments_usd": "100.00",
    "max_operating_expenses_usd": "50.00",
    "max_transaction_fees_usd": "10.00",
    "max_currency_exposure_usd": "0.00",
}


def _dec(val: Any) -> Decimal:
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal value: {val!r}") from exc
    if not d.is_finite():
        raise ValueError("Value must be finite.")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_capital_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                policy TEXT NOT NULL DEFAULT 'strict_principal_protection',
                protected_principal_usd TEXT NOT NULL DEFAULT '0.00',
                locked_profits_usd TEXT NOT NULL DEFAULT '0.00',
                high_water_mark_usd TEXT NOT NULL DEFAULT '0.00',
                cumulative_deposits_usd TEXT NOT NULL DEFAULT '0.00',
                cumulative_withdrawals_usd TEXT NOT NULL DEFAULT '0.00',
                max_drawdown_pct TEXT NOT NULL DEFAULT '0.00',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_reservations (
                id TEXT PRIMARY KEY,
                purpose TEXT NOT NULL,
                amount_usd TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        mem.db.execute(
            "INSERT OR IGNORE INTO scrooge_capital_state (id, updated_at) VALUES (1, ?)",
            (now,),
        )
        mem.db.commit()


def get_capital_state(mem, cfg: dict[str, Any]) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_capital_state WHERE id=1")
        row = cur.fetchone()
        cols = [d[0] for d in cur.description]
        state = dict(zip(cols, row))
        res_rows = mem.db.execute(
            "SELECT amount_usd FROM scrooge_reservations WHERE status='active'"
        ).fetchall()
    reserved = sum((Decimal(r[0]) for r in res_rows), Decimal("0.00")).quantize(Decimal("0.01"))
    floor = (Decimal(state["protected_principal_usd"]) + Decimal(state["locked_profits_usd"])).quantize(Decimal("0.01"))
    state["protected_floor_usd"] = str(floor)
    state["active_reservations_usd"] = str(reserved)
    return state


def update_protected_floor(
    mem,
    cfg: dict[str, Any],
    *,
    protected_principal_usd: str | float | Decimal | None = None,
    lock_additional_profit_usd: str | float | Decimal = "0.00",
    owner_passphrase: str = "",
) -> dict[str, Any]:
    """Increase protected principal or lock realized profits. Scrooge cannot reduce the protected floor."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    cur = get_capital_state(mem, cfg)
    cur_prin = Decimal(cur["protected_principal_usd"])
    cur_locked = Decimal(cur["locked_profits_usd"])

    new_prin = _dec(protected_principal_usd) if protected_principal_usd is not None else cur_prin
    add_lock = _dec(lock_additional_profit_usd)
    if add_lock < Decimal("0.00"):
        raise ValueError("Cannot lock negative profit.")

    if new_prin < cur_prin:
        try:
            owner_auth.require_owner(owner_passphrase, "scrooge_floor_reduction")
        except PermissionError as exc:
            secure.audit("scrooge_floor_reduction_blocked", {"cur": str(cur_prin), "requested": str(new_prin)})
            raise PermissionError(f"Scrooge cannot reduce the protected capital floor. {exc}") from exc

    new_locked = (cur_locked + add_lock).quantize(Decimal("0.01"))
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            "UPDATE scrooge_capital_state SET protected_principal_usd=?, locked_profits_usd=?, updated_at=? WHERE id=1",
            (str(new_prin), str(new_locked), now),
        )
    scrooge_audit.record_audit(mem, "capital_floor_updated", {"principal": str(new_prin), "locked_profits": str(new_locked)})
    return get_capital_state(mem, cfg)


def update_high_water_mark(
    mem,
    cfg: dict[str, Any],
    *,
    verified_equity_usd: str | float | Decimal,
    net_new_deposit_usd: str | float | Decimal = "0.00",
    net_withdrawal_usd: str | float | Decimal = "0.00",
) -> dict[str, Any]:
    """Adjust HWM for owner deposits/withdrawals so deposits never artificially inflate performance."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    cur = get_capital_state(mem, cfg)
    eq = _dec(verified_equity_usd)
    dep = _dec(net_new_deposit_usd)
    wdr = _dec(net_withdrawal_usd)

    prev_hwm = Decimal(cur["high_water_mark_usd"])
    # Shift previous HWM by external cash flows (deposits raise baseline, withdrawals lower baseline)
    adjusted_prev_hwm = max(Decimal("0.00"), (prev_hwm + dep - wdr).quantize(Decimal("0.01")))
    new_hwm = max(adjusted_prev_hwm, eq)

    drawdown_pct = Decimal("0.00")
    if new_hwm > Decimal("0.00") and eq < new_hwm:
        drawdown_pct = (((new_hwm - eq) / new_hwm) * Decimal("100")).quantize(Decimal("0.01"))
    max_dd = max(Decimal(cur["max_drawdown_pct"]), drawdown_pct)

    cum_dep = (Decimal(cur["cumulative_deposits_usd"]) + dep).quantize(Decimal("0.01"))
    cum_wdr = (Decimal(cur["cumulative_withdrawals_usd"]) + wdr).quantize(Decimal("0.01"))
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """UPDATE scrooge_capital_state
               SET high_water_mark_usd=?, cumulative_deposits_usd=?, cumulative_withdrawals_usd=?,
                   max_drawdown_pct=?, updated_at=? WHERE id=1""",
            (str(new_hwm), str(cum_dep), str(cum_wdr), str(max_dd), now),
        )
    return {
        "verified_equity_usd": str(eq),
        "high_water_mark_usd": str(new_hwm),
        "current_drawdown_pct": str(drawdown_pct),
        "max_drawdown_pct": str(max_dd),
    }


def evaluate_proposal_capital(
    mem,
    cfg: dict[str, Any],
    *,
    proposal_description: str,
    requested_amount_usd: str | float | Decimal,
    settled_cash_usd: str | float | Decimal,
    unrealized_gains_usd: str | float | Decimal = "0.00",
    pending_invoices_usd: str | float | Decimal = "0.00",
    tax_reserves_usd: str | float | Decimal = "0.00",
    safety_buffer_usd: str | float | Decimal = "0.00",
    outstanding_liabilities_usd: str | float | Decimal = "0.00",
    risk_limits: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Deterministically verify whether a proposal is permitted under protected capital & risk limits."""
    domains.check_domain_access(cfg, "finance", write=False)
    scrooge_treasury.load_treasury_policy()
    scrooge_circuit_breaker.require_not_frozen(mem, cfg)
    if _MARTINGALE_RE.search(proposal_description or ""):
        secure.audit("scrooge_martingale_blocked", {"desc": proposal_description[:120]})
        raise PermissionError("Prohibited strategy: martingale, doubling down, and credit-card loss recovery are blocked.")

    req = _dec(requested_amount_usd)
    settled = _dec(settled_cash_usd)
    # Unrealized gains and pending invoices are NEVER spendable or deployable
    _ = _dec(unrealized_gains_usd)
    _ = _dec(pending_invoices_usd)

    cap = get_capital_state(mem, cfg)
    wf = scrooge_treasury.compute_waterfall(
        settled_cash=settled,
        outstanding_liabilities=outstanding_liabilities_usd,
        protected_principal=cap["protected_principal_usd"],
        tax_reserves=tax_reserves_usd,
        safety_buffer=safety_buffer_usd,
        protected_realized_profits=cap["locked_profits_usd"],
        committed_expenditures=cap["active_reservations_usd"],
    )
    deployable = Decimal(wf["potentially_deployable_cash_usd"])
    limits = {**DEFAULT_RISK_LIMITS, **(risk_limits or {})}
    max_pos = Decimal(limits["max_position_size_usd"])

    if req > deployable:
        raise PermissionError(
            f"Capital protection block: requested ${req} exceeds potentially deployable settled cash ${deployable} "
            "(protected principal, reserves, unrealized gains, and pending invoices excluded)."
        )
    if req > max_pos:
        raise PermissionError(f"Risk limit block: requested ${req} exceeds max_position_size_usd ${max_pos}.")
    return {
        "permitted": True,
        "requested_usd": str(req),
        "deployable_cash_usd": str(deployable),
        "waterfall": wf,
    }


def reserve_funds_atomic(
    mem,
    cfg: dict[str, Any],
    *,
    purpose: str,
    amount_usd: str | float | Decimal,
    available_deployable_usd: str | float | Decimal,
) -> dict[str, Any]:
    """Atomically reserve funds in SQLite so concurrent proposals cannot overspend."""
    domains.check_domain_access(cfg, "finance", write=False)
    scrooge_treasury.load_treasury_policy()
    scrooge_circuit_breaker.require_not_frozen(mem, cfg)
    init_db(mem)
    amt = _dec(amount_usd)
    avail = _dec(available_deployable_usd)
    if amt <= Decimal("0.00"):
        raise ValueError("Reservation amount must be positive.")
    rid = f"res-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock:
        mem.db.execute("BEGIN IMMEDIATE")
        try:
            rows = mem.db.execute("SELECT amount_usd FROM scrooge_reservations WHERE status='active'").fetchall()
            already = sum((Decimal(r[0]) for r in rows), Decimal("0.00")).quantize(Decimal("0.01"))
            if already + amt > avail:
                mem.db.rollback()
                raise PermissionError(
                    f"Atomic reservation failed: ${already} reserved + ${amt} requested > ${avail} available."
                )
            mem.db.execute(
                "INSERT INTO scrooge_reservations (id, purpose, amount_usd, status, created_at) VALUES (?,?,?,?,?)",
                (rid, str(purpose)[:120], str(amt), "active", now),
            )
            mem.db.commit()
        except Exception:
            if mem.db.in_transaction:
                mem.db.rollback()
            raise
    return {"id": rid, "purpose": purpose, "amount_usd": str(amt), "status": "active"}


def release_reservation(mem, cfg: dict[str, Any], reservation_id: str) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock, mem.db:
        cur = mem.db.execute("UPDATE scrooge_reservations SET status='released' WHERE id=? AND status='active'", (reservation_id,))
    return {"id": reservation_id, "released": cur.rowcount > 0}
