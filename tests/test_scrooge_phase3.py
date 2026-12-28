"""Comprehensive tests for JARVIS: Scrooge AI Phase 3 & Section 2 corrections."""
from __future__ import annotations

from decimal import Decimal
import pytest

from jarvis import (
    config,
    scrooge,
    scrooge_allocation,
    scrooge_contracts,
    scrooge_isolation,
    scrooge_lab,
    scrooge_payment_guard,
    scrooge_performance,
    scrooge_readiness,
    scrooge_recurring,
    scrooge_savings,
    scrooge_scout,
    scrooge_sim30,
    scrooge_skill_market,
    scrooge_time,
)


def test_section2_csv_dedup_unpriced_valuation_and_drawdown(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}

    # Identical rows in a single CSV are allowed, but re-importing the exact same CSV is blocked
    csv_text = "kind,amount,category,month\nexpense,5.00,coffee,2026-12\nexpense,5.00,coffee,2026-12\n"
    res = scrooge.import_budget_csv(mem, cfg, csv_text)
    assert res["imported"] == 2
    with pytest.raises(ValueError, match="Duplicate CSV import"):
        scrooge.import_budget_csv(mem, cfg, csv_text)

    # Portfolio valuation must NOT silently present purchase price as market price
    p = scrooge.create_portfolio(mem, cfg, "ValTest", starting_cash=1000.0)
    scrooge.simulate_trade(mem, cfg, p["id"], "MSFT", "BUY", 2, 100.0)
    unpriced = scrooge.portfolio_summary(mem, cfg, p["id"])
    assert unpriced["valuation_complete"] is False
    assert "MSFT" in unpriced["unpriced_symbols"]
    assert unpriced["positions"][0]["mark_price"] is None
    assert unpriced["positions"][0]["valuation_status"] == "UNAVAILABLE"
    assert unpriced["unpriced_cost_basis"] == 200.0

    # Analytics separates realized vs marked-to-market drawdown
    analytics = scrooge.portfolio_analytics(mem, cfg, p["id"])
    assert analytics["marked_to_market_drawdown_pct"] is None
    assert "realized_drawdown_pct" in analytics


def test_scout_savings_recurring_and_time(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}

    # Scout blocks restricted org records without authorization and blocks auto-apply
    with pytest.raises(PermissionError, match="restricted organizational"):
        scrooge_scout.record_scout_opportunity(
            mem, cfg, category="scholarship", name="CAP Award", source_url="https://example.org",
            eligibility="Requires Civil Air Patrol record", deadline="2027-01-15",
            compensation_usd="1000", required_work="Essay",
        )
    with pytest.raises(PermissionError, match="strictly prohibited"):
        scrooge_scout.auto_apply_opportunity()

    sct = scrooge_scout.record_scout_opportunity(
        mem, cfg, category="open_source_funding", name="OSS Microgrant", source_url="https://example.org/grant",
        eligibility="Open source maintainer", deadline="2027-02-01", compensation_usd="500.00", required_work="CLI tool",
    )
    assert sct["auto_apply_allowed"] is False

    # Savings separates verified vs estimated and blocks auto-cancel
    scrooge_savings.register_subscription(mem, cfg, name="CloudTool", monthly_cost_usd="20.00", last_used_days_ago=45, dependencies="None", foss_alternative="LocalTool")
    sav = scrooge_savings.analyze_savings(mem, cfg)
    assert sav["estimated_monthly_savings_usd"] == "20.00"
    assert sav["verified_monthly_savings_usd"] == "0.00"
    with pytest.raises(PermissionError, match="prohibited"):
        scrooge_savings.auto_cancel_subscription()

    # Recurring revenue blocks unverified GitHub repo
    with pytest.raises(PermissionError, match="GitHub project"):
        scrooge_recurring.create_recurring_stream(mem, cfg, name="RepoTool", category="software_utilities", github_repo="owner/repo")

    # Time Manager calculates effective hourly earnings separately from AI time
    t = scrooge_time.record_time_and_cost(
        mem, cfg, project="Template", owner_hours="4.0", ai_processing_hours="1.5",
        electricity_cost_usd="2.00", hardware_wear_usd="2.00", net_profit_usd="104.00",
    )
    assert t["effective_hourly_earnings_usd"] == "25.00"


