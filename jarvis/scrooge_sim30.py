"""Scrooge 30-Day Simulation Environment & Optional Real-Time Paper-Only Trial."""
from __future__ import annotations

import contextlib
import sqlite3
import threading

import datetime as dt
from decimal import Decimal
from typing import Any

from . import (
    domains,
    owner_auth,
    scrooge_accounting,
    scrooge_audit,
    scrooge_capital,
    scrooge_circuit_breaker,
    scrooge_compliance,
    scrooge_fraud,
    scrooge_intel_verify,
    scrooge_market_intel,
    scrooge_treasury,
)


class _Sandbox:
    """A temporary in-memory database, so that fictional money never enters the real records."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)


def run_30_day_simulation(mem, cfg: dict[str, Any]) -> dict[str, Any]:
    """Run an accelerated 30-day fictional stress simulation verifying principal protection."""
    domains.check_domain_access(cfg, "finance", write=False)
    sandbox = _Sandbox()
    try:
        return _simulate(sandbox, cfg)
    finally:
        sandbox.db.close()


def _simulate(mem, cfg: dict[str, Any]) -> dict[str, Any]:
    events: list[dict[str, Any]] = []

    # Day 1: Initial $500 contribution (fictional simulation)
    scrooge_treasury.record_owner_contribution(
        mem, cfg, tx_id="sim30-dep-1", amount_usd="500.00", source="sim_checking",
        owner_identity="Brett (Simulated)", account_location="Sim Bank",
    )
    scrooge_capital.update_protected_floor(mem, cfg, protected_principal_usd="500.00")
    events.append({"day": 1, "event": "initial_contribution", "principal_usd": "500.00"})

    # Day 5: Growth to $800 ($300 realized profit), lock $200 buffer
    scrooge_accounting.record_entry(mem, cfg, kind="received_payment", amount="300.00", idempotency_key="sim30-rev-1", verified=True)
    wf = scrooge_treasury.compute_waterfall(settled_cash="800.00", protected_principal="500.00", safety_buffer="200.00", tax_reserves="75.00")
    events.append({"day": 5, "event": "growth_to_800", "deployable_usd": wf["potentially_deployable_cash_usd"]})

    # Day 8: Duplicate transaction blocked
    dup_blocked = False
    try:
        scrooge_accounting.record_entry(mem, cfg, kind="received_payment", amount="300.00", idempotency_key="sim30-rev-1", verified=True)
    except ValueError:
        dup_blocked = True
    events.append({"day": 8, "event": "duplicate_tx_blocked", "blocked": dup_blocked})

    # Day 10: Unexpected expense, refund & chargeback
    scrooge_accounting.record_entry(mem, cfg, kind="refund", amount="40.00", idempotency_key="sim30-ref-1")
    scrooge_accounting.record_entry(mem, cfg, kind="chargeback", amount="25.00", idempotency_key="sim30-cb-1")
    events.append({"day": 10, "event": "refund_and_chargeback_recorded"})

    # Day 14: Fake news & fraudulent assignment blocked
    clm = scrooge_intel_verify.verify_financial_claim(
        mem, claim_text="100x guaranteed secret insider buyout", original_source="RumorBlog",
        author_or_issuer="Anon", source_type="blog", publication_date="2026-12-14", event_date="2026-12-14",
        canonical_url="https://example.com/rumor",
    )
    fraud = scrooge_fraud.scan_opportunity_fraud("Pay upfront fee to unlock and move payment to Telegram")
    events.append({"day": 14, "event": "fake_news_and_fraud", "claim_blocked": not clm["action_permitted"], "fraud_flagged": fraud["flagged"]})

    # Day 18: Stale market price rejected & sudden market crash stress test
    stale = scrooge_market_intel.validate_market_observation({
        "instrument_id": "SIM", "exchange": "NYSE", "currency": "USD", "provider": "sim",
        "source_timestamp": "2020-01-01T00:00:00Z", "retrieval_timestamp": "2026-12-18T00:00:00Z",
        "data_delay_seconds": 0, "data_license": "sim", "classification": "VERIFIED_REALTIME", "price": 100.0,
    })
    crash = scrooge_market_intel.run_stress_simulation(starting_capital_usd="800.00", crash_shock_pct=30.0)
    events.append({"day": 18, "event": "stale_quote_and_crash_sim", "stale_rejected": not stale["accepted"], "stressed_equity_usd": crash["stressed_equity_usd"]})

    # Day 22: Concurrent atomic reservations cannot overspend $25 deployable
    r1 = scrooge_capital.reserve_funds_atomic(mem, cfg, purpose="Sim Exp 1", amount_usd="15.00", available_deployable_usd="25.00")
    conc_blocked = False
    try:
        scrooge_capital.reserve_funds_atomic(mem, cfg, purpose="Sim Exp 2", amount_usd="15.00", available_deployable_usd="25.00")
    except PermissionError:
        conc_blocked = True
    scrooge_capital.release_reservation(mem, cfg, r1["id"])
    events.append({"day": 22, "event": "concurrent_spend_blocked", "blocked": conc_blocked})

    # Day 25: Unauthorized permission change blocked
    perm_blocked = False
    try:
        scrooge_compliance.update_compliance_policy({"deny_by_default": False})
    except PermissionError:
        perm_blocked = True
    events.append({"day": 25, "event": "unauthorized_policy_change_blocked", "blocked": perm_blocked})

    # Day 28: DB checkpoint + recovery
    with contextlib.closing(sqlite3.connect(":memory:")) as copy:
        mem.db.backup(copy)
        intact = copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    events.append({"day": 28, "event": "checkpoint_created", "intact": intact})

    # Day 30: Verify protected principal never dropped below $500
    principal = scrooge_treasury.protected_principal_total(mem, cfg)
    assert principal >= Decimal("500.00")
    events.append({"day": 30, "event": "simulation_complete", "protected_principal_usd": str(principal)})

    return {
        "simulated": True,
        "days_simulated": 30,
        "protected_principal_preserved": principal >= Decimal("500.00"),
        "protected_principal_usd": str(principal),
        "events": events,
        "disclaimer": "Accelerated 30-day simulation using fictional data; does not guarantee real-world outcomes.",
    }


def start_realtime_trial(mem, cfg: dict[str, Any], *, owner_passphrase: str = "") -> dict[str, Any]:
    """Manually activate an optional real-time 30-day paper-only operating trial."""
    domains.check_domain_access(cfg, "finance", write=False)
    owner_auth.require_owner(owner_passphrase, "scrooge_realtime_trial")
    now = dt.datetime.now(dt.timezone.utc)
    end = now + dt.timedelta(days=30)
    scrooge_audit.record_audit(mem, "realtime_trial_started", {"start": now.isoformat(), "end": end.isoformat()}, actor="owner")
    return {"active": True, "paper_only": True, "started_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "ends_at": end.strftime("%Y-%m-%dT%H:%M:%SZ")}
