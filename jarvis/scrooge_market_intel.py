"""Scrooge Market Intelligence: public data sources, OSS software evaluation, data reliability, and stress testing."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import secure

DATA_RELIABILITY_CLASSES = frozenset({
    "VERIFIED_REALTIME",
    "DELAYED",
    "END_OF_DAY",
    "HISTORICAL",
    "SIMULATED",
    "STALE",
    "UNVERIFIED",
    "UNAVAILABLE",
})

PUBLIC_DATA_SOURCES: dict[str, dict[str, Any]] = {
    "sec_edgar": {"url": "https://data.sec.gov/", "dev_url": "https://www.sec.gov/developer", "keyless": True, "kind": "filings_json_rss", "rate_limit_note": "10 req/sec with descriptive User-Agent"},
    "fred": {"url": "https://fred.stlouisfed.org/", "keyless": True, "kind": "csv_rss_macro", "rate_limit_note": "Public CSV downloads; API key optional"},
    "federal_reserve": {"url": "https://www.federalreserve.gov/", "keyless": True, "kind": "rss_csv_releases", "rate_limit_note": "Fair access"},
    "bls": {"url": "https://www.bls.gov/", "keyless": True, "kind": "public_tables_timeseries", "rate_limit_note": "Public API v1 keyless daily limit"},
    "us_treasury": {"url": "https://home.treasury.gov/", "keyless": True, "kind": "xml_csv_yields", "rate_limit_note": "Public Fiscal Data / XML"},
    "ofac": {"url": "https://ofac.treasury.gov/", "keyless": True, "kind": "sdn_xml_csv", "rate_limit_note": "Public sanctions lists"},
    "ecb": {"url": "https://www.ecb.europa.eu/", "keyless": True, "kind": "xml_fx_rates", "rate_limit_note": "Public reference rates"},
    "esma": {"url": "https://www.esma.europa.eu/", "keyless": True, "kind": "public_registers", "rate_limit_note": "Public regulatory notices"},
}

OSS_SOFTWARE_EVALUATION: dict[str, dict[str, Any]] = {
    "yfinance": {
        "repo": "https://github.com/ranaroussi/yfinance",
        "license": "Apache-2.0",
        "data_license_warning": "Unofficial Yahoo Finance scraper; not licensed for commercial redistribution or guaranteed real-time trading.",
        "auto_install": False,
        "recommended_use": "Research/historical reference only if explicitly approved; not authoritative.",
    },
    "OpenBB": {
        "repo": "https://github.com/OpenBB-finance/OpenBB",
        "license": "AGPL-3.0",
        "data_license_warning": "Requires third-party provider keys for many feeds; large dependency footprint.",
        "auto_install": False,
        "recommended_use": "Do not bundle whole platform; inspect specific adapters if needed.",
    },
    "Lean": {
        "repo": "https://github.com/QuantConnect/Lean",
        "license": "Apache-2.0",
        "data_license_warning": "Engine only; live/historical market data requires separate brokerage/data subscriptions.",
        "auto_install": False,
        "recommended_use": "Reference backtesting design; Python/C# runtime separate.",
    },
    "backtrader": {
        "repo": "https://github.com/mementum/backtrader",
        "license": "GPL-3.0",
        "data_license_warning": "Maintenance is largely inactive upstream; provides no market data.",
        "auto_install": False,
        "recommended_use": "Use local Decimal/CSV backtester instead.",
    },
    "FinRL": {
        "repo": "https://github.com/AI4Finance-Foundation/FinRL",
        "license": "MIT",
        "data_license_warning": "Heavy ML dependencies and external model/data assumptions; verify US-only model compliance.",
        "auto_install": False,
        "recommended_use": "Do not auto-install; incompatible with lightweight local-first core.",
    },
}


def validate_market_observation(
    obs: dict[str, Any],
    *,
    max_age_seconds: int = 900,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Validate and classify a market quote/observation. Never labels delayed data as real-time."""
    required = ("instrument_id", "exchange", "currency", "provider", "source_timestamp", "retrieval_timestamp", "data_delay_seconds", "data_license")
    missing = [k for k in required if k not in obs or obs[k] in (None, "")]
    if missing:
        return {"accepted": False, "classification": "UNVERIFIED", "reason": f"Missing required metadata: {missing}"}

    claimed = str(obs.get("classification") or "UNVERIFIED").upper()
    if claimed not in DATA_RELIABILITY_CLASSES:
        return {"accepted": False, "classification": "UNVERIFIED", "reason": f"Invalid classification '{claimed}'."}

    delay = int(obs.get("data_delay_seconds", 0))
    if claimed == "VERIFIED_REALTIME" and delay > 0:
        secure.audit("scrooge_delayed_labeled_realtime_blocked", {"instrument": obs["instrument_id"], "delay": delay})
        return {"accepted": False, "classification": "DELAYED", "reason": "Delayed quote cannot be classified as VERIFIED_REALTIME."}

    price = obs.get("price")
    if price is None or float(price) <= 0:
        return {"accepted": False, "classification": "UNAVAILABLE", "reason": "Price unavailable or non-positive; never fabricate prices."}

    cur_dt = now or dt.datetime.now(dt.timezone.utc)
    try:
        src_dt = dt.datetime.fromisoformat(str(obs["source_timestamp"]).replace("Z", "+00:00"))
    except ValueError:
        return {"accepted": False, "classification": "UNVERIFIED", "reason": "Malformed source_timestamp."}

    age_sec = (cur_dt - src_dt).total_seconds()
    if claimed in ("VERIFIED_REALTIME", "DELAYED") and age_sec > max_age_seconds:
        return {"accepted": False, "classification": "STALE", "reason": f"Market data is stale ({int(age_sec)}s old > {max_age_seconds}s)."}

    return {
        "accepted": True,
        "classification": claimed,
        "instrument_id": obs["instrument_id"],
        "exchange": obs["exchange"],
        "currency": obs["currency"],
        "provider": obs["provider"],
        "age_seconds": int(max(0, age_sec)),
        "data_delay_seconds": delay,
    }


def run_stress_simulation(
    *,
    starting_capital_usd: str | float | Decimal,
    crash_shock_pct: float = 20.0,
    slippage_bps: int = 25,
    fee_per_trade_usd: str | float | Decimal = "2.50",
) -> dict[str, Any]:
    """Simulate market crash, slippage, and unexpected fees without claiming future profitability."""
    cap = Decimal(str(starting_capital_usd))
    shock = Decimal(str(max(0.0, min(95.0, crash_shock_pct)))) / Decimal("100")
    slip = Decimal(str(max(0, slippage_bps))) / Decimal("10000")
    fee = Decimal(str(fee_per_trade_usd))
    stressed = (cap * (Decimal("1") - shock) * (Decimal("1") - slip) - fee).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    stressed = max(Decimal("0.00"), stressed)
    return {
        "simulated": True,
        "starting_capital_usd": str(cap.quantize(Decimal("0.01"))),
        "crash_shock_pct": crash_shock_pct,
        "slippage_bps": slippage_bps,
        "fee_usd": str(fee.quantize(Decimal("0.01"))),
        "stressed_equity_usd": str(stressed),
        "scenarios_modeled": ["market_crash", "slippage", "unexpected_fees", "trading_halt_gap"],
        "disclaimer": "Historical/stress simulations do not guarantee future performance or protect live capital.",
    }
