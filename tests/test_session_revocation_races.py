"""Signing out everywhere must win against every sign-in and pairing that started before it.

The ordering tests use one thread. They run the second action at each point where the first one holds no lock,
so they give the same result on every run.
"""
import http.client
import threading

import pytest

from jarvis import companion, sentinel_shield, webui
from tests.test_hud_sign_in import call, hud, page_key, state  # noqa: F401


class Gaps:
    """A lock that runs `action` once, at gap number `at`. A gap is just before or just after the lock is held."""

    def __init__(self, lock, at, action):
        self.lock, self.at, self.action, self.seen, self.ran = lock, at, action, 0, False

    def gap(self):
        number, self.seen = self.seen, self.seen + 1
        if number == self.at and not self.ran:
            self.ran = True
            self.action()

    def __enter__(self):
        if not self.ran:
            self.gap()
        self.lock.acquire()

    def __exit__(self, *_):
        self.lock.release()
        if not self.ran:
            self.gap()


def run_at_every_gap(start):
    """`start(gap_number)` returns (Gaps, finish). Call `finish` for each gap that exists."""
    number = 0
    while True:
        gaps, finish = start(number)
        finish()
        if not gaps.ran:
            return number
        number += 1


def test_sign_out_at_any_point_of_a_sign_in_leaves_no_session():
    def start(number):
        sessions = webui.SessionManager()
        earlier, ticket, unused = sessions.issue(), sessions.ticket(), sessions.ticket()
        gaps = sessions._lock = Gaps(sessions._lock, number, sessions.revoke_all)

        def finish():
            key = sessions.redeem(ticket)
            if gaps.ran:
                assert key is None or not sessions.validate(key), f"a session survived at gap {number}"
                assert not sessions.validate(earlier) and sessions.active_count() == 0
                assert sessions.redeem(ticket) is None and sessions.redeem(unused) is None
        return gaps, finish
    assert run_at_every_gap(start) == 2  # Before and after one single lock.


def test_one_ticket_gives_one_session_at_any_point():
    def start(number):
        sessions, keys = webui.SessionManager(), []
        ticket = sessions.ticket()
        gaps = sessions._lock = Gaps(sessions._lock, number, lambda: keys.append(sessions.redeem(ticket)))

        def finish():
            keys.append(sessions.redeem(ticket))
            assert len([key for key in keys if key]) == 1 == sessions.active_count()
        return gaps, finish
    run_at_every_gap(start)


def test_times_are_checked_exactly():
    sessions = webui.SessionManager(ttl_seconds=100)
    good, late = sessions.ticket(now=0), sessions.ticket(now=0)
    key = sessions.redeem(good, now=webui.TICKET_SECONDS)
    assert key and sessions.redeem(late, now=webui.TICKET_SECONDS + 0.01) is None
    assert sessions.validate(key, now=webui.TICKET_SECONDS + 100)
    assert not sessions.validate(key, now=webui.TICKET_SECONDS + 100.01)
    assert not sessions.validate(key, now=0), "an expired session must not come back"


def test_many_pages_opening_while_everything_is_signed_out(hud):  # noqa: F811
    urls, keys = [hud.open_url() for _ in range(12)], []
    gate = threading.Barrier(len(urls) + 1)

    def visit(url):
        gate.wait()
        keys.append(page_key(hud, url))

    threads = [threading.Thread(target=visit, args=(url,)) for url in urls]
    [thread.start() for thread in threads]
    gate.wait()
    hud.session_manager.revoke_all()
    [thread.join() for thread in threads]
    assert len(keys) == len(urls) and hud.session_manager.active_count() == 0
    assert not any(hud.session_manager.validate(key) for key in keys)
    assert all(page_key(hud, url) == "" for url in urls)
    assert state(hud, page_key(hud, hud.open_url())) == 200


