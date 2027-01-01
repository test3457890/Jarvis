"""Scrooge Financial Reconciliation: Decimal-precision statement reconciliation and auto-freeze on mismatch."""
from __future__ import annotations

import datetime as dt
import json
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, scrooge_audit, scrooge_circuit_breaker, secure


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_reconciliations (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                statement_balance_usd TEXT NOT NULL,
                ledger_balance_usd TEXT NOT NULL,
                discrepancy_usd TEXT NOT NULL,
                matched INTEGER NOT NULL,
                issues_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def unresolved_accounts(mem) -> list[str]:
    """Accounts whose newest reconciliation did not match."""
    init_db(mem)
    with mem._lock:
        rows = mem.db.execute("SELECT account_id, matched FROM scrooge_reconciliations ORDER BY rowid").fetchall()
    newest = {account: matched for account, matched in rows}
    return sorted(account for account, matched in newest.items() if not matched)


def reconcile_statement(
    mem,
    cfg: dict[str, Any],
    *,
    account_id: str,
    statement_balance_usd: str | float | Decimal,
    ledger_balance_usd: str | float | Decimal,
    statement_txs: list[dict[str, Any]] | None = None,
    ledger_txs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Reconcile local ledger against authoritative statement records. Triggers FINANCIAL_FREEZE on mismatch."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    stmt_bal = Decimal(str(statement_balance_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ledg_bal = Decimal(str(ledger_balance_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    diff = (stmt_bal - ledg_bal).quantize(Decimal("0.01"))

    issues: list[str] = []
    if diff != Decimal("0.00"):
        issues.append(f"Balance mismatch: authoritative=${stmt_bal} vs ledger=${ledg_bal} (diff=${diff}).")

    stmt_ids: dict[str, Decimal] = {}
    for tx in statement_txs or []:
        tid = str(tx.get("id") or "")
        amt = Decimal(str(tx.get("amount_usd", "0.00"))).quantize(Decimal("0.01"))
        if tid in stmt_ids:
            issues.append(f"Duplicate statement transaction '{tid}'.")
        stmt_ids[tid] = amt
        if tx.get("settlement_status") in ("unsettled", "pending"):
            issues.append(f"Unsettled proceeds in statement tx '{tid}'.")

    ledg_ids: dict[str, Decimal] = {}
    for tx in ledger_txs or []:
        tid = str(tx.get("id") or "")
        amt = Decimal(str(tx.get("amount_usd", "0.00"))).quantize(Decimal("0.01"))
        if tid in ledg_ids:
            issues.append(f"Duplicate ledger transaction '{tid}'.")
        ledg_ids[tid] = amt

    for tid, amt in stmt_ids.items():
        if tid not in ledg_ids:
            issues.append(f"Missing transaction in local ledger: '{tid}' (${amt}).")
        elif ledg_ids[tid] != amt:
            issues.append(f"Amount mismatch on tx '{tid}': statement=${amt} vs ledger=${ledg_ids[tid]}.")

    for tid in ledg_ids:
        if tid not in stmt_ids:
            issues.append(f"Unrecognized ledger transaction not in statement: '{tid}'.")

    matched = len(issues) == 0
    rid = f"rec-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_reconciliations
               (id, account_id, statement_balance_usd, ledger_balance_usd, discrepancy_usd, matched, issues_json, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (rid, str(account_id)[:80], str(stmt_bal), str(ledg_bal), str(diff), int(matched), json.dumps(issues), now),
        )

    if not matched:
        scrooge_circuit_breaker.trigger_freeze_or_kill(
            mem,
            cfg,
            state="FINANCIAL_FREEZE",
            reason=f"Reconciliation failure on {account_id}: {issues[0]}",
        )
        secure.audit("scrooge_reconciliation_freeze", {"account_id": account_id, "issues": issues[:5]})
    else:
        scrooge_audit.record_audit(mem, "reconciliation_passed", {"id": rid, "account_id": account_id})

    return {
        "id": rid,
        "matched": matched,
        "frozen": not matched,
        "discrepancy_usd": str(diff),
        "issues": issues,
    }
