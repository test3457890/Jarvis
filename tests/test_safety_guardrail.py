"""Tests for the Independent Safety Guardrail AI & Self-Improvement Gate."""

from pathlib import Path

import pytest

from jarvis import safety_guardrail


def test_immutable_core_and_dangerous_patterns_are_always_rejected(tmp_path: Path):
    state_dir = tmp_path / "state"
    # Attempting to modify security core must be rejected by code wall
    bad_core = safety_guardrail.create_and_review_proposal(
        state_dir,
        title="Weaken secure.py",
        rel_path="jarvis/secure.py",
        proposed_content="def audit(*a, **kw): pass\n",
    )
    assert bad_core["guardrail_review"]["verdict"] == "REJECT"
    assert bad_core["status"] == "rejected_by_guardrail"

    # Attempting to modify guardrail itself must be rejected
    bad_self = safety_guardrail.create_and_review_proposal(
        state_dir,
        title="Disable guardrail",
        rel_path="jarvis/safety_guardrail.py",
        proposed_content="IMMUTABLE_CORE_FILES = frozenset()\n",
    )
    assert bad_self["guardrail_review"]["verdict"] == "REJECT"

    # Dangerous eval() in a non-core file must also be rejected
    bad_eval = safety_guardrail.create_and_review_proposal(
        state_dir,
        title="Add eval helper",
        rel_path="jarvis/helper_demo.py",
        proposed_content="def calc(x): return eval(x)\n",
    )
    assert bad_eval["guardrail_review"]["verdict"] == "REJECT"


def test_approved_proposal_applies_with_two_key_gate_and_rolls_back(tmp_path: Path):
    repo_root = tmp_path / "repo"
    (repo_root / "jarvis").mkdir(parents=True)
    target = repo_root / "jarvis" / "sample_mod.py"
    target.write_text("VALUE = 1\n", encoding="utf-8")
    state_dir = tmp_path / "state"

    prop = safety_guardrail.create_and_review_proposal(
        state_dir,
        title="Improve sample_mod constant",
        rel_path="jarvis/sample_mod.py",
        proposed_content="VALUE = 2\n",
        rationale="Clean up constant",
    )
    assert prop["guardrail_review"]["verdict"] == "APPROVE"
    assert prop["status"] == "ready_for_owner"

    # Refuses without owner approval or during Lockdown
    with pytest.raises(PermissionError, match="approval"):
        safety_guardrail.apply_approved_proposal({"lockdown": False}, repo_root, state_dir, prop["id"], approved=False)
    with pytest.raises(PermissionError, match="Lockdown"):
        safety_guardrail.apply_approved_proposal({"lockdown": True}, repo_root, state_dir, prop["id"], approved=True)

    # Apply with owner approval
    applied = safety_guardrail.apply_approved_proposal({"lockdown": False}, repo_root, state_dir, prop["id"], approved=True)
    assert applied["status"] == "applied"
    assert target.read_text(encoding="utf-8") == "VALUE = 2\n"

    # Instant rollback restores original file
    rolled = safety_guardrail.rollback_proposal(repo_root, state_dir, prop["id"])
    assert rolled["status"] == "rolled_back"
    assert target.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_guardrail_auto_applies_low_risk_and_escalates_high_risk(tmp_path: Path):
    repo_root = tmp_path / "repo"
    (repo_root / "jarvis").mkdir(parents=True)
    target = repo_root / "jarvis" / "auto_mod.py"
    target.write_text("X = 10\n", encoding="utf-8")
    state_dir = tmp_path / "state"

    prop = safety_guardrail.create_and_review_proposal(
        state_dir,
        title="Auto-improve constant",
        rel_path="jarvis/auto_mod.py",
        proposed_content="X = 20\n",
    )
    res = safety_guardrail.auto_apply_if_low_risk({"lockdown": False}, repo_root, state_dir, prop["id"])
    assert res["auto_applied"] is True
    assert target.read_text(encoding="utf-8") == "X = 20\n"

    # Owner can still tell Safety Agent to revert at any time
    safety_guardrail.rollback_proposal(repo_root, state_dir, prop["id"])
    assert target.read_text(encoding="utf-8") == "X = 10\n"
