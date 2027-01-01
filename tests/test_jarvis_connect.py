"""Verification Tests for JARVIS Connect: Secure Remote Notifications.

Uses EXCLUSIVELY mocked providers and synthetic/fictional destinations.
Never transmits real external notifications during CI.
"""
from __future__ import annotations

import io
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from jarvis import (
    alignment,
    config,
    domains,
    net,
    notifications,
    providers,
    safety_guardrail,
    scrooge,
    sentinel,
    webui,
)
from jarvis.__main__ import App

PASS = "synthetic owner passphrase"  # Set up by the `owner` fixture.


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self, _n: int = -1) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _make_gateway(tmp_path: Path, secrets_map: dict[str, str] | None = None, http_opener=None, smtp_sender=None):
    sec = dict(secrets_map or {})
    local_events: list[dict] = []
    gw = notifications.NotificationGateway(
        tmp_path / "notifications.db",
        secret_getter=lambda k, d="": sec.get(k, d),
        http_opener=http_opener,
        smtp_sender=smtp_sender,
        local_sink=local_events.append,
    )
    return gw, local_events


def _approve(gw, cfg, rid: str) -> None:
    """Complete a live test through mocked transports, reading the code from the outgoing message."""
    http, smtp, seen = gw._http_opener, gw._smtp_sender, []

    def _capture(req, *_a, **_k):
        seen.append(urllib.parse.unquote_plus(req.data.decode()) + str(req.headers))
        return _FakeHTTPResponse({"ok": True, "sid": "SM_test", "messages": [{"id": "wamid.test"}]})

    gw._http_opener = _capture
    gw._smtp_sender = lambda _c, _d, title, body: seen.append(title + body)
    row = gw._db.execute("SELECT provider FROM verified_recipients WHERE id=?", (rid,)).fetchone()
    try:
        result = gw.send_notification(cfg, assistant="jarvis", priority="normal", title="t", body="b", provider=row[0],
                                      recipient_id=rid, is_test=True, manual_approval=True)
    finally:
        gw._http_opener, gw._smtp_sender = http, smtp
    code = re.search(r"Test code ([A-Z2-9]{4}-[A-Z2-9]{4})", seen[0]).group(1)
    assert code not in json.dumps(result)
    assert gw.confirm_live_test(cfg, rid, code)["live_test_succeeded"] is True


# ---------------------------------------------------------------------------
# 1. Defaults, Local Notifications & Shared Gateway Across All 7 Assistants
# ---------------------------------------------------------------------------

def test_defaults_local_only_and_all_seven_assistants_share_gateway(isolated_app, tmp_path):
    cfg, _, _, _ = isolated_app
    assert config.DEFAULTS["connect_external_enabled"] is False
    assert config.DEFAULTS["connect_default_provider"] == "local_desktop"
    assert config.DEFAULTS["connect_monthly_budget_usd"]["whatsapp_cloud"] == 0.0
    assert config.DEFAULTS["connect_monthly_budget_usd"]["authorized_sms"] == 0.0
    assert notifications.INBOUND_COMMANDS_ENABLED is False
    assert notifications.AUTO_PURCHASE_CREDITS is False
    assert notifications.AUTO_ACTIVATE_SUBSCRIPTIONS is False

    gw, local_events = _make_gateway(tmp_path)
    try:
        # All 7 required assistants route through the single shared gateway offline
        for asst in ("sentinel", "scrooge", "tuki", "watchdog", "pc_health", "jarvis", "arbiter"):
            res = gw.send_notification(
                cfg,
                assistant=asst,
                priority="normal",
                title=f"Update from {asst}",
                body=f"Routine status check from {asst}.",
            )
            assert res["status"] == "delivered"
            assert res["provider"] == "local_desktop"
        assert len(local_events) == 7

        # Silent logging records locally without triggering external delivery
        sil = gw.send_notification(
            cfg,
            assistant="watchdog",
            priority="silent_log",
            title="Heartbeat",
            body="Routine local health event.",
        )
        assert sil["status"] == "delivered" and sil["priority"] == "silent_log"
    finally:
        gw.close()


# ---------------------------------------------------------------------------
# 2. Unauthorized Recipients & Public Topics Blocked
# ---------------------------------------------------------------------------

