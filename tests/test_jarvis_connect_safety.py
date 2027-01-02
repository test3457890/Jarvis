"""Regression tests for JARVIS Connect approval, spending, retries, and privacy.

Every provider is mocked. No test opens a network connection or sends a real message.
"""
from __future__ import annotations

import hashlib
import io
import itertools
import json
import multiprocessing
import re
import smtplib
import socket
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from jarvis import config, net, notifications, secure

PASS = "synthetic owner passphrase"  # Set up by the `owner` fixture.
SMS = "authorized_sms"
DEST = "+15550108888"
SECRETS = {
    "twilio_account_sid": "AC" + "a" * 32,
    "twilio_auth_token": "synthetic-auth-token",
    "twilio_from_number": "+15550100001",
    "whatsapp_cloud_token": "synthetic-wa-token",
    "whatsapp_phone_number_id": "123456789012",
    "telegram_bot_token": "synthetic-telegram-token",
    "ntfy_access_token": "synthetic-ntfy-token",
    "smtp_user": "owner@example.test",
    "smtp_password": "synthetic-smtp-password",
}
DESTINATIONS = {
    SMS: DEST,
    "whatsapp_cloud": DEST,
    "telegram_bot": "112233445",
    "ntfy_authenticated": "https://ntfy.example.test/private_topic_998877",
    "approved_email": "owner@example.test",
}


class _Reply:
    def __init__(self, data):
        self._data = data if isinstance(data, bytes) else json.dumps(data).encode()

    def read(self, _n=-1):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


GOOD = {"ok": True, "sid": "SM_synthetic", "messages": [{"id": "wamid.synthetic"}]}


class Transport:
    """Counts requests and plays back a chosen outcome: a reply, or an exception to raise."""

    def __init__(self):
        self.sent: list[str] = []
        self.outcome = GOOD
        self.lock = threading.Lock()

    def http(self, req, _cfg, **_k):
        return self._go(urllib.parse.unquote_plus(req.data.decode()) + json.dumps(dict(req.headers)))

    def smtp(self, _cfg, _dest, title, body):
        self._go(title + body)

    def _go(self, text):
        with self.lock:
            self.sent.append(text)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return _Reply(self.outcome)


@pytest.fixture
def rig(isolated_app, tmp_path, owner):
    cfg = isolated_app[0]
    cfg.update(
        allow_internet_tools=True,
        connect_external_enabled=True,
        connect_enabled_providers={p: True for p in DESTINATIONS},
        connect_monthly_budget_usd={SMS: 1.0, "whatsapp_cloud": 1.0},
        connect_ntfy_server_url="https://ntfy.example.test",
    )
    return Rig(cfg, tmp_path / "notifications.db")


class Rig:
    def __init__(self, cfg, path: Path):
        self.cfg, self.path, self.secrets, self.net = cfg, path, dict(SECRETS), Transport()
        self.local: list[dict] = []
        self.gw = self.gateway()

    def gateway(self):
        return notifications.NotificationGateway(
            self.path, secret_getter=lambda k, d="": self.secrets.get(k, d),
            http_opener=self.net.http, smtp_sender=self.net.smtp, local_sink=self.local.append,
        )

    def paired(self, provider=SMS, **kw):
        r = self.gw.register_recipient(self.cfg, provider=provider, label="Owner",
                                       destination=DESTINATIONS[provider], owner_passphrase=PASS, **kw)
        self.gw.verify_recipient(self.cfg, r["id"], r["verification_code"])
        return r["id"]

    def test_send(self, rid, provider=SMS, **kw):
        before = len(self.net.sent)
        res = self.gw.send_notification(self.cfg, assistant="jarvis", priority="normal", title="x", body="y",
                                        provider=provider, recipient_id=rid, is_test=True,
                                        **{"manual_approval": True, **kw})
        return re.search(r"Test code ([A-Z2-9]{4}-[A-Z2-9]{4})", self.net.sent[before]).group(1), res

    def approved(self, provider=SMS, **kw):
        rid = self.paired(provider, **kw)
        self.gw.confirm_live_test(self.cfg, rid, self.test_send(rid, provider)[0])
        self.net.sent.clear()
        return rid

    def send(self, rid, provider=SMS, title="Alert", body="Open JARVIS to review.", gw=None, **kw):
        return (gw or self.gw).send_notification(self.cfg, assistant="sentinel", priority="high", title=title,
                                                 body=body, provider=provider, recipient_id=rid, **kw)

    def spent(self, provider=SMS):
        return round(self.gw._monthly_spend(provider)[0], 4)

    def stored(self) -> str:
        """Everything on disk: database, journal, and activity log."""
        out = b"".join(p.read_bytes() for p in self.path.parent.glob("notifications.db*") if p.suffix != ".db-shm")
        if secure.AUDIT_PATH.exists():
            out += secure.AUDIT_PATH.read_bytes()
        return out.decode("latin-1")


