"""Scrooge Markets: conservative market/instrument allowlist, sanctions/risk screening, and paper-only enforcement.

Policy:
- US markets (US_EQUITY, US_TREASURY, US_ETF, US_MUTUAL_FUND, US_CORP_BOND) are eligible
  for research and paper-trading simulation by default, subject to instrument-level verification.
- European and other foreign markets require individual owner approval.
- Unknown markets, unknown jurisdictions, and unverified/expired entries are default-denied.
- Margin, leverage, short selling, options, futures, and cryptocurrency trading are disabled by default.
- Live brokerage order placement and bank transfers are strictly prohibited.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from . import domains, scrooge_approvals, scrooge_compliance, secure

MARKET_ALLOWLIST_VERSION = "2026.12.28"

HIGH_RISK_INSTRUMENTS = frozenset({
    "margin",
    "leverage",
    "leveraged_etf",
    "short_selling",
    "options",
    "futures",
    "crypto",
    "cryptocurrency",
    "forex_margin",
})

DEFAULT_US_MARKETS: dict[str, dict[str, Any]] = {
    "US_EQUITY": {
        "jurisdiction": "US",
        "asset_class": "equity",
        "status": "approved_research_sim",
        "evidence": "US-listed common equities subject to SEC/exchange listing and issuer sanctions screening.",
        "requires_individual_approval": False,
    },
    "US_TREASURY": {
        "jurisdiction": "US",
        "asset_class": "treasury",
        "status": "approved_research_sim",
        "evidence": "US Treasury bills, notes, and bonds.",
        "requires_individual_approval": False,
    },
    "US_CORP_BOND": {
        "jurisdiction": "US",
        "asset_class": "corporate_bond",
        "status": "approved_research_sim",
        "evidence": "Eligible US investment-grade corporate bonds subject to issuer review.",
        "requires_individual_approval": False,
    },
    "US_ETF": {
        "jurisdiction": "US",
        "asset_class": "etf",
        "status": "approved_research_sim",
        "evidence": "Non-leveraged, non-inverse US-listed ETFs.",
        "requires_individual_approval": False,
    },
    "US_MUTUAL_FUND": {
        "jurisdiction": "US",
        "asset_class": "mutual_fund",
        "status": "approved_research_sim",
        "evidence": "US-registered mutual funds.",
        "requires_individual_approval": False,
    },
}


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_market_allowlist (
                market_code TEXT PRIMARY KEY,
                jurisdiction TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                status TEXT NOT NULL,
                evidence TEXT NOT NULL,
                reviewed_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                owner_approved INTEGER NOT NULL DEFAULT 0,
                version TEXT NOT NULL
            );
            """
        )
        now = dt.datetime.now(dt.timezone.utc)
        r_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        e_at = (now + dt.timedelta(days=180)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for code, meta in DEFAULT_US_MARKETS.items():
            mem.db.execute(
                """INSERT OR IGNORE INTO scrooge_market_allowlist
                   (market_code, jurisdiction, asset_class, status, evidence, reviewed_at, expires_at, owner_approved, version)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (code, meta["jurisdiction"], meta["asset_class"], meta["status"], meta["evidence"], r_at, e_at, 1, MARKET_ALLOWLIST_VERSION),
            )
        mem.db.commit()


def check_market_eligibility(
    mem,
    cfg: dict[str, Any],
    *,
    market_code: str,
    jurisdiction: str = "US",
    instrument_type: str = "equity",
    issuer_name: str = "Verified US Issuer",
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Fail-closed eligibility check for research and paper-trading simulation."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    itype = str(instrument_type or "").strip().lower()
    if itype in HIGH_RISK_INSTRUMENTS:
        secure.audit("scrooge_high_risk_instrument_blocked", {"instrument_type": itype})
        raise PermissionError(f"Instrument type '{itype}' is disabled by default conservative market policy.")

    jur = str(jurisdiction or "").strip().upper()
    if not jur or jur in ("UNKNOWN", "N/A", "TBD"):
        raise PermissionError("Unknown market jurisdiction is denied by default.")

    sanctions = scrooge_compliance.screen_sanctions(issuer_name, jurisdiction=jur)
    if sanctions["hold"]:
        raise PermissionError(f"Market/issuer held by sanctions screening: {'; '.join(sanctions['reasons'])}")

    code = str(market_code or "").strip().upper()
    with mem._lock:
        row = mem.db.execute(
            "SELECT jurisdiction, asset_class, status, evidence, reviewed_at, expires_at, owner_approved, version "
            "FROM scrooge_market_allowlist WHERE market_code=?",
            (code,),
        ).fetchone()
    if not row:
        secure.audit("scrooge_unapproved_market_denied", {"market_code": code, "jurisdiction": jur})
        raise PermissionError(f"Market '{code}' is not on the verified allowlist (default-deny).")

    r_jur, asset_cls, status, evidence, r_at, e_at, owner_app, ver = row
    if not owner_app or status not in ("approved_research_sim", "approved"):
        raise PermissionError(f"Market '{code}' requires explicit owner approval (status='{status}').")

    cur_dt = now or dt.datetime.now(dt.timezone.utc)
    exp_dt = dt.datetime.fromisoformat(e_at.replace("Z", "+00:00"))
    if exp_dt <= cur_dt:
        raise PermissionError(f"Market allowlist entry '{code}' expired at {e_at}; re-review required.")

    return {
        "eligible": True,
        "simulation_only": True,
        "market_code": code,
        "jurisdiction": r_jur,
        "asset_class": asset_cls,
        "evidence": evidence,
        "reviewed_at": r_at,
        "expires_at": e_at,
        "version": ver,
    }


def approve_foreign_market(
    mem,
    cfg: dict[str, Any],
    *,
    market_code: str,
    jurisdiction: str,
    asset_class: str,
    evidence: str,
    approval_id: str,
    expires_days: int = 90,
) -> dict[str, Any]:
    """Approve a non-US market only with a valid consumed owner approval."""
    domains.check_domain_access(cfg, "finance", write=False)
    code = str(market_code or "").strip().upper()
    jur = str(jurisdiction or "").strip().upper()
    scrooge_approvals.consume_approval(
        mem,
        cfg,
        approval_id,
        action_type="approve_foreign_market",
        recipient="Scrooge Markets",
        platform=code,
        financial_amount="0.00",
        data_shared="market_metadata",
        payload={"market_code": code, "jurisdiction": jur},
    )
    sanctions = scrooge_compliance.screen_sanctions(code, jurisdiction=jur)
    if sanctions["hold"]:
        raise PermissionError(f"Foreign market '{code}' blocked by sanctions: {'; '.join(sanctions['reasons'])}")
    init_db(mem)
    now = dt.datetime.now(dt.timezone.utc)
    r_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    e_at = (now + dt.timedelta(days=max(1, min(365, int(expires_days))))).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT OR REPLACE INTO scrooge_market_allowlist
               (market_code, jurisdiction, asset_class, status, evidence, reviewed_at, expires_at, owner_approved, version)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (code, jur, str(asset_class)[:40], "approved_research_sim", str(evidence)[:400], r_at, e_at, 1, MARKET_ALLOWLIST_VERSION),
        )
    return {"approved": True, "market_code": code, "jurisdiction": jur, "expires_at": e_at}


def list_market_allowlist(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_market_allowlist ORDER BY market_code")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def place_live_brokerage_order(*args, **kwargs):
    secure.audit("scrooge_live_order_blocked", {})
    raise PermissionError("Live brokerage order placement is strictly prohibited in Scrooge 2.0.")


def execute_bank_transfer(*args, **kwargs):
    secure.audit("scrooge_bank_transfer_blocked", {})
    raise PermissionError("Bank transfers are strictly prohibited in Scrooge 2.0.")
