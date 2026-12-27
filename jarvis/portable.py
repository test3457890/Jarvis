"""Portable External SSD lifecycle, integrity verification, encrypted vault, backup, and recovery.

Designed for 1 TB / 2 TB external SSDs moving across Windows PCs without hardcoded
drive letters:
- Bootstraps portable directories (portable_data, models, knowledge, workspace, backups)
  and a drive-letter-independent Jarvis-Portable.bat launcher.
- Verifies downloaded models and dependencies against trusted SHA-256 manifests.
- Encrypts portable secrets/data using scrypt + HMAC-SHA256 authenticated encryption
  (portable across machines, unlike machine/user-bound Windows DPAPI) with lock/unlock.
- Performs online SQLite backups, PRAGMA integrity checks, WAL flush, recovery from
  verified backups after unclean drive removal, and safe eject preparation.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import config, secure

MANIFEST_FILENAME = "sha256_manifest.json"
VAULT_FILENAME = "portable_vault.enc.json"
PORTABLE_MARKER = "jarvis.portable"


def bootstrap_portable_ssd(root: str | Path) -> dict[str, Any]:
    """Create the canonical portable SSD layout and drive-letter-independent launcher."""
    base = Path(root).resolve()
    layout = config.portable_layout(base)
    for key in ("root", "data", "models", "knowledge", "workspace", "backups"):
        layout[key].mkdir(parents=True, exist_ok=True)
    for sub in ("wikipedia", "technical_docs", "cybersecurity", "reference_manuals", "user_documents"):
        (layout["knowledge"] / sub).mkdir(parents=True, exist_ok=True)

    marker = base / PORTABLE_MARKER
    if not marker.exists():
        marker.write_text(json.dumps({"format": "jarvis-portable-v1", "created": time.time()}, indent=2), encoding="utf-8")

    launcher = base / "Jarvis-Portable.bat"
    launcher_body = (
        "@echo off\r\n"
        "setlocal\r\n"
        "set \"JARVIS_PORTABLE_ROOT=%~dp0\"\r\n"
        "if \"%JARVIS_PORTABLE_ROOT:~-1%\"==\"\\\" set \"JARVIS_PORTABLE_ROOT=%JARVIS_PORTABLE_ROOT:~0,-1%\"\r\n"
        "set \"OLLAMA_MODELS=%JARVIS_PORTABLE_ROOT%\\models\"\r\n"
        "set \"OLLAMA_HOST=127.0.0.1:11434\"\r\n"
        "set \"OLLAMA_NO_CLOUD=1\"\r\n"
        "set \"HF_HUB_OFFLINE=1\"\r\n"
        "set \"TRANSFORMERS_OFFLINE=1\"\r\n"
        "set \"DO_NOT_TRACK=1\"\r\n"
        "if exist \"%JARVIS_PORTABLE_ROOT%\\.venv\\Scripts\\python.exe\" (\r\n"
        "  \"%JARVIS_PORTABLE_ROOT%\\.venv\\Scripts\\python.exe\" -m jarvis %*\r\n"
        ") else (\r\n"
        "  python -m jarvis %*\r\n"
        ")\r\n"
    )
    launcher_body = launcher_body.replace("setlocal\r\n", 'setlocal\r\ncd /d "%~dp0"\r\n')
    launcher.write_bytes(launcher_body.encode("utf-8"))
    shell = """#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$ROOT"
export JARVIS_PORTABLE_ROOT="$ROOT" OLLAMA_MODELS="$ROOT/models"
export OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NO_CLOUD=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 DO_NOT_TRACK=1
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  exec "$ROOT/.venv/bin/python" -m jarvis "$@"
fi
exec python3 -m jarvis "$@"
"""
    launchers = {"windows": str(launcher)}
    for system, name in (("macos", "Jarvis-Portable.command"), ("linux", "Jarvis-Portable.sh")):
        target = base / name
        target.write_text(shell, encoding="utf-8")
        target.chmod(0o755)
        launchers[system] = str(target)
    return {
        "root": str(base),
        "marker": str(marker),
        "launcher": str(launcher),
        "launchers": launchers,
        "directories": {k: str(v) for k, v in layout.items()},
    }


def compute_sha256(path: str | Path) -> str:
    """Compute lowercase SHA-256 hex digest for a file in bounded 1 MiB chunks."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def write_integrity_manifest(root: str | Path, rel_paths: list[str]) -> Path:
    """Record trusted SHA-256 digests for models/dependencies relative to portable root."""
    base = Path(root).resolve()
    entries = {}
    for rel in rel_paths:
        clean = str(rel).replace("\\", "/").lstrip("/")
        target = (base / clean).resolve()
        if base not in target.parents and target != base:
            raise ValueError(f"Path '{rel}' escapes portable root.")
        if not target.is_file():
            raise FileNotFoundError(f"Cannot hash missing file: {target}")
        entries[clean] = {"sha256": compute_sha256(target), "size": target.stat().st_size}
    manifest_path = base / "portable_data" / MANIFEST_FILENAME
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps({"version": 1, "files": entries}, indent=2, sort_keys=True), encoding="utf-8")
    return manifest_path


