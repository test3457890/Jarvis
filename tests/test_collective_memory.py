"""Only synthetic claims; all operations use the existing local reference inbox/index."""
import json

import pytest

from jarvis import collective_memory as cm, config, knowledge, reference


def _stage(tmp_path, provider, scope, text):
    file = tmp_path / "synthetic.txt"
    file.write_text(text, encoding="utf-8")
    review = cm.preview(file, provider, "unknown", scope)
    identifier = review["approval_digest"]
    reference.save_candidate(review, identifier)
    return identifier


def _approve(identifier, scope, cfg):
    review = cm.review(identifier, scope)
    return cm.approve(identifier, scope, review["approval_digest"], non_sensitive=True, cfg=cfg)


def test_reviewed_memory_scope_deduplication_and_revocation(isolated_app, tmp_path):
    cfg, _, _, _ = isolated_app
    item = "Synthetic compass calibration procedure was reviewed."
    a = _stage(tmp_path, "claude", "alpha", item)
    b = _stage(tmp_path, "gemini", "alpha", item)
    c = _stage(tmp_path, "meta-ai", "beta", item)
    with pytest.raises(ValueError, match="scope"):
        cm.review(a, "beta")
    assert cm.status("alpha") == {"claims": []}
    review = cm.review(a, "alpha")
    with pytest.raises(ValueError, match="confirmation"):
        cm.approve(a, "alpha", review["approval_digest"], cfg=cfg)
    with pytest.raises(PermissionError):
        cm.approve(a, "alpha", review["approval_digest"], non_sensitive=True, cfg={**cfg, "lockdown": True})
    result = _approve(a, "alpha", cfg)
    assert result["index_current"] and result["origins"] == 1
    second = _approve(b, "alpha", cfg)
    assert second["claim_id"] == result["claim_id"] and second["origins"] == 2
    assert len(cm.status("alpha")["claims"]) == 1
    library = knowledge.OfflineKnowledgeLibrary(config.APP_DIR / "knowledge.db")
    try:
        assert library.search("compass", scope="alpha", collection=cm.COLLECTION)
        with pytest.raises(ValueError):
            library.search("compass", scope="beta", collection=cm.COLLECTION)
        with pytest.raises(ValueError):
            library.search("compass", collection=cm.COLLECTION)
        _approve(c, "beta", cfg)
        assert library.search("compass", scope="beta", collection=cm.COLLECTION)
        rev = cm.revoke("alpha", result["claim_id"], None, cfg)
        assert rev["approval_digest"] != review["approval_digest"]
        done = cm.revoke("alpha", result["claim_id"], rev["approval_digest"], cfg)
        assert done["removed"] and done["index_current"]
        assert not library.search("compass", scope="alpha", collection=cm.COLLECTION)
        assert library.search("compass", scope="beta", collection=cm.COLLECTION)
    finally:
        library.close()


def test_failed_index_blocks_stale_collective_search(isolated_app, tmp_path, monkeypatch):
    cfg, _, _, _ = isolated_app
    a = _stage(tmp_path, "chatgpt", "alpha", "Synthetic compass evidence")
    result = _approve(a, "alpha", cfg)
    preview = cm.revoke("alpha", result["claim_id"], None, cfg)
    real = cm._reindex
    monkeypatch.setattr(cm, "_reindex", lambda scope: (_ for _ in ()).throw(OSError("synthetic failure")))
    gone = cm.revoke("alpha", result["claim_id"], preview["approval_digest"], cfg)
    assert gone["removed"] and not gone["index_current"]
    lib = knowledge.OfflineKnowledgeLibrary(config.APP_DIR / "knowledge.db")
    try:
        with pytest.raises(ValueError, match="stale"):
            lib.search("compass", collection=cm.COLLECTION, scope="alpha")
        monkeypatch.setattr(cm, "_reindex", real)
        with cm._mutation("alpha"):
            cm._reindex("alpha")
        assert not lib.search("compass", collection=cm.COLLECTION, scope="alpha")
    finally:
        lib.close()


def test_tampered_and_unknown_candidate_rejected(isolated_app, tmp_path):
    a = _stage(tmp_path, "gemini", "alpha", "Synthetic example")
    path = config.APP_DIR / "reference-candidates" / (a + ".json")
    data = json.loads(path.read_text())
    data["content"] = "tampered"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="invalid"):
        cm.review(a, "alpha")
    with pytest.raises(ValueError):
        cm.preview(tmp_path / "synthetic.txt", "other", "unknown", "")
    with pytest.raises(ValueError):
        cm.preview(tmp_path / "synthetic.txt", "invalid", "unknown", "alpha")
    assert knowledge.cli(["index", "--scope", "alpha", "--collection", "collective_memory", str(tmp_path)]) == 1
