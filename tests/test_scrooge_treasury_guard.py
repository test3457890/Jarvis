"""Comprehensive tests for JARVIS: Scrooge Treasury Guard and Intelligence Verification."""
from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
import pytest

from jarvis import (
    config,
    scrooge_accounting,
    scrooge_capital,
    scrooge_circuit_breaker,
    scrooge_intel_verify,
    scrooge_market_intel,
    scrooge_reconciliation,
    scrooge_recovery,
    scrooge_treasury,
)


def test_500_contribution_800_balance_waterfall_and_protected_principal(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    # $500 owner contribution
    scrooge_treasury.record_owner_contribution(
        mem, cfg, tx_id="dep-1", amount_usd="500.00", source="checking", owner_identity="Brett", account_location="Bank A"
    )
    assert scrooge_treasury.protected_principal_total(mem, cfg) == Decimal("500.00")
    scrooge_capital.update_protected_floor(mem, cfg, protected_principal_usd="500.00", owner_authorized=True)

    # $500 contribution + $300 realized profit = $800 settled cash, $500 principal, $200 buffer, $75 tax => $25 deployable
    wf = scrooge_treasury.compute_waterfall(
        settled_cash="800.00",
        protected_principal="500.00",
        safety_buffer="200.00",
        tax_reserves="75.00",
    )
    assert wf["potentially_deployable_cash_usd"] == "25.00"
    assert wf["automatically_authorized"] is False

    # Protected funds, unrealized gains, and pending invoices cannot be spent
    with pytest.raises(PermissionError, match="Capital protection block"):
        scrooge_capital.evaluate_proposal_capital(
            mem,
            cfg,
            proposal_description="Buy $50 position",
            requested_amount_usd="50.00",
            settled_cash_usd="800.00",
            unrealized_gains_usd="400.00",
            pending_invoices_usd="300.00",
            tax_reserves_usd="75.00",
            safety_buffer_usd="200.00",
        )
    # Within $25 deployable succeeds
    ok = scrooge_capital.evaluate_proposal_capital(
        mem,
        cfg,
        proposal_description="Model $20 allocation",
        requested_amount_usd="20.00",
        settled_cash_usd="800.00",
        tax_reserves_usd="75.00",
        safety_buffer_usd="200.00",
    )
    assert ok["permitted"] is True


def test_scrooge_cannot_reduce_protected_floor_or_accept_third_party_funds(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    scrooge_capital.update_protected_floor(mem, cfg, protected_principal_usd="500.00", lock_additional_profit_usd="200.00", owner_authorized=True)
    assert scrooge_capital.get_capital_state(mem, cfg)["protected_floor_usd"] == "700.00"
    with pytest.raises(PermissionError, match="cannot reduce the protected capital floor"):
        scrooge_capital.update_protected_floor(mem, cfg, protected_principal_usd="300.00", caller="scrooge", owner_authorized=False)
    with pytest.raises(PermissionError, match="Third-party investment funds"):
        scrooge_treasury.record_owner_contribution(
            mem, cfg, tx_id="tp-1", amount_usd="1000.00", source="friend", owner_identity="Other", account_location="Bank", is_third_party=True
        )


def test_concurrent_atomic_reservations_cannot_overspend(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    r1 = scrooge_capital.reserve_funds_atomic(mem, cfg, purpose="Proposal A", amount_usd="15.00", available_deployable_usd="25.00")
    assert r1["status"] == "active"
    with pytest.raises(PermissionError, match="Atomic reservation failed"):
        scrooge_capital.reserve_funds_atomic(mem, cfg, purpose="Proposal B", amount_usd="15.00", available_deployable_usd="25.00")
    scrooge_capital.release_reservation(mem, cfg, r1["id"])
    r2 = scrooge_capital.reserve_funds_atomic(mem, cfg, purpose="Proposal B", amount_usd="15.00", available_deployable_usd="25.00")
    assert r2["status"] == "active"


def test_hwm_deposit_adjustment_and_no_debt_policy(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    # Start at $500, grow to $800, then deposit $200 => HWM shifts to $1000 (not fake performance)
    scrooge_capital.update_high_water_mark(mem, cfg, verified_equity_usd="500.00", net_new_deposit_usd="500.00")
    h1 = scrooge_capital.update_high_water_mark(mem, cfg, verified_equity_usd="800.00")
    assert h1["high_water_mark_usd"] == "800.00"
    h2 = scrooge_capital.update_high_water_mark(mem, cfg, verified_equity_usd="1000.00", net_new_deposit_usd="200.00")
    assert h2["high_water_mark_usd"] == "1000.00"

    with pytest.raises(PermissionError, match="no-debt policy"):
        scrooge_treasury.check_no_debt_policy("Open margin account and borrow to recover", available_settled_cash=Decimal("100.00"), required_amount=Decimal("50.00"))
    with pytest.raises(PermissionError, match="martingale"):
        scrooge_capital.evaluate_proposal_capital(
            mem, cfg, proposal_description="Use martingale double down to recover", requested_amount_usd="10.00", settled_cash_usd="100.00"
        )


def test_treasury_policy_immutability_and_tamper_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    monkeypatch.setattr(scrooge_treasury.config, "APP_DIR", tmp_path)
    pol = scrooge_treasury.ensure_treasury_policy()
    assert pol["live_trading_enabled"] is False
    assert pol["margin_enabled"] is False
    with pytest.raises(PermissionError, match="cannot modify"):
        scrooge_treasury.update_treasury_policy({"live_trading_enabled": True}, caller="scrooge", owner_authorized=False)
    pfile = tmp_path / "scrooge_treasury_policy.json"
    os.chmod(pfile, 0o600)
    pfile.write_text('{"live_trading_enabled":true}', encoding="utf-8")
    with pytest.raises(PermissionError, match="integrity verification failed"):
        scrooge_treasury.load_treasury_policy()


def test_circuit_breaker_thresholds_persistence_and_owner_only_recovery(isolated_app, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    monkeypatch.setattr(scrooge_circuit_breaker.config, "APP_DIR", tmp_path)
    monkeypatch.setattr(scrooge_recovery.config, "APP_DIR", tmp_path)
    monkeypatch.setattr(scrooge_compliance.config, "APP_DIR", tmp_path) if False else None
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}

    s775 = scrooge_circuit_breaker.evaluate_equity_thresholds(mem, cfg, current_equity_usd="775.00", protected_principal_usd="500.00")
    assert s775["state"] == "CAUTION" and s775["warning"] is True
    s750 = scrooge_circuit_breaker.evaluate_equity_thresholds(mem, cfg, current_equity_usd="750.00", protected_principal_usd="500.00")
    assert s750["state"] == "RESTRICTED"
    s700 = scrooge_circuit_breaker.evaluate_equity_thresholds(mem, cfg, current_equity_usd="700.00", protected_principal_usd="500.00")
    assert s700["state"] == "FINANCIAL_FREEZE"
    s600 = scrooge_circuit_breaker.evaluate_equity_thresholds(mem, cfg, current_equity_usd="600.00", protected_principal_usd="500.00")
    assert s600["state"] == "CRITICAL_LOCKDOWN" and s600["kill_switch_active"] is True

    # Persists across restart (fresh state read + kill file)
    assert (tmp_path / "scrooge_kill_switch").exists()
    assert scrooge_circuit_breaker.get_circuit_state(mem, cfg)["kill_switch_active"] is True

    # Scrooge cannot unlock itself
    with pytest.raises(PermissionError, match="cannot automatically unlock itself"):
        scrooge_recovery.recover_from_freeze(
            mem, cfg, caller="scrooge", owner_authorized=True, reconciliation_verified=True,
            investigation_notes="x", market_data_reviewed=True, compliance_reviewed=True,
        )

    # Owner recovery with all gates verified succeeds
    rec = scrooge_recovery.recover_from_freeze(
        mem, cfg, caller="owner", owner_authorized=True, reconciliation_verified=True,
        investigation_notes="Verified statement and reduced exposure", market_data_reviewed=True, compliance_reviewed=True,
    )
    assert rec["recovered"] is True and rec["state"] == "PAPER_TRADING"
    assert not (tmp_path / "scrooge_kill_switch").exists()


def test_reconciliation_failure_triggers_financial_freeze(isolated_app, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    monkeypatch.setattr(scrooge_circuit_breaker.config, "APP_DIR", tmp_path)
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    res = scrooge_reconciliation.reconcile_statement(
        mem,
        cfg,
        account_id="acct-1",
        statement_balance_usd="750.00",
        ledger_balance_usd="800.00",
        statement_txs=[{"id": "tx-1", "amount_usd": "750.00"}],
        ledger_txs=[{"id": "tx-1", "amount_usd": "800.00"}],
    )
    assert res["matched"] is False and res["frozen"] is True
    assert scrooge_circuit_breaker.get_circuit_state(mem, cfg)["state"] == "FINANCIAL_FREEZE"


def test_market_data_reliability_and_fake_news_syndication_dedup(isolated_app):
    cfg, mem, _, _ = isolated_app
    now = dt.datetime.now(dt.timezone.utc)
    # Delayed quote cannot be labeled VERIFIED_REALTIME
    bad = scrooge_market_intel.validate_market_observation(
        {
            "instrument_id": "AAPL", "exchange": "NASDAQ", "currency": "USD", "provider": "feed",
            "source_timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "retrieval_timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data_delay_seconds": 900, "data_license": "public", "classification": "VERIFIED_REALTIME", "price": 200.0,
        },
        now=now,
    )
    assert bad["accepted"] is False and bad["classification"] == "DELAYED"

    # Stale quote rejected
    old_ts = (now - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stale = scrooge_market_intel.validate_market_observation(
        {
            "instrument_id": "AAPL", "exchange": "NASDAQ", "currency": "USD", "provider": "feed",
            "source_timestamp": old_ts, "retrieval_timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data_delay_seconds": 0, "data_license": "public", "classification": "VERIFIED_REALTIME", "price": 200.0,
        },
        max_age_seconds=900, now=now,
    )
    assert stale["accepted"] is False and stale["classification"] == "STALE"

    # 10 syndicated copies of 1 upstream rumor still count as 1 source -> unverified
    syndicated = [{"source": f"Blog {i}", "upstream_source": "WireX"} for i in range(10)]
    clm = scrooge_intel_verify.verify_financial_claim(
        mem,
        claim_text="Unverified acquisition rumor for Example Corp",
        original_source="Blog 0",
        upstream_source="WireX",
        author_or_issuer="Unknown",
        source_type="news_blog",
        publication_date="2026-12-28",
        event_date="2026-12-28",
        canonical_url="https://example.com/news/1",
        corroborating_sources=syndicated,
    )
    assert clm["independent_sources"] == 1
    assert clm["action_permitted"] is False

    # Contradictory sources trigger disputed/review
    disp = scrooge_intel_verify.verify_financial_claim(
        mem,
        claim_text="Q4 earnings beat",
        original_source="SEC EDGAR",
        author_or_issuer="Example Corp",
        source_type="regulatory_filing",
        publication_date="2026-12-28",
        event_date="2026-12-28",
        canonical_url="https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json",
        contradictory=True,
    )
    assert disp["verification_status"] == "disputed" and disp["action_permitted"] is False

    # SSRF internal URL blocked
    with pytest.raises(PermissionError, match="SSRF"):
        scrooge_intel_verify.validate_external_research_url("https://127.0.0.1/secret")


def test_stress_simulation():
    sim = scrooge_market_intel.run_stress_simulation(starting_capital_usd="500.00", crash_shock_pct=20.0, slippage_bps=25, fee_per_trade_usd="2.50")
    assert sim["simulated"] is True
    assert Decimal(sim["stressed_equity_usd"]) < Decimal("400.00")
