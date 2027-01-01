"""Owner sign-in for actions that only the owner may take.

A request that reaches JARVIS carries no proof of who sent it. Anything that can read the HUD page
can send `owner_authorized: true`. Code that needs the owner calls `require_owner` with the passphrase.

- The passphrase is set in a terminal (`python -m jarvis owner-setup`), never from the HUD or by an AI.
- Only an encrypted copy of the owner's keys is stored. Opening it is the proof, so there is no
  password hash and no flag that could be edited to pass the check.
- Wrong guesses are counted on disk before each check, so restarting or guessing in parallel does not help.
- An offline recovery key, shown once, can set a new passphrase.
- The owner's keys also sign settings that JARVIS may read but not change, and open evidence
  that JARVIS may write but not read.

Limit: a program running as the same operating system user can replace these files, and JARVIS with them.
This protects against the HUD, other web pages, AI output, and edited settings files. It does not protect
against malware that already controls the account.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import config, secure

MIN_PASSPHRASE_LENGTH = 12
FREE_ATTEMPTS = 5
FIRST_LOCK_SECONDS = 60
LONGEST_LOCK_SECONDS = 3600
SCRYPT_N = 2**15
SETUP_HINT = "Run 'python -m jarvis owner-setup' in a terminal on this computer first."

_RAW = serialization.Encoding.Raw, serialization.PublicFormat.Raw


class OwnerAuthError(PermissionError):
    """The owner was not proven. The protected action must not run."""


class OwnerNotSetUpError(OwnerAuthError):
    """No owner passphrase exists yet."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def _db_path() -> Path:
    return config.APP_DIR / "owner_auth" / "owner.db"


@contextlib.contextmanager
def _transaction() -> Iterator[sqlite3.Connection]:
    """Hold the write lock of the owner file, also against a second JARVIS process."""
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path.parent, 0o700)
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        if os.name != "nt":
            os.chmod(path, 0o600)
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """CREATE TABLE IF NOT EXISTS owner (
                   id INTEGER PRIMARY KEY CHECK (id = 1), created_at TEXT NOT NULL, scrypt_n INTEGER NOT NULL,
                   sign_public TEXT NOT NULL, seal_public TEXT NOT NULL,
                   pass_salt TEXT NOT NULL, pass_box TEXT NOT NULL,
                   recovery_salt TEXT NOT NULL, recovery_box TEXT NOT NULL,
                   failures INTEGER NOT NULL DEFAULT 0, locked_until REAL NOT NULL DEFAULT 0)"""
        )
        yield db
        db.execute("COMMIT")
    except sqlite3.DatabaseError as exc:
        raise OwnerAuthError("The owner sign-in file could not be read, so the action was refused.") from exc
    finally:
        db.close()  # An open transaction is undone here.


def _row() -> dict[str, Any] | None:
    if not _db_path().is_file():
        return None
    with _transaction() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM owner WHERE id=1").fetchone()
    return dict(row) if row else None


def _owner() -> dict[str, Any]:
    row = _row()
    if row is None:
        raise OwnerNotSetUpError(f"No owner passphrase is set up. {SETUP_HINT}")
    return row


def _derive(text: str, salt: bytes, n: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=8, p=1).derive(text.encode("utf-8"))


def _context(row: dict[str, Any], kind: str) -> bytes:
    # Binds the encrypted keys to their public halves, so neither can be swapped alone.
    return f"jarvis-owner:1:{kind}:{row['sign_public']}:{row['seal_public']}".encode("ascii")


def _wrap(text: str, keys: bytes, row: dict[str, Any], kind: str) -> tuple[str, str]:
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    box = nonce + AESGCM(_derive(text, salt, row["scrypt_n"])).encrypt(nonce, keys, _context(row, kind))
    return _b64(salt), _b64(box)