def test_unauthorized_recipients_and_public_topics_blocked(isolated_app, tmp_path, owner):
    cfg, _, _, _ = isolated_app
    cfg.update(
        allow_internet_tools=True,
        connect_external_enabled=True,
        connect_enabled_providers={"telegram_bot": True, "ntfy_authenticated": True},
    )
    gw, _ = _make_gateway(
        tmp_path,
        secrets_map={"telegram_bot_token": "123456:SYNTHETIC_BOT_TOKEN", "ntfy_access_token": "tk_synthetic_ntfy"},
        http_opener=lambda *a, **k: _FakeHTTPResponse({"ok": True}),
    )
    try:
        # Public Telegram channel rejected
        with pytest.raises(PermissionError, match="Public Telegram"):
            gw.register_recipient(
                cfg,
                provider="telegram_bot",
                label="Public channel",
                destination="@public_broadcast",
                owner_passphrase=PASS,
            )

        # Public or weak ntfy topic rejected
        with pytest.raises(PermissionError, match="Publicly readable"):
            gw.register_recipient(
                cfg,
                provider="ntfy_authenticated",
                label="Public ntfy",
                destination="https://ntfy.example.test/my_private_topic_123456",
                owner_passphrase=PASS,
                metadata={"public_topic": True},
            )
        with pytest.raises(PermissionError, match="reserved, access-controlled"):
            gw.register_recipient(
                cfg,
                provider="ntfy_authenticated",
                label="Unreserved ntfy.sh",
                destination="https://ntfy.sh/my_private_topic_123456",
                owner_passphrase=PASS,
            )

        # Unapproved registration rejected
        with pytest.raises(PermissionError):
            gw.register_recipient(
                cfg,
                provider="telegram_bot",
                label="Unapproved",
                destination="987654321",
                owner_passphrase="",
            )

        # Registered but UNVERIFIED recipient is blocked
        reg = gw.register_recipient(
            cfg,
            provider="telegram_bot",
            label="Owner Telegram",
            destination="987654321",
            owner_passphrase=PASS,
        )
        with pytest.raises(PermissionError, match="unverified"):
            gw.send_notification(
                cfg,
                assistant="sentinel",
                priority="high",
                title="Alert",
                body="Check Sentinel.",
                provider="telegram_bot",
                recipient_id=reg["id"],
            )

        # Unknown recipient ID is blocked
        with pytest.raises(PermissionError, match="not registered"):
            gw.send_notification(
                cfg,
                assistant="sentinel",
                priority="high",
                title="Alert",
                body="Check Sentinel.",
                provider="telegram_bot",
                recipient_id="rcpt-nonexistent",
            )

        # Verify, send, then revoke -> revoked recipient is immediately blocked
        gw.verify_recipient(cfg, reg["id"], reg["verification_code"])
        _approve(gw, cfg, reg["id"])
        ok = gw.send_notification(
            cfg,
            assistant="sentinel",
            priority="high",
            title="Verified Alert",
            body="Open JARVIS to review.",
            provider="telegram_bot",
            recipient_id=reg["id"],
        )
        assert ok["status"] == "delivered"

        assert gw.revoke_recipient(reg["id"]) is True
        with pytest.raises(PermissionError, match="revoked"):
            gw.send_notification(
                cfg,
                assistant="sentinel",
                priority="high",
                title="After Revoke",
                body="Should fail.",
                provider="telegram_bot",
                recipient_id=reg["id"],
            )
    finally:
        gw.close()


# ---------------------------------------------------------------------------
# 3. Sensitive Information Redacted Before External Delivery
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("sensitive_body", [
    "Exposed SSN 900-00-0000 detected",
    "Leaked password=SyntheticSecret99!",
    "Found API key AKIAIOSFODNN7EXAMPLE in logs",
    "Bank account 123456789012 routing number 021000021",
    "Account balance: $48,210.55 in checking",
    "Medical record MRN: 882194 diagnosis: synthetic",
    "Confidential internal use only CAP personnel record",
    'Unredacted log dump {"action":"network_blocked","detail":{"host":"x"}}',
])
def test_sensitive_information_redacted_in_external_messages(isolated_app, tmp_path, owner, sensitive_body):
    cfg, _, _, _ = isolated_app
    cfg.update(
        allow_internet_tools=True,
        connect_external_enabled=True,
        connect_enabled_providers={"telegram_bot": True},
    )
    sent_payloads: list[dict] = []

    def _mock_open(req, _cfg, **_kwargs):
        sent_payloads.append(json.loads(req.data.decode("utf-8")))
        return _FakeHTTPResponse({"ok": True})

    gw, _ = _make_gateway(
        tmp_path,
        secrets_map={"telegram_bot_token": "123456:SYNTHETIC_BOT_TOKEN"},
        http_opener=_mock_open,
    )
    try:
        reg = gw.register_recipient(cfg, provider="telegram_bot", label="Owner", destination="112233445", owner_passphrase=PASS)
        gw.verify_recipient(cfg, reg["id"], reg["verification_code"])
        _approve(gw, cfg, reg["id"])
        res = gw.send_notification(
            cfg,
            assistant="sentinel",
            priority="critical",
            title="Security Event",
            body=sensitive_body,
            provider="telegram_bot",
            recipient_id=reg["id"],
        )
        assert res["sent_text"].startswith("Sentinel notice: ")
        assert len(sent_payloads) == 1
        assert sent_payloads[0]["text"] == "Sentinel notice\n\nSentinel has a critical notice for you. Open JARVIS on your computer."
    finally:
        gw.close()


