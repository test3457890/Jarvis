"""A request for approval can be halfway when a Lockdown, a freeze, or a recovery happens. It must never leave a usable approval.

Each test stops the request at one exact point, so the order of events is always the same. Everything here is made up.
"""
import threading
import time
from types import SimpleNamespace

import pytest

from jarvis import (
    __main__ as main_mod, config, memory as mem_mod, scrooge, scrooge_approvals as approvals, scrooge_circuit_breaker as breaker,
    scrooge_recovery, skills,
)
from tests.test_scrooge_owner_controls import REVIEWED, fin, limits, reserve  # noqa: F401

ACTION = {"action_type": "contact_client", "recipient": "Shop", "platform": "shop"}


def ask(f, **extra):
    return approvals.request_approval(f.mem, f.cfg, **{**ACTION, **extra})


def rows(f):
    return [r[0] for r in f.mem.db.execute("SELECT status FROM scrooge_approvals ORDER BY rowid")]


def toggle(f):
    """Press the Lockdown button of the real app."""
    app = SimpleNamespace(cfg=f.cfg, memory=f.mem, brain=SimpleNamespace(ctx=SimpleNamespace(pending=None)), listener=None,
                          emit=lambda *a: None, state=lambda: {}, _sentinel_shield=None, _incident_active=lambda: False,
                          _refuse_during_incident=lambda *a, **k: None)
    getattr(main_mod.App, "_toggle", main_mod.App.toggle)(app, "lockdown")


def freeze(f):
    breaker.trigger_freeze_or_kill(f.mem, f.cfg, state="FINANCIAL_FREEZE", reason="test")


def kill(f):
    breaker.trigger_freeze_or_kill(f.mem, f.cfg, state="CRITICAL_LOCKDOWN", reason="test", kill_switch=True)


def equity(f):
    breaker.evaluate_equity_thresholds(f.mem, f.cfg, current_equity_usd="650", protected_principal_usd="500")


def scrooge_lockdown(f):
    scrooge.activate_scrooge_lockdown(f.mem, f.cfg)


def withdraw_permission(f):
    f.cfg["domain_permissions"] = {"finance": False}


def arbiter_kill(f):
    data = f.dir / "arbiter"
    data.mkdir()
    (data / "KILL").write_text("stop", encoding="utf-8")
    f.cfg["arbiter_data_dir"] = str(data)


def recover(f):
    """End every kind of containment, as the owner."""
    if f.cfg.get("lockdown"):
        f.cfg["lockdown"] = False
        config.save(f.cfg)
    if breaker.get_circuit_state(f.mem, f.cfg)["state"] in breaker.BLOCKED_EXECUTION_STATES:
        scrooge_recovery.recover_from_freeze(f.mem, f.cfg, owner_passphrase=f.key, **REVIEWED)


def while_preparing(monkeypatch, f, event, call=ask):
    """Run `event` after the request passed its first checks and before it stores anything. Return what the request did."""
    reached, go, out = threading.Event(), threading.Event(), {}
    real = approvals.compute_action_hash

    def paused(**kwargs):
        if threading.current_thread().name == "request":
            reached.set()
            assert go.wait(20)
        return real(**kwargs)
    monkeypatch.setattr(approvals, "compute_action_hash", paused)

    def work():
        try:
            out["result"] = call(f)
        except PermissionError as exc:
            out["refused"] = str(exc)
    thread = threading.Thread(target=work, name="request")
    thread.start()
    assert reached.wait(20)
    event(f)
    go.set()
    thread.join(20)
    assert not thread.is_alive()
    return out


STOPS = [toggle, freeze, kill, equity, scrooge_lockdown]


@pytest.mark.parametrize("stop", [*STOPS, withdraw_permission, arbiter_kill])
def test_a_request_that_was_being_prepared_stores_nothing_after_a_stop(fin, monkeypatch, stop):  # noqa: F811
    ask(fin)
    out = while_preparing(monkeypatch, fin, stop)
    assert "refused" in out and len(rows(fin)) == 1
    if stop in STOPS:
        assert rows(fin) == ["revoked"]