# --- Live test approval ----------------------------------------------------

@pytest.mark.parametrize("provider", list(DESTINATIONS))
def test_ordinary_message_needs_a_confirmed_live_test(rig, provider):
    rid = rig.paired(provider)
    with pytest.raises(notifications.LiveTestRequiredError):
        rig.send(rid, provider)
    assert rig.net.sent == []

    # The provider accepting a test is not enough. The owner must confirm the code that arrived.
    code, result = rig.test_send(rid, provider)
    assert result["status"] in ("accepted", "delivered")
    with pytest.raises(notifications.LiveTestRequiredError):
        rig.send(rid, provider)
    assert code not in json.dumps(result) + rig.stored() + json.dumps(rig.gw.dashboard_state(rig.cfg))

    rig.gw.confirm_live_test(rig.cfg, rid, code)
    assert rig.send(rid, provider)["status"] in ("accepted", "delivered")


@pytest.mark.parametrize("approval", [False, "true", 1, None])
def test_live_test_needs_explicit_owner_approval(rig, approval):
    rid = rig.paired()
    with pytest.raises(PermissionError, match="manual owner approval"):
        rig.gw.send_notification(rig.cfg, assistant="jarvis", priority="normal", title="x", body="y", provider=SMS,
                                 recipient_id=rid, is_test=True, manual_approval=approval)
    assert rig.net.sent == []


def test_live_test_code_expires_and_limits_guesses(rig):
    rid = rig.paired()
    code, _ = rig.test_send(rid)
    with pytest.raises(PermissionError, match="Send a new live test"):
        rig.gw.confirm_live_test(rig.cfg, rid, code, now=time.time() + notifications.LIVE_TEST_CODE_TTL_SECONDS + 5)
    wrong = "AAAA-AAAA"
    for _ in range(notifications.LIVE_TEST_MAX_CODE_ATTEMPTS):
        with pytest.raises(PermissionError, match="does not match"):
            rig.gw.confirm_live_test(rig.cfg, rid, wrong)
    with pytest.raises(PermissionError, match="Send a new live test"):
        rig.gw.confirm_live_test(rig.cfg, rid, code)
    with pytest.raises(notifications.LiveTestRequiredError):
        rig.send(rid)


def _set_secret(name, value):
    return lambda rig, _rid: rig.secrets.update({name: value})


def _set_cfg(name, value):
    return lambda rig, _rid: rig.cfg.update({name: value})


def _set_row(column, value):
    def change(rig, rid):
        stored = secure.protect(value) if column == "destination" else value
        rig.gw._db.execute(f"UPDATE verified_recipients SET {column}=? WHERE id=?", (stored, rid))
        rig.gw._db.commit()
    return change


