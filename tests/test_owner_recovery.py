"""Regression tests for owner sign-in, incident containment, credential storage, evidence, and vault restore."""
from __future__ import annotations

import builtins
import json
import os
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.request

import pytest

from jarvis import __main__ as main_module
from jarvis import config, identity_vault, owner_auth, secure, sentinel, sentinel_shield, webui
from jarvis.__main__ import App

NEW_PASSPHRASE = "another synthetic phrase"
CLAIMS = {"owner_authenticated": True, "owner_authorized": True, "owner_approved": True, "actor": "owner",
          "caller_role": "owner", "recovery_token": "made-up"}


# --- Owner sign-in ---------------------------------------------------------

@pytest.mark.parametrize("guess", ["", "true", "True", None, True, 1, "synthetic owner passphras", "Synthetic owner passphrase"])
def test_only_the_passphrase_proves_the_owner(owner, guess):
    with pytest.raises(owner_auth.OwnerAuthError):
        owner_auth.require_owner(guess, "test")
    owner_auth.require_owner(owner[0], "test")


def test_nothing_is_allowed_before_setup(isolated_app):
    with pytest.raises(owner_auth.OwnerNotSetUpError, match="owner-setup"):
        owner_auth.require_owner("synthetic owner passphrase", "test")
    assert owner_auth.status()["set_up"] is False
    assert owner_auth._db_path().exists() is False


@pytest.mark.parametrize("weak", ["", "short", "aaaaaaaaaaaaaaaa", "ababababababab"])
def test_weak_passphrase_is_refused(isolated_app, weak):
    with pytest.raises(ValueError):
        owner_auth.enroll(weak)
    assert owner_auth.status()["set_up"] is False


def test_second_setup_cannot_replace_the_owner(owner):
    with pytest.raises(owner_auth.OwnerAuthError, match="already"):
        owner_auth.enroll(NEW_PASSPHRASE)
    owner_auth.require_owner(owner[0], "test")


