"""Scrooge Paper-Trading & Product Margin Simulator (Strictly Read-Only Finance Domain).

All market simulations, virtual trades, and product/merch margin calculations run
locally in SQLite and are gated by `domains.check_domain_access(cfg, "finance", write=False)`.
No real-money brokerage APIs, bank transfers, or live order placements exist here.
"""
from __future__ import annotations

import re
import secrets
import time
from typing import Any

from . import domains, secure
from .skills import skill

_ILLICIT_FINANCE_RE = re.compile(
    r"(?:\.onion\b|\bdark\s*web\b|\btor\s+market\b|\billegal\b|\bcontraband\b|\bweapon\b|\bdrug\s+sale\b|"
    r"\bsell\s+(?:user\s+)?data\b|\bpump\s+and\s+dump\b|\binsider\s+trading\b|\bmoney\s+launder\w*\b|"
    r"\bwash\s+trad\w*\b|\bwire\s+transfer\b|\bplace\s+real\s+order\b|\bconnect\s+bank\b)",
    re.I,
)


def check_scrooge_compliance(text: str) -> None:
    """Deterministic legal/ethical guardrail blocking illicit, dark-web, or real-money requests."""
    if _ILLICIT_FINANCE_RE.search(text or ""):
        secure.audit("scrooge_compliance_blocked", {"reason": "illicit_or_prohibited_financial_action"})
        raise PermissionError(
            "Blocked by Scrooge compliance policy: illicit, dark-web, data-brokering, market-manipulation, "
            "and real-money brokerage actions are strictly prohibited."
        )


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_portfolios (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                cash REAL NOT NULL,
                starting_cash REAL NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_positions (
                portfolio_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                qty REAL NOT NULL,
                avg_cost REAL NOT NULL,
                PRIMARY KEY (portfolio_id, symbol)
            );
            CREATE TABLE IF NOT EXISTS scrooge_trades (
                id TEXT PRIMARY KEY,
                portfolio_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                qty REAL NOT NULL,
                price REAL NOT NULL,
                ts REAL NOT NULL
            );
            """
        )
        mem.db.commit()


def create_portfolio(mem, cfg: dict, name: str, starting_cash: float = 10000.0) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    clean_name = str(name or "").strip()[:60]
    if not clean_name:
        raise ValueError("Portfolio name is required.")
    cash = float(starting_cash)
    if cash <= 0 or cash > 100_000_000:
        raise ValueError("Starting paper cash must be between 0 and 100,000,000.")
    init_db(mem)
    pid = f"sim-{secrets.token_hex(4)}"
    now = time.time()
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT INTO scrooge_portfolios(id, name, cash, starting_cash, created_at) VALUES (?,?,?,?,?)",
            (pid, clean_name, cash, cash, now),
        )
    secure.audit("scrooge_paper_portfolio_created", {"id": pid, "starting_cash": cash})
    return portfolio_summary(mem, cfg, pid)


def simulate_trade(
    mem,
    cfg: dict,
    portfolio_id: str,
    symbol: str,
    side: str,
    qty: float,
    price: float,
) -> dict[str, Any]:
    """Execute a strictly simulated BUY or SELL trade in SQLite paper-trading ledger."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    sym = str(symbol or "").strip().upper()[:12]
    if not sym or not sym.replace(".", "").isalnum():
        raise ValueError("Provide a valid ticker symbol.")
    op = str(side or "").strip().upper()
    if op not in ("BUY", "SELL"):
        raise ValueError("Trade side must be BUY or SELL.")
    q = float(qty)
    p = float(price)
    if q <= 0 or p <= 0:
        raise ValueError("Quantity and price must be positive.")

    with mem._lock:
        row = mem.db.execute("SELECT cash FROM scrooge_portfolios WHERE id=?", (portfolio_id,)).fetchone()
        if not row:
            raise ValueError(f"Paper portfolio '{portfolio_id}' not found.")
        cash = float(row[0])
        pos = mem.db.execute(
            "SELECT qty, avg_cost FROM scrooge_positions WHERE portfolio_id=? AND symbol=?",
            (portfolio_id, sym),
        ).fetchone()
        cur_qty = float(pos[0]) if pos else 0.0
        cur_cost = float(pos[1]) if pos else 0.0
        notional = round(q * p, 4)

        if op == "BUY":
            if notional > cash + 1e-9:
                raise ValueError(f"Insufficient paper cash (${cash:.2f} available, ${notional:.2f} required).")
            new_qty = cur_qty + q
            new_cost = ((cur_qty * cur_cost) + notional) / new_qty
            new_cash = round(cash - notional, 4)
            mem.db.execute(
                "INSERT OR REPLACE INTO scrooge_positions(portfolio_id, symbol, qty, avg_cost) VALUES (?,?,?,?)",
                (portfolio_id, sym, new_qty, round(new_cost, 6)),
            )
        else:
            if q > cur_qty + 1e-9:
                raise ValueError(f"Insufficient paper shares ({cur_qty} {sym} held, {q} requested).")
            new_qty = round(cur_qty - q, 8)
            new_cash = round(cash + notional, 4)
            if new_qty <= 1e-9:
                mem.db.execute(
                    "DELETE FROM scrooge_positions WHERE portfolio_id=? AND symbol=?",
                    (portfolio_id, sym),
                )
            else:
                mem.db.execute(
                    "UPDATE scrooge_positions SET qty=? WHERE portfolio_id=? AND symbol=?",
                    (new_qty, portfolio_id, sym),
                )

        tid = f"tr-{secrets.token_hex(5)}"
        mem.db.execute("UPDATE scrooge_portfolios SET cash=? WHERE id=?", (new_cash, portfolio_id))
        mem.db.execute(
            "INSERT INTO scrooge_trades(id, portfolio_id, symbol, side, qty, price, ts) VALUES (?,?,?,?,?,?,?)",
            (tid, portfolio_id, sym, op, q, p, time.time()),
        )
        mem.db.commit()

    secure.audit("scrooge_paper_trade", {"portfolio": portfolio_id, "symbol": sym, "side": op, "qty": q, "price": p})
    return portfolio_summary(mem, cfg, portfolio_id)


def portfolio_summary(
    mem,
    cfg: dict,
    portfolio_id: str,
    market_prices: dict[str, float] | None = None,
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    prices = {str(k).upper(): float(v) for k, v in (market_prices or {}).items()}
    with mem._lock:
        prow = mem.db.execute(
            "SELECT id, name, cash, starting_cash, created_at FROM scrooge_portfolios WHERE id=?",
            (portfolio_id,),
        ).fetchone()
        if not prow:
            raise ValueError(f"Paper portfolio '{portfolio_id}' not found.")
        pos_rows = mem.db.execute(
            "SELECT symbol, qty, avg_cost FROM scrooge_positions WHERE portfolio_id=? ORDER BY symbol",
            (portfolio_id,),
        ).fetchall()
        trade_count = mem.db.execute(
            "SELECT COUNT(*) FROM scrooge_trades WHERE portfolio_id=?",
            (portfolio_id,),
        ).fetchone()[0]

    positions = []
    market_val = 0.0
    for sym, qty, avg_cost in pos_rows:
        mark = prices.get(sym, avg_cost)
        val = round(qty * mark, 2)
        market_val += val
        positions.append({
            "symbol": sym,
            "qty": qty,
            "avg_cost": round(avg_cost, 4),
            "mark_price": round(mark, 4),
            "market_value": val,
            "unrealized_pnl": round((mark - avg_cost) * qty, 2),
        })
    cash = round(float(prow[2]), 2)
    starting = round(float(prow[3]), 2)
    equity = round(cash + market_val, 2)
    return {
        "simulated": True,
        "id": prow[0],
        "name": prow[1],
        "cash": cash,
        "starting_cash": starting,
        "positions_value": round(market_val, 2),
        "total_equity": equity,
        "total_pnl": round(equity - starting, 2),
        "trade_count": trade_count,
        "positions": positions,
    }


def estimate_product_margin(
    unit_cost: float,
    sale_price: float,
    *,
    platform_fee_pct: float = 15.0,
    shipping_cost: float = 0.0,
    ad_spend_per_unit: float = 0.0,
) -> dict[str, Any]:
    """Calculate net profit and margin for 3D-printed art, thumbnails, shirts, or digital goods."""
    cost = float(unit_cost)
    price = float(sale_price)
    if price <= 0 or cost < 0 or platform_fee_pct < 0 or platform_fee_pct >= 100:
        raise ValueError("Provide valid non-negative costs and a positive sale price.")
    fee = round(price * (float(platform_fee_pct) / 100.0), 2)
    total_cost = round(cost + fee + float(shipping_cost) + float(ad_spend_per_unit), 2)
    net_profit = round(price - total_cost, 2)
    margin_pct = round((net_profit / price) * 100.0, 2)
    return {
        "sale_price": round(price, 2),
        "platform_fee": fee,
        "total_cost": total_cost,
        "net_profit": net_profit,
        "margin_percent": margin_pct,
        "profitable": net_profit > 0,
    }


@skill(
    "Calculate net profit and margin for 3D-printed art, thumbnails, shirts, or digital products.",
    params={
        "unit_cost": ("number", "Unit production cost in USD", True),
        "sale_price": ("number", "Selling price in USD", True),
        "platform_fee_pct": ("number", "Platform fee percentage (default 15)", False),
        "shipping_cost": ("number", "Shipping cost in USD (default 0)", False),
    },
)
def scrooge_margin(ctx, unit_cost, sale_price, platform_fee_pct=15.0, shipping_cost=0.0):
    res = estimate_product_margin(unit_cost, sale_price, platform_fee_pct=platform_fee_pct, shipping_cost=shipping_cost)
    return (f"Sale ${res['sale_price']:.2f} - Cost/Fees ${res['total_cost']:.2f} "
            f"= Net Profit ${res['net_profit']:.2f} ({res['margin_percent']:.1f}% margin)")
