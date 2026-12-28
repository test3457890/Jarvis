"""Scrooge Accounting: Decimal-precision local ledger, duplicate-payment protection, and reporting."""
from __future__ import annotations

import csv
import datetime as dt
import io
import secrets
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from . import domains, memory, scrooge_audit, secure

ENTRY_KINDS = frozenset({
    "gross_income",
    "pending_invoice",
    "received_payment",
    "refund",
    "chargeback",
    "platform_fee",
    "software_expense",
    "hardware_expense",
    "business_expense",
    "investment_gain",
    "investment_loss",
    "tax_reserve",
})

_EXPENSE_KINDS = frozenset({
    "refund",
    "chargeback",
    "platform_fee",
    "software_expense",
    "hardware_expense",
    "business_expense",
})


def _dec(val: Any, *, allow_zero: bool = False) -> Decimal:
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal amount: {val!r}") from exc
    if not d.is_finite():
        raise ValueError("Amount must be finite.")
    if allow_zero:
        if d < Decimal("0"):
            raise ValueError("Amount must be non-negative.")
    else:
        if d <= Decimal("0"):
            raise ValueError("Amount must be positive.")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_accounting_entries (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                amount TEXT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'USD',
                fx_rate_to_usd TEXT NOT NULL DEFAULT '1.000000',
                usd_amount TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                project TEXT NOT NULL DEFAULT '',
                payment_date TEXT NOT NULL,
                supporting_doc TEXT NOT NULL DEFAULT '',
                idempotency_key TEXT UNIQUE,
                verified INTEGER NOT NULL DEFAULT 0,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def record_entry(
    mem,
    cfg: dict[str, Any],
    *,
    kind: str,
    amount: str | float | Decimal,
    currency: str = "USD",
    fx_rate_to_usd: str | float | Decimal = "1.000000",
    category: str = "",
    project: str = "",
    payment_date: str | None = None,
    supporting_doc: str = "",
    idempotency_key: str | None = None,
    verified: bool = False,
    note: str = "",
) -> dict[str, Any]:
    """Record a Decimal-precision accounting entry with duplicate-payment protection."""
    domains.check_domain_access(cfg, "finance", write=False)
    if kind not in ENTRY_KINDS:
        raise ValueError(f"Invalid accounting entry kind '{kind}'.")
    init_db(mem)

    amt_dec = _dec(amount)
    try:
        fx_dec = Decimal(str(fx_rate_to_usd))
        if not fx_dec.is_finite() or fx_dec <= Decimal("0"):
            raise ValueError("FX rate must be positive.")
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid FX rate.") from exc

    usd_dec = (amt_dec * fx_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    pdate = payment_date or dt.date.today().isoformat()
    dt.date.fromisoformat(pdate)  # validate YYYY-MM-DD
    cur = str(currency or "USD").strip().upper()[:6]
    idem = str(idempotency_key).strip()[:120] if idempotency_key else None

    if idem:
        with mem._lock:
            existing = mem.db.execute(
                "SELECT id FROM scrooge_accounting_entries WHERE idempotency_key=?",
                (idem,),
            ).fetchone()
            if existing:
                raise ValueError(f"Duplicate payment/entry blocked (idempotency_key='{idem}').")

    eid = f"acc-{secrets.token_hex(6)}"
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_note = memory.redact(str(note or "").strip())[:400]
    clean_doc = memory.redact(str(supporting_doc or "").strip())[:240]

    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_accounting_entries
               (id, kind, amount, currency, fx_rate_to_usd, usd_amount, category, project,
                payment_date, supporting_doc, idempotency_key, verified, note, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                eid,
                kind,
                str(amt_dec),
                cur,
                str(fx_dec.quantize(Decimal("0.000001"))),
                str(usd_dec),
                memory.redact(str(category or "").strip())[:80],
                memory.redact(str(project or "").strip())[:80],
                pdate,
                clean_doc,
                idem,
                int(bool(verified)),
                clean_note,
                now_iso,
            ),
        )
    scrooge_audit.record_audit(mem, "accounting_entry", {"id": eid, "kind": kind, "usd_amount": str(usd_dec)})
    return {"id": eid, "kind": kind, "usd_amount": str(usd_dec), "currency": cur, "verified": bool(verified)}


def list_entries(mem, cfg: dict[str, Any], *, kind: str | None = None) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        if kind:
            cur = mem.db.execute(
                "SELECT * FROM scrooge_accounting_entries WHERE kind=? ORDER BY payment_date DESC, created_at DESC",
                (kind,),
            )
        else:
            cur = mem.db.execute(
                "SELECT * FROM scrooge_accounting_entries ORDER BY payment_date DESC, created_at DESC"
            )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def accounting_summary(mem, cfg: dict[str, Any]) -> dict[str, Any]:
    """Summarize accounting with strict separation of projected, pending, received, and verified profit."""
    rows = list_entries(mem, cfg)
    gross = Decimal("0.00")
    pending = Decimal("0.00")
    received = Decimal("0.00")
    verified_rev = Decimal("0.00")
    expenses = Decimal("0.00")
    tax_reserves = Decimal("0.00")
    inv_net = Decimal("0.00")

    for r in rows:
        amt = Decimal(r["usd_amount"])
        k = r["kind"]
        if k == "gross_income":
            gross += amt
        elif k == "pending_invoice":
            pending += amt
        elif k == "received_payment":
            received += amt
            if r["verified"]:
                verified_rev += amt
        elif k in _EXPENSE_KINDS:
            expenses += amt
        elif k == "tax_reserve":
            tax_reserves += amt
        elif k == "investment_gain":
            inv_net += amt
        elif k == "investment_loss":
            inv_net -= amt

    verified_profit = (verified_rev - expenses).quantize(Decimal("0.01"))
    net_income = (received - expenses).quantize(Decimal("0.01"))
    return {
        "gross_income_usd": str(gross.quantize(Decimal("0.01"))),
        "pending_invoices_usd": str(pending.quantize(Decimal("0.01"))),
        "received_payments_usd": str(received.quantize(Decimal("0.01"))),
        "verified_revenue_usd": str(verified_rev.quantize(Decimal("0.01"))),
        "operating_expenses_usd": str(expenses.quantize(Decimal("0.01"))),
        "net_income_usd": str(net_income),
        "verified_profit_usd": str(verified_profit),
        "tax_reserves_usd": str(tax_reserves.quantize(Decimal("0.01"))),
        "investment_net_usd": str(inv_net.quantize(Decimal("0.01"))),
        "entry_count": len(rows),
    }


def export_accounting_csv(mem, cfg: dict[str, Any]) -> str:
    rows = list_entries(mem, cfg)
    out = io.StringIO()
    cols = [
        "id", "kind", "amount", "currency", "fx_rate_to_usd", "usd_amount",
        "category", "project", "payment_date", "supporting_doc", "verified", "note",
    ]
    writer = csv.DictWriter(out, fieldnames=cols)
    writer.writeheader()
    for row in rows:
        safe = {}
        for c in cols:
            v = row.get(c, "")
            if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")):
                v = "'" + v
            safe[c] = v
        writer.writerow(safe)
    return out.getvalue()
