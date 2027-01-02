import hashlib
import os

import pytest

from jarvis import config, memory as mem_mod, owner_auth, planner, secure, skills


@pytest.fixture()
def isolated_app(tmp_path, monkeypatch):
    """Isolate all runtime files (DB, config, secrets, audit log, notes, code) to tmp_path."""
    app_dir = tmp_path / "appdata_jarvis"
    app_dir.mkdir(parents=True, exist_ok=True)
    notes_dir = app_dir / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)
    code_dir = tmp_path / "jarvis_code"
    code_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "APP_DIR", app_dir)
    monkeypatch.setattr(config, "CONFIG_PATH", app_dir / "config.json")
    monkeypatch.setattr(mem_mod, "APP_DIR", app_dir)
    monkeypatch.setattr(mem_mod, "DB_PATH", app_dir / "memory.db")
    monkeypatch.setattr(secure, "APP_DIR", app_dir)
    monkeypatch.setattr(secure, "SECRETS_PATH", app_dir / "secrets.bin")
    monkeypatch.setattr(secure, "AUDIT_PATH", app_dir / "actions.log")
    monkeypatch.setattr(planner, "APP_DIR", app_dir)
    monkeypatch.setattr(planner, "CANVAS_CACHE", app_dir / "canvas.ics")

    cfg = dict(config.DEFAULTS)
    cfg["notes_dir"] = str(notes_dir)
    cfg["code_dir"] = str(code_dir)
    cfg["speak_replies"] = False

    db = mem_mod.Memory()
    planner.init_db(db)
    from jarvis import comms
    comms.init_db(db)
    ctx = skills.Context(cfg, db)
    yield cfg, db, ctx, app_dir
    db.db.close()


@pytest.fixture
def mock_canvas_secret(monkeypatch):
    def set_feed(url):
        monkeypatch.setattr(secure, "get_secret",
                            lambda name, default="": url if name == "canvas_feed_url" else default)
    return set_feed


OWNER_PASSPHRASE = "synthetic owner passphrase"


@pytest.fixture
def local_encryption(monkeypatch):
    """Windows uses real DPAPI. Elsewhere a reversible stand-in lets the storage code run."""
    if os.name == "nt":
        return
    mask = hashlib.sha256(b"test").digest()

    def fake(data, encrypt):
        if not encrypt:
            digest, data = data[:32], data[32:]
            if hashlib.sha256(data).digest() != digest:
                raise OSError("could not decrypt")
        out = bytes(b ^ mask[i % 32] for i, b in enumerate(data))
        return hashlib.sha256(out).digest() + out if encrypt else out

    monkeypatch.setattr(secure, "_dpapi", fake)


@pytest.fixture
def owner(isolated_app, local_encryption, monkeypatch):
    """An owner who has set a passphrase. Returns it with the recovery key."""
    monkeypatch.setattr(owner_auth, "SCRYPT_N", 2**4)
    return OWNER_PASSPHRASE, owner_auth.enroll(OWNER_PASSPHRASE)
