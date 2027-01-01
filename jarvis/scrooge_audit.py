"""Scrooge Audit and Recovery: hash-chained audit trail, checkpoints, rollback, and privacy isolation."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
from pathlib import Path
from typing import Any

from . import config, owner_auth, recovery, secure

GENESIS_HASH = "0" * 64

_CLOUD_SYNC_MARKERS = ("google drive", "onedrive", "dropbox", "icloud", "box.com", "googledrive")
_RESTRICTED_DOMAINS = ("financial", "medical", "university", "civil_air_patrol", "cap", "cybersecurity", "client")


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_audit (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_checkpoints (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                backup_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def record_audit(mem, event_type: str, detail: dict[str, Any], *, actor: str = "scrooge") -> dict[str, Any]:
    """Append a tamper-evident hash-chained Scrooge audit entry and mirror to secure.audit."""
    init_db(mem)
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Shortened before hashing, so that the saved text always matches its hash.
    detail_json = json.dumps(detail or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=True)[:2000]
    event_type, actor = event_type[:80], actor[:60]
    with mem._lock, mem.db:
        last = mem.db.execute("SELECT entry_hash FROM scrooge_audit ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = last[0] if last else GENESIS_HASH
        body = f"{ts}|{event_type}|{actor}|{detail_json}|{prev_hash}"
        entry_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        mem.db.execute(
            "INSERT INTO scrooge_audit (ts, event_type, actor, detail_json, prev_hash, entry_hash) VALUES (?,?,?,?,?,?)",
            (ts, event_type, actor, detail_json, prev_hash, entry_hash),
        )
    secure.audit(f"scrooge_{event_type}", detail)
    return {"ts": ts, "event_type": event_type, "entry_hash": entry_hash}


def verify_audit_chain(mem) -> dict[str, Any]:
    """Verify the integrity of the Scrooge hash-chained audit log."""
    init_db(mem)
    with mem._lock:
        rows = mem.db.execute(
            "SELECT seq, ts, event_type, actor, detail_json, prev_hash, entry_hash FROM scrooge_audit ORDER BY seq ASC"
        ).fetchall()
    prev = GENESIS_HASH
    for seq, ts, event_type, actor, detail_json, prev_hash, entry_hash in rows:
        if prev_hash != prev:
            return {"verified": False, "count": len(rows), "bad_seq": seq, "reason": "prev_hash mismatch"}
        expected = hashlib.sha256(f"{ts}|{event_type}|{actor}|{detail_json}|{prev_hash}".encode("utf-8")).hexdigest()
        if entry_hash != expected:
            return {"verified": False, "count": len(rows), "bad_seq": seq, "reason": "entry_hash mismatch"}
        prev = entry_hash
    return {"verified": True, "count": len(rows), "head_hash": prev}


def list_audit(mem, limit: int = 50) -> list[dict[str, Any]]:
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute(
            "SELECT seq, ts, event_type, actor, detail_json, entry_hash FROM scrooge_audit ORDER BY seq DESC LIMIT ?",
            (max(1, min(500, int(limit))),),
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def create_checkpoint(mem, label: str = "manual") -> dict[str, Any]:
    """Create a self-contained SQLite backup checkpoint for Scrooge recovery/rollback."""
    init_db(mem)
    backup_name = recovery.backup(mem)
    cid = f"chk-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT INTO scrooge_checkpoints (id, label, backup_name, created_at) VALUES (?,?,?,?)",
            (cid, str(label or "manual")[:80], backup_name, now),
        )
    record_audit(mem, "checkpoint_created", {"id": cid, "backup": backup_name})
    return {"id": cid, "label": label, "backup_name": backup_name, "created_at": now}


def rollback_checkpoint(mem, backup_name: str, *, owner_passphrase: str = "") -> dict[str, Any]:
    """Restore memory.db from a verified local backup checkpoint, as the owner."""
    backup_path = config.APP_DIR / "backups" / Path(backup_name).name
    if not backup_path.exists():
        raise FileNotFoundError(f"Backup checkpoint not found: {backup_path.name}")
    owner_auth.require_owner(owner_passphrase, "scrooge_rollback")
    recovery.restore(mem, backup_path.name)
    record_audit(mem, "checkpoint_restored", {"backup": backup_path.name}, actor="owner")
    return {"restored": True, "backup_name": backup_path.name}


def check_privacy_isolation(
    *,
    data_classification: str,
    destination: str,
    external_ai_authorized: bool = False,
) -> dict[str, Any]:
    """Block synchronizing restricted data to cloud drives or unauthorized external AI providers."""
    cls = str(data_classification or "").strip().lower()
    dest = str(destination or "").strip().lower()
    if any(m in dest for m in _CLOUD_SYNC_MARKERS) and cls in _RESTRICTED_DOMAINS:
        secure.audit("scrooge_privacy_sync_blocked", {"classification": cls, "destination": dest[:80]})
        raise PermissionError(
            f"Blocked: restricted '{cls}' data must not be synchronized to cloud storage ({destination})."
        )
    if "external_ai" in dest and not external_ai_authorized:
        secure.audit("scrooge_privacy_ai_upload_blocked", {"classification": cls})
        raise PermissionError(
            "Blocked: client or restricted materials cannot be uploaded to external AI providers without authorization."
        )
    return {"allowed": True, "classification": cls, "destination": destination}
