"""A page or program gets a HUD key only with a one-time ticket. Everything runs on loopback with made-up values."""
import http.client
import json
import os
import socket
import stat

import pytest

from jarvis import __main__ as main, companion, config, hud_access, platform_compat, secure, webui
from tests.conftest import OWNER_PASSPHRASE


@pytest.fixture
def hud(isolated_app):
    app = main.App(isolated_app[0], use_voice=False)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = webui.serve(app, port)
    server.port = port
    server.app = app
    yield server
    server.shutdown()
    server.server_close()


def call(port, method, path, headers=None, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        reply = connection.getresponse()
        return reply.status, reply.read().decode()
    finally:
        connection.close()


def page_key(server, url):
    status, page = call(server.port, "GET", url.partition(str(server.port))[2])
    assert status == 200
    return page.split('const KEY = "')[1].split('"')[0]


def state(server, key):
    return call(server.port, "GET", "/api/state", {"X-Jarvis-Key": key})[0]


def test_reading_the_page_address_gives_no_key(hud):
    for path in ("/", "/open", "/open?ticket=", "/open?ticket=guess"):
        assert page_key(hud, f"http://127.0.0.1:{hud.port}{path}") == ""
    status, page = call(hud.port, "GET", "/command-center")
    assert status == 200 and "__JARVIS_KEY__" not in page
    assert hud.session_manager.active_count() == 0


def test_a_ticket_works_once_and_only_for_a_short_time(hud):
    url = hud.open_url()
    key = page_key(hud, url)
    assert state(hud, key) == 200
    assert page_key(hud, url) == ""
    sessions = webui.SessionManager()
    late = sessions.ticket(now=0)
    assert sessions.redeem(late, now=webui.TICKET_SECONDS + 1) is None


def test_signing_out_every_page_also_stops_reloads_tickets_and_the_event_stream(hud):
    key, unused = page_key(hud, hud.open_url()), hud.open_url()
    stream = http.client.HTTPConnection("127.0.0.1", hud.port, timeout=5)
    stream.request("GET", f"/api/events?key={key}")
    events = stream.getresponse()
    hud.app.bus.publish("reply", "before")
    assert b"before" in events.readline()
    hud.session_manager.revoke_all()
    hud.app.bus.publish("reply", "private reply after sign-out")
    assert b"private reply" not in events.read()
    stream.close()
    assert state(hud, key) == 403
    assert page_key(hud, f"http://127.0.0.1:{hud.port}/") == ""
    assert page_key(hud, unused) == ""
    assert state(hud, page_key(hud, hud.open_url())) == 200


def test_event_stream_listens_before_it_says_it_is_ready(hud, monkeypatch):
    key, order = page_key(hud, hud.open_url()), []
    subscribe, end = hud.app.bus.subscribe, webui.BaseHTTPRequestHandler.end_headers
    monkeypatch.setattr(hud.app.bus, "subscribe", lambda: (order.append("listen"), subscribe())[1])
    monkeypatch.setattr(webui.BaseHTTPRequestHandler, "end_headers", lambda self: (order.append("ready"), end(self))[1])
    stream = http.client.HTTPConnection("127.0.0.1", hud.port, timeout=5)
    stream.request("GET", f"/api/events?key={key}")
    stream.getresponse()
    stream.close()
    assert order == ["listen", "ready"]


def test_only_this_account_can_ask_for_a_ticket(hud):
    saved = hud_access._key_path()
    if os.name != "nt":
        assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    url = hud_access.signed_in_url(hud.port)
    assert state(hud, page_key(hud, url)) == 200
    opener = json.loads(saved.read_text())["key"]
    for headers in ({}, {hud_access.OPENER_HEADER: "wrong"},
                    {hud_access.OPENER_HEADER: opener, "Origin": f"http://127.0.0.1:{hud.port}"},
                    {hud_access.OPENER_HEADER: opener, "Host": "evil.invalid"}):
        status, text = call(hud.port, "POST", "/api/open", headers)
        assert status == 403 and "ticket" not in text
    # A failed second start must not replace the key of the HUD that is running.
    with pytest.raises(OSError):
        blocked = webui.ThreadingHTTPServer.allow_reuse_address
        webui.ThreadingHTTPServer.allow_reuse_address = False
        try:
            webui.serve(hud.app, hud.port)
        finally:
            webui.ThreadingHTTPServer.allow_reuse_address = blocked
    assert hud_access.signed_in_url(hud.port)
    saved.write_text("not json")
    assert hud_access.signed_in_url(hud.port) is None


def test_many_wrong_keys_are_slowed_but_the_owner_is_not_locked_out(hud):
    key = page_key(hud, hud.open_url())
    replies = [state(hud, "wrong") for _ in range(31)]
    assert replies == [403] * 30 + [429]
    assert state(hud, key) == 200
    assert hud_access.signed_in_url(hud.port)
    assert secure.AUDIT_PATH.read_text(encoding="utf-8").count("hud_auth_failures") == 1


def test_open_command_shows_the_running_hud(hud, monkeypatch, capsys):
    opened = []
    config.save(dict(config.load(), web_port=hud.port))
    monkeypatch.setattr(platform_compat, "open_hud_url", opened.append)
    monkeypatch.setattr(main, "App", lambda *a, **k: pytest.fail("a second Jarvis was started"))
    for arguments in (["open"], []):
        assert main.main(arguments) == 0
        assert state(hud, page_key(hud, opened.pop())) == 200
    assert "ticket" not in capsys.readouterr().out
    config.save(dict(config.load(), web_port=1))
    assert main.main(["open"]) == 1 and not opened


def test_pairing_needs_the_owner(hud, owner):
    cfg = dict(config.DEFAULTS, remote_companion_enabled=True)
    with pytest.raises(PermissionError):
        companion.create_pairing_code(cfg, owner_passphrase="wrong passphrase")
    hud.app.cfg["remote_companion_enabled"] = True
    key = page_key(hud, hud.open_url())
    headers = {"X-Jarvis-Key": key, "Content-Type": "application/json"}
    assert call(hud.port, "POST", "/api/companion", headers, json.dumps({"action": "pair_code"}))[0] == 403
    status, text = call(hud.port, "POST", "/api/companion", headers, json.dumps({"action": "pair_code", "owner_passphrase": owner[0]}))
    assert status == 200 and owner[0] not in text


@pytest.fixture
def terminal(monkeypatch):
    def answer(hidden=(), shown=()):
        hidden, shown = iter(hidden), iter(shown)
        monkeypatch.setattr(main, "_at_terminal", lambda: True)
        monkeypatch.setattr(main.getpass, "getpass", lambda prompt="": next(hidden))
        monkeypatch.setattr("builtins.input", lambda prompt="": next(shown))
    return answer


def test_connect_credentials_are_saved_without_turning_anything_on(owner, terminal, capsys):
    secret = "synthetic-token-value"
    before = config.load()
    terminal([OWNER_PASSPHRASE, secret], ["1234567890"])
    assert main.main(["connect-credentials", "whatsapp_cloud"]) == 0
    assert secure.get_secret("whatsapp_cloud_token") == secret
    assert config.load() == before and not before["connect_external_enabled"]
    assert main.main(["connect-credentials"]) == 0
    out = capsys.readouterr().out
    assert "whatsapp_cloud: saved" in out and "telegram_bot: not saved" in out
    assert secret not in out + secure.AUDIT_PATH.read_text(encoding="utf-8")
    terminal([OWNER_PASSPHRASE])
    assert main.main(["connect-credentials", "whatsapp_cloud", "--remove"]) == 0
    assert not secure.has_secret("whatsapp_cloud_token") and not secure.has_secret("whatsapp_phone_number_id")


def test_connect_credentials_refuse_a_wrong_owner_bad_values_and_no_terminal(owner, terminal, monkeypatch, capsys):
    terminal(["wrong passphrase", "token"], ["1234567890"])
    assert main.main(["connect-credentials", "whatsapp_cloud"]) == 1
    terminal([OWNER_PASSPHRASE, "token"], ["not a number"])
    assert main.main(["connect-credentials", "whatsapp_cloud"]) == 1
    monkeypatch.setattr(main, "_at_terminal", lambda: False)
    assert main.main(["connect-credentials", "telegram_bot"]) == 1
    assert secure.secrets_status() == "empty"