@pytest.mark.parametrize("end", ["expired", "signed out"])
def test_an_open_event_stream_ends_with_its_own_session_only(hud, end):  # noqa: F811
    keys = [page_key(hud, hud.open_url()) for _ in range(2)]
    connections = [http.client.HTTPConnection("127.0.0.1", hud.port, timeout=5) for _ in keys]
    streams = []
    for connection, key in zip(connections, keys):
        connection.request("GET", f"/api/events?key={key}")
        streams.append(connection.getresponse())
    if end == "expired":
        hud.session_manager._sessions[keys[0]] = 0.0
    else:
        hud.session_manager.revoke(keys[0])
    hud.app.bus.publish("reply", "after the end")
    assert streams[0].read() == b""
    assert b"after the end" in streams[1].readline()
    [connection.close() for connection in connections]
    assert state(hud, keys[0]) == 403 and state(hud, keys[1]) == 200


@pytest.mark.parametrize("cancel", [True, False])
def test_lockdown_at_any_point_of_pairing_a_phone_wins(isolated_app, owner, monkeypatch, cancel):
    cfg, mem, *_ = isolated_app
    real = companion._PAIR_LOCK
    companion.reset_rate_limiter()

    def start(number):
        cfg.update(remote_companion_enabled=True, lockdown=False)
        monkeypatch.setattr(companion, "_PAIR_LOCK", real)
        mem.db.execute("DELETE FROM paired_devices") if number else companion.init_db(mem)
        mem.db.commit()
        code, before = companion.create_pairing_code(cfg, owner_passphrase=owner[0])["code"], []

        def lock_down():
            cfg["lockdown"] = True
            before.append(len(companion.list_devices(mem, cfg)["devices"]))
            if cancel:
                companion.cancel_pairing()
        gaps = Gaps(real, number, lock_down)
        monkeypatch.setattr(companion, "_PAIR_LOCK", gaps)

        def finish():
            try:
                companion.complete_pairing(mem, cfg, code=code, device_name="Test phone")
            except PermissionError:
                pass
            if gaps.ran:
                assert before == [len(companion.list_devices(mem, cfg)["devices"])], "a phone was added after Lockdown"
        return gaps, finish
    run_at_every_gap(start)


def test_the_lockdown_button_cancels_waiting_pairing_codes(hud, owner):  # noqa: F811
    app = hud.app
    shield = app._get_sentinel_shield()
    app.cfg.update(remote_companion_enabled=True, sentinel_remote_enabled=True, sentinel_remote_reviewed=True, lockdown=False)
    phone = companion.create_pairing_code(app.cfg, owner_passphrase=owner[0])["code"]
    remote = shield.start_remote_device_pairing(app.cfg, owner_passphrase=owner[0])["pairing_code"]
    for _ in range(2):  # On and off again.
        app.toggle("lockdown")
    assert not app.cfg["lockdown"]
    companion.reset_rate_limiter()
    with pytest.raises(PermissionError, match="Invalid or expired"):
        companion.complete_pairing(app.memory, app.cfg, code=phone, device_name="Test phone")
    with pytest.raises(PermissionError, match="Invalid or expired"):
        shield.complete_remote_device_pairing(app.cfg, code=remote, device_name="Test device")


def test_containment_cancels_waiting_pairing_codes(isolated_app, owner, tmp_path):
    cfg, mem, *_ = isolated_app
    sessions = webui.SessionManager()
    shield = sentinel_shield.SentinelShield(tmp_path / "sentinel", session_invalidator=sessions.revoke_all)
    try:
        cfg.update(remote_companion_enabled=True, sentinel_remote_enabled=True, sentinel_remote_reviewed=True, lockdown=False)
        phone = companion.create_pairing_code(cfg, owner_passphrase=owner[0])["code"]
        remote = shield.start_remote_device_pairing(cfg, owner_passphrase=owner[0])["pairing_code"]
        key, ticket = sessions.issue(), sessions.ticket()
        actions, _ = shield._execute_containment(cfg, "LOCKDOWN", "test")
        assert "pairing_codes_cancelled" in actions
        assert not sessions.validate(key) and sessions.redeem(ticket) is None
        # Even when Lockdown ends at once, the old codes stay dead.
        cfg.update(remote_companion_enabled=True, sentinel_remote_enabled=True, lockdown=False)
        companion.reset_rate_limiter()
        with pytest.raises(PermissionError, match="Invalid or expired"):
            companion.complete_pairing(mem, cfg, code=phone, device_name="Test phone")
        with pytest.raises(PermissionError, match="Invalid or expired"):
            shield.complete_remote_device_pairing(cfg, code=remote, device_name="Test device")
    finally:
        shield.close()
