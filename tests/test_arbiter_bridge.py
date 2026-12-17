"""Tests for the Jarvis <-> Arbiter Command Center bridge and HUD controls."""

import hashlib
import json
from pathlib import Path

import pytest

from jarvis import arbiter_bridge, config


def _make_chain_record(seq: int, prev: str, event: dict) -> dict:
    rec = {"seq": seq, "ts": "2026-12-16T20:00:00Z", "prev": prev, "event": event}
    body = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    rec["hash"] = hashlib.sha256(body).hexdigest()
    return rec


def test_verify_arbiter_chain_valid_and_tampered(tmp_path: Path):
    log_path = tmp_path / "hub.log.jsonl"
    r1 = _make_chain_record(1, arbiter_bridge.GENESIS, {"event": "accept", "from": "node-a"})
    r2 = _make_chain_record(2, r1["hash"], {"event": "action_allowed", "action": "opensky_action", "approval": "yes"})
    log_path.write_text(json.dumps(r1) + "\n" + json.dumps(r2) + "\n", encoding="utf-8")

    ok = arbiter_bridge.verify_arbiter_chain(log_path)
    assert ok["verified"] is True
    assert ok["total_lines"] == 2
    assert len(ok["events"]) == 2
    assert ok["events"][0]["seq"] == 2  # newest first

    # Tamper line 2 content without recomputing hash
    r2_bad = {**r2, "event": {"event": "tampered"}}
    log_path.write_text(json.dumps(r1) + "\n" + json.dumps(r2_bad) + "\n", encoding="utf-8")
    bad = arbiter_bridge.verify_arbiter_chain(log_path)
    assert bad["verified"] is False
    assert bad["bad_line"] == 2
    assert "changed" in bad["reason"]


def test_workspace_state_nodes_approvals_and_kill_switch(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "save", lambda cfg: None)
    data_dir = tmp_path / "arbiter_data"
    data_dir.mkdir()
    (data_dir / "keys.json").write_text(
        json.dumps({
            "nodes": {
                "node-a": {"role": "defender", "public": "a" * 64, "private": "SHOULD_NEVER_APPEAR"},
                "agent-1": {"role": "agent", "public": "b" * 64},
            }
        }),
        encoding="utf-8",
    )

    cfg = {"lockdown": False}
    arbiter_bridge.set_data_dir(cfg, str(data_dir))
    item = arbiter_bridge.enqueue_approval(
        data_dir,
        source="opensky",
        action="opensky_action",
        target="Wondershare Filmora",
        risk="low",
        summary="Import staged clips into Filmora media bin",
        steps=[{"op": "focus_window", "target": "Filmora"}, {"op": "send_hotkey", "value": "ctrl+i"}],
    )

    state = arbiter_bridge.workspace_state(cfg)
    assert state["configured"] is True
    assert state["killed"] is False
    assert state["pending_count"] == 1
    assert len(state["nodes"]) == 2
    assert all("private" not in n for n in state["nodes"])
    assert "SHOULD_NEVER_APPEAR" not in json.dumps(state)

    # Freezing the hub blocks approvals
    kill_res = arbiter_bridge.set_kill_switch(cfg, True)
    assert kill_res["killed"] is True
    with pytest.raises(ValueError, match="KILL switch"):
        arbiter_bridge.decide_approval(cfg, item["id"], approve=True)

    # Denying while frozen is still allowed
    denied = arbiter_bridge.decide_approval(cfg, item["id"], approve=False)
    assert denied["status"] == "denied"

    # Unfreeze and approve a fresh item
    arbiter_bridge.set_kill_switch(cfg, False)
    item2 = arbiter_bridge.enqueue_approval(
        data_dir, source="video-mcp", action="stage_filmora", summary="Stage rough cut copy"
    )
    approved = arbiter_bridge.decide_approval(cfg, item2["id"], approve=True)
    assert approved["status"] == "approved"
    assert approved["decided_by"] == "jarvis-hud"


def test_lockdown_blocks_arbiter_approvals_and_unkill(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "save", lambda cfg: None)
    data_dir = tmp_path / "arbiter_data"
    data_dir.mkdir()
    cfg = {"lockdown": False, "arbiter_data_dir": str(data_dir)}
    item = arbiter_bridge.enqueue_approval(data_dir, source="opensky", action="click", summary="Click Export")
    arbiter_bridge.set_kill_switch(cfg, True)

    cfg["lockdown"] = True
    with pytest.raises(ValueError, match="Lockdown"):
        arbiter_bridge.decide_approval(cfg, item["id"], approve=True)
    with pytest.raises(ValueError, match="Lockdown"):
        arbiter_bridge.set_kill_switch(cfg, False)


def test_register_video_mcp_server_disabled_by_default(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "save", lambda cfg: None)
    fake_server = tmp_path / "server.py"
    fake_server.write_text("# mcp server\n", encoding="utf-8")
    cfg = {"lockdown": False, "mcp_servers": []}
    res = arbiter_bridge.register_video_mcp_server(cfg, str(fake_server))
    assert res["registered"] is True
    saved = next(s for s in cfg["mcp_servers"] if s["id"] == "arbiter-video-mcp")
    assert saved["enabled"] is False
    assert "read_only" in saved["capabilities"]


def test_ui_html_contains_arbiter_hud_panel():
    ui_path = Path(__file__).resolve().parents[1] / "jarvis" / "ui.html"
    html = ui_path.read_text(encoding="utf-8")
    assert 'data-panel="arbiter-panel"' in html
    assert 'id="arbiter-panel"' in html
    assert 'id="arbiter-kill-btn"' in html
    assert 'id="arbiter-approvals-list"' in html
    assert "loadArbiterPanel" in html