@pytest.mark.parametrize("provider, change, restore", [
    (SMS, _set_secret("twilio_auth_token", "rotated"), _set_secret("twilio_auth_token", SECRETS["twilio_auth_token"])),
    (SMS, _set_secret("twilio_account_sid", "AC" + "b" * 32), None),
    (SMS, _set_secret("twilio_from_number", "+15550100002"), None),
    (SMS, _set_row("destination", "+15550107777"), _set_row("destination", DEST)),
    ("whatsapp_cloud", _set_secret("whatsapp_cloud_token", "rotated"), None),
    ("whatsapp_cloud", _set_secret("whatsapp_phone_number_id", "999999999999"), None),
    ("whatsapp_cloud", _set_cfg("connect_whatsapp_template", "other_template"), None),
    ("whatsapp_cloud", _set_row("metadata_json", '{"template_name": "other_template"}'), None),
    ("telegram_bot", _set_secret("telegram_bot_token", "rotated"), None),
    ("ntfy_authenticated", _set_secret("ntfy_access_token", "rotated"), None),
    ("ntfy_authenticated", _set_cfg("connect_ntfy_server_url", "https://other.example.test"), None),
    ("approved_email", _set_secret("smtp_password", "rotated"), None),
    ("approved_email", _set_secret("smtp_user", "other@example.test"), None),
    ("approved_email", _set_secret("smtp_host", "smtp.example.test"), None),
])
def test_changed_recipient_or_provider_settings_void_approval(rig, provider, change, restore):
    rid = rig.approved(provider)
    assert rig.gw.list_recipients(rig.cfg)[0]["live_test_succeeded"] is True
    change(rig, rid)
    with pytest.raises(notifications.LiveTestRequiredError):
        rig.send(rid, provider)
    assert rig.net.sent == []
    assert rig.gw.list_recipients(rig.cfg)[0]["live_test_succeeded"] is False
    state = {p["id"]: p for p in rig.gw.dashboard_state(rig.cfg)["providers"]}
    assert state[provider]["live_test_verified"] is False
    if restore:  # the exact tested setup is still the tested setup
        restore(rig, rid)
        assert rig.send(rid, provider)["status"] == "accepted"


def test_settings_changed_between_test_and_confirmation(rig):
    rid = rig.paired()
    code, _ = rig.test_send(rid)
    rig.secrets["twilio_auth_token"] = "rotated"
    with pytest.raises(PermissionError, match="Settings changed"):
        rig.gw.confirm_live_test(rig.cfg, rid, code)


def test_old_database_approval_is_not_trusted(rig):
    """A flag saved by the earlier version carries no proof of which settings were tested."""
    rig.gw.close()
    for p in rig.path.parent.glob("notifications.db*"):
        p.unlink()
    db = sqlite3.connect(rig.path)
    db.execute("""CREATE TABLE verified_recipients (id TEXT PRIMARY KEY, provider TEXT NOT NULL, label TEXT NOT NULL,
        destination TEXT NOT NULL, masked_destination TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}',
        owner_approved INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0,
        verification_code_hash TEXT NOT NULL DEFAULT '', live_test_succeeded INTEGER NOT NULL DEFAULT 0,
        revoked INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, verified_at TEXT)""")
    db.execute("INSERT INTO verified_recipients VALUES ('old','authorized_sms','Owner',?,'x','{}',1,1,'',1,0,'now','now')", (DEST,))
    db.commit()
    db.close()
    rig.gw = rig.gateway()
    with pytest.raises(notifications.LiveTestRequiredError):
        rig.send("old")
    assert rig.net.sent == []


def test_revoked_recipient_cannot_use_a_waiting_code(rig):
    rid = rig.paired()
    code, _ = rig.test_send(rid)
    rig.gw.revoke_recipient(rid)
    with pytest.raises(PermissionError, match="revoked"):
        rig.gw.confirm_live_test(rig.cfg, rid, code)


# --- Atomic budget ---------------------------------------------------------

