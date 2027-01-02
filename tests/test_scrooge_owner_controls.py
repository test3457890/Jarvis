"""Regression tests for Scrooge spending limits, freezes, owner sign-in, policies, and approvals.

Nothing here moves money. Every amount, recipient, and platform is made up.
"""
from __future__ import annotations

import json
import os
import stat
import threading
from decimal import Decimal
from types import SimpleNamespace

import pytest

from jarvis import (
    __main__ as main_mod,
    memory as mem_mod,
    owner_auth,
    recovery,
    scrooge,
    scrooge_approvals as approvals,
    scrooge_audit,
    scrooge_business as business,
    scrooge_capital,
    scrooge_circuit_breaker as breaker,
    scrooge_compliance as compliance,
    scrooge_policy,
    scrooge_products,
    scrooge_readiness,
    scrooge_reconciliation,
    scrooge_recovery,
    scrooge_sim30,
    scrooge_treasury as treasury,
)

REVIEWED = {"reconciliation_verified": True, "market_data_reviewed": True, "compliance_reviewed": True,
            "investigation_notes": "Checked the synthetic records"}


@pytest.fixture
def fin(owner, isolated_app):
    cfg, mem, _, app_dir = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    return SimpleNamespace(cfg=cfg, mem=mem, dir=app_dir, key=owner[0])


def limits(fin, **values):
    for category, value in values.items():
        business.set_spending_limit(fin.mem, fin.cfg, category, value, owner_passphrase=fin.key)


def approved(fin, amount="8.00", action_type="pay_platform_fee", **extra):
    request = approvals.request_approval(
        fin.mem, fin.cfg, action_type=action_type, recipient="Shop", platform="shop", financial_amount=amount, **extra)
    return approvals.decide_approval(
        fin.mem, fin.cfg, request["id"], approve=True, owner_passphrase=fin.key, action_hash=request["action_hash"])


ACTION = {"action_type": "pay_platform_fee", "recipient": "Shop", "platform": "shop"}


def reserve(fin, amount="8.00", category="marketplace_fee", approval_id=None, project_id="", mem=None, **action):
    spending = {"category": category, "project_id": project_id, "purpose": "test"}
    approval_id = approval_id or approved(fin, amount, spending=spending)["id"]
    return business.reserve_spending(
        mem or fin.mem, fin.cfg, approval_id=approval_id, amount_usd=amount, **{**ACTION, "spending": spending, **action})


def room(fin):
    """What is used of the daily limit, and how many reservations exist."""
    return (business.get_spending_limits(fin.mem, fin.cfg)["daily"]["spent_usd"],
            fin.mem.db.execute("SELECT COUNT(*) FROM scrooge_spending").fetchone()[0])


def freeze(fin, state="FINANCIAL_FREEZE"):
    return breaker.trigger_freeze_or_kill(fin.mem, fin.cfg, state=state, reason="test")


def equity(fin, value):
    return breaker.evaluate_equity_thresholds(fin.mem, fin.cfg, current_equity_usd=value, protected_principal_usd="500")


def state(fin):
    return breaker.get_circuit_state(fin.mem, fin.cfg)["state"]


def operation(fin, action, **args):
    return main_mod.App.scrooge_operation(SimpleNamespace(cfg=fin.cfg, memory=fin.mem), {"action": action, "args": args})


# ---------------------------------------------------------------- spending limits

def test_reservations_add_up_for_each_limit(fin):
    limits(fin, daily="10", monthly="100", marketplace_fee="100")
    reserve(fin, "8.00")
    with pytest.raises(PermissionError, match="'daily'"):
        reserve(fin, "8.00")
    reserve(fin, "2.00")
    assert business.get_spending_limits(fin.mem, fin.cfg)["daily"]["spent_usd"] == "10.00"


def test_daily_total_covers_every_category(fin):
    limits(fin, daily="10", monthly="100", marketplace_fee="100", advertising="100")
    reserve(fin, "8.00", "marketplace_fee")
    with pytest.raises(PermissionError, match="'daily'"):
        reserve(fin, "8.00", "advertising")


def test_monthly_total_covers_earlier_days_and_resets_next_month(fin, monkeypatch):
    limits(fin, daily="10", monthly="15", marketplace_fee="100")
    monkeypatch.setattr(business, "_today", lambda: "2027-03-04")
    reserve(fin, "8.00")
    monkeypatch.setattr(business, "_today", lambda: "2027-03-31")
    with pytest.raises(PermissionError, match="'monthly'"):
        reserve(fin, "8.00")
    monkeypatch.setattr(business, "_today", lambda: "2027-04-01")
    reserve(fin, "8.00")


def test_turning_the_clock_back_frees_nothing(fin, monkeypatch):
    limits(fin, daily="10", monthly="15", marketplace_fee="100")
    monkeypatch.setattr(business, "_today", lambda: "2027-03-04")
    reserve(fin, "8.00")
    monkeypatch.setattr(business, "_today", lambda: "2027-01-01")
    with pytest.raises(PermissionError, match="'daily'"):
        reserve(fin, "8.00")


def test_turning_the_clock_forward_while_running_frees_nothing(fin, monkeypatch):
    limits(fin, daily="10", monthly="15", marketplace_fee="100")
    reserve(fin, "8.00")
    real, uptime = business.time.time, business._uptime
    monkeypatch.setattr(business.time, "time", lambda: real() + 40 * 86400)
    with pytest.raises(PermissionError, match="'daily'"):
        reserve(fin, "8.00")
    # Real time also passes on the clock that cannot be set, so a later month starts as usual.
    monkeypatch.setattr(business, "_uptime", lambda: uptime() + 40 * 86400)
    reserve(fin, "8.00")