def test_contracts_lab_skill_market_and_allocation(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}

    ctr = scrooge_contracts.review_contract(
        mem, cfg, title="Logo Design", counterparty="Client X",
        contract_text="Deliverables: SVG logo. Payment due Net 15. Client requires unlimited revisions and unlimited liability.",
    )
    assert ctr["human_review_required"] is True and ctr["signed"] is False
    assert len(ctr["warnings"]) >= 1
    with pytest.raises(PermissionError, match="never sign contracts"):
        scrooge_contracts.sign_contract()

    lab = scrooge_lab.simulate_business_idea(
        cfg, idea_name="Budget Template", price_usd="20.00", variable_cost_usd="2.00",
        startup_cost_usd="50.00", monthly_operating_cost_usd="10.00", expected_monthly_units=10,
    )
    assert lab["simulated"] is True and lab["real_financial_authority"] is False

    svcs = scrooge_skill_market.list_skill_services(cfg)
    assert len(svcs) >= 13
    with pytest.raises(PermissionError, match="Prohibited service"):
        scrooge_skill_market.validate_service_request("academic cheating service")

    alloc = scrooge_allocation.recommend_surplus_allocation(
        cfg, settled_cash_usd="800.00", protected_principal_usd="500.00",
        safety_buffer_usd="200.00", tax_reserves_usd="75.00",
        candidate_options=[{"name": "Ad Campaign", "required_usd": "50.00"}],
    )
    assert alloc["potentially_deployable_cash_usd"] == "25.00"
    assert any(o["option"] == "take_no_action" and o["feasible"] for o in alloc["options"])
    assert any(o["option"] == "Ad Campaign" and not o["feasible"] for o in alloc["options"])


def test_isolation_payment_guard_performance_readiness_and_30day_sim(isolated_app, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_DIR", tmp_path)
    cfg, mem, _, _ = isolated_app
    # Level 0 when disabled
    assert scrooge_readiness.assess_readiness(mem, cfg)["level"] == 0

    cfg["domain_permissions"] = {"finance": True}
    with pytest.raises(PermissionError, match="isolated domain"):
        scrooge_isolation.validate_category_transfer(source_category="personal_finance", target_category="cap")
    with pytest.raises(PermissionError, match="protected_principal"):
        scrooge_isolation.validate_category_transfer(source_category="protected_principal", target_category="freelance_income", owner_authorized=True)

    inv = scrooge_payment_guard.create_invoice(mem, cfg, client="Acme", platform="upwork", amount_usd="250.00", invoice_fingerprint="acme-001")
    assert inv["contributes_to_operating_funds"] is False
    with pytest.raises(ValueError, match="Duplicate invoice"):
        scrooge_payment_guard.create_invoice(mem, cfg, client="Acme", platform="upwork", amount_usd="250.00", invoice_fingerprint="acme-001")

    perf = scrooge_performance.performance_report(mem, cfg, period="monthly")
    assert perf["auto_increase_spend_allowed"] is False

    sim = scrooge_sim30.run_30_day_simulation(mem, cfg)
    assert sim["days_simulated"] == 30 and sim["protected_principal_preserved"] is True

    r4 = scrooge_readiness.assess_readiness(mem, cfg, tests_passed=True)
    assert r4["level"] == 4 and r4["real_money_trading_authority"] is False
    r5 = scrooge_readiness.assess_readiness(mem, cfg, tests_passed=True, independent_review_passed=True, owner_authorized_level5=True)
    assert r5["level"] == 5 and r5["real_money_trading_authority"] is False