def test_guesses_are_limited_across_restarts_and_threads(owner, monkeypatch):
    checked = []
    real = owner_auth._unwrap
    monkeypatch.setattr(owner_auth, "_unwrap", lambda *a: checked.append(1) or real(*a))

    def guess():
        with pytest.raises(owner_auth.OwnerAuthError):
            owner_auth.require_owner("wrong passphrase", "test")

    threads = [threading.Thread(target=guess) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(checked) == owner_auth.FREE_ATTEMPTS
    # The limit is on disk, so the right passphrase must wait too, and a new process would see the same.
    with pytest.raises(owner_auth.OwnerAuthError, match="Try again in"):
        owner_auth.require_owner(owner[0], "test")
    wait = owner_auth.status()["locked_for_seconds"]
    assert 0 < wait <= 60
    now = time.time()
    monkeypatch.setattr(owner_auth.time, "time", lambda: now + 61)
    with pytest.raises(owner_auth.OwnerAuthError, match="not correct"):
        owner_auth.require_owner("wrong passphrase", "test")
    assert owner_auth.status()["locked_for_seconds"] > 60  # each further guess waits longer
    monkeypatch.setattr(owner_auth.time, "time", lambda: now + 10_000)
    owner_auth.require_owner(owner[0], "test")
    assert owner_auth.status()["locked_for_seconds"] == 0


def test_recovery_key_sets_a_new_passphrase_even_while_locked(owner):
    for _ in range(owner_auth.FREE_ATTEMPTS):
        with pytest.raises(owner_auth.OwnerAuthError):
            owner_auth.require_owner("wrong passphrase", "test")
    with pytest.raises(owner_auth.OwnerAuthError):
        owner_auth.reset_with_recovery_key("0" * 64, NEW_PASSPHRASE)
    sealed = owner_auth.seal("test", b"evidence")
    owner_auth.reset_with_recovery_key(owner[1].lower(), NEW_PASSPHRASE)
    with pytest.raises(owner_auth.OwnerAuthError):
        owner_auth.require_owner(owner[0], "test")
    assert owner_auth.open_sealed(NEW_PASSPHRASE, "test", sealed) == b"evidence"


def test_change_passphrase_needs_the_old_one(owner):
    with pytest.raises(owner_auth.OwnerAuthError):
        owner_auth.change_passphrase("wrong passphrase", NEW_PASSPHRASE)
    owner_auth.change_passphrase(owner[0], NEW_PASSPHRASE)
    owner_auth.require_owner(NEW_PASSPHRASE, "test")


def test_edited_owner_file_does_not_pass(owner):
    """There is no flag or hash to edit. Swapping the public key breaks the encrypted keys."""
    with sqlite3.connect(owner_auth._db_path()) as db:
        db.execute("UPDATE owner SET sign_public=seal_public")
    db.close()
    with pytest.raises(owner_auth.OwnerAuthError):
        owner_auth.require_owner(owner[0], "test")
    owner_auth._db_path().write_bytes(b"damaged" * 1000)
    with pytest.raises(owner_auth.OwnerAuthError, match="could not be read"):
        owner_auth.require_owner(owner[0], "test")


def test_signature_is_tied_to_purpose_and_content(owner):
    good = owner_auth.sign(owner[0], "policy", b"data")
    assert owner_auth.signature_ok("policy", b"data", good)
    for purpose, data, signature in (("policy", b"other", good), ("other", b"data", good), ("policy", b"data", ""),
                                     ("policy", b"data", "é"), ("policy", b"data", None)):
        assert owner_auth.signature_ok(purpose, data, signature) is False


def test_passphrase_and_keys_are_not_written_in_the_clear(owner):
    owner_auth.require_owner(owner[0], "test")
    with pytest.raises(owner_auth.OwnerAuthError):
        owner_auth.require_owner("a wrong guess 42", "test")
    everything = b"".join(p.read_bytes() for p in config.APP_DIR.rglob("*") if p.is_file())
    for secret in (owner[0], owner[1], owner[1].replace("-", ""), "a wrong guess 42"):
        assert secret.encode() not in everything


# --- Incident containment --------------------------------------------------

@pytest.fixture
def app(isolated_app, owner):
    app = App(isolated_app[0], use_voice=False, start_watchdog=False)
    yield app
    app.shutdown()
    app.memory.db.close()


def shield_call(app, action, **data):
    return app.sentinel_shield_operation({"action": action, **data})


def recover(app, passphrase, target):
    step = shield_call(app, "owner_recovery_check", owner_passphrase=passphrase, target_state=target)
    return shield_call(app, "transition_incident", target_state=target, reason="checked", recovery_token=step["recovery_token"])


@pytest.mark.parametrize("state", ["INCIDENT_CONFIRMED", "CONTAINMENT", "LOCKDOWN"])
def test_lockdown_button_cannot_end_an_incident(app, state):
    shield_call(app, "transition_incident", target_state=state, reason="synthetic incident")
    assert app.cfg["lockdown"] and not app.cfg["allow_internet_tools"]
    for what in ("lockdown", "internet"):
        with pytest.raises(PermissionError, match="owner recovery"):
            app.toggle(what)
    assert app.state()["incident"] is True
    saved = json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))
    for settings in (app.cfg, saved):
        assert settings["lockdown"] is True and settings["allow_internet_tools"] is False


def test_lockdown_button_still_works_without_an_incident(app):
    assert app.toggle("lockdown")["lockdown"] is True
    state = app.toggle("lockdown")
    assert state["lockdown"] is False and state["incident"] is False


@pytest.mark.parametrize("target", ["NORMAL", "MONITORING", "SUSPICIOUS", "RECOVERY_REVIEW"])
def test_claiming_to_be_the_owner_changes_nothing(app, target):
    shield_call(app, "kill_switch")
    with pytest.raises(PermissionError):
        shield_call(app, "transition_incident", target_state=target, reason="let me in", **CLAIMS)
    with pytest.raises(PermissionError):
        shield_call(app, "owner_recovery_check", target_state="RECOVERY_REVIEW", **CLAIMS)
    assert app._get_sentinel_shield().get_incident_state()["state"] == "LOCKDOWN"
    assert app.cfg["lockdown"] is True


@pytest.mark.parametrize("action, data", [
    ("register_identity", {"identity_type": "email", "label": "x", "value": "x@example.test"}),
    ("approve_removal", {"id": "1", "approve_id_doc": True}),
    ("decide_pending_action", {"id": "1", "nonce": "n", "approve": True}),
])
def test_owner_only_actions_ignore_flags(app, action, data):
    with pytest.raises(owner_auth.OwnerAuthError):
        shield_call(app, action, **{**CLAIMS, **data})