@pytest.mark.parametrize("stop", STOPS)
def test_nothing_from_before_or_during_a_stop_is_usable_after_recovery(fin, monkeypatch, stop):  # noqa: F811
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    terms = {"category": "marketplace_fee", "project_id": "", "purpose": "test"}
    money = {"action_type": "pay_platform_fee", "financial_amount": "8.00", "spending": terms}
    before, decided = ask(fin, **money), ask(fin, **money)
    approvals.decide_approval(fin.mem, fin.cfg, decided["id"], approve=True, owner_passphrase=fin.key, action_hash=decided["action_hash"])

    def stop_ask_and_recover(f):
        stop(f)
        with pytest.raises(PermissionError):
            ask(f, **money)
        recover(f)
    out = while_preparing(monkeypatch, fin, stop_ask_and_recover, lambda f: ask(f, **money))
    assert "were revoked while" in out["refused"] and rows(fin) == ["revoked", "revoked"]
    for old in (before, decided):
        with pytest.raises(ValueError, match="revoked"):
            approvals.decide_approval(fin.mem, fin.cfg, old["id"], approve=True, owner_passphrase=fin.key, action_hash=old["action_hash"])
        with pytest.raises(PermissionError, match="revoked"):
            reserve(fin, approval_id=old["id"])
    assert ask(fin, **money)["status"] == "pending"  # A new request works again.


@pytest.mark.parametrize("stop", STOPS)
def test_a_stop_that_begins_while_the_request_is_being_stored_revokes_it(fin, monkeypatch, stop):  # noqa: F811
    """The request holds the lock and has passed every check. The stop must wait, and then revoke the new approval."""
    approvals.init_db(fin.mem)
    breaker.init_db(fin.mem)
    real, started = approvals._refuse_when_frozen, threading.Event()
    revoke, threads = approvals.revoke_all_pending, []
    monkeypatch.setattr(approvals, "revoke_all_pending", lambda mem: (started.set(), revoke(mem))[1])

    def checked_then_stop(mem, cfg):
        real(mem, cfg)
        threads.append(threading.Thread(target=stop, args=(fin,)))
        threads[0].start()
        time.sleep(0.05)  # The stop is now running. It cannot finish, because this request holds the lock.
        assert threads[0].is_alive()
    monkeypatch.setattr(approvals, "_refuse_when_frozen", checked_then_stop)
    assert ask(fin)["id"]
    threads[0].join(20)
    assert started.is_set() and rows(fin) == ["revoked"]


def test_a_second_process_with_old_settings_cannot_store_an_approval(fin):  # noqa: F811
    old_settings = dict(fin.cfg)
    second = SimpleNamespace(cfg=old_settings, mem=mem_mod.Memory(), dir=fin.dir, key=fin.key)
    try:
        request = ask(second)
        toggle(fin)
        assert not old_settings.get("lockdown")
        for act in (lambda: ask(second),
                    lambda: approvals.decide_approval(second.mem, second.cfg, request["id"], approve=True, owner_passphrase=fin.key,
                                                      action_hash=request["action_hash"])):
            with pytest.raises((PermissionError, ValueError)):
                act()
        assert rows(fin) == ["revoked"]
    finally:
        second.mem.db.close()


@pytest.mark.parametrize("text,locked", [(None, False), ('{"lockdown": false}', False), ('{"lockdown": true}', True),
                                         ("{broken", True), ("[]", True)])
def test_settings_that_cannot_be_read_count_as_lockdown(isolated_app, text, locked):
    if text is not None:
        config.CONFIG_PATH.write_text(text, encoding="utf-8")
    assert config.saved_lockdown() is locked


def test_many_requests_and_stops_at_once_leave_nothing_usable(fin):  # noqa: F811
    for stop in (kill, toggle):
        gate = threading.Barrier(7)

        def work():
            gate.wait()
            for _ in range(5):
                try:
                    ask(fin)
                except PermissionError:
                    pass
        threads = [threading.Thread(target=work) for _ in range(6)]
        for thread in threads:
            thread.start()
        gate.wait()
        stop(fin)
        for thread in threads:
            thread.join(30)
        assert not {"pending", "approved"} & set(rows(fin))
        recover(fin)
        assert not {"pending", "approved"} & set(rows(fin))


def test_a_question_that_was_being_prepared_is_dropped_by_lockdown(isolated_app, monkeypatch):
    cfg, _, ctx, _ = isolated_app
    name = next(n for n, s in skills.SKILLS.items() if s["risky"] and not s["internet"] and s["preview"] and not any(
        required for _, _, required in s["params"].values()))

    def preview(_ctx, **_):
        cfg["lockdown"] = True  # The owner presses Lockdown at this moment.
        ctx.pending = None
        return "do something"
    monkeypatch.setitem(skills.SKILLS, name, {**skills.SKILLS[name], "preview": preview})
    monkeypatch.setattr(skills, "permission_level", lambda *_: "ask")
    assert "Lockdown" in skills.run(ctx, name, {}) and ctx.pending is None