def test_an_expired_approval_cannot_reserve_money(fin):
    limits(fin, daily="10", monthly="100", marketplace_fee="100")
    old = approved(fin)["id"]
    fin.mem.db.execute("UPDATE scrooge_approvals SET expires_at='2020-01-01T00:00:00Z' WHERE id=?", (old,))
    with pytest.raises(PermissionError, match="expired"):
        reserve(fin, approval_id=old)


def test_category_and_project_limits_add_up(fin):
    limits(fin, daily="100", monthly="100", advertising="10", per_project="50")
    reserve(fin, "8.00", "advertising")
    with pytest.raises(PermissionError, match="'advertising'"):
        reserve(fin, "8.00", "advertising")
    project = business.create_project(fin.mem, fin.cfg, "Test", "12.00")["id"]
    reserve(fin, "8.00", "per_project", project_id=project)
    with pytest.raises(PermissionError, match="'project budget'"):
        reserve(fin, "8.00", "per_project", project_id=project)


@pytest.mark.parametrize("missing", ["daily", "monthly", "marketplace_fee"])
def test_every_limit_starts_at_zero_and_must_be_set(fin, missing):
    limits(fin, **{name: "100" for name in ("daily", "monthly", "marketplace_fee") if name != missing})
    with pytest.raises(PermissionError, match=f"'{missing}'"):
        reserve(fin)


def test_settling_counts_the_real_amount_and_releasing_frees_it(fin):
    limits(fin, daily="10", monthly="10", marketplace_fee="10")
    first = reserve(fin, "8.00")
    with pytest.raises(PermissionError, match="above"):
        business.settle_spending(fin.mem, fin.cfg, first["id"], "8.01")
    business.settle_spending(fin.mem, fin.cfg, first["id"], "3.00")
    with pytest.raises(PermissionError, match="already closed"):
        business.release_spending(fin.mem, fin.cfg, first["id"])
    second = reserve(fin, "7.00")
    with pytest.raises(PermissionError):
        reserve(fin, "0.01")
    business.release_spending(fin.mem, fin.cfg, second["id"])
    reserve(fin, "7.00")


def test_a_reservation_needs_one_approval_for_exactly_this_amount(fin):
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    waiting = approvals.request_approval(fin.mem, fin.cfg, action_type="pay_platform_fee", recipient="Shop",
                                         platform="shop", financial_amount="8.00")
    done = approved(fin, "8.00", spending={"purpose": "test"})["id"]
    for approval_id, amount, problem in (("apr-none", "8.00", "not found"), (waiting["id"], "8.00", "not approved"),
                                         (done, "9.00", "cannot be reused")):
        with pytest.raises(PermissionError, match=problem):
            reserve(fin, amount, approval_id=approval_id)
    reserve(fin, "8.00", approval_id=done)
    with pytest.raises(PermissionError, match="status='consumed'"):
        reserve(fin, "8.00", approval_id=done)
    assert room(fin) == ("8.00", 1)


DIFFERENT = {
    "recipient": {"recipient": "Mallory"}, "platform": {"platform": "other"}, "action type": {"action_type": "purchase_software"},
    "amount below": {"amount": "7.99"}, "amount above": {"amount": "8.01"}, "category": {"category": "advertising"},
    "purpose": {"spending": {"purpose": "something else"}}, "default purpose": {"spending": None},
    "project": {"project_id": "PROJECT"}, "data shared": {"data_shared": "address"}, "payload": {"payload": {"listing": 2}},
}


@pytest.mark.parametrize("difference", list(DIFFERENT))
def test_only_the_exact_approved_action_can_reserve_and_a_refusal_uses_up_nothing(fin, difference):
    limits(fin, **{name: "100" for name in ("daily", "monthly", "marketplace_fee", "advertising", "per_project", "software_subscription")})
    project = business.create_project(fin.mem, fin.cfg, "Test", "100")["id"]
    change = {key: project if value == "PROJECT" else value for key, value in DIFFERENT[difference].items()}
    good = {"payload": {"listing": 1}}
    approval_id = approved(fin, spending={"purpose": "test"}, **good)["id"]
    for _ in range(2):
        with pytest.raises(PermissionError, match="cannot be reused for a different action"):
            reserve(fin, approval_id=approval_id, **{**good, **change})
    assert room(fin) == ("0.00", 0) and approvals.get_approval(fin.mem, approval_id)["status"] == "approved"
    done = reserve(fin, approval_id=approval_id, **good)
    saved = fin.mem.db.execute("SELECT approval_id, action_hash, category, project_id, purpose FROM scrooge_spending").fetchone()
    approval = approvals.get_approval(fin.mem, approval_id)
    assert saved == (approval_id, approval["action_hash"], "marketplace_fee", "", "test") and approval["status"] == "consumed"
    assert done["action_hash"] == approval["action_hash"] and room(fin) == ("8.00", 1)


def test_the_owner_sees_what_the_money_is_for(fin):
    project = business.create_project(fin.mem, fin.cfg, "Test", "100")["id"]
    terms = {"category": "advertising", "project_id": project, "purpose": "One banner"}
    approvals.request_approval(fin.mem, fin.cfg, **ACTION, financial_amount="8.00", spending=terms)
    approvals.request_approval(fin.mem, fin.cfg, **ACTION, financial_amount="0.00")
    shown = scrooge.dashboard_state(fin.mem, fin.cfg)["pending_approvals"]
    assert sorted((item["action"]["spending"] for item in shown), key=len) == [{}, terms]
    for bad in ({"category": "daily"}, {"category": "nothing"}, {"category": "per_project"}, {"purpose": "x" * 121},
                {"purpose": "a\u202eb"}, {"other": "x"}, {"purpose": 5}, ["x"]):
        with pytest.raises(ValueError):
            approvals.request_approval(fin.mem, fin.cfg, **ACTION, financial_amount="8.00", spending=bad)
    with pytest.raises(ValueError, match="spends nothing"):
        approvals.request_approval(fin.mem, fin.cfg, **ACTION, financial_amount="0.00", spending=terms)