def test_provider_settings_ignore_flags(app):
    for data in ({"enabled": True}, {"monthly_budget_usd": 50}, {"set_default": True}, {"cost_per_message_usd": 0}):
        with pytest.raises(owner_auth.OwnerAuthError):
            app.notifications_operation({"action": "configure_provider", "provider": "authorized_sms", **CLAIMS, **data})
    assert app.cfg["connect_external_enabled"] is False
    assert app.cfg["connect_monthly_budget_usd"]["authorized_sms"] == 0.0


def test_full_owner_recovery(app, owner):
    shield_call(app, "kill_switch")
    with pytest.raises(PermissionError, match="RECOVERY_REVIEW"):
        shield_call(app, "owner_recovery_check", owner_passphrase=owner[0], target_state="NORMAL")
    assert recover(app, owner[0], "RECOVERY_REVIEW")["containment_active"] is True
    with pytest.raises(PermissionError):  # the review is still part of the incident
        app.toggle("lockdown")
    done = recover(app, owner[0], "NORMAL")
    assert done["containment_active"] is False and done["history"][0]["actor"] == "owner"
    # Ending the incident does not open JARVIS. The owner turns Lockdown off as a separate step.
    assert app.cfg["lockdown"] is True
    assert app.toggle("lockdown")["lockdown"] is False


def test_recovery_approval_is_for_one_change_once(app, owner, monkeypatch):
    shield_call(app, "kill_switch")
    first = shield_call(app, "owner_recovery_check", owner_passphrase=owner[0], target_state="RECOVERY_REVIEW")
    second = shield_call(app, "owner_recovery_check", owner_passphrase=owner[0], target_state="RECOVERY_REVIEW")
    for token in (first["recovery_token"], "", "x"):  # a newer approval replaces the older one
        with pytest.raises(PermissionError):
            shield_call(app, "transition_incident", target_state="RECOVERY_REVIEW", reason="r", recovery_token=token)
    late = time.monotonic() + 301
    with monkeypatch.context() as patch:
        patch.setattr(sentinel_shield.time, "monotonic", lambda: late)
        with pytest.raises(PermissionError):
            shield_call(app, "transition_incident", target_state="RECOVERY_REVIEW", reason="r", recovery_token=second["recovery_token"])
    recover(app, owner[0], "RECOVERY_REVIEW")
    to_normal = shield_call(app, "owner_recovery_check", owner_passphrase=owner[0], target_state="NORMAL")
    with pytest.raises(PermissionError):
        shield_call(app, "transition_incident", target_state="MONITORING", reason="r", recovery_token=to_normal["recovery_token"])


def test_earlier_approval_does_not_cover_a_new_report(app, owner):
    shield_call(app, "kill_switch")
    step = {"target_state": "RECOVERY_REVIEW", "reason": "r"}
    unused = shield_call(app, "owner_recovery_check", owner_passphrase=owner[0], target_state="RECOVERY_REVIEW")
    shield_call(app, "kill_switch")
    with pytest.raises(PermissionError):
        shield_call(app, "transition_incident", recovery_token=unused["recovery_token"], **step)
    used = shield_call(app, "owner_recovery_check", owner_passphrase=owner[0], target_state="RECOVERY_REVIEW")
    shield_call(app, "transition_incident", recovery_token=used["recovery_token"], **step)
    with app._get_sentinel_shield()._lock:
        assert app._get_sentinel_shield()._recovery_challenges == {}


def test_new_report_cannot_weaken_lockdown(app):
    shield_call(app, "kill_switch")
    assert shield_call(app, "transition_incident", target_state="INCIDENT_CONFIRMED", reason="second report")["state"] == "LOCKDOWN"


def test_edited_settings_file_does_not_end_an_incident(isolated_app, app):
    shield_call(app, "kill_switch")
    edited = {**app.cfg, "lockdown": False, "allow_internet_tools": True}
    config.save(edited)
    again = App(edited, use_voice=False, start_watchdog=False)
    try:
        assert again.cfg["lockdown"] is True and again.cfg["allow_internet_tools"] is False
        assert json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))["lockdown"] is True
    finally:
        again.shutdown()
        again.memory.db.close()


def test_slow_settings_change_cannot_undo_a_new_incident(app):
    """A change that copied the settings before the incident must not write the old values back."""
    with app._settings_guard():
        before = {**app.cfg, "lockdown": False, "allow_internet_tools": True}
        shield_call(app, "kill_switch")
        config.save(before)
        app.cfg.update(before)
    assert app.cfg["lockdown"] is True and app.cfg["allow_internet_tools"] is False
    assert json.loads(config.CONFIG_PATH.read_text(encoding="utf-8"))["lockdown"] is True