def verify_integrity_manifest(root: str | Path, expected_hashes: dict[str, str] | None = None) -> dict[str, Any]:
    """Verify portable files against trusted SHA-256 digests. Fails closed on mismatch."""
    base = Path(root).resolve()
    if expected_hashes is not None:
        files = {k.replace("\\", "/").lstrip("/"): {"sha256": v.lower()} for k, v in expected_hashes.items()}
    else:
        manifest_path = base / "portable_data" / MANIFEST_FILENAME
        if not manifest_path.is_file():
            return {"ok": False, "checked": 0, "mismatches": [], "missing": [MANIFEST_FILENAME]}
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = data.get("files") or {}

    mismatches = []
    missing = []
    checked = 0
    for rel, meta in files.items():
        target = (base / rel).resolve()
        if base not in target.parents or not target.is_file():
            missing.append(rel)
            continue
        actual = compute_sha256(target)
        expected = str(meta.get("sha256", "")).lower()
        checked += 1
        if not hmac.compare_digest(actual, expected):
            mismatches.append({"file": rel, "expected": expected, "actual": actual})

    ok = not mismatches and not missing
    if not ok:
        secure.audit("portable_integrity_failed", {"mismatches": len(mismatches), "missing": len(missing)})
    return {"ok": ok, "checked": checked, "mismatches": mismatches, "missing": missing}


def _derive_keys(passphrase: str, salt: bytes) -> tuple[bytes, bytes]:
    master = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=64)
    return master[:32], master[32:]


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = []
    counter = 0
    produced = 0
    while produced < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        blocks.append(block)
        produced += len(block)
        counter += 1
    return b"".join(blocks)[:length]