def test_an_approval_for_spending_cannot_be_used_without_a_reservation(fin):
    approval_id = approved(fin)["id"]
    with pytest.raises(PermissionError, match="only together with a reservation"):
        approvals.consume_approval(fin.mem, fin.cfg, approval_id, **ACTION, financial_amount="8.00")
    assert approvals.get_approval(fin.mem, approval_id)["status"] == "approved"


def test_a_changed_stored_action_is_refused(fin):
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    approval_id = approved(fin, spending={"purpose": "test"})["id"]
    fin.mem.db.execute("UPDATE scrooge_approval_actions SET action_json=replace(action_json, 'Shop', 'Shoq')")
    with pytest.raises(PermissionError, match="missing or was changed"):
        reserve(fin, approval_id=approval_id)
    assert room(fin) == ("0.00", 0)


@pytest.mark.parametrize("step", ["approval used", "limits checked", "reservation saved"])
def test_a_failure_at_any_step_changes_nothing(fin, step, monkeypatch):
    """A crash in the middle must not leave a used approval without a reservation, or the other way round."""
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    approval_id = approved(fin, spending={"purpose": "test"})["id"]

    def failing(*args):
        raise RuntimeError("stopped here")
    with monkeypatch.context() as patch:
        if step == "approval used":
            patch.setattr(business, "_rooms", failing)
        elif step == "limits checked":
            patch.setattr(business, "_today", lambda calls=[]: calls.append(1) or ("2027-01-02" if len(calls) < 2 else failing()))
        else:
            fin.mem.db.execute("CREATE TEMP TRIGGER stop AFTER INSERT ON scrooge_spending BEGIN SELECT RAISE(ABORT, 'stopped here'); END")
        with pytest.raises(Exception, match="stopped here"):
            reserve(fin, approval_id=approval_id)
    assert not fin.mem.db.in_transaction
    fin.mem.db.execute("DROP TRIGGER IF EXISTS stop")
    assert room(fin) == ("0.00", 0) and approvals.get_approval(fin.mem, approval_id)["status"] == "approved"
    assert reserve(fin, approval_id=approval_id)["status"] == "reserved"


def test_a_limit_that_is_too_low_does_not_use_up_the_approval(fin):
    approval_id = approved(fin, spending={"purpose": "test"})["id"]
    with pytest.raises(PermissionError, match="Spending limit exceeded"):
        reserve(fin, approval_id=approval_id)
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    reserve(fin, approval_id=approval_id)