def _unwrap(text: str, row: dict[str, Any], kind: str) -> bytes | None:
    box = _unb64(row[f"{kind}_box"])
    key = _derive(text, _unb64(row[f"{kind}_salt"]), row["scrypt_n"])
    try:
        return AESGCM(key).decrypt(box[:12], box[12:], _context(row, kind))
    except InvalidTag:
        return None


def _check_new_passphrase(passphrase: str) -> str:
    text = str(passphrase or "")
    if len(text) < MIN_PASSPHRASE_LENGTH or len(set(text)) < 5:
        raise ValueError(f"Use at least {MIN_PASSPHRASE_LENGTH} characters, with some variety.")
    return text


def status() -> dict[str, Any]:
    """Safe to show. Holds no secret."""
    row = _row()
    wait = max(0.0, row["locked_until"] - time.time()) if row else 0.0
    return {"set_up": row is not None, "locked_for_seconds": int(wait + 0.999), "setup_hint": SETUP_HINT}


def enroll(passphrase: str) -> str:
    """Create the owner. Returns the recovery key, which is not stored and cannot be shown again."""
    text = _check_new_passphrase(passphrase)
    sign, seal = Ed25519PrivateKey.generate(), X25519PrivateKey.generate()
    keys = sign.private_bytes_raw() + seal.private_bytes_raw()
    row = {"scrypt_n": SCRYPT_N, "sign_public": _b64(sign.public_key().public_bytes(*_RAW)),
           "seal_public": _b64(seal.public_key().public_bytes(*_RAW))}
    raw = secrets.token_hex(32).upper()
    recovery_key = "-".join(raw[i:i + 8] for i in range(0, len(raw), 8))
    pass_salt, pass_box = _wrap(text, keys, row, "pass")
    recovery_salt, recovery_box = _wrap(raw, keys, row, "recovery")
    with _transaction() as db:
        if db.execute("SELECT 1 FROM owner").fetchone():
            raise OwnerAuthError("An owner passphrase is already set up.")
        db.execute(
            """INSERT INTO owner(id, created_at, scrypt_n, sign_public, seal_public, pass_salt, pass_box,
                                 recovery_salt, recovery_box) VALUES (1,?,?,?,?,?,?,?,?)""",
            (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), row["scrypt_n"], row["sign_public"],
             row["seal_public"], pass_salt, pass_box, recovery_salt, recovery_box),
        )
    secure.audit("owner_auth_set_up", {})
    return recovery_key


def _open_keys(passphrase: str, purpose: str) -> bytes:
    """Check the passphrase and return the owner's private keys. Every guess is counted before it is checked."""
    _owner()
    now = time.time()
    refused = 0.0
    with _transaction() as db:
        db.row_factory = sqlite3.Row
        row = dict(db.execute("SELECT * FROM owner WHERE id=1").fetchone() or {})
        if not row:
            raise OwnerNotSetUpError(f"No owner passphrase is set up. {SETUP_HINT}")
        refused = row["locked_until"] - now
        if refused <= 0:
            count = row["failures"] + 1
            wait = min(LONGEST_LOCK_SECONDS, FIRST_LOCK_SECONDS * 2 ** min(20, count - FREE_ATTEMPTS)) if count >= FREE_ATTEMPTS else 0
            db.execute("UPDATE owner SET failures=?, locked_until=? WHERE id=1", (count, now + wait if wait else 0))
    if refused > 0:
        secure.audit("owner_auth_locked", {"purpose": purpose})
        raise OwnerAuthError(f"Too many wrong passphrases. Try again in {int(refused) + 1} seconds.")
    keys = _unwrap(str(passphrase or ""), row, "pass")
    if keys is None:
        secure.audit("owner_auth_failed", {"purpose": purpose})
        raise OwnerAuthError("The owner passphrase is not correct. Nothing was changed.")
    with _transaction() as db:
        db.execute("UPDATE owner SET failures=0, locked_until=0 WHERE id=1")
    secure.audit("owner_auth_passed", {"purpose": purpose})
    return keys


