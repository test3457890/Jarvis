import datetime as dt
import json
import os
from pathlib import Path
import subprocess

import pytest

from jarvis import knowledge, reference, skills
from jarvis.brain import Brain


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout.decode().strip()


def _checkout(tmp_path):
    root = tmp_path / "reference"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.name", "Synthetic")
    _git(root, "config", "user.email", "fixture@example.invalid")
    _git(root, "remote", "add", "origin", "https://github.com/example/reference.git")
    (root / "AGENTS.md").write_text("Use plain language. Do not grant authority.", encoding="utf-8")
    (root / "global.md").write_text("Required global reference.", encoding="utf-8")
    (root / "writing.md").write_text("Use short sentences.", encoding="utf-8")
    (root / "project.md").write_text("Scope alpha example.", encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps({"schema_version": 1, "reference_version": "0.1.0",
        "entry_point": "AGENTS.md", "always_read": ["AGENTS.md", "global.md"],
        "routes": [{"id": "writing", "documents": ["writing.md"]}, {"id": "project", "documents": ["project.md"]}]}), encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "fixture")
    return root, _git(root, "rev-parse", "HEAD")


def _expires():
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_reference_preview_activation_scope_and_rollback(isolated_app, tmp_path, monkeypatch):
    root, commit = _checkout(tmp_path)
    # Network must remain unused, even while building a pack.
    from jarvis import net
    monkeypatch.setattr(net, "urlopen", lambda *a, **k: pytest.fail("network used"))
    global_pack = reference.build(root, "example/reference", commit, ["writing"], "", _expires())
    scoped = reference.build(root, "example/reference", commit, ["project"], "alpha", _expires())
    assert reference.policy_context("") == ""
    assert "Use plain language" in reference.preview(global_pack)["local_diff"]
    with pytest.raises(reference.ReferenceError, match="digest"):
        reference.activate(global_pack, "wrong")
    reference.activate(global_pack, global_pack["digest"])
    reference.activate(scoped, scoped["digest"])
    assert "Scope alpha example" not in reference.policy_context("beta")
    assert "Scope alpha example" in reference.policy_context("alpha")
    assert reference.policy_context("alpha").count("Use plain language") == 1
    assert reference.status("alpha")["active"]["revision"] == commit
    (root / "project.md").write_text("Updated scope alpha.", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "update fixture")
    rev2 = _git(root, "rev-parse", "HEAD")
    new = reference.build(root, "example/reference", rev2, ["project"], "alpha", _expires())
    reference.activate(new, new["digest"])
    with pytest.raises(reference.ReferenceError, match="differ"):
        reference.policy_context("alpha")
    reference.rollback("alpha", scoped["digest"])
    assert "Scope alpha example" in reference.policy_context("alpha")


def test_reference_rejects_unapproved_or_tampered_inputs(isolated_app, tmp_path):
    root, commit = _checkout(tmp_path)
    for args in [("wrong/reference", commit, ["writing"], ""), ("example/reference", "main", ["writing"], ""),
                 ("example/reference", commit, ["missing"], ""), ("example/reference", commit, ["project"], "")]:
        with pytest.raises(reference.ReferenceError):
            reference.build(root, *args, _expires())
    snapshot = reference.build(root, "example/reference", commit, ["writing"], "", _expires())
    snapshot["contents"]["AGENTS.md"] = "changed"
    with pytest.raises(reference.ReferenceError, match="integrity"):
        reference.activate(snapshot, snapshot["digest"])
    assert reference.status("")["active"] is None
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["always_read"].append("../outside.md")
    (root / "manifest.json").write_text(json.dumps(manifest))
    _git(root, "add", ".")
    _git(root, "commit", "-m", "invalid path")
    with pytest.raises(reference.ReferenceError, match="path"):
        reference.build(root, "example/reference", _git(root, "rev-parse", "HEAD"), [], "", _expires())


def test_reference_missing_and_nonregular_blob(isolated_app, tmp_path):
    root, commit = _checkout(tmp_path)
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["always_read"].append("absent.md")
    (root / "manifest.json").write_text(json.dumps(manifest))
    _git(root, "add", ".")
    _git(root, "commit", "-m", "missing")
    with pytest.raises(reference.ReferenceError, match="Missing"):
        reference.build(root, "example/reference", _git(root, "rev-parse", "HEAD"), [], "", _expires())