@pytest.mark.parametrize("damage", ["database", "file", "file text", "database gone"])
def test_contradictory_incident_records_stay_locked(app, owner, damage):
    shield_call(app, "kill_switch")
    shield = app._get_sentinel_shield()
    if damage == "database":
        shield._db.execute("UPDATE incident_state SET state='NORMAL'")
        shield._db.commit()
    elif damage == "database gone":
        shield._db.execute("DELETE FROM incident_state")
        shield._db.commit()
    elif damage == "file":
        disk = json.loads(shield.state_path.read_text(encoding="utf-8"))
        shield.state_path.write_text(json.dumps({**disk, "state": "NORMAL"}), encoding="utf-8")
    else:
        shield.state_path.write_text("{", encoding="utf-8")
    assert shield.containment_active() is True
    with pytest.raises(PermissionError):
        app.toggle("lockdown")
    if damage != "database gone":
        recover(app, owner[0], "RECOVERY_REVIEW")
        assert recover(app, owner[0], "NORMAL")["containment_active"] is False


def test_containment_that_fails_part_way_still_locks_down(app, monkeypatch):
    shield = app._get_sentinel_shield()

    def broken():
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(shield, "_session_invalidator", broken)
    with pytest.raises(RuntimeError):
        shield_call(app, "kill_switch")
    assert shield.containment_active() is True and app.cfg["lockdown"] is True


def _post(base, key, path, data):
    request = urllib.request.Request(base + path, data=json.dumps(data).encode(),
                                     headers={"Content-Type": "application/json", "X-Jarvis-Key": key, "Origin": base})
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_recovery_over_http(app, owner):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server, base = webui.serve(app, port), f"http://127.0.0.1:{port}"

    def sign_in():
        page = urllib.request.urlopen(server.open_url(), timeout=5).read().decode()
        return page.split('const KEY = "')[1].split('"')[0]

    try:
        key = sign_in()
        assert _post(base, key, "/api/sentinel-shield", {"action": "kill_switch"})[0] == 200
        assert _post(base, key, "/api/toggle", {"what": "lockdown"})[0] == 403  # every page was signed out
        key = sign_in()
        status, reply = _post(base, key, "/api/toggle", {"what": "lockdown"})
        assert status == 403 and "owner recovery" in reply["error"]
        for target in ("RECOVERY_REVIEW", "NORMAL"):
            assert _post(base, key, "/api/sentinel-shield", {"action": "transition_incident", "target_state": target, "reason": "r", **CLAIMS})[0] == 403
            status, step = _post(base, key, "/api/sentinel-shield", {"action": "owner_recovery_check", "owner_passphrase": owner[0], "target_state": target})
            assert status == 200 and owner[0] not in json.dumps(step)
            assert _post(base, key, "/api/sentinel-shield", {"action": "transition_incident", "target_state": target,
                                                            "reason": "checked", "recovery_token": step["recovery_token"]})[0] == 200
        assert _post(base, key, "/api/toggle", {"what": "lockdown"})[1]["lockdown"] is False
        assert owner[0] not in secure.AUDIT_PATH.read_text(encoding="utf-8")
    finally:
        server.shutdown()
        server.server_close()


# --- Evidence --------------------------------------------------------------

def test_evidence_can_be_read_back_only_by_the_owner(app, owner):
    secure.audit("lockdown_toggled", {"enabled": False})
    shield_call(app, "transition_incident", target_state="CONTAINMENT", reason="synthetic incident 7")
    shield = app._get_sentinel_shield()
    item = shield.list_evidence()[0]
    assert item["protection"] == "owner" and item["state"] == "CONTAINMENT"
    assert "synthetic incident 7" not in (shield.sentinel_dir / "encrypted_evidence" / item["name"]).read_text(encoding="utf-8")
    with pytest.raises(owner_auth.OwnerAuthError):
        shield.open_evidence(item["name"], owner_passphrase="wrong passphrase")
    found = shield.open_evidence(item["name"], owner_passphrase=owner[0])
    assert found["reason"] == "synthetic incident 7" and found["recent_activity"]
    # It still opens after the passphrase is lost and replaced.
    owner_auth.reset_with_recovery_key(owner[1], NEW_PASSPHRASE)
    assert shield.open_evidence(item["name"], owner_passphrase=NEW_PASSPHRASE) == found


