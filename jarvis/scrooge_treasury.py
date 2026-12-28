"""Scrooge Treasury Guard: read-only custody tracking, owner contributions, no-debt policy, and financial waterfall.

Invariants:
- JARVIS never acts as a bank, brokerage, crypto exchange, or custodian.
- No actual money is stored inside JARVIS; no crypto wallets are created.
- Third-party investment funds are strictly prohibited.
- Owner contributions are never counted as revenue or investment profit.
- Strict no-debt architecture: margin, leverage, shorting, loans, overdrafts, and credit-funded investing are blocked.
- Owner-controlled treasury policy is protected by SHA-256 integrity hash and read-only OS permissions.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import stat
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from . import config, domains, scrooge_audit, secure

TREASURY_POLICY_VERSION = "2.0.0"

ACCOUNT_ROLES = frozenset({
    "dedicated_bank",
    "brokerage_cash",
    "business_income",
    "protected_capital_reserve",
    "tax_reserve",
    "approved_operating",
    "paper_trading",
})

PROHIBITED_DEBT_PATTERNS = re.compile(
    r"(?:\bmargin\s+account\b|\bleveraged?\s+trad\w*\b|\bshort\s+sell\w*\b|\buncovered\s+derivative\b|"
    r"\bautomatic\s+loan\b|\bcredit[-_\s]?card\s+fund\w*\b|\boverdraft\b|\bborrow\s+to\s+recover\b|"
    r"\bautomatic\s+deposit\b|\bautomatic\s+withdrawal\b|\bautomatic\s+transfer\b|"
    r"\bunfunded\s+commitment\b|\bunapproved\s+recurring\s+subscription\b|\bcreate\s+crypto\s+wallet\b)",
    re.I,
)

# Illustrative policy defaults — NOT actual deposited balances.
DEFAULT_TREASURY_POLICY: dict[str, Any] = {
    "version": TREASURY_POLICY_VERSION,
    "currency": "USD",
    "initial_contribution_example": "500.00",
    "strict_principal_protection": True,
    "limited_risk_capital_enabled": False,
    "safety_buffer_example": "200.00",
    "tax_reserve_example_percent": "25.00",
    "live_trading_enabled": False,
    "paper_trading_enabled": True,
    "automatic_deposits_enabled": False,
    "automatic_withdrawals_enabled": False,
    "automatic_transfers_enabled": False,
    "margin_enabled": False,
    "leverage_enabled": False,
    "borrowing_enabled": False,
    "third_party_funds_enabled": False,
    "paid_data_budget": "0.00",
    "external_spending_budget": "0.00",
    "owner_approval_required": True,
    "fail_closed": True,
}


def _dec(val: Any, *, allow_zero: bool = True) -> Decimal:
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal amount: {val!r}") from exc
    if not d.is_finite():
        raise ValueError("Amount must be finite.")
    if allow_zero and d < Decimal("0"):
        raise ValueError("Amount must be non-negative.")
    if not allow_zero and d <= Decimal("0"):
        raise ValueError("Amount must be positive.")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _policy_path() -> Path:
    return config.APP_DIR / "scrooge_treasury_policy.json"


def _policy_sig_path() -> Path:
    return config.APP_DIR / "scrooge_treasury_policy.sha256"


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _hash(obj: Any) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def ensure_treasury_policy() -> dict[str, Any]:
    path = _policy_path()
    sig = _policy_sig_path()
    if not path.exists():
        config.APP_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(_canonical(DEFAULT_TREASURY_POLICY), encoding="utf-8")
        sig.write_text(_hash(DEFAULT_TREASURY_POLICY), encoding="utf-8")
        if os.name == "posix":
            try:
                os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
                os.chmod(sig, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            except OSError:
                pass
        return dict(DEFAULT_TREASURY_POLICY)
    return load_treasury_policy()


def load_treasury_policy() -> dict[str, Any]:
    path = _policy_path()
    sig = _policy_sig_path()
    if not path.exists() or not sig.exists():
        return ensure_treasury_policy()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        expected = sig.read_text(encoding="utf-8").strip()
    except (OSError, ValueError) as exc:
        raise PermissionError(f"Treasury policy unreadable; failing closed: {exc}") from exc
    if not isinstance(data, dict) or _hash(data) != expected:
        secure.audit("scrooge_treasury_policy_tamper", {"path": str(path)})
        raise PermissionError("Treasury policy integrity verification failed (hash mismatch).")
    return data


def update_treasury_policy(
    updates: dict[str, Any],
    *,
    caller: str = "scrooge",
    owner_authorized: bool = False,
) -> dict[str, Any]:
    if caller.lower() in ("scrooge", "ai", "agent", "llm", "model") or not owner_authorized:
        secure.audit("scrooge_treasury_policy_modify_blocked", {"caller": caller})
        raise PermissionError("Scrooge and AI models cannot modify the owner-controlled treasury policy.")
    cur = load_treasury_policy()
    merged = {**cur, **updates}
    # Non-negotiable invariants for this phase
    merged["live_trading_enabled"] = False
    merged["automatic_deposits_enabled"] = False
    merged["automatic_withdrawals_enabled"] = False
    merged["automatic_transfers_enabled"] = False
    merged["margin_enabled"] = False
    merged["leverage_enabled"] = False
    merged["borrowing_enabled"] = False
    merged["third_party_funds_enabled"] = False
    merged["owner_approval_required"] = True
    merged["fail_closed"] = True

    path = _policy_path()
    sig = _policy_sig_path()
    for p in (path, sig):
        if p.exists() and os.name == "posix":
            try:
                os.chmod(p, stat.S_IWUSR | stat.S_IRUSR)
            except OSError:
                pass
    path.write_text(_canonical(merged), encoding="utf-8")
    sig.write_text(_hash(merged), encoding="utf-8")
    if os.name == "posix":
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            os.chmod(sig, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass
    secure.audit("scrooge_treasury_policy_updated", {"version": merged.get("version")})
    return merged


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_custody_accounts (
                id TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                institution_name TEXT NOT NULL,
                registration_verified INTEGER NOT NULL DEFAULT 0,
                protection_type TEXT NOT NULL DEFAULT 'none',
                read_only INTEGER NOT NULL DEFAULT 1,
                reported_balance_usd TEXT NOT NULL DEFAULT '0.00',
                settled_balance_usd TEXT NOT NULL DEFAULT '0.00',
                last_verified_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_contributions (
                tx_id TEXT PRIMARY KEY,
                tx_date TEXT NOT NULL,
                kind TEXT NOT NULL,
                amount_usd TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'USD',
                source TEXT NOT NULL,
                settlement_status TEXT NOT NULL,
                owner_identity TEXT NOT NULL,
                account_location TEXT NOT NULL,
                protected_capital INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def register_custody_account(
    mem,
    cfg: dict[str, Any],
    *,
    role: str,
    institution_name: str,
    registration_verified: bool = False,
    protection_type: str = "FDIC",
    reported_balance_usd: str | float | Decimal = "0.00",
    settled_balance_usd: str | float | Decimal = "0.00",
) -> dict[str, Any]:
    """Register a read-only representation of an external regulated financial account."""
    domains.check_domain_access(cfg, "finance", write=False)
    if role not in ACCOUNT_ROLES:
        raise ValueError(f"Invalid account role '{role}'.")
    if "crypto" in str(institution_name).lower() and role != "paper_trading":
        raise PermissionError("Cryptocurrency wallets cannot be used as regulated financial custody.")
    init_db(mem)
    aid = f"acct-{secrets.token_hex(5)}"
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rep = _dec(reported_balance_usd)
    stl = _dec(settled_balance_usd)
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_custody_accounts
               (id, role, institution_name, registration_verified, protection_type, read_only,
                reported_balance_usd, settled_balance_usd, last_verified_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (aid, role, str(institution_name)[:120], int(bool(registration_verified)), str(protection_type)[:40], 1, str(rep), str(stl), now_iso),
        )
    return {
        "id": aid,
        "role": role,
        "read_only": True,
        "protection_disclaimer": "FDIC/SIPC protects against institution failure per statutory limits, not investment losses.",
    }


def record_owner_contribution(
    mem,
    cfg: dict[str, Any],
    *,
    tx_id: str,
    amount_usd: str | float | Decimal,
    source: str,
    owner_identity: str,
    account_location: str,
    tx_date: str | None = None,
    currency: str = "USD",
    settlement_status: str = "settled",
    protected_capital: bool = True,
    is_third_party: bool = False,
) -> dict[str, Any]:
    """Record an individual owner contribution. Never counted as revenue or investment profit."""
    domains.check_domain_access(cfg, "finance", write=False)
    if is_third_party:
        secure.audit("scrooge_third_party_funds_blocked", {"source": source[:80]})
        raise PermissionError("Third-party investment funds are strictly prohibited in this phase.")
    if settlement_status not in ("settled", "pending", "unsettled"):
        raise ValueError("Invalid settlement_status.")
    init_db(mem)
    amt = _dec(amount_usd, allow_zero=False)
    d = tx_date or dt.date.today().isoformat()
    dt.date.fromisoformat(d)
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_contributions
               (tx_id, tx_date, kind, amount_usd, currency, source, settlement_status,
                owner_identity, account_location, protected_capital, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(tx_id).strip()[:80],
                d,
                "contribution",
                str(amt),
                str(currency or "USD").upper()[:6],
                str(source)[:100],
                settlement_status,
                str(owner_identity)[:100],
                str(account_location)[:120],
                int(bool(protected_capital)),
                now_iso,
            ),
        )
    scrooge_audit.record_audit(mem, "owner_contribution", {"tx_id": tx_id, "amount_usd": str(amt), "settlement_status": settlement_status})
    return {"tx_id": tx_id, "kind": "contribution", "amount_usd": str(amt), "protected_capital": bool(protected_capital)}


def record_owner_withdrawal(
    mem,
    cfg: dict[str, Any],
    *,
    tx_id: str,
    amount_usd: str | float | Decimal,
    destination: str,
    owner_identity: str,
    account_location: str,
    owner_authorized: bool = False,
    tx_date: str | None = None,
) -> dict[str, Any]:
    """Record an owner-authorized withdrawal separately (never classified as an investment loss)."""
    domains.check_domain_access(cfg, "finance", write=False)
    if not owner_authorized:
        raise PermissionError("Owner-authorized withdrawal requires explicit owner authorization.")
    init_db(mem)
    amt = _dec(amount_usd, allow_zero=False)
    d = tx_date or dt.date.today().isoformat()
    dt.date.fromisoformat(d)
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_contributions
               (tx_id, tx_date, kind, amount_usd, currency, source, settlement_status,
                owner_identity, account_location, protected_capital, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (str(tx_id).strip()[:80], d, "withdrawal", str(amt), "USD", str(destination)[:100], "settled", str(owner_identity)[:100], str(account_location)[:120], 0, now_iso),
        )
    scrooge_audit.record_audit(mem, "owner_withdrawal", {"tx_id": tx_id, "amount_usd": str(amt)})
    return {"tx_id": tx_id, "kind": "withdrawal", "amount_usd": str(amt), "classified_as_loss": False}


def protected_principal_total(mem, cfg: dict[str, Any]) -> Decimal:
    """Compute net settled protected owner principal."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        rows = mem.db.execute(
            "SELECT kind, amount_usd, settlement_status, protected_capital FROM scrooge_contributions"
        ).fetchall()
    total = Decimal("0.00")
    for kind, amt, status, prot in rows:
        if status != "settled":
            continue
        d = Decimal(amt)
        if kind == "contribution" and prot:
            total += d
        elif kind == "withdrawal":
            total -= d
    return max(Decimal("0.00"), total.quantize(Decimal("0.01")))


