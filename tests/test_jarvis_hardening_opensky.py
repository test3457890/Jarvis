"""Tests for Jarvis hardened Docker run, native Opensky integration, and sensitive HTTP confirmation gates."""

import subprocess

import pytest

from jarvis import containers, uia_control


def test_run_hardened_container_enforces_lockdown_approval_and_security_flags(monkeypatch):
    cfg = {"lockdown": True}
    with pytest.raises(PermissionError, match="Lockdown"):
        containers.run_hardened_container(cfg, "python:3.12-slim", ["python", "--version"], approved=True)

    cfg = {"lockdown": False}
    with pytest.raises(PermissionError, match="approval"):
        containers.run_hardened_container(cfg, "python:3.12-slim", ["python", "--version"], approved=False)

    # Mock docker daemon + subprocess run to verify exact hardened flags
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="Python 3.12.16\n", stderr="")

    monkeypatch.setattr(containers, "docker_available", lambda: {"cli_installed": True, "daemon_running": True, "version": "27.0", "reason": "Ready"})
    monkeypatch.setattr(containers.subprocess, "run", fake_run)

    res = containers.run_hardened_container(cfg, "python:3.12-slim", ["python", "--version"], approved=True)
    assert res["ok"] is True
    assert "Python 3.12.16" in res["stdout"]
    argv = captured["argv"]
    assert "--read-only" in argv
    assert "--cap-drop=ALL" in argv
    assert "--network" in argv and "none" in argv
    assert "--pull=never" in argv
    assert "--user" in argv and "65534:65534" in argv


def test_jarvis_opensky_preview_blocks_sensitive_apps_and_hotkeys():
    # Unlisted browser blocked
    bad_app = uia_control.preview_opensky_plan("Chrome", [{"op": "focus_window", "target": "Chrome"}])
    assert bad_app["blocked"] is True

    # Sensitive control blocked even inside allowlisted app
    bad_ctrl = uia_control.preview_opensky_plan(
        "Wondershare Filmora", [{"op": "type_text", "target": "Password", "value": "secret"}]
    )
    assert bad_ctrl["blocked"] is True

    # Valid multi-editor target allowed
    ok = uia_control.preview_opensky_plan(
        "Adobe Premiere Pro",
        [{"op": "focus_window", "target": "Premiere"}, {"op": "send_hotkey", "value": "ctrl+i"}],
        step_delay_ms=100,  # clamped up to >= 250ms
    )
    assert ok["ok"] is True
    assert ok["blocked"] is False
    assert ok["step_delay_ms"] >= uia_control.OPENSKY_MIN_DELAY_MS


def test_jarvis_opensky_execute_dry_run_pacing_and_cancel():
    cfg = {"lockdown": False}
    steps = [
        {"op": "focus_window", "target": "Filmora"},
        {"op": "click_target", "target": "Import Media"},
    ]

    # Refuses without server-side approval
    with pytest.raises(PermissionError, match="approval"):
        uia_control.execute_opensky_plan(cfg, "Wondershare Filmora", steps, dry_run=True, approved=False)

    # Dry run succeeds
    dry = uia_control.execute_opensky_plan(cfg, "Wondershare Filmora", steps, dry_run=True, approved=True)
    assert dry["ok"] is True
    assert dry["mode"] == "dry_run"

    # Live execution with pacing and mid-run emergency cancel
    ran = []
    sleeps = []

    def fake_runner(app, step):
        ran.append(step["op"])
        if len(ran) == 1:
            uia_control.cancel_active()
        return f"ran:{step['op']}"

    live = uia_control.execute_opensky_plan(
        cfg,
        "Wondershare Filmora",
        steps,
        dry_run=False,
        step_delay_ms=400,
        approved=True,
        runner=fake_runner,
        sleep_fn=lambda s: sleeps.append(s),
    )
    assert live["halted"] is True
    assert ran == ["focus_window"]
    assert sleeps == [0.4]