# ---------------------------------------------------------------------------
# 4. Offline Mode, Lockdown, Deduplication & Quiet Hours
# ---------------------------------------------------------------------------

def test_offline_lockdown_dedup_and_quiet_hours(isolated_app, tmp_path, owner):
    cfg, _, _, _ = isolated_app
    cfg.update(
        allow_internet_tools=False,
        connect_external_enabled=True,
        connect_enabled_providers={"telegram_bot": True},
    )
    gw, _ = _make_gateway(
        tmp_path,
        secrets_map={"telegram_bot_token": "123456:SYNTHETIC_BOT_TOKEN"},
        http_opener=lambda *a, **k: _FakeHTTPResponse({"ok": True}),
    )
    try:
        reg = gw.register_recipient(cfg, provider="telegram_bot", label="Owner", destination="112233445", owner_passphrase=PASS)
        gw.verify_recipient(cfg, reg["id"], reg["verification_code"])

        # Offline Mode blocks external notifications
        with pytest.raises(PermissionError, match="Offline Mode"):
            gw.send_notification(
                cfg,
                assistant="jarvis",
                priority="normal",
                title="Reminder",
                body="Offline test.",
                provider="telegram_bot",
                recipient_id=reg["id"],
            )

        # Lockdown blocks external notifications even with Internet ON
        cfg["allow_internet_tools"] = True
        cfg["lockdown"] = True
        with pytest.raises(PermissionError, match="Lockdown"):
            gw.send_notification(
                cfg,
                assistant="jarvis",
                priority="normal",
                title="Reminder",
                body="Lockdown test.",
                provider="telegram_bot",
                recipient_id=reg["id"],
            )
        cfg["lockdown"] = False

        _approve(gw, cfg, reg["id"])
        # Duplicate notifications are suppressed within window
        now = 1_750_000_000.0
        first = gw.send_notification(
            cfg,
            assistant="pc_health",
            priority="high",
            title="GPU temp warning",
            body="GPU reached 80C.",
            provider="telegram_bot",
            recipient_id=reg["id"],
            now=now,
        )
        assert first["status"] == "delivered"
        dup = gw.send_notification(
            cfg,
            assistant="pc_health",
            priority="high",
            title="GPU temp warning",
            body="GPU reached 80C.",
            provider="telegram_bot",
            recipient_id=reg["id"],
            now=now + 60,
        )
        assert dup["status"] == "suppressed_duplicate"

        # Quiet hours defer normal notifications, allow critical when configured
        cfg["connect_quiet_hours_enabled"] = True
        cfg["connect_quiet_hours"] = [22, 7]
        cfg["connect_quiet_hours_allow_critical"] = True
        deferred = gw.send_notification(
            cfg,
            assistant="scrooge",
            priority="normal",
            title="Daily market note",
            body="Paper portfolio summary ready in JARVIS.",
            provider="telegram_bot",
            recipient_id=reg["id"],
            now=now + 100,
            hour_override=23,
        )
        assert deferred["status"] == "deferred_quiet_hours"

        crit = gw.send_notification(
            cfg,
            assistant="sentinel",
            priority="critical",
            title="Containment alert",
            body="Review security state in JARVIS.",
            provider="telegram_bot",
            recipient_id=reg["id"],
            now=now + 120,
            hour_override=23,
        )
        assert crit["status"] == "delivered"
    finally:
        gw.close()


# ---------------------------------------------------------------------------
# 5. Spending Limits, Inbound Command Block & Invalid Credentials Secret Safety
# ---------------------------------------------------------------------------