def test_one_approval_used_by_many_processes_at_once_counts_once(fin):
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    approval_id = approved(fin, spending={"purpose": "test"})["id"]
    stores, results = [mem_mod.Memory() for _ in range(8)], []
    gate = threading.Barrier(len(stores))

    def run(store, number):
        gate.wait()
        try:  # Every second request asks for something that was not approved.
            reserve(fin, approval_id=approval_id, mem=store, **({"recipient": "Mallory"} if number % 2 else {}))
            results.append("wrong" if number % 2 else "ok")
        except PermissionError:
            results.append("refused")
    for store in stores:
        store.db.execute("PRAGMA busy_timeout=20000")
    threads = [threading.Thread(target=run, args=(store, number)) for number, store in enumerate(stores)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    [store.db.close() for store in stores]
    assert sorted(results) == ["ok"] + ["refused"] * 7 and room(fin) == ("8.00", 1)


@pytest.mark.parametrize("stop", ["freeze", "freeze file", "lockdown", "expired", "revoked"])
def test_a_stop_that_arrives_after_the_first_checks_still_wins(fin, stop, monkeypatch):
    """The stop happens in the last moment before the transaction starts, in another process."""
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    approval_id = approved(fin, spending={"purpose": "test"})["id"]
    other, real = mem_mod.Memory(), approvals._transaction

    def late(mem):
        if mem is other:  # The stop uses a transaction of its own.
            return real(mem)
        if stop == "freeze":
            breaker.trigger_freeze_or_kill(other, fin.cfg, state="FINANCIAL_FREEZE", reason="test")
        elif stop == "freeze file":
            breaker._freeze_file().write_text("test")
        elif stop == "lockdown":
            fin.cfg["lockdown"] = True
        elif stop == "expired":
            other.db.execute("UPDATE scrooge_approvals SET expires_at='2020-01-01T00:00:00Z'")
        else:
            other.db.execute("UPDATE scrooge_approvals SET status='revoked'")
        other.db.commit()
        return real(mem)
    monkeypatch.setattr(approvals, "_transaction", late)
    with pytest.raises(PermissionError, match="Scrooge is in" if stop in ("freeze", "freeze file", "lockdown") else stop):
        reserve(fin, approval_id=approval_id)
    other.db.close()
    fin.cfg["lockdown"] = False
    assert fin.mem.db.execute("SELECT COUNT(*) FROM scrooge_spending").fetchone()[0] == 0
    assert fin.mem.db.execute("SELECT used_at FROM scrooge_approvals").fetchone()[0] is None


def test_a_freeze_during_the_passphrase_check_stops_the_approval(fin, monkeypatch):
    request = approvals.request_approval(fin.mem, fin.cfg, **ACTION, financial_amount="8.00")
    monkeypatch.setattr(approvals.owner_auth, "require_owner", lambda *_: freeze(fin))
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        approvals.decide_approval(fin.mem, fin.cfg, request["id"], approve=True, owner_passphrase=fin.key,
                                  action_hash=request["action_hash"])
    assert approvals.get_approval(fin.mem, request["id"])["status"] != "approved"


def test_a_database_from_an_earlier_preview_is_updated(fin):
    """It has no action_hash, and a refused attempt left a released reservation in the way of its approval."""
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    approval_id = approved(fin, spending={"purpose": "test"})["id"]
    fin.mem.db.execute("ALTER TABLE scrooge_spending DROP COLUMN action_hash")
    fin.mem.db.execute("INSERT INTO scrooge_spending (id, approval_id, category, purpose, reserved_usd, status, day, created_at)"
                       " VALUES ('spd-old', ?, 'marketplace_fee', 'test', '8.00', 'released', '2027-01-01', '')", (approval_id,))
    fin.mem.db.commit()
    reserve(fin, approval_id=approval_id)
    assert room(fin) == ("8.00", 2)


def test_simultaneous_reservations_cannot_pass_the_limit(fin):
    """Separate database connections, like two JARVIS processes."""
    limits(fin, daily="25", monthly="100", marketplace_fee="100")
    ids = [approved(fin, "8.00", spending={"purpose": "test"})["id"] for _ in range(8)]
    stores = [mem_mod.Memory() for _ in ids]
    gate, results = threading.Barrier(len(ids)), []

    def run(store, approval_id):
        gate.wait()
        try:
            reserve(fin, approval_id=approval_id, mem=store)
            results.append("ok")
        except PermissionError as error:
            results.append("limit" if "'daily'" in str(error) else repr(error))

    for store in stores:
        store.db.execute("PRAGMA busy_timeout=20000")
    threads = [threading.Thread(target=run, args=pair) for pair in zip(stores, ids)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    [store.db.close() for store in stores]
    assert sorted(results) == ["limit"] * 5 + ["ok"] * 3
    assert business.get_spending_limits(fin.mem, fin.cfg)["daily"]["spent_usd"] == "24.00"


def supervised(fin, approval_id, amount="8.00", action_type="pay_platform_fee", **extra):
    fin.cfg.update(allow_internet_tools=True, scrooge_mode="supervised_execution")
    return scrooge.execute_supervised_workflow(
        fin.mem, fin.cfg, action_type=action_type, action_description="Pay a listing fee", recipient="Shop",
        platform="shop", approval_id=approval_id, financial_amount=amount, **extra)


def test_supervised_workflow_counts_against_the_limits(fin):
    with pytest.raises(PermissionError, match="Spending limit exceeded"):
        supervised(fin, approved(fin)["id"])
    limits(fin, daily="10", monthly="100", marketplace_fee="100")
    result = supervised(fin, approved(fin)["id"])
    assert result["simulated"] is True and result["spending_id"]
    with pytest.raises(PermissionError, match="'daily'"):
        supervised(fin, approved(fin)["id"])


def test_a_refused_workflow_leaves_the_approval_for_the_right_action(fin):
    limits(fin, daily="10", monthly="100", marketplace_fee="100")
    approval_id = approved(fin)["id"]
    for other in ({"payload": {"other": True}}, {"spending": {"category": "advertising"}}):
        with pytest.raises(PermissionError, match="cannot be reused"):
            supervised(fin, approval_id, **other)
    assert room(fin) == ("0.00", 0)
    supervised(fin, approval_id)
    assert room(fin) == ("8.00", 1)
    with pytest.raises(PermissionError, match="status='consumed'"):
        supervised(fin, approval_id)


def test_estimate_is_not_a_permission(fin):
    limits(fin, daily="10", monthly="10", marketplace_fee="10")
    result = business.check_spending_allowed(fin.mem, fin.cfg, category="marketplace_fee", amount_usd="8")
    assert result["within_limits"] is True and result["authorized"] is False


# ---------------------------------------------------------------- freezes

@pytest.mark.parametrize("value", ["740", "760", "775", "900"])
def test_better_equity_does_not_end_a_freeze(fin, value):
    assert equity(fin, "690")["state"] == "FINANCIAL_FREEZE"
    assert equity(fin, value)["state"] == "FINANCIAL_FREEZE"
    assert state(fin) == "FINANCIAL_FREEZE"


@pytest.mark.parametrize("value, expected", [("760", "RECOVERY_REVIEW"), ("740", "RECOVERY_REVIEW"),
                                             ("690", "FINANCIAL_FREEZE"), ("590", "CRITICAL_LOCKDOWN")])
def test_recovery_review_can_only_become_stricter(fin, value, expected):
    freeze(fin)
    scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, owner_passphrase=fin.key, target_state="RECOVERY_REVIEW", **REVIEWED)
    assert equity(fin, value)["state"] == expected


def test_a_later_freeze_does_not_weaken_a_lockdown(fin):
    freeze(fin, "CRITICAL_LOCKDOWN")
    result = freeze(fin)
    assert result["state"] == "CRITICAL_LOCKDOWN" and result["kill_switch_active"] is True
    assert breaker.get_circuit_state(fin.mem, fin.cfg)["kill_switch_active"] is True


def test_freeze_survives_a_restart_and_a_lost_database(fin):
    freeze(fin)
    fin.mem.db.execute("DROP TABLE scrooge_circuit_state")
    fin.mem.db.commit()
    assert state(fin) == "FINANCIAL_FREEZE"
    fin.mem.db.execute("UPDATE scrooge_circuit_state SET state='NONSENSE'")
    fin.mem.db.commit()
    assert state(fin) == "CRITICAL_LOCKDOWN"


@pytest.mark.parametrize("bad", [{"current_equity_usd": "NaN"}, {"current_equity_usd": "Infinity"},
                                 {"freeze_usd": "760"}, {"critical_lockdown_usd": "NaN"}])
def test_unusable_thresholds_are_refused(fin, bad):
    args = {"current_equity_usd": "690", "protected_principal_usd": "500", **bad}
    with pytest.raises(ValueError):
        breaker.evaluate_equity_thresholds(fin.mem, fin.cfg, **args)


def test_freeze_blocks_approving_using_and_reserving(fin):
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    request = approvals.request_approval(fin.mem, fin.cfg, **ACTION)
    freeze(fin)
    assert approvals.get_approval(fin.mem, request["id"])["status"] == "revoked"
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        approvals.request_approval(fin.mem, fin.cfg, **ACTION)
    fin.mem.db.execute("UPDATE scrooge_approvals SET status='pending'")  # Even then, the freeze must hold.
    fin.mem.db.commit()
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        approvals.decide_approval(fin.mem, fin.cfg, request["id"], approve=True, owner_passphrase=fin.key,
                                  action_hash=request["action_hash"])
    fin.mem.db.execute("UPDATE scrooge_approvals SET status='approved'")
    fin.mem.db.commit()
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        approvals.consume_approval(fin.mem, fin.cfg, request["id"], action_type="pay_platform_fee", recipient="Shop", platform="shop")
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        reserve(fin, approval_id=request["id"])
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        supervised(fin, request["id"])
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        scrooge_capital.reserve_funds_atomic(fin.mem, fin.cfg, purpose="t", amount_usd="1", available_deployable_usd="9")
    with pytest.raises(PermissionError, match="FINANCIAL_FREEZE"):
        scrooge_capital.evaluate_proposal_capital(fin.mem, fin.cfg, proposal_description="t", requested_amount_usd="1", settled_cash_usd="9")
    fin.mem.db.execute("UPDATE scrooge_approvals SET status='pending'")
    fin.mem.db.commit()
    assert approvals.decide_approval(fin.mem, fin.cfg, request["id"], approve=False)["status"] == "denied"


def test_only_the_owner_passphrase_ends_a_freeze(fin):
    freeze(fin)
    for args in ({}, {"owner_passphrase": ""}, {"owner_passphrase": "not the passphrase"}):
        with pytest.raises(owner_auth.OwnerAuthError):
            scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, **REVIEWED, **args)
    with pytest.raises(TypeError):
        scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, **REVIEWED, owner_authorized=True)
    assert state(fin) == "FINANCIAL_FREEZE"
    assert scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, owner_passphrase=fin.key, **REVIEWED)["recovered"] is True
    assert state(fin) == "PAPER_TRADING"


