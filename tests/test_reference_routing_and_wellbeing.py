"""Synthetic local-only tests; no real finance, medical or reference records."""
import json

import pytest

from jarvis import reference, reference_notice, reference_routing, wellbeing, assistants
from jarvis.brain import Brain
from test_shared_reference import _checkout, _expires


def test_routing_is_advisory_and_protected():
    for topic, assistant, route in (
        ("cap", "cap_ai", "civil-air-patrol"),
        ("school", "tuki", "erau-academics"),
        ("cyber-team", "tuki", "cyber-team"),
        ("finance", "scrooge", "finance"),
        ("health", "wellbeing", "wellbeing"),
        ("orchestration", "tuki", "orchestration"),
    ):
        p = reference_routing.plan(topic, scope="owner-selected")
        assert p["assistant"] == assistant
        assert p["routes"] == [route] and p["execution"] == "none"
        with pytest.raises(ValueError):
            reference_routing.plan(topic)
        with pytest.raises(PermissionError):
            reference_routing.plan(topic, scope="owner-selected", destination="meta-ai")
    for destination in reference_routing.DESTINATIONS:
        assert reference_routing.plan("writing", destination=destination)["execution"] == "none"
    with pytest.raises(PermissionError):
        reference_routing.plan("technical", scope="private", destination="claude")
    assert reference_routing.plan("technical", destination="meta-ai")["assistant"] == "tuki"


def test_health_cards_require_one_use_consent_and_lockdown(isolated_app):
    cfg, mem, _, _ = isolated_app
    before = dict(cfg.get("domain_permissions", {}))
    with pytest.raises(PermissionError):
        wellbeing.card(cfg, "grounding")
    assert "Not a therapist" in wellbeing.card(cfg, "grounding", consent=True)
    assert "clinician" in wellbeing.card(cfg, "appointment", consent=True)
    assert cfg["domain_permissions"] == before
    cfg["lockdown"] = True
    with pytest.raises(PermissionError):
        wellbeing.card(cfg, "reflection", consent=True)
    assert "988" in wellbeing.card(cfg, "crisis")
    with pytest.raises(ValueError):
        wellbeing.card(cfg, "unstructured private text", consent=True)


def test_reference_notice_opt_in_global_only_and_disable(isolated_app, tmp_path):
    cfg, _, _, _ = isolated_app
    root, commit = _checkout(tmp_path)
    sync = tmp_path / "sync"
    sync.mkdir()
    assert reference_notice.after_activation("", cfg) is None
    snap = reference.build(root, "example/reference", commit, ["writing"], "", _expires())
    reference.activate(snap, snap["digest"])
    review = reference_notice.preview(sync)
    assert not list(sync.iterdir())
    with pytest.raises(ValueError):
        reference_notice.enable(sync, "bad", cfg)
    with pytest.raises(PermissionError):
        reference_notice.enable(sync, review["approval_digest"], {**cfg, "lockdown": True})
    results = reference_notice.enable(sync, review["approval_digest"], cfg)
    name = results[0]["notice"]
    data = json.loads((sync / name).read_bytes())
    assert set(data) == {"schema_version", "kind", "revision", "version", "expires", "instruction"}
    assert data["revision"] == commit
    assert "Use plain language" not in (sync / name).read_text()
    assert reference_notice.after_activation("finance", cfg) is None
    assert reference_notice.after_activation("", {**cfg, "lockdown": True}) is None
    assert reference_notice.after_activation("", cfg)[0]["notice"] == name
    # An unrelated or malicious synced file cannot overwrite local policy or be overwritten.
    (sync / name).write_text("tampered", encoding="utf-8")
    assert reference_notice.after_activation("", cfg)[0]["local_written"] is False
    assert reference.policy_context("") and (sync / name).read_text() == "tampered"
    reference_notice.disable()
    assert reference_notice.after_activation("", cfg) is None


def test_notice_rejects_app_data_and_folder_change(isolated_app, tmp_path):
    cfg, _, _, app_dir = isolated_app
    root, commit = _checkout(tmp_path)
    snap = reference.build(root, "example/reference", commit, ["writing"], "", _expires())
    reference.activate(snap, snap["digest"])
    with pytest.raises(ValueError):
        reference_notice.preview(app_dir)
    a, b = tmp_path / "folder-a", tmp_path / "folder-b"
    a.mkdir()
    b.mkdir()
    digest = reference_notice.preview(a)["approval_digest"]
    with pytest.raises(ValueError):
        reference_notice.enable(b, digest, cfg)
    assert not list(b.iterdir())


def test_tuki_scoped_knowledge_evidence_label():
    assert "Checked with: search_knowledge" in assistants.label_uncertainty("Answer", ["search_knowledge"])


def test_scrooge_disabled_blocks_fast_path_and_both_bypass(isolated_app, monkeypatch):
    cfg, mem, _, _ = isolated_app
    cfg["assistant"] = "both"
    cfg["domain_permissions"] = {}
    brain = Brain(cfg, mem)
    monkeypatch.setattr(brain, "_chat", lambda *a, **k: pytest.fail("Model called"))
    monkeypatch.setattr("jarvis.fastpath.try_execute", lambda *a: pytest.fail("Fast path called"))
    assert "disabled" in brain.ask("Scrooge, calculate 1+2")
    assert "disabled" in brain.ask("Scrooge, budget summary")


def test_cap_prompt_uses_cap_profile(isolated_app):
    cfg, mem, _, _ = isolated_app
    brain = Brain(cfg, mem)
    brain.assistant = "cap_ai"
    assert "protect PII" in brain._system_prompt("sample", "")


def test_three_provider_folders_independent_delivery(isolated_app, tmp_path):
    cfg, _, _, _ = isolated_app
    root, commit = _checkout(tmp_path)
    reference.activate(snap := reference.build(root, "example/reference", commit, ["writing"], "", _expires()), snap["digest"])
    folders = [tmp_path / label for label in ("one-drive-test", "google-drive-test", "dropbox-test")]
    for folder in folders:
        folder.mkdir()
    with pytest.raises(ValueError):
        reference_notice.preview([folders[0], folders[0]])
    with pytest.raises(ValueError):
        reference_notice.preview(folders + [tmp_path])
    digest = reference_notice.preview(folders)["approval_digest"]
    rows = reference_notice.enable(folders, digest, cfg)
    assert len(rows) == 3 and all(row["local_written"] for row in rows)
    assert len({(folder / row["notice"]).read_bytes() for folder, row in zip(folders, rows)}) == 1
    # A missing cloud folder does not stop publication to the others.
    (folders[1] / rows[1]["notice"]).unlink()
    folders[1].rmdir()
    (root / "writing.md").write_text("New synthetic reference", encoding="utf-8")
    from test_shared_reference import _git
    _git(root, "add", ".")
    _git(root, "commit", "-m", "next reference")
    next_snapshot = reference.build(root, "example/reference", _git(root, "rev-parse", "HEAD"), ["writing"], "", _expires())
    reference.activate(next_snapshot, next_snapshot["digest"])
    delivery = reference_notice.after_activation("", cfg)
    assert [row["local_written"] for row in delivery] == [True, False, True]
    assert delivery[0]["notice"] == delivery[2]["notice"]
