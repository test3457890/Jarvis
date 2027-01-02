"""The HUD sign-in, incident containment, and Scrooge owner approvals work together. Everything is made up and local."""
import json
import threading

import pytest

from jarvis import scrooge_approvals as approvals, scrooge_business as business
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
    for item in (request, waiting):
        assert status(money, item) == "revoked"
        with pytest.raises(PermissionError, match="revoked"):
            reserve(money, item)
    assert reservations(money) == 0


def test_reserving_while_an_incident_starts_ends_in_one_clean_state(money):
    """Either the money was reserved before the incident, or nothing was. An approval is never left usable."""
    for _ in range(8):
        money.app.cfg["lockdown"] = False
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