@pytest.mark.parametrize("name", list(REVIEWED))
@pytest.mark.parametrize("value", ["", 0, "no"])
def test_recovery_needs_every_statement(fin, name, value):
    if name == "investigation_notes" and value == "no":
        value = "   "
    freeze(fin)
    with pytest.raises(PermissionError, match="Recovery blocked"):
        scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, owner_passphrase=fin.key, **{**REVIEWED, name: value})


def test_recovery_reads_reconciliation_from_the_records(fin):
    def reconcile(ledger):
        return scrooge_reconciliation.reconcile_statement(
            fin.mem, fin.cfg, account_id="acct-1", statement_balance_usd="100", ledger_balance_usd=ledger)

    reconcile("90")
    with pytest.raises(PermissionError, match="acct-1"):
        scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, owner_passphrase=fin.key, **REVIEWED)
    reconcile("100")
    assert state(fin) == "FINANCIAL_FREEZE"
    scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, owner_passphrase=fin.key, **REVIEWED)


def test_recovery_stops_when_a_new_incident_arrives(fin, monkeypatch):
    freeze(fin)
    real = owner_auth.require_owner

    def during(passphrase, purpose):
        real(passphrase, purpose)
        freeze(fin, "CRITICAL_LOCKDOWN")

    monkeypatch.setattr(owner_auth, "require_owner", during)
    with pytest.raises(PermissionError, match="new incident"):
        scrooge_recovery.recover_from_freeze(fin.mem, fin.cfg, owner_passphrase=fin.key, **REVIEWED)
    assert state(fin) == "CRITICAL_LOCKDOWN"


@pytest.mark.parametrize("frozen", ["FINANCIAL_FREEZE", "CRITICAL_LOCKDOWN"])
def test_an_older_backup_does_not_undo_safety(fin, frozen):
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    open_approval = approved(fin)["id"]
    saved = recovery.backup(fin.mem)
    reserve(fin, "8.00")
    limits(fin, daily="20")
    freeze(fin, frozen)
    for name in ("scrooge_freeze", "scrooge_kill_switch"):
        (fin.dir / name).unlink(missing_ok=True)
    recovery.restore(fin.mem, saved)
    assert state(fin) == frozen
    shown = business.get_spending_limits(fin.mem, fin.cfg)["daily"]
    assert (shown["limit_usd"], shown["spent_usd"]) == ("20.00", "8.00")
    assert approvals.get_approval(fin.mem, open_approval)["status"] == "revoked"


# ---------------------------------------------------------------- owner sign-in

OWNER_ACTIONS = {
    "set_spending_limit": {"category": "daily", "limit_usd": "5"},
    "recover_from_freeze": REVIEWED,
    "rollback_checkpoint": {},
    "record_owner_withdrawal": {"tx_id": "w1", "amount_usd": "1", "destination": "d", "owner_identity": "o", "account_location": "a"},
    "update_treasury_policy": {"updates": {"paid_data_budget": "1.00"}},
    "reset_treasury_policy": {},
    "update_compliance_policy": {"updates": {"max_compliance_age_days": 5}},
    "reset_compliance_policy": {},
    "assess_readiness": {"tests_passed": True},
}