def test_knowledge_scope_same_path_same_timestamp_missing_root(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    note = root / "note.md"
    note.write_text("alpha compass secret")
    lib = knowledge.OfflineKnowledgeLibrary(tmp_path / "kb.db")
    try:
        lib.sync_directory(root, "technical_docs", scope="alpha")
        lib.sync_directory(root, "technical_docs", scope="beta")
        assert not lib.search("compass", collection="technical_docs")
        before = note.stat()
        note.write_text("beta compass update")
        os.utime(note, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert lib.sync_directory(root, "technical_docs", scope="beta")["indexed"] == 1
        assert "alpha compass" in lib.search("compass", collection="technical_docs", scope="alpha")[0]["content"]
        assert "beta compass" in lib.search("compass", collection="technical_docs", scope="beta")[0]["content"]
        assert lib.sync_directory(tmp_path / "unmounted", "technical_docs", scope="beta")["unavailable"]
        assert lib.search("compass", collection="technical_docs", scope="beta")
        note.unlink()
        assert lib.sync_directory(root, "technical_docs", scope="beta")["removed"] == 1
        assert not lib.search("compass", collection="technical_docs", scope="beta")
        assert lib.search("compass", collection="technical_docs", scope="alpha")
    finally:
        lib.close()


def test_knowledge_symlink_and_failed_sync_preserve_index(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    note = root / "ok.md"
    note.write_text("original compass")
    lib = knowledge.OfflineKnowledgeLibrary(tmp_path / "kb.db")
    try:
        lib.sync_directory(root)
        outside = tmp_path / "outside.md"
        outside.write_text("outside compass")
        try:
            (root / "link.md").symlink_to(outside)
        except (OSError, NotImplementedError):
            pytest.skip("Symlink creation unavailable")
        note.unlink()
        with pytest.raises(ValueError, match="symlink"):
            lib.sync_directory(root)
        assert "original compass" in lib.search("compass")[0]["content"]
    finally:
        lib.close()


def test_memory_and_diary_default_scope(isolated_app):
    cfg, db, ctx, _ = isolated_app
    db.remember("compass alpha", project="alpha")
    db.remember("compass beta", project="beta")
    db.remember("compass global")
    alpha = db.create_conversation("Alpha", "alpha")
    db.log("user", "compass alpha diary", alpha["id"])
    assert db.recall("compass") == ["compass global"]
    assert not db.search_diary("compass")
    cfg["active_project"] = "alpha"
    result = skills.recall(ctx, "compass")
    assert "alpha" in result and "beta" not in result
    assert db.forget("compass") == ["compass global"]
    assert db.recall("compass", project="alpha")


def test_dictated_ambiguous_confirmation_never_executes(isolated_app, monkeypatch):
    cfg, db, ctx, _ = isolated_app
    brain = Brain(cfg, db)
    brain.ctx.pending = {"name": "power"}
    calls = []
    def confirm(yes, **kwargs):
        calls.append(yes)
        brain.ctx.pending = None
        return "cancelled"
    monkeypatch.setattr(brain, "confirm_pending", confirm)
    assert "ambiguous" in brain.ask("yes but do not do it")
    assert calls == [False]


def test_packets_and_candidates_never_promote_or_read_memory(isolated_app, tmp_path):
    cfg, db, _, _ = isolated_app
    db.remember("private compass memory", project="alpha")
    task = tmp_path / "task.txt"
    task.write_text("Review a generic code example. api_key=synthetic-secret")
    packet = reference.packet_preview(task, "approved assistant", "alpha")
    assert "private compass memory" not in json.dumps(packet)
    assert "synthetic-secret" not in json.dumps(packet)
    candidate = reference.candidate_preview(task, "alpha")
    with pytest.raises(reference.ReferenceError):
        reference.save_candidate(candidate, "incorrect")
    reference.save_candidate(candidate, candidate["approval_digest"])
    assert not reference.policy_context("alpha")
    assert not db.recall("generic", project="alpha")
    with pytest.raises(reference.ReferenceError, match="duplicate"):
        reference.save_candidate(candidate, candidate["approval_digest"])


def test_project_change_does_not_reuse_prior_history(isolated_app, monkeypatch):
    cfg, db, _, _ = isolated_app
    brain = Brain(cfg, db)
    monkeypatch.setattr(brain, "_chat", lambda *a, **k: {"content": "Acknowledged"})
    cfg["active_project"] = "alpha"
    brain.ask("Alpha confidential example")
    alpha_id = brain.conversation_id
    assert db.conversation_project(alpha_id) == "alpha"
    cfg["active_project"] = "beta"
    brain.ensure_conversation_scope()
    assert db.conversation_project(brain.conversation_id) == "beta"
    assert "Alpha confidential" not in json.dumps(brain.history)
    assert brain.conversation_id != alpha_id
