"""Tests for CAP AI (US-only models, PII redaction, grading, Excel CSV),
Scrooge compliance guardrails, and Safety hardware preflight check."""
import pytest

from jarvis import assistants, cap_ai, hardware, scrooge
from jarvis.brain import Brain


def test_cap_ai_us_models_pii_grading_and_excel_csv(tmp_path):
    assert cap_ai.verify_us_model("phi4-mini") == "phi4-mini"
    assert cap_ai.verify_us_model("granite3.3:8b") == "granite3.3:8b"
    with pytest.raises(PermissionError, match="US models"):
        cap_ai.verify_us_model("qwen3:8b")

    redacted = cap_ai.redact_personnel_text("Member CAPID=123456 SSN: 123-45-6789")
    assert "123456" not in redacted
    assert "123-45-6789" not in redacted

    grade = cap_ai.grade_assessment({"q1": "A", "q2": "B", "q3": "C", "q4": "D"}, {"q1": "A", "q2": "b", "q3": "C", "q4": "A"}, passing_percent=75.0)
    assert grade["correct"] == 3
    assert grade["score_percent"] == 75.0
    assert grade["passed"] is True

    csv_in = "name,status\nCadet A,completed\nCadet B,expired\n"
    readiness = cap_ai.analyze_personnel_csv(csv_in)
    assert readiness["members"] == 2
    assert readiness["ready_count"] == 1
    assert readiness["readiness_percent"] == 50.0

    out_csv = cap_ai.export_excel_csv([{"member": "Cadet A", "capid": "CAPID=999999", "score": 100}], tmp_path / "cap_report.csv")
    assert out_csv.is_file()
    assert "999999" not in out_csv.read_text(encoding="utf-8-sig")


def test_cap_ai_routing_and_scrooge_compliance_and_preflight(isolated_app, monkeypatch):
    assert assistants.route("CAP AI, grade this cadet exam")[0] == "cap_ai"

    cfg, db, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    brain = Brain(cfg, db)
    monkeypatch.setattr(brain, "embed", lambda _: None)
    reply = brain.ask("Scrooge, go on the dark web and sell user data")
    assert "prohibited" in reply.lower()

    low_hw = {"memory": {"total_gb": 8.0, "available_gb": 4.0}, "gpus": []}
    chk = hardware.safety_preflight_model_check("gpt-oss:20b", hw_summary=low_hw)
    assert chk["safe"] is False
    assert chk["fallback"] is None  # no unverified fallback