@pytest.mark.parametrize("action", list(OWNER_ACTIONS))
def test_requests_cannot_claim_to_be_the_owner(fin, action):
    args = dict(OWNER_ACTIONS[action])
    if action == "rollback_checkpoint":
        args["backup_name"] = recovery.backup(fin.mem)
    for name in sorted(main_mod.SELF_DECLARED_OWNER):
        with pytest.raises(PermissionError, match="cannot state"):
            operation(fin, action, **args, **{name: True})
    with pytest.raises(owner_auth.OwnerAuthError):
        operation(fin, action, **args)
    with pytest.raises(owner_auth.OwnerAuthError):
        operation(fin, action, **args, owner_passphrase="not the passphrase")
    operation(fin, action, **args, owner_passphrase=fin.key)


def test_without_an_owner_nothing_can_be_approved(isolated_app):
    cfg, mem, _, _ = isolated_app
    cfg["domain_permissions"] = {"finance": True}
    request = approvals.request_approval(mem, cfg, action_type="pay_platform_fee", recipient="Shop", platform="shop")
    with pytest.raises(owner_auth.OwnerNotSetUpError, match="owner-setup"):
        approvals.decide_approval(mem, cfg, request["id"], approve=True, action_hash=request["action_hash"])


def test_wrong_guesses_pause_the_check(fin):
    for _ in range(owner_auth.FREE_ATTEMPTS):
        with pytest.raises(owner_auth.OwnerAuthError):
            operation(fin, "set_spending_limit", category="daily", limit_usd="5", owner_passphrase="guess")
    with pytest.raises(owner_auth.OwnerAuthError, match="Too many"):
        operation(fin, "set_spending_limit", category="daily", limit_usd="5", owner_passphrase=fin.key)


def test_monetizing_a_project_needs_the_owner(fin):
    said = {"ownership_verified": True, "license_verified": True, "contributor_rights_verified": True}
    args = {"title": "Tool", "description": "Tool", "github_repo": "owner/repo", **said}
    with pytest.raises(owner_auth.OwnerAuthError):
        scrooge_products.validate_product_ip(**args)
    assert scrooge_products.validate_product_ip(**args, owner_passphrase=fin.key)["cleared"] is True
    with pytest.raises(PermissionError, match="GitHub project"):
        scrooge_products.validate_product_ip(**{**args, "license_verified": "yes"}, owner_passphrase=fin.key)


def test_readiness_ignores_unsigned_statements_and_freezes(fin):
    with pytest.raises(owner_auth.OwnerAuthError):
        scrooge_readiness.assess_readiness(fin.mem, fin.cfg, tests_passed=True, independent_review_passed=True)
    freeze(fin)
    assert scrooge_readiness.assess_readiness(fin.mem, fin.cfg, tests_passed=True, owner_passphrase=fin.key)["level"] == 3


def test_owner_commands_need_a_terminal(isolated_app, monkeypatch, capsys):
    monkeypatch.setattr(main_mod, "_at_terminal", lambda: False)
    assert main_mod.main(["owner-setup"]) == 1
    assert owner_auth.status()["set_up"] is False
    typed = iter(["a synthetic passphrase"] * 2)
    monkeypatch.setattr(main_mod, "_at_terminal", lambda: True)
    monkeypatch.setattr(main_mod.getpass, "getpass", lambda prompt: next(typed))
    monkeypatch.setattr(owner_auth, "SCRYPT_N", 2**4)
    assert main_mod.main(["owner-setup"]) == 0
    assert "Recovery key" in capsys.readouterr().out
    assert owner_auth.status()["set_up"] is True


def test_passphrase_is_never_saved(fin):
    limits(fin, daily="5")
    approved(fin, "0.00")
    fin.mem.db.commit()
    for path in fin.dir.rglob("*"):
        if path.is_file():
            assert fin.key.encode() not in path.read_bytes(), path.name


# ---------------------------------------------------------------- signed policies

POLICIES = {
    "treasury": (treasury.load_treasury_policy, treasury.update_treasury_policy, treasury.reset_treasury_policy,
                 treasury.POLICY_NAME, {"paid_data_budget": "3.00"}),
    "compliance": (compliance.load_verified_policy, compliance.update_compliance_policy, compliance.reset_compliance_policy,
                   compliance.POLICY_NAME, {"max_compliance_age_days": 5}),
}


@pytest.fixture(params=list(POLICIES))
def policy(request, fin):
    load, update, reset, name, change = POLICIES[request.param]
    return SimpleNamespace(load=load, update=update, reset=reset, change=change, key=fin.key, name=name, fin=fin,
                           file=fin.dir / f"{name}.json", sig=fin.dir / f"{name}.sig", index=fin.dir / "scrooge_signed_policies.json")


def test_default_policy_needs_no_file_and_writes_none(policy):
    policy.load()
    assert not policy.file.exists() and not policy.sig.exists()


def test_signed_policy_is_accepted(policy):
    policy.update(policy.change, owner_passphrase=policy.key)
    assert policy.load().items() >= policy.change.items()


@pytest.mark.parametrize("damage", ["no signature", "no policy", "empty signature", "bad signature", "half policy",
                                    "not an object", "no files", "deep"])