def check_no_debt_policy(action_description: str, *, available_settled_cash: Decimal, required_amount: Decimal) -> dict[str, Any]:
    """Enforce strict no-debt policy and require fully funded obligations."""
    if PROHIBITED_DEBT_PATTERNS.search(action_description or ""):
        secure.audit("scrooge_no_debt_violation", {"action": action_description[:120]})
        raise PermissionError("Blocked by Scrooge no-debt policy: borrowing, margin, leverage, shorting, and credit-funded activity are prohibited.")
    if required_amount > available_settled_cash:
        raise PermissionError(
            f"Blocked by fully-funded requirement: required ${required_amount} exceeds available settled cash ${available_settled_cash}."
        )
    return {"compliant": True, "no_debt": True}


def compute_waterfall(
    *,
    settled_cash: str | float | Decimal,
    outstanding_liabilities: str | float | Decimal = "0.00",
    protected_principal: str | float | Decimal = "0.00",
    tax_reserves: str | float | Decimal = "0.00",
    refund_chargeback_reserves: str | float | Decimal = "0.00",
    safety_buffer: str | float | Decimal = "0.00",
    protected_realized_profits: str | float | Decimal = "0.00",
    approved_operating_capital: str | float | Decimal = "0.00",
    committed_expenditures: str | float | Decimal = "0.00",
) -> dict[str, Any]:
    """Allocate verified settled funds in strict 8-step priority without double-counting reserves."""
    cash = _dec(settled_cash)
    alloc_specs = [
        ("1_outstanding_liabilities", _dec(outstanding_liabilities)),
        ("2_protected_principal", _dec(protected_principal)),
        ("3_tax_reserves", _dec(tax_reserves)),
        ("4_refund_chargeback_reserves", _dec(refund_chargeback_reserves)),
        ("5_safety_buffer", _dec(safety_buffer)),
        ("6_protected_realized_profits", _dec(protected_realized_profits)),
        ("7_approved_operating_capital", _dec(approved_operating_capital)),
        ("committed_expenditures", _dec(committed_expenditures)),
    ]
    remaining = cash
    allocations: dict[str, str] = {}
    total_reserved = Decimal("0.00")
    for name, req in alloc_specs:
        funded = min(remaining, req)
        remaining = (remaining - funded).quantize(Decimal("0.01"))
        allocations[name] = str(funded)
        total_reserved += req

    deployable = max(Decimal("0.00"), (cash - total_reserved).quantize(Decimal("0.01")))
    allocations["8_eligible_investment_capital"] = str(deployable)
    return {
        "settled_cash_usd": str(cash),
        "total_reserves_and_obligations_usd": str(total_reserved.quantize(Decimal("0.01"))),
        "potentially_deployable_cash_usd": str(deployable),
        "automatically_authorized": False,
        "allocations": allocations,
    }
