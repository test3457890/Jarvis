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


import hashlib
from decimal import Decimal, ROUND_HALF_UP

def _dec(val: Any, places: str = "0.01") -> Decimal:
    return Decimal(str(val)).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def check_scrooge_compliance(text: str) -> None:
    """Deterministic legal/ethical guardrail blocking illicit, dark-web, or real-money requests."""
    if _ILLICIT_FINANCE_RE.search(text or ""):
        secure.audit("scrooge_compliance_blocked", {"reason": "illicit_or_prohibited_financial_action"})
        raise PermissionError(
            "Blocked by Scrooge compliance policy: illicit, dark-web, data-brokering, market-manipulation, "
            "and real-money brokerage actions are strictly prohibited."
        )
    from . import scrooge_compliance
    res = scrooge_compliance.evaluate_compliance(action_description=str(text or ""))
    if not res["passed"]:
        raise PermissionError(f"Blocked by Scrooge compliance policy: {'; '.join(res['reasons'])}")


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_ledger (id TEXT PRIMARY KEY,kind TEXT,amount REAL,category TEXT,project TEXT,recurring INTEGER,month TEXT,note TEXT);
            CREATE TABLE IF NOT EXISTS scrooge_csv_imports (fingerprint TEXT PRIMARY KEY, row_count INTEGER NOT NULL, imported_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS scrooge_orders (id TEXT PRIMARY KEY,name TEXT,quantity REAL,unit_cost REAL,sale_price REAL,fee_pct REAL,shipping_cost REAL,status TEXT);
            CREATE TABLE IF NOT EXISTS scrooge_goals (id TEXT PRIMARY KEY,name TEXT,target REAL,saved REAL);
            CREATE TABLE IF NOT EXISTS scrooge_bills (id TEXT PRIMARY KEY,name TEXT,amount REAL,due_day INTEGER,autopay INTEGER,last_paid_month TEXT);
            CREATE TABLE IF NOT EXISTS scrooge_journal (id TEXT PRIMARY KEY,portfolio_id TEXT,thesis TEXT,risk TEXT,outcome TEXT);
            CREATE TABLE IF NOT EXISTS scrooge_watchlist (symbol TEXT PRIMARY KEY,target_buy REAL,target_sell REAL,note TEXT);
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
        cols = {r[1] for r in mem.db.execute("PRAGMA table_info(scrooge_ledger)").fetchall()}
        if "import_fingerprint" not in cols:
            mem.db.execute("ALTER TABLE scrooge_ledger ADD COLUMN import_fingerprint TEXT DEFAULT ''")
        mem.db.commit()
    from . import (
        scrooge_accounting,
        scrooge_approvals,
        scrooge_assets,
        scrooge_audit,
        scrooge_business,
        scrooge_capital,
        scrooge_circuit_breaker,
        scrooge_compliance,
        scrooge_contracts,
        scrooge_creative,
        scrooge_demand,
        scrooge_freelance,
        scrooge_intel_verify,
        scrooge_markets,
        scrooge_microbusiness,
        scrooge_payment_guard,
        scrooge_products,
        scrooge_reconciliation,
        scrooge_recurring,
        scrooge_savings,
        scrooge_scout,
        scrooge_tax,
        scrooge_time,
        scrooge_treasury,
    )
    scrooge_compliance.init_db(mem)
    scrooge_approvals.init_db(mem)
    scrooge_audit.init_db(mem)
    scrooge_accounting.init_db(mem)
    scrooge_tax.init_db(mem)
    scrooge_business.init_db(mem)
    scrooge_markets.init_db(mem)
    scrooge_freelance.init_db(mem)
    scrooge_products.init_db(mem)
    scrooge_creative.init_db(mem)
    scrooge_treasury.init_db(mem)
    scrooge_capital.init_db(mem)
    scrooge_circuit_breaker.init_db(mem)
    scrooge_intel_verify.init_db(mem)
    scrooge_reconciliation.init_db(mem)
    scrooge_scout.init_db(mem)
    scrooge_savings.init_db(mem)
    scrooge_recurring.init_db(mem)
    scrooge_time.init_db(mem)
    scrooge_contracts.init_db(mem)
    scrooge_payment_guard.init_db(mem)
    scrooge_microbusiness.init_db(mem)
    scrooge_assets.init_db(mem)
    scrooge_demand.init_db(mem)


def create_portfolio(mem, cfg: dict, name: str, starting_cash: float = 10000.0) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    clean_name = _label(name)[:60]
    if not clean_name:
        raise ValueError("Portfolio name is required.")
    cash = _number(starting_cash,.01,100_000_000)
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
    q = _number(qty,.00000001)
    p = _number(price,.00000001)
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
    prices = {str(k).upper(): Decimal(str(v)) for k, v in (market_prices or {}).items()}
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
    market_val = Decimal("0.00")
    unpriced_cost = Decimal("0.00")
    unpriced_symbols: list[str] = []
    for sym, qty, avg_cost in pos_rows:
        q_dec = Decimal(str(qty))
        c_dec = Decimal(str(avg_cost))
        if sym in prices:
            mark = prices[sym]
            val = (q_dec * mark).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            market_val += val
            positions.append({
                "symbol": sym,
                "qty": float(q_dec),
                "avg_cost": float(c_dec.quantize(Decimal("0.0001"))),
                "mark_price": float(mark.quantize(Decimal("0.0001"))),
                "market_value": float(val),
                "unrealized_pnl": float(((mark - c_dec) * q_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "valuation_status": "PROVIDED_SIMULATED",
            })
        else:
            unpriced_symbols.append(sym)
            unpriced_cost += (q_dec * c_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            positions.append({
                "symbol": sym,
                "qty": float(q_dec),
                "avg_cost": float(c_dec.quantize(Decimal("0.0001"))),
                "mark_price": None,
                "market_value": None,
                "unrealized_pnl": None,
                "valuation_status": "UNAVAILABLE",
            })
    cash = Decimal(str(prow[2])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    starting = Decimal(str(prow[3])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    equity = (cash + market_val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "simulated": True,
        "id": prow[0],
        "name": prow[1],
        "cash": float(cash),
        "starting_cash": float(starting),
        "positions_value": float(market_val),
        "unpriced_cost_basis": float(unpriced_cost),
        "unpriced_symbols": unpriced_symbols,
        "valuation_complete": len(unpriced_symbols) == 0,
        "total_equity": float(equity),
        "total_pnl": float((equity - starting).quantize(Decimal("0.01"))),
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
    cost = _number(unit_cost)
    price = _number(sale_price,.01)
    platform_fee_pct = _number(platform_fee_pct,0,99.99)
    shipping_cost = _number(shipping_cost)
    ad_spend_per_unit = _number(ad_spend_per_unit)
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
        "break_even_price": round((cost+shipping_cost+ad_spend_per_unit)/(1-platform_fee_pct/100),2),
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
    domains.check_domain_access(ctx.cfg,"finance",write=False)
    res = estimate_product_margin(unit_cost, sale_price, platform_fee_pct=platform_fee_pct, shipping_cost=shipping_cost)
    return (f"Sale ${res['sale_price']:.2f} - Cost/Fees ${res['total_cost']:.2f} "
            f"= Net Profit ${res['net_profit']:.2f} ({res['margin_percent']:.1f}% margin)")


# Local-only bookkeeping. Parameterized SQL and redacted labels; no financial network clients.
import csv
import datetime as dt
import io
import math
from .memory import redact


def _number(value, minimum=0, maximum=1e9):
    n=float(value)
    if not math.isfinite(n) or not minimum <= n <= maximum:
        raise ValueError("Amount outside allowed range.")
    return n


def _label(value):
    clean=redact(str(value or "").strip())[:500]
    check_scrooge_compliance(clean)
    return clean


def _month(value=None):
    value=value or dt.date.today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])",str(value)):
        raise ValueError("Use YYYY-MM.")
    return value


def _finance(mem,cfg):
    domains.check_domain_access(cfg,"finance",write=False)
    init_db(mem)


def _rows(mem,sql,args=()):
    with mem._lock:
        cursor=mem.db.execute(sql,args)
        names=[x[0] for x in cursor.description]
        return [dict(zip(names,row)) for row in cursor.fetchall()]


def _write(mem,sql,args):
    with mem._lock,mem.db:
        return mem.db.execute(sql,args).rowcount


def record_ledger_entry(mem,cfg,kind,amount,category="",project="",recurring=False,month=None,note="",import_fingerprint=""):
    _finance(mem,cfg)
    if kind not in ("income","expense"): raise ValueError("Choose income or expense.")
    key=secrets.token_hex(8)
    amt=float(_dec(_number(amount,0.01)))
    _write(mem,"INSERT INTO scrooge_ledger(id,kind,amount,category,project,recurring,month,note,import_fingerprint) VALUES (?,?,?,?,?,?,?,?,?)",(key,kind,amt,_label(category),_label(project),int(bool(recurring)),_month(month),_label(note),str(import_fingerprint or "")[:64]))
    return {"id":key}


def list_ledger_entries(mem,cfg,month=None):
    _finance(mem,cfg)
    return _rows(mem,"SELECT * FROM scrooge_ledger WHERE month=? ORDER BY id",(_month(month),)) if month else _rows(mem,"SELECT * FROM scrooge_ledger ORDER BY month,id")


def delete_ledger_entry(mem,cfg,id):
    _finance(mem,cfg); return {"deleted":_write(mem,"DELETE FROM scrooge_ledger WHERE id=?",(id,))}


def cashflow_summary(mem,cfg,month=None,tax_pct=20):
    rows=list_ledger_entries(mem,cfg,_month(month))
    income=sum((Decimal(str(r["amount"])) for r in rows if r["kind"]=="income"),Decimal("0.00"))
    expenses=sum((Decimal(str(r["amount"])) for r in rows if r["kind"]=="expense"),Decimal("0.00"))
    net=income-expenses
    tax=(max(Decimal("0.00"),net)*Decimal(str(_number(tax_pct,0,100)))/Decimal("100")).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
    burn=sum((Decimal(str(r["amount"])) for r in rows if r["kind"]=="expense" and r["recurring"]),Decimal("0.00"))
    cats={}
    for row in rows:
        if row["kind"]=="expense":
            cats[row["category"]]=float((Decimal(str(cats.get(row["category"],0)))+Decimal(str(row["amount"]))).quantize(Decimal("0.01")))
    return {"income":float(income.quantize(Decimal("0.01"))),"expenses":float(expenses.quantize(Decimal("0.01"))),"net_profit":float(net.quantize(Decimal("0.01"))),"tax_reserve":float(tax),"take_home":float((net-tax).quantize(Decimal("0.01"))),"recurring_monthly_burn":float(burn.quantize(Decimal("0.01"))),"category_breakdown":cats}


def export_ledger_csv(mem,cfg,month=None):
    rows=list_ledger_entries(mem,cfg,month)
    out=io.StringIO()
    cols=["id","kind","amount","category","project","recurring","month","note"]
    writer=csv.DictWriter(out,fieldnames=cols);writer.writeheader()
    for row in rows:
        writer.writerow({k:("'"+v if isinstance(v,str) and v.startswith(("=","+","-","@","\t","\r")) else v) for k,v in row.items() if k in cols})
    return out.getvalue()


def import_budget_csv(mem,cfg,text):
    _finance(mem,cfg)
    if not isinstance(text,str) or len(text.encode())>500000: raise ValueError("CSV limit is 500 KB.")
    fp=hashlib.sha256(text.strip().encode("utf-8")).hexdigest()
    with mem._lock:
        if mem.db.execute("SELECT 1 FROM scrooge_csv_imports WHERE fingerprint=?",(fp,)).fetchone():
            raise ValueError("Duplicate CSV import detected; identical file already imported.")
    rows=list(csv.DictReader(io.StringIO(text)))
    prepared=[]
    for r in rows:
        if r.get("kind") not in ("income","expense"): raise ValueError("CSV kind must be income or expense.")
        prepared.append((secrets.token_hex(8),r["kind"],float(_dec(_number(r["amount"],0.01))),_label(r.get("category")),_label(r.get("project")),int(str(r.get("recurring")).lower() in ("1","true","yes")),_month(r.get("month")),_label(r.get("note")),fp))
    with mem._lock,mem.db:
        mem.db.executemany("INSERT INTO scrooge_ledger(id,kind,amount,category,project,recurring,month,note,import_fingerprint) VALUES (?,?,?,?,?,?,?,?,?)",prepared)
        mem.db.execute("INSERT INTO scrooge_csv_imports(fingerprint,row_count,imported_at) VALUES (?,?,?)",(fp,len(prepared),time.time()))
    return {"imported":len(prepared),"fingerprint":fp}


def create_order(mem,cfg,name,quantity,unit_cost,sale_price,platform_fee_pct=15,shipping_cost=0):
    _finance(mem,cfg);key=secrets.token_hex(8)
    qty=_number(quantity,1);cost=_number(unit_cost);price=_number(sale_price,.01);fee=_number(platform_fee_pct,0,99.99);shipping=_number(shipping_cost)
    result=estimate_product_margin(cost,price,platform_fee_pct=fee,shipping_cost=shipping)
    _write(mem,"INSERT INTO scrooge_orders VALUES (?,?,?,?,?,?,?,?)",(key,_label(name),qty,cost,price,fee,shipping,"quoted"))
    return {"id":key,**result}


def update_order_status(mem,cfg,id,status):
    _finance(mem,cfg)
    if status not in ("quoted","in_progress","completed","paid","cancelled"): raise ValueError("Invalid status.")
    return {"updated":_write(mem,"UPDATE scrooge_orders SET status=? WHERE id=?",(status,id))}


def list_orders(mem,cfg):
    _finance(mem,cfg);rows=_rows(mem,"SELECT * FROM scrooge_orders")
    for r in rows:
        r.update(estimate_product_margin(r["unit_cost"],r["sale_price"],platform_fee_pct=r["fee_pct"],shipping_cost=r["shipping_cost"]))
        r["order_profit"]=round(r["net_profit"]*r["quantity"],2)
    return rows


def create_goal(mem,cfg,name,target):
    _finance(mem,cfg);key=secrets.token_hex(8)
    _write(mem,"INSERT INTO scrooge_goals VALUES (?,?,?,0)",(key,_label(name),_number(target,.01)));return {"id":key}


def contribute_goal(mem,cfg,id,amount):
    _finance(mem,cfg);return {"updated":_write(mem,"UPDATE scrooge_goals SET saved=saved+? WHERE id=?",(_number(amount,.01),id))}


def list_goals(mem,cfg):
    _finance(mem,cfg)
    rows=_rows(mem,"SELECT * FROM scrooge_goals")
    for r in rows:
        r["remaining"]=max(0,r["target"]-r["saved"]);r["progress_pct"]=min(100,round(100*r["saved"]/r["target"],2))
    return rows


def add_bill(mem,cfg,name,amount,due_day,autopay=False):
    _finance(mem,cfg);key=secrets.token_hex(8)
    day=_number(due_day,1,31)
    if day!=int(day):raise ValueError("Due day must be an integer.")
    _write(mem,"INSERT INTO scrooge_bills VALUES (?,?,?,?,?,?)",(key,_label(name),_number(amount,.01),int(day),int(bool(autopay)),""));return {"id":key}


def mark_bill_paid(mem,cfg,id,month=None):
    _finance(mem,cfg);return {"updated":_write(mem,"UPDATE scrooge_bills SET last_paid_month=? WHERE id=?",(_month(month),id))}


def list_bills(mem,cfg):
    _finance(mem,cfg);return _rows(mem,"SELECT * FROM scrooge_bills")


def upcoming_bills(mem,cfg,days=7,today=None):
    import calendar
    today=today or dt.date.today()
    month=today.strftime("%Y-%m")
    results=[]
    for row in list_bills(mem,cfg):
        if row["last_paid_month"]==month:continue
        due=today.replace(day=min(row["due_day"],calendar.monthrange(today.year,today.month)[1]))
        delta=(due-today).days
        if delta<=days:results.append({**row,"due":due.isoformat(),"days":delta,"overdue":delta<0})
    return sorted(results,key=lambda r:r["days"])


def list_portfolios(mem,cfg):
    _finance(mem,cfg)
    return [portfolio_summary(mem,cfg,r["id"]) for r in _rows(mem,"SELECT id FROM scrooge_portfolios")]


def portfolio_analytics(mem,cfg,portfolio_id,market_prices=None):
    base=portfolio_summary(mem,cfg,portfolio_id,market_prices=market_prices)
    trades=_rows(mem,"SELECT * FROM scrooge_trades WHERE portfolio_id=? ORDER BY ts,rowid",(portfolio_id,))
    holdings={};pnl=Decimal("0.00");wins=0;sells=0;peak=Decimal(str(base["starting_cash"]));realized_dd=Decimal("0.00")
    for t in trades:
        qty,cost=holdings.get(t["symbol"],(Decimal("0"),Decimal("0")))
        q,p=Decimal(str(t["qty"])),Decimal(str(t["price"]))
        if t["side"]=="BUY":
            holdings[t["symbol"]]=(qty+q,((qty*cost)+(q*p))/(qty+q))
        else:
            gain=q*(p-cost);pnl+=gain;sells+=1;wins+=gain>0;holdings[t["symbol"]]=(qty-q,cost)
            equity=Decimal(str(base["starting_cash"]))+pnl;peak=max(peak,equity)
            if peak>0:realized_dd=max(realized_dd,Decimal("100")*(peak-equity)/peak)
    mtm_dd=None
    if market_prices and base["valuation_complete"]:
        mtm_eq=Decimal(str(base["total_equity"]))
        mtm_peak=max(peak,Decimal(str(base["starting_cash"])))
        mtm_dd=float(max(Decimal("0.00"),(Decimal("100")*(mtm_peak-mtm_eq)/mtm_peak)).quantize(Decimal("0.01"))) if mtm_peak>0 else 0.0
    return {
        "realized_pnl":float(pnl.quantize(Decimal("0.01"))),
        "closed_sells":sells,
        "win_rate_pct":round(100*wins/sells,2) if sells else None,
        "max_drawdown_pct":float(realized_dd.quantize(Decimal("0.01"))),
        "realized_drawdown_pct":float(realized_dd.quantize(Decimal("0.01"))),
        "marked_to_market_drawdown_pct":mtm_dd,
        "drawdown_basis":"realized equity only; marked_to_market_drawdown_pct requires verified market_prices",
    }


def calculate_position_size(account,risk_pct,entry,stop):
    account=_number(account,.01);risk=_number(risk_pct,0,100);entry=_number(entry,.01);stop=_number(stop,.01)
    if entry==stop:raise ValueError("Entry and stop must differ.")
    return {"simulated":True,"quantity":math.floor(min(account/entry,account*risk/100/abs(entry-stop)))}


def add_trade_journal(mem,cfg,portfolio_id,thesis,risk="",outcome=""):
    _finance(mem,cfg);portfolio_summary(mem,cfg,portfolio_id);key=secrets.token_hex(8)
    _write(mem,"INSERT INTO scrooge_journal VALUES (?,?,?,?,?)",(key,portfolio_id,_label(thesis),_label(risk),_label(outcome)));return {"id":key}


def list_trade_journal(mem,cfg,portfolio_id):
    _finance(mem,cfg);return _rows(mem,"SELECT * FROM scrooge_journal WHERE portfolio_id=?",(portfolio_id,))


def upsert_watchlist(mem,cfg,symbol,target_buy,target_sell,note=""):
    _finance(mem,cfg);symbol=_label(symbol).upper()
    if not re.fullmatch(r"[A-Z0-9.]{1,12}",symbol):raise ValueError("Invalid ticker.")
    _write(mem,"INSERT OR REPLACE INTO scrooge_watchlist VALUES (?,?,?,?)",(symbol,_number(target_buy,.01),_number(target_sell,.01),_label(note)));return {"symbol":symbol}


def remove_watchlist(mem,cfg,symbol):
    _finance(mem,cfg);return {"deleted":_write(mem,"DELETE FROM scrooge_watchlist WHERE symbol=?",(symbol.upper(),))}


def list_watchlist(mem,cfg):
    _finance(mem,cfg);return _rows(mem,"SELECT * FROM scrooge_watchlist")


def backtest_sma_csv(mem,cfg,text,short=5,long=20):
    _finance(mem,cfg)
    if not isinstance(text,str) or len(text.encode())>500000 or not 1<=short<long<=250:raise ValueError("Invalid CSV size or SMA periods.")
    rows=[(dt.date.fromisoformat(r["date"]),_number(r["close"],.01)) for r in csv.DictReader(io.StringIO(text))]
    if len(rows)<=long or any(a[0]>=b[0] for a,b in zip(rows,rows[1:])):raise ValueError("Use sufficient strictly ordered dates.")
    cash=10000.;shares=0;signal=False
    prices=[r[1] for r in rows]
    trades=0
    for i in range(long,len(prices)):
        # Previous close generates signal; execute at next close. No lookahead.
        buy=sum(prices[i-short:i])/short>sum(prices[i-long:i])/long
        if buy and not signal:shares=cash/prices[i];cash=0;trades+=1
        elif signal and not buy:cash=shares*prices[i];shares=0;trades+=1
        signal=buy
    return {"simulated":True,"starting_cash":10000,"final_equity":round(cash+shares*prices[-1],2),"trades":trades,"note":"Hypothetical, excludes fees/slippage."}


@skill("Calculate simulated risk position size.",params={"account":("number","Paper account",True),"risk_pct":("number","Risk percentage",True),"entry":("number","Entry",True),"stop":("number","Stop",True)})
def scrooge_position_size(ctx,account,risk_pct,entry,stop):
    domains.check_domain_access(ctx.cfg,"finance",write=False)
    return str(calculate_position_size(account,risk_pct,entry,stop))


@skill("Summarize local ledger cashflow.",params={})
def scrooge_cashflow(ctx):
    return str(cashflow_summary(ctx.memory,ctx.cfg))


@skill("List upcoming and overdue local recurring bills.",params={})
def scrooge_upcoming_bills(ctx):
    return str(upcoming_bills(ctx.memory,ctx.cfg))


def activate_scrooge_lockdown(mem, cfg: dict[str, Any]) -> dict[str, Any]:
    """Immediately stop external Scrooge operations, revoke pending approvals, and preserve audit logs."""
    from . import config as _cfg, scrooge_approvals, scrooge_audit, scrooge_circuit_breaker
    cfg["scrooge_mode"] = "lockdown"
    cfg["lockdown"] = True
    _cfg.save(cfg)
    revoked = scrooge_approvals.revoke_all_pending(mem)
    cb = scrooge_circuit_breaker.trigger_freeze_or_kill(
        mem, cfg, state="CRITICAL_LOCKDOWN", reason="Scrooge Lockdown activated", kill_switch=True
    )
    scrooge_audit.record_audit(mem, "lockdown_activated", {"revoked_approvals": revoked})
    return {"lockdown": True, "scrooge_mode": "lockdown", "revoked_approvals": revoked, "circuit_breaker": cb}


# Money that comes in is not spending. Every other amount counts against the owner's spending limits.
INCOMING_ACTIONS = frozenset({"accept_contract", "submit_deliverable"})
SPENDING_CATEGORY = {"purchase_software": "software_subscription", "enable_integration": "external_api"}


def execute_supervised_workflow(
    mem,
    cfg: dict[str, Any],
    *,
    action_type: str,
    action_description: str,
    recipient: str,
    platform: str,
    approval_id: str,
    financial_amount: str | float = "0.00",
    data_shared: str = "none",
    entity_name: str = "Owner",
    jurisdiction: str = "US",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Enforce the 9-step independent compliance, risk, Sentinel, Arbiter, and owner-approval gate."""
    from . import (
        scrooge_approvals,
        scrooge_audit,
        scrooge_business,
        scrooge_circuit_breaker,
        scrooge_compliance,
        scrooge_fraud,
        scrooge_risk,
        scrooge_treasury,
        sentinel,
    )
    scrooge_circuit_breaker.require_not_frozen(mem, cfg)
    scrooge_treasury.load_treasury_policy()
    amount = Decimal(str(financial_amount or 0))
    if not amount.is_finite() or amount < 0:
        raise ValueError("financial_amount must be zero or more.")
    scrooge_risk.check_mode_permission(cfg, requires_network=True, requires_external_action=True)
    inj = scrooge_risk.scan_untrusted_text(action_description, source=platform)
    fraud = scrooge_fraud.scan_opportunity_fraud(action_description)
    comp = scrooge_compliance.evaluate_compliance(
        action_description=action_description,
        entity_name=entity_name,
        jurisdiction=jurisdiction,
    )
    risk = scrooge_risk.evaluate_action_risk(
        action_type=action_type,
        financial_amount=float(financial_amount or 0),
        shares_pii=(data_shared != "none"),
        external_upload=(action_type == "upload_external_file"),
        fraud_flagged=fraud["flagged"],
        compliance_passed=comp["passed"],
        injection_detected=inj["injection_detected"],
    )
    if risk["blocked"]:
        scrooge_audit.record_audit(mem, "workflow_blocked", {"action_type": action_type, "risk": risk})
        raise PermissionError(f"Blocked by Scrooge Risk/Compliance/Fraud gate: {risk['factors']}")
    posture = sentinel.audit_posture(cfg)
    if posture.get("lockdown"):
        raise PermissionError("Blocked by Sentinel: Lockdown is active.")
    reservation = None
    if amount > 0 and action_type not in INCOMING_ACTIONS:
        reservation = scrooge_business.reserve_spending(
            mem, cfg, category=SPENDING_CATEGORY.get(action_type, "marketplace_fee"), amount_usd=amount,
            purpose=f"{action_type} on {platform}", approval_id=approval_id)
    try:
        consumed = scrooge_approvals.consume_approval(
            mem,
            cfg,
            approval_id,
            action_type=action_type,
            recipient=recipient,
            platform=platform,
            financial_amount=financial_amount,
            data_shared=data_shared,
            payload=payload,
        )
    except (PermissionError, ValueError):
        if reservation:
            scrooge_business.release_spending(mem, cfg, reservation["id"])
        raise
    if reservation:
        scrooge_business.settle_spending(mem, cfg, reservation["id"], amount)
    scrooge_audit.record_audit(
        mem,
        "workflow_executed",
        {"approval_id": approval_id, "action_type": action_type, "platform": platform},
    )
    return {
        "executed": True,
        "simulated": True,
        "spending_id": reservation["id"] if reservation else "",
        "approval_id": consumed["id"],
        "action_type": action_type,
        "platform": platform,
        "sentinel_checks": len(posture.get("checks", [])),
        "compliance_version": comp["policy_version"],
    }


def dashboard_state(mem, cfg: dict[str, Any]) -> dict[str, Any]:
    """Return full Scrooge 2.0 dashboard state, distinguishing real vs simulated/projected data."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    from . import (
        owner_auth,
        scrooge_accounting,
        scrooge_approvals,
        scrooge_audit,
        scrooge_business,
        scrooge_capital,
        scrooge_circuit_breaker,
        scrooge_compliance,
        scrooge_creative,
        scrooge_freelance,
        scrooge_markets,
        scrooge_products,
        scrooge_readiness,
        scrooge_recurring,
        scrooge_risk,
        scrooge_savings,
        scrooge_scout,
        scrooge_treasury,
    )
    # A refused policy blocks actions. The dashboard still opens, so that the owner can see why and repair it.
    policies, problems = {}, []
    for name, load in (("compliance", scrooge_compliance.load_verified_policy), ("treasury", scrooge_treasury.load_treasury_policy)):
        try:
            policies[name] = load()
        except PermissionError as error:
            policies[name] = {}
            problems.append(str(error))
    acc = scrooge_accounting.accounting_summary(mem, cfg)
    approvals = scrooge_approvals.list_approvals(mem)
    pending_approvals = [a for a in approvals if a["status"] == "pending"]
    freelance = scrooge_freelance.list_opportunities(mem, cfg)
    scam_warnings = [j for j in freelance if j.get("scam_warnings_json") not in ("[]", "", None)]
    return {
        "enabled": True,
        "mode": scrooge_risk.current_mode(cfg),
        "lockdown": bool(cfg.get("lockdown")),
        "real_money_execution": False,
        "policy_version": policies["compliance"].get("version"),
        "policy_problems": problems,
        "owner": owner_auth.status(),
        "readiness": scrooge_readiness.assess_readiness(mem, cfg),
        "accounting": acc,
        "cashflow": cashflow_summary(mem, cfg),
        "orders": list_orders(mem, cfg),
        "bills": upcoming_bills(mem, cfg),
        "goals": list_goals(mem, cfg),
        "portfolios_simulated": list_portfolios(mem, cfg),
        "freelance_opportunities": freelance,
        "scout_opportunities": scrooge_scout.list_scout_opportunities(mem, cfg),
        "savings_analysis": scrooge_savings.analyze_savings(mem, cfg),
        "recurring_streams": scrooge_recurring.list_recurring_streams(mem, cfg),
        "digital_products": scrooge_products.list_products(mem, cfg),
        "creative_staged": scrooge_creative.list_staged_assets(mem, cfg),
        "projects": scrooge_business.list_projects(mem, cfg),
        "spending_limits": scrooge_business.get_spending_limits(mem, cfg),
        "spending": scrooge_business.list_spending(mem, cfg, limit=20),
        "market_allowlist": scrooge_markets.list_market_allowlist(mem, cfg),
        "pending_approvals": pending_approvals,
        "scam_warnings_count": len(scam_warnings),
        "audit_chain": scrooge_audit.verify_audit_chain(mem),
        "recent_audit": scrooge_audit.list_audit(mem, limit=20),
        "treasury_guard": {
            "policy": policies["treasury"],
            "protected_principal_usd": str(scrooge_treasury.protected_principal_total(mem, cfg)),
            "capital_state": scrooge_capital.get_capital_state(mem, cfg),
            "circuit_breaker": scrooge_circuit_breaker.get_circuit_state(mem, cfg),
            "incidents": scrooge_circuit_breaker.list_incidents(mem, cfg),
        },
    }


@skill("Run deterministic Scrooge compliance and sanctions check.", params={"action": ("string", "Action description", True), "entity": ("string", "Entity or counterparty", False), "jurisdiction": ("string", "Jurisdiction code", False)})
def scrooge_compliance_check(ctx, action, entity="Owner", jurisdiction="US"):
    domains.check_domain_access(ctx.cfg, "finance", write=False)
    from . import scrooge_compliance
    return str(scrooge_compliance.evaluate_compliance(action_description=action, entity_name=entity, jurisdiction=jurisdiction))


@skill("Summarize Scrooge 2.0 dashboard status.", params={})
def scrooge_dashboard(ctx):
    return str(dashboard_state(ctx.memory, ctx.cfg))

