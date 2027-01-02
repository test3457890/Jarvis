"""The HUD sign-in, incident containment, and Scrooge owner approvals work together. Everything is made up and local."""
import json
import threading

import pytest

from jarvis import config, scrooge_approvals as approvals, scrooge_business as business
from tests.test_hud_sign_in import call, hud, page_key  # noqa: F401

ACTION = {"action_type": "pay_platform_fee", "recipient": "Shop", "platform": "shop"}
TERMS = {"purpose": "test"}


@pytest.fixture
def money(hud, owner):  # noqa: F811
    app = hud.app
    app.cfg.update(domain_permissions={"finance": True}, lockdown=False)
    for name in ("daily", "monthly", "marketplace_fee"):
        business.set_spending_limit(app.memory, app.cfg, name, "100", owner_passphrase=owner[0])
    hud.key = owner[0]
    return hud


def ask(server):
    return approvals.request_approval(server.app.memory, server.app.cfg, **ACTION, financial_amount="8.00", spending=TERMS)


def approve(server, request, page):
    body = {"action": "decide_approval", "args": {"approval_id": request["id"], "approve": True, "owner_passphrase": server.key,
                                                  "action_hash": request["action_hash"]}}
    return call(server.port, "POST", "/api/scrooge", {"X-Jarvis-Key": page, "Content-Type": "application/json"}, json.dumps(body))


def reserve(server, request):
    return business.reserve_spending(server.app.memory, server.app.cfg, approval_id=request["id"], amount_usd="8.00", spending=TERMS, **ACTION)


def status(server, request):
    return approvals.get_approval(server.app.memory, request["id"])["status"]


def reservations(server):
    return server.app.memory.db.execute("SELECT COUNT(*) FROM scrooge_spending").fetchone()[0] if server.app.memory.db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='scrooge_spending'").fetchone() else 0


def test_an_approval_needs_a_page_that_is_still_signed_in(money):
    request, page = ask(money), page_key(money, money.open_url())
    money.session_manager.revoke_all()
    assert approve(money, request, page)[0] == 403 and status(money, request) == "pending"
    code, text = approve(money, request, page_key(money, money.open_url()))
    assert code == 200, text
    assert reserve(money, request)["status"] == "reserved" and status(money, request) == "consumed"


def test_containment_withdraws_spending_approvals_for_good(money):
    request, waiting, page = ask(money), ask(money), page_key(money, money.open_url())
    assert approve(money, request, page)[0] == 200
    money.app._get_sentinel_shield()._execute_containment(money.app.cfg, "LOCKDOWN", "test")
    assert approve(money, waiting, page)[0] == 403
    with pytest.raises(PermissionError):
        reserve(money, request)
    money.app.cfg["lockdown"] = False  # As after an owner recovery.
    config.save(money.app.cfg)
    for item in (request, waiting):
        assert status(money, item) == "revoked"
        with pytest.raises(PermissionError, match="revoked"):
            reserve(money, item)
    assert reservations(money) == 0


def test_reserving_while_an_incident_starts_ends_in_one_clean_state(money):
    """Either the money was reserved before the incident, or nothing was. An approval is never left usable."""
    for _ in range(8):
        money.app.cfg["lockdown"] = False
        config.save(money.app.cfg)
        request, before, gate = ask(money), reservations(money), threading.Barrier(2)
        approvals.decide_approval(money.app.memory, money.app.cfg, request["id"], approve=True, owner_passphrase=money.key,
                                  action_hash=request["action_hash"])

        def contain():
            gate.wait()
            money.app._get_sentinel_shield()._execute_containment(money.app.cfg, "LOCKDOWN", "test")
        thread = threading.Thread(target=contain)
        thread.start()
        gate.wait()
        try:
            reserve(money, request)
            expected = ("consumed", before + 1)
        except PermissionError:
            expected = ("revoked", before)
        thread.join()
        assert (status(money, request), reservations(money)) == expected


def recover(server):
    """End a contained incident in the two steps that the owner takes, then turn off Lockdown."""
    shield = server.app._get_sentinel_shield()
    for target in ("RECOVERY_REVIEW", "NORMAL"):
        token = shield.issue_recovery_challenge(owner_passphrase=server.key, target_state=target)["recovery_token"]
        shield.transition_incident_state(server.app.cfg, target, reason="reviewed", recovery_token=token)
    server.app.toggle("lockdown")
    assert not server.app.cfg["lockdown"] and not server.app._incident_active()


@pytest.mark.parametrize("recovered", [False, True])
def test_a_request_that_was_being_prepared_during_an_incident_is_never_stored(money, monkeypatch, recovered):
    """The request stops between its first checks and storing. The whole incident, and its recovery, happen in that gap."""
    before, reached, go, out = ask(money), threading.Event(), threading.Event(), []
    real = approvals.compute_action_hash

    def paused(**kwargs):
        if threading.current_thread().name == "request":
            reached.set()
            assert go.wait(20)
        return real(**kwargs)
    monkeypatch.setattr(approvals, "compute_action_hash", paused)

    def work():
        try:
            ask(money)
            out.append("stored")
        except PermissionError:
            out.append("refused")
    thread = threading.Thread(target=work, name="request")
    thread.start()
    assert reached.wait(20)
    money.app._get_sentinel_shield().transition_incident_state(money.app.cfg, "LOCKDOWN", reason="test")
    if recovered:
        recover(money)
    go.set()
    thread.join(20)
    assert out == ["refused"]
    if not recovered:
        recover(money)
    left = money.app.memory.db.execute("SELECT id, status FROM scrooge_approvals").fetchall()
    assert left == [(before["id"], "revoked")]
    assert ask(money)["status"] == "pending"  # After recovery the owner can be asked again.


def test_no_other_waiting_action_can_be_created_during_an_incident(money):
    app, done = money.app, []
    shield = app._get_sentinel_shield()
    old = shield.queue_pending_action("footprint_submission", "made up")
    app._queue_sensitive_action("made up", lambda: done.append(1))
    shield.transition_incident_state(app.cfg, "LOCKDOWN", reason="test")
    assert app._sensitive_pending is None
    with pytest.raises(PermissionError):
        shield.queue_pending_action("footprint_submission", "made up")
    with pytest.raises(PermissionError):
        app._queue_sensitive_action("made up", lambda: done.append(1))
    assert app._sensitive_pending is None
    recover(money)
    assert [(a["id"], a["status"]) for a in shield.list_pending_actions()] == [(old["id"], "revoked")]
    assert app._queue_sensitive_action("made up", lambda: done.append(1))["pending"] and not done
