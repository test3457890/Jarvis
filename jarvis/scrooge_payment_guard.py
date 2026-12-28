"""Scrooge Customer & Payment Protection: invoice lifecycle, duplicate/fraud checks, and settled-only gating."""
from __future__ import annotations

import datetime as dt
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, scrooge_fraud, secure

REVENUE_STAGES = (
    "quoted",
    "contractually_expected",
    "invoiced",
    "pending_payment",
    "settled_payment",
    "verified_realized_profit",
)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_invoices (
                id TEXT PRIMARY KEY,
                client TEXT NOT NULL,
                platform TEXT NOT NULL,
                amount_usd TEXT NOT NULL,
                stage TEXT NOT NULL,
                invoice_fingerprint TEXT UNIQUE,
                reconciled INTEGER NOT NULL DEFAULT 0,
                refund_requested INTEGER NOT NULL DEFAULT 0,
                chargeback INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def create_invoice(
    mem,
    cfg: dict[str, Any],
    *,
    client: str,
    platform: str,
    amount_usd: str | float | Decimal,
    invoice_fingerprint: str,
    stage: str = "invoiced",
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    if stage not in REVENUE_STAGES:
        raise ValueError(f"Invalid revenue stage '{stage}'.")
    init_db(mem)
    amt = Decimal(str(amount_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    fp = str(invoice_fingerprint or "").strip()[:120]
    if not fp:
        raise ValueError("invoice_fingerprint is required to prevent duplicate invoices.")
    with mem._lock:
        if mem.db.execute("SELECT 1 FROM scrooge_invoices WHERE invoice_fingerprint=?", (fp,)).fetchone():
            raise ValueError(f"Duplicate invoice blocked (fingerprint='{fp}').")
    iid = f"inv-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_invoices
               (id, client, platform, amount_usd, stage, invoice_fingerprint, reconciled, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (iid, str(client)[:100], str(platform)[:60], str(amt), stage, fp, 0, now),
        )
    return {"id": iid, "amount_usd": str(amt), "stage": stage, "contributes_to_operating_funds": False}


def verify_payment_message(message_text: str, *, platform: str = "upwork") -> dict[str, Any]:
    """Detect fake payment confirmations, off-platform requests, and payment redirection fraud."""
    scan = scrooge_fraud.scan_opportunity_fraud(message_text, payment_method=platform)
    return {
        "suspicious": scan["flagged"],
        "warnings": scan["warnings"],
        "safe_to_mark_settled": False,
        "note": "Only reconciled, settled bank/platform statements may mark funds as settled.",
    }


def available_operating_from_invoices(mem, cfg: dict[str, Any]) -> dict[str, str]:
    """Only reconciled, settled payments contribute to available operating funds."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        rows = mem.db.execute("SELECT stage, amount_usd, reconciled, chargeback FROM scrooge_invoices").fetchall()
    settled = Decimal("0.00")
    pending = Decimal("0.00")
    for stage, amt_s, rec, cb in rows:
        if cb:
            continue
        amt = Decimal(amt_s)
        if stage in ("settled_payment", "verified_realized_profit") and rec:
            settled += amt
        else:
            pending += amt
    return {
        "reconciled_settled_usd": str(settled.quantize(Decimal("0.01"))),
        "non_settled_excluded_usd": str(pending.quantize(Decimal("0.01"))),
    }