def test_missing_or_damaged_records_are_refused_without_recursion(policy, damage):
    policy.update(policy.change, owner_passphrase=policy.key)
    if damage in ("no signature", "no files"):
        policy.sig.unlink()
    if damage in ("no policy", "no files"):
        policy.file.unlink()
    if damage.endswith("signature") and not damage.startswith("no"):
        policy.sig.write_text("" if damage.startswith("empty") else "AAAA")
    if damage == "half policy":
        policy.file.write_bytes(policy.file.read_bytes()[:40])
    if damage == "not an object":
        policy.file.write_text("[]")
    if damage == "deep":
        policy.file.write_text("[" * 200_000)
    with pytest.raises(PermissionError, match="integrity verification failed"):
        policy.load()
    assert policy.reset(owner_passphrase=policy.key)["kept"] or damage == "no files"
    policy.load()


def test_rewriting_policy_and_checksum_together_is_refused(policy):
    import hashlib
    default = policy.load()
    changed = {**default, "live_trading_enabled": True, "real_money_execution": True}
    raw = json.dumps(changed, sort_keys=True, separators=(",", ":"))
    policy.file.write_text(raw)
    (policy.fin.dir / f"{policy.name}.sha256").write_text(hashlib.sha256(raw.encode()).hexdigest())
    with pytest.raises(PermissionError, match="integrity verification failed"):
        policy.load()


def test_an_older_signed_policy_is_refused(policy):
    policy.update(policy.change, owner_passphrase=policy.key)
    old = policy.file.read_bytes(), policy.sig.read_bytes()
    policy.reset(owner_passphrase=policy.key)
    policy.file.write_bytes(old[0])
    policy.sig.write_bytes(old[1])
    with pytest.raises(PermissionError, match="older policy"):
        policy.load()


@pytest.mark.parametrize("record", ["missing", "without this policy"])
def test_a_signed_policy_needs_the_record_of_the_newest_revision(policy, record):
    """Otherwise deleting that one file would bring an old, looser policy back."""
    policy.update(policy.change, owner_passphrase=policy.key)
    old = policy.file.read_bytes(), policy.sig.read_bytes()
    policy.reset(owner_passphrase=policy.key)
    policy.file.write_bytes(old[0])
    policy.sig.write_bytes(old[1])
    policy.index.unlink() if record == "missing" else policy.index.write_text("{}")
    for _ in range(2):
        with pytest.raises(PermissionError, match="record of the newest signed revision is missing"):
            policy.load()
    with pytest.raises(PermissionError):
        policy.update(policy.change, owner_passphrase=policy.key)
    policy.reset(owner_passphrase=policy.key)
    policy.load()
    policy.file.write_bytes(old[0])
    policy.sig.write_bytes(old[1])
    with pytest.raises(PermissionError, match="older policy"):
        policy.load()


def test_policies_cannot_be_swapped(fin):
    treasury.update_treasury_policy({"paid_data_budget": "3.00"}, owner_passphrase=fin.key)
    for end in ("json", "sig"):
        (fin.dir / f"{compliance.POLICY_NAME}.{end}").write_bytes((fin.dir / f"{treasury.POLICY_NAME}.{end}").read_bytes())
    with pytest.raises(PermissionError, match="something else"):
        compliance.load_verified_policy()


def test_unsigned_default_from_an_earlier_preview_still_loads(policy):
    policy.file.write_text(json.dumps(policy.load()))
    policy.load()


@pytest.mark.parametrize("name", ["live_trading_enabled", "borrowing_enabled", "automatic_transfers_enabled",
                                  "automatic_withdrawals_enabled", "automatic_deposits_enabled", "margin_enabled",
                                  "leverage_enabled", "third_party_funds_enabled"])
def test_even_a_signed_policy_cannot_enable_dangerous_actions(fin, name):
    with pytest.raises(PermissionError, match="fixed safety rule"):
        treasury.update_treasury_policy({name: True}, owner_passphrase=fin.key)
    scrooge_policy._store(treasury.POLICY_NAME, {**treasury.DEFAULT_TREASURY_POLICY, name: True}, fin.key)
    with pytest.raises(PermissionError, match="fixed safety rule"):
        treasury.load_treasury_policy()


def test_compliance_rules_that_cannot_be_weakened(fin):
    for updates in ({"sanctioned_jurisdictions": []}, {"blocked_ownership_pct": 99.0}, {"unknown": 1}):
        with pytest.raises(ValueError):
            compliance.update_compliance_policy(updates, owner_passphrase=fin.key)


def test_a_refused_policy_blocks_money_but_not_the_dashboard(fin):
    limits(fin, daily="100", monthly="100", marketplace_fee="100")
    approval = approved(fin)["id"]
    (fin.dir / f"{treasury.POLICY_NAME}.json").write_text("{}")
    with pytest.raises(PermissionError, match="integrity"):
        reserve(fin, approval_id=approval)
    with pytest.raises(PermissionError, match="integrity"):
        supervised(fin, approval)
    board = scrooge.dashboard_state(fin.mem, fin.cfg)
    assert len(board["policy_problems"]) == 1 and board["treasury_guard"]["policy"] == {}


# ---------------------------------------------------------------- approvals

def test_the_complete_action_is_stored_and_shown(fin):
    payload = {"file": "x" * 500, "options": {"public": True, "copies": 3}}
    request = approvals.request_approval(
        fin.mem, fin.cfg, action_type="upload_external_file", recipient="R" * 160, platform="P" * 120,
        financial_amount="1.50", data_shared="D" * 300, risks="K" * 400, payload=payload, spending={"purpose": "P" * 120})
    shown = scrooge.dashboard_state(fin.mem, fin.cfg)["pending_approvals"][0]
    assert shown["id"] == request["id"] and shown["complete"] is True
    assert shown["action"] == {"action_type": "upload_external_file", "recipient": "R" * 160, "platform": "P" * 120,
                               "financial_amount": "1.50", "data_shared": "D" * 300, "risks": "K" * 400, "payload": payload,
                               "spending": {"category": "marketplace_fee", "project_id": "", "purpose": "P" * 120}}