def test_spending_limits_whatsapp_sms_inbound_block_and_secret_safety(isolated_app, tmp_path, owner):
    cfg, _, _, _ = isolated_app
    cfg.update(
        allow_internet_tools=True,
        connect_external_enabled=True,
        connect_enabled_providers={
            "whatsapp_cloud": True,
            "authorized_sms": True,
            "ntfy_authenticated": True,
            "approved_email": True,
        },
        connect_monthly_budget_usd={"whatsapp_cloud": 0.0, "authorized_sms": 0.0},
    )

    secret_token = "SUPER_SECRET_CREDENTIAL_VALUE_999"

    def _mock_ok(req, _cfg, **_kwargs):
        host = urllib.parse.urlsplit(req.full_url).hostname
        if host == "graph.facebook.com":
            return _FakeHTTPResponse({"messages": [{"id": "wamid.synthetic"}]})
        if host == "api.twilio.com":
            return _FakeHTTPResponse({"sid": "SM_synthetic_123"})
        return _FakeHTTPResponse({"ok": True})

    gw, _ = _make_gateway(
        tmp_path,
        secrets_map={
            "whatsapp_cloud_token": secret_token,
            "whatsapp_phone_number_id": "123456789012",
            "twilio_account_sid": "AC" + "a" * 32,
            "twilio_auth_token": secret_token,
            "twilio_from_number": "+15550100001",
            "ntfy_access_token": secret_token,
            "smtp_user": "owner@example.test",
            "smtp_password": secret_token,
        },
        http_opener=_mock_ok,
        smtp_sender=lambda _c, _d, _t, _b: None,
    )
    try:
        wa = gw.register_recipient(cfg, provider="whatsapp_cloud", label="Owner WA", destination="+15550109999", owner_passphrase=PASS)
        gw.verify_recipient(cfg, wa["id"], wa["verification_code"])
        sms = gw.register_recipient(cfg, provider="authorized_sms", label="Owner SMS", destination="+15550108888", owner_passphrase=PASS)
        gw.verify_recipient(cfg, sms["id"], sms["verification_code"])

        # Approve both with a temporary budget, then clear the spending this used
        cfg["connect_monthly_budget_usd"] = {"whatsapp_cloud": 1.0, "authorized_sms": 1.0}
        _approve(gw, cfg, wa["id"])
        _approve(gw, cfg, sms["id"])
        cfg["connect_monthly_budget_usd"] = {"whatsapp_cloud": 0.0, "authorized_sms": 0.0}
        gw._db.execute("DELETE FROM monthly_spend")
        gw._db.commit()

        # Default $0.00 spending limit blocks BOTH paid providers!
        with pytest.raises(notifications.SpendingLimitExceededError):
            gw.send_notification(cfg, assistant="sentinel", priority="critical", title="Alert", body="Review locally.", provider="whatsapp_cloud", recipient_id=wa["id"])
        with pytest.raises(notifications.SpendingLimitExceededError):
            gw.send_notification(cfg, assistant="sentinel", priority="critical", title="Alert", body="Review locally.", provider="authorized_sms", recipient_id=sms["id"])

        # Raising WhatsApp budget to $0.005 allows 1 message ($0.004) and blocks the 2nd ($0.008 > $0.005)
        cfg["connect_monthly_budget_usd"]["whatsapp_cloud"] = 0.005
        first_wa = gw.send_notification(
            cfg,
            assistant="arbiter",
            priority="high",
            title="Pending review",
            body="Open JARVIS Arbiter panel.",
            provider="whatsapp_cloud",
            recipient_id=wa["id"],
            is_test=True,
            manual_approval=True,
        )
        assert first_wa["status"] == "accepted"
        with pytest.raises(notifications.SpendingLimitExceededError):
            gw.send_notification(
                cfg,
                assistant="arbiter",
                priority="high",
                title="Second alert",
                body="Should hit budget cap.",
                provider="whatsapp_cloud",
                recipient_id=wa["id"],
            )

        # Authenticated ntfy and approved email succeed cleanly with mocked transports
        ntfy_r = gw.register_recipient(
            cfg,
            provider="ntfy_authenticated",
            label="Private ntfy",
            destination="https://ntfy.example.test/jarvis_private_topic_998877",
            owner_passphrase=PASS,
        )
        gw.verify_recipient(cfg, ntfy_r["id"], ntfy_r["verification_code"])
        _approve(gw, cfg, ntfy_r["id"])
        ntfy_res = gw.send_notification(cfg, assistant="tuki", priority="normal", title="Build finished", body="Review logs in JARVIS.", provider="ntfy_authenticated", recipient_id=ntfy_r["id"])
        assert ntfy_res["status"] == "accepted"

        em_r = gw.register_recipient(cfg, provider="approved_email", label="Owner Email", destination="owner@example.test", owner_passphrase=PASS)
        gw.verify_recipient(cfg, em_r["id"], em_r["verification_code"])
        _approve(gw, cfg, em_r["id"])
        em_res = gw.send_notification(cfg, assistant="jarvis", priority="daily_summary", title="Daily Summary", body="3 tasks due today.", provider="approved_email", recipient_id=em_r["id"])
        assert em_res["status"] == "accepted"

        # Incoming messages CANNOT execute commands on any provider
        for prov in ("whatsapp_cloud", "telegram_bot", "authorized_sms"):
            with pytest.raises(notifications.InboundCommandBlockedError):
                notifications.reject_inbound_message(prov, "+15550109999", "approve transfer $500")

        # Invalid credentials error MUST NOT expose raw secret token and trips circuit breaker after 3 failures
        def _failing_opener(req, _cfg, **_kwargs):
            raise urllib.error.HTTPError(req.full_url, 401, f"Unauthorized token={secret_token}", {}, io.BytesIO(b""))

        gw._http_opener = _failing_opener
        for i in range(3):
            fail_res = gw.send_notification(
                cfg,
                assistant="tuki",
                priority="normal",
                title=f"Fail check {i}",
                body="Testing error redaction.",
                provider="ntfy_authenticated",
                recipient_id=ntfy_r["id"],
                max_retries=0,
            )
            assert fail_res["status"] == "failed"
            assert secret_token not in fail_res["detail"]

        # 4th attempt is halted by failure circuit breaker to prevent runaway retries/costs
        with pytest.raises(PermissionError, match="circuit breaker"):
            gw.send_notification(
                cfg,
                assistant="tuki",
                priority="normal",
                title="Fail check 4",
                body="Should be paused.",
                provider="ntfy_authenticated",
                recipient_id=ntfy_r["id"],
                max_retries=0,
            )
    finally:
        gw.close()