def require_owner(passphrase: str, purpose: str) -> None:
    """Raise unless this is the owner's passphrase. Call it once for each protected action."""
    _open_keys(passphrase, purpose)


def _replace_passphrase(keys: bytes, new_passphrase: str) -> None:
    row = _owner()
    salt, box = _wrap(new_passphrase, keys, row, "pass")
    with _transaction() as db:
        db.execute("UPDATE owner SET pass_salt=?, pass_box=?, failures=0, locked_until=0 WHERE id=1", (salt, box))
    secure.audit("owner_auth_passphrase_changed", {})


def change_passphrase(old_passphrase: str, new_passphrase: str) -> None:
    text = _check_new_passphrase(new_passphrase)
    _replace_passphrase(_open_keys(old_passphrase, "change_passphrase"), text)


def reset_with_recovery_key(recovery_key: str, new_passphrase: str) -> None:
    """Set a new passphrase. The key is 256 random bits, so guesses need no limit and a lock cannot block it."""
    text = _check_new_passphrase(new_passphrase)
    raw = "".join(c for c in str(recovery_key or "").upper() if c in "0123456789ABCDEF")
    keys = _unwrap(raw, _owner(), "recovery")
    if keys is None:
        secure.audit("owner_auth_failed", {"purpose": "recovery_key"})
        raise OwnerAuthError("The recovery key is not correct. Nothing was changed.")
    _replace_passphrase(keys, text)


# --------------------------------------------------------------- signed settings and sealed evidence

def _message(purpose: str, data: bytes) -> bytes:
    return f"jarvis-owner-signature:1:{purpose}:".encode("utf-8") + data


def sign(passphrase: str, purpose: str, data: bytes) -> str:
    """Sign settings as the owner."""
    return _b64(Ed25519PrivateKey.from_private_bytes(_open_keys(passphrase, purpose)[:32]).sign(_message(purpose, data)))


def signature_ok(purpose: str, data: bytes, signature: str) -> bool:
    """Check the owner's signature. Needs no passphrase, so JARVIS can check it but cannot create it."""
    try:
        Ed25519PublicKey.from_public_bytes(_unb64(_owner()["sign_public"])).verify(
            _unb64(str(signature or "")), _message(purpose, data))
        return True
    except (InvalidSignature, ValueError, UnicodeEncodeError):
        return False


def _seal_key(shared: bytes, ephemeral: bytes, owner: bytes, purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=ephemeral + owner,
                info=f"jarvis-owner-seal:1:{purpose}".encode("utf-8")).derive(shared)


def seal(purpose: str, data: bytes) -> dict[str, str]:
    """Encrypt something that only the owner can open again. Works while JARVIS is locked down."""
    owner = _unb64(_owner()["seal_public"])
    private = X25519PrivateKey.generate()
    ephemeral = private.public_key().public_bytes(*_RAW)
    key = _seal_key(private.exchange(X25519PublicKey.from_public_bytes(owner)), ephemeral, owner, purpose)
    nonce = secrets.token_bytes(12)
    return {"cipher": "X25519+HKDF-SHA256+AES-256-GCM", "purpose": purpose, "ephemeral": _b64(ephemeral),
            "nonce": _b64(nonce), "ciphertext": _b64(AESGCM(key).encrypt(nonce, data, purpose.encode("utf-8")))}


def open_sealed(passphrase: str, purpose: str, box: dict[str, str]) -> bytes:
    private = X25519PrivateKey.from_private_bytes(_open_keys(passphrase, purpose)[32:])
    try:
        ephemeral = _unb64(box["ephemeral"])
        key = _seal_key(private.exchange(X25519PublicKey.from_public_bytes(ephemeral)), ephemeral,
                        private.public_key().public_bytes(*_RAW), purpose)
        return AESGCM(key).decrypt(_unb64(box["nonce"]), _unb64(box["ciphertext"]), purpose.encode("utf-8"))
    except (InvalidTag, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("This sealed file is damaged or was made for a different owner.") from exc