class PortableVault:
    """Cross-PC encrypted JSON store with explicit lock/unlock state."""

    def __init__(self, vault_path: str | Path):
        self.path = Path(vault_path)
        self._data: dict[str, Any] | None = None

    def is_locked(self) -> bool:
        return self._data is None

    def lock(self) -> None:
        self._data = None

    def save_encrypted(self, data: dict[str, Any], passphrase: str) -> None:
        if not passphrase or len(passphrase) < 8:
            raise ValueError("Passphrase must be at least 8 characters.")
        plaintext = json.dumps(data, sort_keys=True).encode("utf-8")
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(16)
        enc_key, mac_key = _derive_keys(passphrase, salt)
        stream = _keystream(enc_key, nonce, len(plaintext))
        ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
        tag = hmac.new(mac_key, salt + nonce + ciphertext, hashlib.sha256).digest()
        envelope = {
            "v": 1,
            "kdf": "scrypt",
            "salt": base64.b64encode(salt).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
            "mac": base64.b64encode(tag).decode("ascii"),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        self._data = dict(data)

    def unlock(self, passphrase: str) -> dict[str, Any]:
        if not self.path.is_file():
            raise FileNotFoundError("Portable vault does not exist.")
        env = json.loads(self.path.read_text(encoding="utf-8"))
        salt = base64.b64decode(env["salt"])
        nonce = base64.b64decode(env["nonce"])
        ciphertext = base64.b64decode(env["ciphertext"])
        tag = base64.b64decode(env["mac"])
        enc_key, mac_key = _derive_keys(passphrase, salt)
        expected_tag = hmac.new(mac_key, salt + nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected_tag):
            raise PermissionError("Invalid passphrase or corrupted portable vault.")
        stream = _keystream(enc_key, nonce, len(ciphertext))
        plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
        self._data = json.loads(plaintext.decode("utf-8"))
        return dict(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        if self._data is None:
            raise PermissionError("Portable vault is locked.")
        return self._data.get(key, default)


def check_sqlite_integrity(db_path: str | Path) -> dict[str, Any]:
    """Run SQLite PRAGMA integrity_check on a database file."""
    p = Path(db_path)
    if not p.is_file():
        return {"ok": False, "detail": "Database file missing."}
    try:
        conn = sqlite3.connect(p)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            ok = bool(row and str(row[0]).lower() == "ok")
            return {"ok": ok, "detail": str(row[0] if row else "unknown")}
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "detail": str(exc)[:200]}


def backup_portable_state(app_dir: str | Path, backups_dir: str | Path) -> dict[str, Any]:
    """Create a consistent online SQLite backup + config snapshot with SHA-256 verification."""
    src_dir = Path(app_dir)
    dst_root = Path(backups_dir)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = dst_root / f"backup-{stamp}-{secrets.token_hex(3)}"
    target.mkdir(parents=True, exist_ok=True)

    backed_up = []
    db_src = src_dir / "memory.db"
    if db_src.is_file():
        db_dst = target / "memory.db"
        src_conn = sqlite3.connect(db_src)
        dst_conn = sqlite3.connect(db_dst)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        backed_up.append("memory.db")

    for name in ("config.json", VAULT_FILENAME):
        f = src_dir / name
        if f.is_file():
            shutil.copy2(f, target / name)
            backed_up.append(name)

    hashes = {name: compute_sha256(target / name) for name in backed_up}
    (target / "backup_manifest.json").write_text(
        json.dumps({"created": time.time(), "files": hashes}, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    secure.audit("portable_backup_created", {"files": backed_up})
    return {"backup_dir": str(target), "files": backed_up, "hashes": hashes}


def recover_database(db_path: str | Path, backups_dir: str | Path) -> dict[str, Any]:
    """Verify SQLite integrity; if corrupted, restore from the latest SHA-256-verified backup."""
    target = Path(db_path)
    status = check_sqlite_integrity(target)
    if status["ok"]:
        return {"recovered": False, "status": "healthy", "detail": status["detail"]}

    broot = Path(backups_dir)
    if not broot.is_dir():
        return {"recovered": False, "status": "unrecoverable", "detail": "No backups directory."}

    candidates = sorted((d for d in broot.iterdir() if d.is_dir() and (d / "memory.db").is_file()), reverse=True)
    for cand in candidates:
        manifest_file = cand / "backup_manifest.json"
        if manifest_file.is_file():
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            expected = (manifest.get("files") or {}).get("memory.db", "")
            if expected and not hmac.compare_digest(compute_sha256(cand / "memory.db"), expected.lower()):
                continue
        if not check_sqlite_integrity(cand / "memory.db")["ok"]:
            continue
        if target.is_file():
            shutil.copy2(target, target.with_name(f"memory.corrupt-{int(time.time())}.db"))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cand / "memory.db", target)
        secure.audit("portable_db_recovered", {"from_backup": cand.name})
        return {"recovered": True, "status": "restored", "backup_used": str(cand)}

    return {"recovered": False, "status": "unrecoverable", "detail": "No valid verified backup found."}


def safe_shutdown_and_prepare_eject(mem, app_dir: str | Path, backups_dir: str | Path, vault: PortableVault | None = None) -> dict[str, Any]:
    """Flush SQLite WAL, close DB connection cleanly, create verified backup, and lock vault."""
    if mem is not None and getattr(mem, "db", None) is not None:
        with mem._lock:
            try:
                mem.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                mem.db.commit()
            except sqlite3.Error:
                pass
            mem.db.close()
            mem.db = None
    backup = backup_portable_state(app_dir, backups_dir)
    if vault is not None:
        vault.lock()
    return {"safe_to_eject": True, "backup": backup, "vault_locked": vault.is_locked() if vault else None}


def portable_model_bundle_plan(capacity_gb=2000):
    from . import providers, setupwizard
    if not 1 <= capacity_gb <= 2000:
        raise ValueError("Portable capacity must be 1 to 2000 GB")
    models = list(setupwizard.PROFILE_DOWNLOADS["portable-2tb"]["models"])
    details = providers.estimate_model_storage(models)
    return {**details, "capacity_gb":capacity_gb, "fits":details["total_disk_gb"] <= capacity_gb,
            "note":"Plan only; actual downloads require explicit setup approval and sufficient disk space."}