# ---------------------------------------------------------------------------
# 6. Loopback HTTP API, Immutable Core & Existing Security Controls Intact
# ---------------------------------------------------------------------------

def test_notifications_http_api_and_security_controls_intact(isolated_app):
    cfg, mem, _, _ = isolated_app
    # notifications.py is protected in immutable core and alignment guard
    assert safety_guardrail.is_immutable_core("jarvis/notifications.py")[0] is True
    assert alignment.check_rogue_payload("read_file", {"path": "/home/user/.config/jarvis/sentinel/notifications.db"})[0] is True

    # Existing Scrooge, domain, and US-model controls remain intact
    with pytest.raises(PermissionError):
        scrooge.list_ledger_entries(mem, cfg)
    with pytest.raises(PermissionError):
        domains.check_domain_access(cfg, "finance", write=True)
    assert providers.is_us_model("qwen3:8b") is False

    # Loopback HTTP API enforces Host, Origin, and X-Jarvis-Key
    app = App(cfg, use_voice=False, start_watchdog=False)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = webui.serve(app, port)
    base = f"http://127.0.0.1:{port}"
    try:
        # Unauthenticated request blocked with 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base + "/api/notifications", timeout=5)
        assert exc.value.code == 403

        html = urllib.request.urlopen(server.open_url(), timeout=5).read().decode()
        key = html.split('const KEY = "')[1].split('"')[0]
        headers = {"Content-Type": "application/json", "X-Jarvis-Key": key, "Origin": base}

        req = urllib.request.Request(base + "/api/notifications", headers=headers)
        with urllib.request.urlopen(req, timeout=5) as resp:
            st = json.loads(resp.read())
            assert st["external_enabled"] is False
            assert st["default_provider"] == "local_desktop"
            assert st["inbound_commands_enabled"] is False
            assert len(st["assistants"]) == 7

        # Send manually approved local test via HTTP
        t_req = urllib.request.Request(
            base + "/api/notifications",
            data=json.dumps({"action": "send_test", "provider": "local_desktop", "manual_approval": True}).encode(),
            headers=headers,
        )
        with urllib.request.urlopen(t_req, timeout=5) as resp:
            out = json.loads(resp.read())
            assert out["status"] == "delivered" and out["is_test"] is True

        # Disable all external notifications button works
        d_req = urllib.request.Request(
            base + "/api/notifications",
            data=json.dumps({"action": "disable_all_external"}).encode(),
            headers=headers,
        )
        with urllib.request.urlopen(d_req, timeout=5) as resp:
            out = json.loads(resp.read())
            assert out["external_enabled"] is False

        # Sentinel posture audit verifies connect_notifications check passes
        audit = sentinel.audit_posture(cfg, live_port=port)
        conn_chk = next(c for c in audit["checks"] if c["id"] == "connect_notifications")
        assert conn_chk["status"] == "pass" and conn_chk["verification_level"] == "tested_enforcement"
    finally:
        server.shutdown()
        server.server_close()
        app.shutdown()
        app.memory.db.close()