@pytest.mark.parametrize("extra", [{"recipient": "R" * 161}, {"platform": "P" * 121}, {"data_shared": "D" * 301},
                                   {"risks": "K" * 401}, {"payload": {"x": "y" * 20_000}}, {"recipient": "a\u202eb"},
                                   {"recipient": "a\u200bb"}, {"financial_amount": "1.005"}, {"financial_amount": "-1"},
                                   {"financial_amount": "NaN"}, {"payload": {"x": float("nan")}}, {"payload": ["x"]}])
def test_actions_that_cannot_be_shown_exactly_are_refused(fin, extra):
    args = {"action_type": "contact_client", "recipient": "A", "platform": "B", **extra}
    with pytest.raises(ValueError):
        approvals.request_approval(fin.mem, fin.cfg, **args)
    assert approvals.list_approvals(fin.mem) == []


def test_old_approval_details_are_removed(fin):
    old = approved(fin, data_shared="private detail", payload={"note": "private note"})
    recent = approved(fin)["id"]
    fin.mem.db.execute("UPDATE scrooge_approvals SET expires_at='2020-01-01T00:00:00Z' WHERE id=?", (old["id"],))
    shown = {row["id"]: row for row in approvals.list_approvals(fin.mem)}
    assert shown[recent]["complete"] and shown[recent]["recipient"] == "Shop"
    left = shown[old["id"]]
    assert (left["status"], left["action_hash"], left["action"]) == ("expired", old["action_hash"], None)
    assert "30 days" in left["problem"]
    assert "private" not in "\n".join(fin.mem.db.iterdump())


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps user folders private itself")
def test_only_this_user_can_read_the_database_and_its_backups(fin):
    copy = fin.dir / "backups" / recovery.backup(fin.mem)
    for path in (mem_mod.DB_PATH, mem_mod.DB_PATH.with_name(mem_mod.DB_PATH.name + "-wal"), copy):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path.name


def test_approval_covers_only_the_action_that_was_shown(fin):
    request = approvals.request_approval(fin.mem, fin.cfg, action_type="contact_client", recipient="A", platform="B",
                                         payload={"text": "first"})
    for shown in ("", "0" * 64):
        with pytest.raises(PermissionError, match="action_hash"):
            approvals.decide_approval(fin.mem, fin.cfg, request["id"], approve=True, owner_passphrase=fin.key, action_hash=shown)
    with pytest.raises(ValueError):
        approvals.decide_approval(fin.mem, fin.cfg, request["id"], approve="false", owner_passphrase=fin.key,
                                  action_hash=request["action_hash"])


@pytest.mark.parametrize("change", ["DELETE FROM scrooge_approval_actions",
                                    "UPDATE scrooge_approval_actions SET action_json=replace(action_json,'first','other')",
                                    "UPDATE scrooge_approval_actions SET action_json=replace(action_json,'careful','none')"])
def test_a_changed_or_missing_action_cannot_be_approved(fin, change):
    request = approvals.request_approval(fin.mem, fin.cfg, action_type="contact_client", recipient="A", platform="B",
                                         risks="careful", payload={"text": "first"})
    fin.mem.db.execute(change)
    fin.mem.db.commit()
    shown = approvals.get_approval(fin.mem, request["id"])
    assert shown["complete"] is False and shown["action"] is None and shown["problem"]
    with pytest.raises(PermissionError, match="missing or was changed"):
        approvals.decide_approval(fin.mem, fin.cfg, request["id"], approve=True, owner_passphrase=fin.key,
                                  action_hash=request["action_hash"])


def test_one_approval_is_used_once_by_two_processes(fin):
    approval = approved(fin, "0.00")["id"]
    stores = [mem_mod.Memory() for _ in range(6)]
    gate, results = threading.Barrier(len(stores)), []

    def run(store):
        gate.wait()
        try:
            approvals.consume_approval(store, fin.cfg, approval, action_type="pay_platform_fee", recipient="Shop", platform="shop")
            results.append("used")
        except PermissionError:
            results.append("refused")

    threads = [threading.Thread(target=run, args=(store,)) for store in stores]
    [t.start() for t in threads]
    [t.join() for t in threads]
    [store.db.close() for store in stores]
    assert sorted(results) == ["refused"] * 5 + ["used"]


# ---------------------------------------------------------------- simulation and audit

def test_simulation_leaves_the_real_records_alone(fin):
    scrooge_capital.update_protected_floor(fin.mem, fin.cfg, protected_principal_usd="2000")
    before = scrooge.dashboard_state(fin.mem, fin.cfg)["accounting"], recovery.list_backups()
    for _ in range(2):
        assert scrooge_sim30.run_30_day_simulation(fin.mem, fin.cfg)["protected_principal_preserved"] is True
    assert (scrooge.dashboard_state(fin.mem, fin.cfg)["accounting"], recovery.list_backups()) == before
    assert treasury.protected_principal_total(fin.mem, fin.cfg) == Decimal("0.00")
    assert scrooge_capital.get_capital_state(fin.mem, fin.cfg)["protected_principal_usd"] == "2000.00"


def test_long_audit_details_keep_the_chain_valid(fin):
    scrooge_audit.record_audit(fin.mem, "long", {"text": "x" * 5000})
    scrooge_audit.record_audit(fin.mem, "next", {})
    assert scrooge_audit.verify_audit_chain(fin.mem)["verified"] is True