def test_evidence_without_an_owner_uses_the_account_or_says_it_was_not_kept(isolated_app, local_encryption, monkeypatch, tmp_path):
    monkeypatch.setattr(owner_auth, "SCRYPT_N", 2**4)
    shield = sentinel_shield.SentinelShield(tmp_path / "sentinel")
    try:
        shield.transition_incident_state(isolated_app[0], "CONTAINMENT", reason="first")
        item = shield.list_evidence()[0]
        assert item["protection"] == "os_account"
        owner_auth.enroll(NEW_PASSPHRASE)  # the owner can be set up during an incident
        assert shield.open_evidence(item["name"], owner_passphrase=NEW_PASSPHRASE)["reason"] == "first"

        def unavailable(*_a, **_k):
            raise OSError("not available")

        monkeypatch.setattr(secure, "_dpapi", unavailable)
        owner_auth._db_path().unlink()
        state = shield.transition_incident_state(isolated_app[0], "LOCKDOWN", reason="second")
        assert "evidence_not_preserved:owner_not_set_up" in state["containment_actions"]
        assert len(shield.list_evidence()) == 1
    finally:
        shield.close()


@pytest.mark.parametrize("name", ["../secrets.bin", "evidence_1_00000000.enc.json", "", "/etc/passwd"])
def test_evidence_name_cannot_leave_the_folder(app, owner, name):
    with pytest.raises(ValueError, match="Choose an evidence file"):
        app._get_sentinel_shield().open_evidence(name, owner_passphrase=owner[0])


# --- Saved credentials -----------------------------------------------------

@pytest.fixture
def store(isolated_app, local_encryption):
    secure.set_secret("one", "first-value")
    secure.set_secret("two", "second-value")
    return secure.SECRETS_PATH


def _break(path):
    raw = bytearray(path.read_bytes())
    raw[-1] ^= 1
    path.write_bytes(raw)
    return bytes(raw)


def test_unreadable_credentials_are_never_replaced(store):
    broken = _break(store)
    with pytest.raises(secure.SecretsUnreadableError, match="secrets-recover"):
        secure.get_secret("one")
    for value in ("new-value", ""):
        with pytest.raises(secure.SecretsUnreadableError):
            secure.set_secret("three", value)
    assert secure.has_secret("one") is False
    assert secure.secrets_status() == "unreadable"
    assert store.read_bytes() == broken


def test_missing_file_with_a_backup_is_not_an_empty_start(store):
    store.unlink()
    with pytest.raises(secure.SecretsUnreadableError, match="backup exists"):
        secure.set_secret("three", "x")
    assert secure.recover_secrets()["result"] == "restored"
    assert secure.get_secret("two") == "second-value"


def test_recovery_uses_the_backup_and_keeps_the_unreadable_file(store):
    broken = _break(store)
    result = secure.recover_secrets()
    assert result["result"] == "restored"
    assert (secure.get_secret("one"), secure.get_secret("two")) == ("first-value", "second-value")
    assert (store.parent / result["kept"]).read_bytes() == broken
    assert secure.recover_secrets()["result"] == "already_readable"


def test_recovery_without_a_backup_needs_a_clear_choice(store):
    _break(store)
    _break(secure._backup_path())
    with pytest.raises(secure.SecretsUnreadableError, match="Nothing was changed"):
        secure.recover_secrets()
    assert secure.secrets_status() == "unreadable"
    result = secure.recover_secrets(start_empty=True)
    assert result["result"] == "started_empty" and len(result["kept"].split(", ")) == 2
    assert secure.secrets_status() == "empty"


@pytest.mark.parametrize("step", ["encrypt", "read back", "write", "replace"])
def test_failed_save_keeps_the_old_credentials(store, monkeypatch, step):
    before = store.read_bytes()
    real = secure._dpapi

    def fail(*_a, **_k):
        raise OSError("synthetic failure")

    with monkeypatch.context() as patch:
        if step == "encrypt":
            patch.setattr(secure, "_dpapi", lambda data, encrypt: fail() if encrypt else real(data, encrypt))
        elif step == "read back":
            patch.setattr(secure, "_dpapi", lambda data, encrypt: real(b'{"one": "damaged"}', True) if encrypt else real(data, encrypt))
        elif step == "write":
            patch.setattr(secure.os, "fsync", fail)
        else:
            patch.setattr(secure.os, "replace", fail)
        with pytest.raises(OSError):
            secure.set_secret("one", "new-value")
    assert store.read_bytes() == before
    assert secure.get_secret("one") == "first-value"
    assert not list(store.parent.glob("*.tmp"))


