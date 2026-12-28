"""Comprehensive tests for JARVIS: Scrooge Phase 4 - MicroBusiness and Service Intelligence."""
from __future__ import annotations

import pytest

from jarvis import (
    images,
    scrooge,
    scrooge_assets,
    scrooge_demand,
    scrooge_microbusiness,
    scrooge_sentinel_guard,
)


def test_microbusiness_11_step_workflow_packages_and_stopping_rules(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    scrooge.init_db(mem)

    # Predefined packages exist and are unpublished
    with mem._lock:
        pkgs = mem.db.execute("SELECT id, published FROM scrooge_service_packages").fetchall()
    assert len(pkgs) >= 6
    assert all(p[1] == 0 for p in pkgs)

    # Custom package creation
    pkg = scrooge_microbusiness.create_service_package(
        mem, cfg, package_id="custom_a11y", name="Custom A11y", category="technical",
        deliverables=["Audit PDF"], file_formats=["PDF"], estimated_hours="2.0", pricing_assumptions_usd="90.00",
    )
    assert pkg["published"] is False and pkg["auto_publish_allowed"] is False

    # Unauthorized security assessment & restricted digital restoration are blocked
    with pytest.raises(PermissionError, match="explicit target authorization"):
        scrooge_microbusiness.start_microbiz_job(
            mem, cfg, title="Security Scan", category="technical",
            description="Run vulnerability assessment on example.com", quoted_revenue_usd="200.00",
        )
    with pytest.raises(PermissionError, match="restricted CAP"):
        scrooge_microbusiness.start_microbiz_job(
            mem, cfg, title="Restore Civil Air Patrol record", category="digital_restoration",
            description="Digitize CAPR form", quoted_revenue_usd="50.00",
        )

    # External spending > $0.00 blocked by default
    with pytest.raises(PermissionError):
        scrooge_microbusiness.start_microbiz_job(
            mem, cfg, title="Thumbnails", category="creative",
            description="3 thumbnails", quoted_revenue_usd="45.00", estimated_cost_usd="10.00",
        )

    # Zero-cost job pauses at Step 6 awaiting owner approval
    job = scrooge_microbusiness.start_microbiz_job(
        mem, cfg, title="Thumbnails", category="creative",
        description="3 original thumbnails", quoted_revenue_usd="45.00",
    )
    assert job["current_step"] == "6_owner_approval_proposal"
    assert job["autonomously_accepted"] is False
    assert job["settled_revenue_usd"] == "0.00"

    # Stopping rule recommends pausing unprofitable service and never increases spend
    stop = scrooge_microbusiness.evaluate_stopping_rule(
        settled_revenue_usd="10.00", actual_expenses_usd="15.00", owner_hours="2.0"
    )
    assert stop["recommend_pause"] is True and stop["increase_spend_to_recover_allowed"] is False


def test_zero_cost_experiment_and_marketplace_policy(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}

    with pytest.raises(PermissionError, match="0.00"):
        scrooge_microbusiness.run_zero_cost_experiment(
            mem, cfg, name="Paid Test", category="creative", completion_hours="1.0", quality_score=80, external_spend_usd="5.00"
        )
    exp = scrooge_microbusiness.run_zero_cost_experiment(
        mem, cfg, name="3 Sample Thumbnails", category="creative", completion_hours="1.5", quality_score=92, estimated_profit_usd="45.00"
    )
    assert exp["synthetic_only"] is True and exp["fake_clients_created"] == 0 and exp["fake_sales_created"] == 0

    # Marketplace stays disabled until ToS + AI + owner approval, and anti-bot bypass is blocked
    m_off = scrooge_microbusiness.verify_service_marketplace(mem, cfg, marketplace_id="fiverr", tos_verified=True, ai_policy_verified=False, owner_approved=True)
    assert m_off["enabled"] is False
    with pytest.raises(PermissionError, match="anti-bot"):
        scrooge_microbusiness.verify_service_marketplace(mem, cfg, marketplace_id="fiverr", bypass_antibot=True)


def test_asset_licensing_micro_software_and_demand_retention(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}

    with pytest.raises(PermissionError, match="protected music"):
        scrooge_assets.register_licensed_asset(
            mem, cfg, title="Copyrighted artwork remix", origin="fan", software_and_model="Pillow", license_terms="resell"
        )
    ast = scrooge_assets.register_licensed_asset(
        mem, cfg, title="Minimal Budget Sheet", origin="owner_original", software_and_model="Python", license_terms="Single-user commercial"
    )
    assert ast["commercial_rights_verified"] is True

    # Micro-software blocks unauthorized repo monetization and non-US models
    with pytest.raises(PermissionError, match="GitHub project"):
        scrooge_assets.evaluate_micro_software(mem, cfg, name="Tool", category="productivity_utilities", github_repo="other/repo")
    with pytest.raises(PermissionError):
        scrooge_assets.evaluate_micro_software(mem, cfg, name="Tool", category="productivity_utilities", model_used="qwen3:8b")

    # Demand & retention block scraping, bulk messaging, and fake reviews
    with pytest.raises(PermissionError, match="scraping restricted"):
        scrooge_demand.record_demand_signal(mem, cfg, service_topic="Thumbnails", source_url="https://x.com", evidence_summary="test", scraped_restricted=True)
    with pytest.raises(PermissionError, match="bulk messaging"):
        scrooge_demand.prepare_outreach_or_retention_draft(mem, cfg, customer_label="All", offer_type="personalized_outreach", draft_message="Hi", is_bulk=True)
    with pytest.raises(PermissionError, match="fabricating testimonials"):
        scrooge_demand.prepare_outreach_or_retention_draft(mem, cfg, customer_label="Bob", offer_type="follow_up_reminder", draft_message="Review", fake_review=True)

    ret = scrooge_demand.prepare_outreach_or_retention_draft(
        mem, cfg, customer_label="Client A", offer_type="maintenance_package", draft_message="Monthly check-in"
    )
    assert ret["sent"] is False and ret["auto_charge_enabled"] is False


def test_sentinel_deliverable_sanitization(isolated_app, tmp_path, monkeypatch):
    cfg, _, _, _ = isolated_app
    # Credential, CAP record, and internal path are flagged and sanitized
    res = scrooge_sentinel_guard.inspect_and_sanitize_deliverable(
        cfg,
        text_content="File at /home/antigravity/secret.txt with token ghp_1234567890abcdefghij and SSN 123-45-6789",
        provenance_note="Owner original",
    )
    assert res["blocked"] is True
    assert "credential_exposure_detected" in res["findings"]
    assert "internal_path_exposed" in res["findings"]
    assert "/home/antigravity" not in res["sanitized_text"]
    assert "123-45-6789" not in res["sanitized_text"]

    # Image metadata stripping preserves valid PNG bytes
    monkeypatch.setattr(images.config, "APP_DIR", tmp_path)
    png_path = images.generate_thumbnail("Clean", "Asset", filename="clean.png")
    stripped = scrooge_sentinel_guard.strip_image_metadata(png_path.read_bytes())
    assert stripped.startswith(b"\x89PNG")