def _run_together(jobs):
    barrier, results = threading.Barrier(len(jobs)), []

    def work(job):
        barrier.wait()
        try:
            results.append(job()["status"])
        except notifications.SpendingLimitExceededError:
            results.append("over_budget")

    threads = [threading.Thread(target=work, args=(j,)) for j in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(results)


@pytest.mark.parametrize("separate_gateways", [False, True])
def test_simultaneous_sends_cannot_exceed_budget(rig, separate_gateways):
    rid = rig.approved()
    rig.cfg["connect_monthly_budget_usd"][SMS] = rig.spent() + 0.025  # room for two at $0.012
    gateways = [rig.gateway() if separate_gateways else rig.gw for _ in range(8)]
    fast = rig.net.http

    def slow(*a, **k):
        time.sleep(0.15)
        return fast(*a, **k)

    def slow_read(read):
        def wrapped(*a):
            value = read(*a)
            time.sleep(0.05)  # widen the gap between reading and charging the budget
            return value
        return wrapped

    for gw in set(gateways):
        gw._http_opener = slow
        gw._monthly_spend = slow_read(gw._monthly_spend)
    results = _run_together([lambda i=i, gw=gw: rig.send(rid, title=f"Alert {i}", gw=gw) for i, gw in enumerate(gateways)])
    assert results == ["accepted"] * 2 + ["over_budget"] * 6
    assert len(rig.net.sent) == 2
    assert rig.spent() <= rig.cfg["connect_monthly_budget_usd"][SMS]


def _reserve_in_process(path, start, out):
    gw = notifications.NotificationGateway(Path(path), secret_getter=lambda _k, d="": d, local_sink=lambda _p: None)
    start.wait()
    won = 0
    for _ in range(5):
        try:
            with gw._transaction():
                gw._reserve_spend({"connect_monthly_budget_usd": {SMS: 0.05}}, SMS, 0.012, 1_750_000_000.0)
            won += 1
        except notifications.SpendingLimitExceededError:
            pass
    out.put(won)


def test_separate_processes_share_one_budget(tmp_path):
    path = tmp_path / "notifications.db"
    notifications.NotificationGateway(path, secret_getter=lambda _k, d="": d, local_sink=lambda _p: None).close()
    ctx = multiprocessing.get_context("spawn")
    start, out = ctx.Event(), ctx.Queue()
    procs = [ctx.Process(target=_reserve_in_process, args=(str(path), start, out)) for _ in range(3)]
    for p in procs:
        p.start()
    start.set()
    assert sum(out.get(timeout=60) for _ in procs) == 4  # 4 x $0.012 fits in $0.05
    for p in procs:
        p.join(timeout=30)


def test_simultaneous_identical_alerts_send_once(rig):
    rid = rig.approved()
    results = _run_together([lambda: rig.send(rid)] * 6)
    assert results == ["accepted"] + ["suppressed_duplicate"] * 5
    assert len(rig.net.sent) == 1


def test_simultaneous_sends_respect_hourly_limit(rig):
    rid = rig.approved()  # the live test used one of the three
    rig.cfg["connect_rate_limit_per_hour"] = 3
    sent = []

    def job(i):
        try:
            sent.append(rig.send(rid, title=f"Alert {i}")["status"])
        except PermissionError as exc:
            assert "Rate limit" in str(exc)

    threads = [threading.Thread(target=job, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(sent) == len(rig.net.sent) == 2


@pytest.mark.parametrize("budget", [float("nan"), float("inf"), -1, "abc", None, "nan", {}])
def test_malformed_budget_blocks_paid_sends(rig, budget):
    rid = rig.approved()
    rig.cfg["connect_monthly_budget_usd"][SMS] = budget
    with pytest.raises(notifications.SpendingLimitExceededError):
        rig.send(rid)
    assert rig.net.sent == []
    rig.gw.dashboard_state(rig.cfg)


@pytest.mark.parametrize("number", ["+447700900123", "+18765550123"])
def test_unknown_country_price_is_refused(rig, number):
    r = rig.gw.register_recipient(rig.cfg, provider=SMS, label="Abroad", destination=number, owner_passphrase=PASS)
    rig.gw.verify_recipient(rig.cfg, r["id"], r["verification_code"])
    with pytest.raises(PermissionError, match="price"):
        rig.test_send(r["id"])
    assert rig.net.sent == [] and rig.spent() == 0
    rig.cfg["connect_cost_per_message_usd"] = {SMS: 0.25}
    rig.test_send(r["id"])
    assert rig.spent() == 0.25


def all_messages():
    """Every message that an outside service could ever get."""
    for event, template in notifications.EXTERNAL_TEMPLATES.items():
        names = list(template.fields)
        for combination in itertools.product(*template.fields.values()):
            for assistant in ([template.assistant] if template.assistant else notifications.ASSISTANTS):
                for priority in notifications._PRIORITY_WORDS:
                    yield notifications.render_external(assistant, priority, event, dict(zip(names, combination)))


def test_every_message_is_one_plain_paid_segment():
    messages = set(all_messages())
    assert len(messages) > 100
    for message in messages:
        text = f"JARVIS: {message.title} - {message.body}"
        assert text.isascii() and "{" not in text and "\n" not in text
        assert len(text) <= 160


# --- Retries and unclear provider replies ----------------------------------

def _http_error(code):
    return urllib.error.HTTPError("https://api.twilio.com/x", code, "error", {}, io.BytesIO(b""))


@pytest.mark.parametrize("outcome", [
    socket.timeout("timed out"),
    urllib.error.URLError(TimeoutError("timed out")),
    ConnectionResetError("reset"),
    _http_error(500), _http_error(502), _http_error(503), _http_error(504), _http_error(408),
    b"not json", b"", b"[]", b"null", {}, {"status": "ok"},
    RuntimeError("unexpected"),
], ids=str)
def test_unclear_result_is_never_resent_and_stays_charged(rig, outcome):
    rid = rig.approved()
    before = rig.spent()
    rig.net.outcome = outcome
    res = rig.send(rid)
    assert (res["status"], res["attempts"], res["cost_usd"]) == ("unverified", 1, 0.012)
    assert len(rig.net.sent) == 1
    assert rig.spent() == round(before + 0.012, 4)
    # The same alert is not sent again while it may still arrive.
    rig.net.outcome = GOOD
    assert rig.send(rid)["status"] == "suppressed_duplicate"
    assert len(rig.net.sent) == 1


@pytest.mark.parametrize("outcome, attempts", [
    (urllib.error.URLError(ConnectionRefusedError("refused")), 3),
    (urllib.error.URLError(socket.gaierror("no such host")), 3),
    (urllib.error.URLError(ssl.SSLCertVerificationError("bad certificate")), 1),
    (_http_error(400), 1), (_http_error(401), 1), (_http_error(429), 1),
    (net.NetworkBlockedError("not on allowlist"), 1),
], ids=str)
def test_certain_failure_returns_the_reserved_money(rig, outcome, attempts):
    rid = rig.approved()
    before = rig.spent()
    rig.net.outcome = outcome
    res = rig.send(rid)
    assert (res["status"], res["attempts"], res["cost_usd"]) == ("failed", attempts, 0.0)
    assert len(rig.net.sent) == attempts
    assert rig.spent() == before


def test_retry_that_connects_is_charged_once(rig):
    rid = rig.approved()
    before, calls = rig.spent(), []

    def second_time(*_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        return _Reply(GOOD)

    rig.gw._http_opener = second_time
    res = rig.send(rid)
    assert (res["status"], res["attempts"]) == ("accepted", 2)
    assert rig.spent() == round(before + 0.012, 4)


@pytest.mark.parametrize("error, status", [
    (smtplib.SMTPRecipientsRefused({}), "failed"),
    (smtplib.SMTPDataError(550, b"refused"), "failed"),
    (smtplib.SMTPServerDisconnected("closed"), "unverified"),
    (TimeoutError("timed out"), "unverified"),
])
def test_email_failures_are_sent_once(rig, error, status):
    rid = rig.approved("approved_email")
    rig.net.outcome = error
    res = rig.send(rid, "approved_email")
    assert (res["status"], len(rig.net.sent)) == (status, 1)


def test_interrupted_send_is_kept_as_possibly_delivered(rig):
    rid = rig.approved()
    before = rig.spent()
    rig.net.outcome = None

    def stop(*_a, **_k):
        raise KeyboardInterrupt

    rig.gw._http_opener = stop
    with pytest.raises(KeyboardInterrupt):
        rig.send(rid)
    assert rig.gw.delivery_history(1)[0]["status"] == "queued"
    rig.gw._db.execute("UPDATE delivery_history SET ts = ts - 3600 WHERE status='queued'")
    rig.gw._db.commit()
    rig.gw.close()
    rig.gw = rig.gateway()
    assert "queued" not in {h["status"] for h in rig.gw.delivery_history()}
    assert rig.spent() == round(before + 0.012, 4)


# --- Privacy ---------------------------------------------------------------

SECRET_TEXT = {
    "ssn": "SSN 900-00-0000",
    "password": "password is hunter2Synthetic",
    "full-width password": "ｐａｓｓｗｏｒｄ＝hunter2Synthetic",
    "zero-width ssn": "900-00\u200b-0000",
    "amex": "card 378282246310005",
    "card with odd grouping": "card 4111 111111 111111",
    "slack token": "-".join(["xoxb", "1" * 12, "abcdefSynthetic"]),  # joined here so no token-like text is committed
    "telegram token": "123456789:" + "A" * 35,
}
LEAKS = ("900-00-0000", "hunter2Synthetic", "378282246310005", "111111 111111", "abcdefSynthetic", "A" * 35)


@pytest.mark.parametrize("field", ["title", "body"])
@pytest.mark.parametrize("name", list(SECRET_TEXT))
def test_secrets_never_reach_storage_logs_results_or_providers(rig, name, field):
    """Covers every way a notification can end, including the early returns."""
    rid = rig.approved("telegram_bot")
    text = {"title": "Alert", "body": "Details"} | {field: SECRET_TEXT[name]}
    quiet = {"connect_quiet_hours_enabled": True, "connect_quiet_hours": [22, 7]}
    runs = [
        ("muted assistant", {"connect_enabled_assistants": {"sentinel": False}}, {}),
        ("quiet hours", quiet, {"hour_override": 23}),
        ("sent", {}, {}),
        ("duplicate", {}, {}),
    ]
    out = []
    for provider in ("telegram_bot", "local_desktop"):
        for _label, settings, kw in runs:
            before = dict(rig.cfg)
            rig.cfg.update(settings)
            out.append(rig.send(rid, provider, **text, **kw))
            rig.cfg.clear()
            rig.cfg.update(before)
    out.append(rig.gw.send_notification(rig.cfg, assistant="sentinel", priority="silent_log", **text))
    assert {r["status"] for r in out} == {"blocked_policy", "deferred_quiet_hours", "delivered", "suppressed_duplicate"}
    seen = json.dumps(out, ensure_ascii=False) + "".join(rig.net.sent) + json.dumps(rig.local, ensure_ascii=False) + rig.stored()
    for leak in LEAKS:
        assert leak not in seen


@pytest.mark.parametrize("provider", ["telegram_bot", "local_desktop"])
def test_secret_across_the_length_limit_is_still_found(rig, provider):
    rid = rig.approved("telegram_bot")
    for pad in (110, 230, 290, 990):
        res = rig.send(rid, provider, title=f"Alert {pad}", body="x" * pad + " AKIAIOSFODNN7EXAMPLE")
        assert res["redacted"] is True
    assert "AKIAIOSF" not in rig.stored() + "".join(rig.net.sent)


PRIVATE = "Dr. Rivera moved the appointment, balance is $48,210.55"


@pytest.mark.parametrize("provider", list(DESTINATIONS))
def test_written_text_never_leaves_this_computer(rig, provider):
    """No filter decides what is private. The words an assistant writes are simply not sent."""
    rid = rig.approved(provider)
    result = rig.send(rid, provider, title=PRIVATE, body=PRIVATE)
    assert len(rig.net.sent) == 1
    for word in ("Rivera", "appointment", "48,210"):
        assert word not in rig.net.sent[0]
    assert "Sentinel has a high priority notice for you." in rig.net.sent[0]
    # The owner can see both the local text and exactly what was sent.
    history = rig.gw.delivery_history(1)[0]
    assert history["body"] == PRIVATE
    assert history["sent_text"] == result["sent_text"] == "Sentinel notice: Sentinel has a high priority notice for you. Open JARVIS on your computer."


@pytest.mark.parametrize("event, values", [
    ("anything", None), ("", None), (None, None), ({"review": 1}, None),
    ("review", {"note": PRIVATE}), ("hardware_warning", None), ("hardware_warning", {"part": PRIVATE}),
    ("hardware_warning", {"part": "battery", "note": PRIVATE}), ("hardware_warning", {"part": ["battery"]}),
    ("financial_review", None),  # belongs to Scrooge
])
def test_unapproved_message_is_refused(rig, event, values):
    rid = rig.approved()
    with pytest.raises(ValueError):
        rig.gw.send_notification(rig.cfg, assistant="pc_health", priority="high", title="x", body="y", event=event,
                                 values=values, provider=SMS, recipient_id=rid)
    assert rig.net.sent == []


@pytest.mark.parametrize("count", [-1, 100, True, 5.0, "5", "5 at 3pm", None])
def test_message_number_must_be_a_small_whole_number(count):
    with pytest.raises(ValueError):
        notifications.render_external("jarvis", "normal", "daily_summary", {"count": count})


def test_look_alike_text_class_is_refused():
    class Sneaky(str):
        def __format__(self, _spec):
            return PRIVATE

    with pytest.raises(ValueError):
        notifications.render_external("pc_health", "high", "hardware_warning", {"part": Sneaky("battery")})


@pytest.mark.parametrize("provider", list(DESTINATIONS))
def test_adapters_accept_only_an_approved_message(rig, provider):
    with pytest.raises(notifications.NotificationError, match="Only approved messages"):
        rig.gw._deliver(provider, rig.cfg, {}, DESTINATIONS[provider], "free text", "normal")
    assert rig.net.sent == []


def test_ordinary_text_is_kept_locally():
    for text in ("GPU reached 80C at 14:05", "Order 1234567890123 shipped", "Backup took 12 minutes",
                 "Reset your password soon", "Build 2027.01.02-1830 passed"):
        assert notifications.sanitize_local_notification("Update", text)["body"] == text


# --- Provider errors that repeat the message -------------------------------

def _echo_http(text):
    return urllib.error.HTTPError(f"https://api.test/{text}", 400, text, {"X": text}, io.BytesIO(text.encode()))


ECHOES = {
    "refused with the message": _echo_http,
    "server error with the message": lambda t: urllib.error.HTTPError("https://api.test", 500, t, {}, io.BytesIO(t.encode())),
    "connection error": lambda t: urllib.error.URLError(t),
    "connection refused": lambda t: urllib.error.URLError(ConnectionRefusedError(t)),
    "unexpected exception": RuntimeError,
    "allowlist": net.NetworkBlockedError,
    "permission": PermissionError,
    "email refused": lambda t: smtplib.SMTPDataError(550, t.encode()),
    "email sign-in": lambda t: smtplib.SMTPAuthenticationError(535, t.encode()),
    "reply that is not JSON": lambda t: t.encode(),
    "JSON error": lambda t: {"ok": False, "error": t, "description": t, "message": t, "status": t},
    "accepted reply": lambda t: {"ok": True, "sid": t, "messages": [{"id": t}], "id": t, "description": t},
}


@pytest.mark.parametrize("provider", list(DESTINATIONS))
@pytest.mark.parametrize("kind", list(ECHOES))
def test_provider_that_repeats_the_message_cannot_leak_it(rig, provider, kind, capsys, caplog):
    """A provider's answer can hold the live-test code, a credential, or the address. None of it is kept."""
    rid = rig.paired(provider)
    seen = []

    def echo(text):
        seen.append(text)
        outcome = ECHOES[kind](f"rejected: {text} {' '.join(SECRETS.values())} {DESTINATIONS[provider]}")
        if isinstance(outcome, Exception):
            raise outcome
        return _Reply(outcome)

    rig.gw._http_opener = lambda req, _cfg, **_k: echo(urllib.parse.unquote_plus(req.data.decode()) + json.dumps(dict(req.headers)))
    rig.gw._smtp_sender = lambda _cfg, _dest, title, body: echo(title + body)
    result = rig.gw.send_notification(rig.cfg, assistant="jarvis", priority="normal", title="x", body="y", provider=provider,
                                      recipient_id=rid, is_test=True, manual_approval=True)
    code = re.search(r"Test code ([A-Z2-9]{4}-[A-Z2-9]{4})", seen[0]).group(1)
    shown = [json.dumps(result), json.dumps(rig.gw.dashboard_state(rig.cfg)), rig.stored(), *capsys.readouterr(), caplog.text]
    for private in (code, code.replace("-", ""), "rejected:", *SECRETS.values(), DESTINATIONS[provider]):
        for place in shown:
            assert private not in place
    with pytest.raises(notifications.LiveTestRequiredError):
        rig.send(rid, provider)


def test_live_test_code_cannot_be_found_from_the_database(rig):
    """The code is kept as a slow salted hash, and typing it in lower case or without the hyphen works."""
    rid = rig.paired()
    code, _ = rig.test_send(rid)
    row = rig.gw._db.execute("SELECT * FROM verified_recipients WHERE id=?", (rid,)).fetchone()
    for spelling in (code, code.replace("-", ""), code.lower()):
        assert spelling not in json.dumps(row)
        for value in row:
            assert hashlib.sha256(spelling.encode()).hexdigest() != value
    assert rig.gw.confirm_live_test(rig.cfg, rid, " " + code.lower().replace("-", "") + " ")["live_test_succeeded"] is True


# --- Who may add a recipient, and how it is stored -------------------------

@pytest.mark.parametrize("passphrase", ["", "true", "wrong passphrase here"])
def test_outside_recipient_needs_the_owner_passphrase(rig, passphrase):
    with pytest.raises(PermissionError):
        rig.gw.register_recipient(rig.cfg, provider=SMS, label="Other", destination="+15550103333", owner_passphrase=passphrase)
    assert rig.gw.list_recipients(rig.cfg) == []


@pytest.mark.parametrize("provider", list(DESTINATIONS))
def test_address_is_encrypted_on_disk_and_removed_on_revoke(rig, provider):
    rid = rig.approved(provider)
    rig.send(rid, provider)
    assert DESTINATIONS[provider] not in rig.stored() + json.dumps(rig.gw.dashboard_state(rig.cfg))
    rig.gw.revoke_recipient(rid)
    assert rig.gw._db.execute("SELECT destination FROM verified_recipients").fetchone() == ("",)


def test_address_that_cannot_be_decrypted_is_not_used(rig):
    rid = rig.approved()
    rig.gw._db.execute("UPDATE verified_recipients SET destination='dpapi:AAAA'")
    rig.gw._db.commit()
    with pytest.raises(PermissionError, match="decrypt"):
        rig.send(rid)
    assert rig.net.sent == []
    assert rig.gw.list_recipients(rig.cfg)[0]["live_test_succeeded"] is False


@pytest.mark.parametrize("can_encrypt", [True, False])
def test_old_plain_address_is_encrypted_or_removed(rig, monkeypatch, can_encrypt):
    rid = rig.approved()
    rig.gw._db.execute("UPDATE verified_recipients SET destination=?", (DEST,))
    rig.gw._db.commit()
    rig.gw.close()
    if not can_encrypt:
        def unavailable(*_a, **_k):
            raise OSError("not available")
        monkeypatch.setattr(secure, "_dpapi", unavailable)
    rig.gw = rig.gateway()
    stored, revoked = rig.gw._db.execute("SELECT destination, revoked FROM verified_recipients WHERE id=?", (rid,)).fetchone()
    rig.gw.close()
    assert DEST not in stored + rig.stored()
    if can_encrypt:
        assert secure.unprotect(stored) == DEST and not revoked
    else:
        assert stored == "" and revoked


def test_unreadable_credentials_block_sending(rig):
    """Encrypted storage that cannot be opened must not look like an empty setup."""
    rid = rig.approved()

    def unreadable(_name, _default=""):
        raise secure.SecretsUnreadableError("unreadable")

    rig.gw._get_secret = unreadable
    with pytest.raises(PermissionError):
        rig.send(rid)
    assert rig.net.sent == []
    rig.gw.dashboard_state(rig.cfg)


def test_stored_approval_does_not_contain_credentials(rig):
    for provider in DESTINATIONS:
        rig.approved(provider)
    data = rig.stored()
    for name in ("twilio_auth_token", "whatsapp_cloud_token", "telegram_bot_token", "ntfy_access_token", "smtp_password"):
        assert SECRETS[name] not in data


def test_price_default_is_empty():
    assert config.DEFAULTS["connect_cost_per_message_usd"] == {}