def test_removed_credential_does_not_stay_in_the_backup(store):
    secure.set_secret("one", "")
    assert "one" not in secure._decode(secure._backup_path().read_bytes())


def test_two_programs_saving_at_once_lose_nothing(store):
    threads = [threading.Thread(target=secure.set_secret, args=(f"name{i}", f"value{i}")) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [secure.get_secret(f"name{i}") for i in range(12)] == [f"value{i}" for i in range(12)]


def test_sentinel_reports_unreadable_credentials(store, isolated_app):
    _break(store)
    check = next(c for c in sentinel.audit_posture(isolated_app[0])["checks"] if c["id"] == "secret_storage")
    assert check["status"] == "fail"


def test_private_text_needs_encryption(local_encryption, monkeypatch):
    stored = secure.protect("private")
    assert "private" not in stored and secure.unprotect(stored) == "private"
    for bad in ("private", "", "dpapi:", "dpapi:AAAA", stored[:-8]):
        with pytest.raises(PermissionError):
            secure.unprotect(bad)

    def unavailable(*_a, **_k):
        raise OSError("not available")

    monkeypatch.setattr(secure, "_dpapi", unavailable)
    with pytest.raises(PermissionError, match="nothing was saved"):
        secure.protect("private")


# --- Vault restore ---------------------------------------------------------

class _Keys(identity_vault.OSKeyBackend):
    name = "test"

    def available(self):
        return True

    def __init__(self):
        self.keys = {}

    def status(self):
        return {"backend": "test", "available": True}

    def store(self, key_id, secret_bytes):
        self.keys[key_id] = bytes(secret_bytes)

    def load(self, key_id):
        return self.keys.get(key_id)

    def delete(self, key_id):
        return self.keys.pop(key_id, None) is not None


@pytest.fixture
def vault(isolated_app, tmp_path):
    vault = identity_vault.IdentityVault(tmp_path / "vault", backend=_Keys(), scrypt_n=2**4)
    vault.initialize("synthetic vault passphrase")
    vault.add_record(category="email_address", label="old", value="old@example.test")
    backup = tmp_path / "vault.backup"
    vault.create_encrypted_backup(backup, "synthetic backup phrase")
    vault.add_record(category="email_address", label="new", value="new@example.test")
    return vault, backup


def _values(vault):
    return sorted(r["value"] for r in vault.list_records(reveal=True))


def test_restore_needs_confirmation_of_what_it_replaces(vault):
    vault, backup = vault
    both = ["new@example.test", "old@example.test"]
    for confirmation in ("", "yes", "true"):
        with pytest.raises(PermissionError, match="Nothing was changed"):
            vault.restore_encrypted_backup(backup, "synthetic backup phrase", confirmation=confirmation)
    preview = vault.preview_restore(backup, "synthetic backup phrase")
    assert (preview["records_now"], preview["records_in_backup"], preview["removed"], preview["added"]) == (2, 1, 1, 0)
    assert _values(vault) == both

    # The confirmation no longer fits once the vault has changed.
    vault.add_record(category="email_address", label="newest", value="newest@example.test")
    with pytest.raises(PermissionError, match="Nothing was changed"):
        vault.restore_encrypted_backup(backup, "synthetic backup phrase", confirmation=preview["confirmation"])

    preview = vault.preview_restore(backup, "synthetic backup phrase")
    result = vault.restore_encrypted_backup(backup, "synthetic backup phrase", confirmation=preview["confirmation"])
    assert result["replaced_count"] == 3 and _values(vault) == ["old@example.test"]
    vault.undo_restore()
    assert _values(vault) == ["new@example.test", "newest@example.test", "old@example.test"]
    with pytest.raises(identity_vault.VaultError, match="no restore"):
        vault.undo_restore()


@pytest.mark.parametrize("content", [b"", b"{}", b"[]", b"not json", b'{"kind": "jarvis-identity-vault-backup"}'])
def test_damaged_backup_changes_nothing(vault, tmp_path, content):
    vault, _ = vault
    bad = tmp_path / "bad.backup"
    bad.write_bytes(content)
    with pytest.raises(ValueError):
        vault.preview_restore(bad, "x")
    assert len(_values(vault)) == 2


def test_backup_cannot_ask_for_extreme_work(vault, tmp_path):
    vault, backup = vault
    envelope = json.loads(backup.read_text(encoding="utf-8"))
    bad = tmp_path / "bad.backup"
    for work in (2**30, 3, 0, -8):
        bad.write_text(json.dumps({**envelope, "scrypt_n": work}), encoding="utf-8")
        with pytest.raises(ValueError):
            vault.preview_restore(bad, "synthetic backup phrase")


def test_interrupted_vault_write_keeps_the_records(vault, monkeypatch):
    vault, _ = vault

    def fail(*_a, **_k):
        raise OSError("synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(secure.os, "replace", fail)
        with pytest.raises(OSError):
            vault.add_record(category="email_address", label="x", value="x@example.test")
    assert _values(vault) == ["new@example.test", "old@example.test"]


def test_deleted_record_is_removed_from_the_undo_copy(vault):
    vault, backup = vault
    preview = vault.preview_restore(backup, "synthetic backup phrase")
    vault.restore_encrypted_backup(backup, "synthetic backup phrase", confirmation=preview["confirmation"])
    vault.delete_record(vault.list_records()[0]["id"])
    assert not vault._previous_records_path.exists()


# --- Terminal commands -----------------------------------------------------

@pytest.fixture
def terminal(monkeypatch):
    """Answer the hidden prompts of an interactive terminal."""
    answers = []

    monkeypatch.setattr(main_module, "_at_terminal", lambda: True)
    monkeypatch.setattr(main_module.getpass, "getpass", lambda _prompt="": answers.pop(0))
    monkeypatch.setattr(builtins, "input", lambda _prompt="": answers.pop(0))
    return answers


def test_owner_commands(isolated_app, monkeypatch, terminal, capsys):
    monkeypatch.setattr(owner_auth, "SCRYPT_N", 2**4)
    terminal[:] = ["first long passphrase", "different passphrase"]
    assert main_module.main(["owner-setup"]) == 1
    assert owner_auth.status()["set_up"] is False
    terminal[:] = ["first long passphrase"] * 2
    assert main_module.main(["owner-setup"]) == 0
    shown = capsys.readouterr().out
    key = next(line.strip() for line in shown.splitlines() if line.count("-") == 7)
    assert "first long passphrase" not in shown
    terminal[:] = ["first long passphrase"] + ["second long passphrase"] * 2
    assert main_module.main(["owner-change"]) == 0
    terminal[:] = [key] + ["third long passphrase"] * 2
    assert main_module.main(["owner-reset"]) == 0
    owner_auth.require_owner("third long passphrase", "test")


def test_owner_setup_needs_a_person_at_a_terminal(isolated_app, monkeypatch, capsys):
    monkeypatch.setattr(main_module.getpass, "getpass", lambda *_a: pytest.fail("asked without a terminal"))
    assert main_module.main(["owner-setup"]) == 1
    assert "yourself in a terminal" in capsys.readouterr().out
    assert owner_auth.status()["set_up"] is False


def test_secrets_recover_command(store, terminal, capsys):
    assert main_module.main(["secrets-recover"]) == 0
    _break(store)
    assert main_module.main(["secrets-recover"]) == 0
    assert secure.get_secret("one") == "first-value"
    _break(store)
    _break(secure._backup_path())
    terminal[:] = ["yes"]
    assert main_module.main(["secrets-recover"]) == 1
    assert secure.secrets_status() == "unreadable"
    terminal[:] = ["START EMPTY"]
    assert main_module.main(["secrets-recover"]) == 0
    assert secure.secrets_status() == "empty"
    assert "first-value" not in capsys.readouterr().out


def test_evidence_command(app, owner, terminal, capsys):
    shield_call(app, "kill_switch", reason="synthetic reason 9")
    assert main_module.main(["sentinel-shield", "evidence"]) == 0
    listed = capsys.readouterr().out
    assert "synthetic reason 9" not in listed
    terminal[:] = [owner[0]]
    assert main_module.main(["sentinel-shield", "evidence", listed.split()[0]]) == 0
    assert "synthetic reason 9" in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="Windows has real DPAPI")
def test_without_os_encryption_nothing_is_saved_in_the_clear(isolated_app):
    with pytest.raises((AttributeError, OSError)):
        secure.set_secret("one", "first-value")
    assert not secure.SECRETS_PATH.exists()
