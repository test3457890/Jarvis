"""Separate Encrypted Identity Vault for Sentinel Privacy Shield.

Isolation & Cryptographic Guarantees:
- Stored in its own dedicated directory (`<APP_DIR>/identity_vault/`), completely isolated
  from general AI memory (`memory.db`), chat histories, embedding databases, collective
  memory, cloud-sync folders, Git repositories, diagnostic reports, ordinary logs,
  Scrooge financial tables, and CAP/university records.
- Uses ONLY established, independently reviewed cryptographic primitives from the
  `cryptography` library:
    * AES-256-GCM (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`) for
      authenticated encryption of vault records and key wrapping.
    * Scrypt (`cryptography.hazmat.primitives.kdf.scrypt.Scrypt`) for deriving
      passphrase-wrapping and recovery-key-wrapping keys.
  No custom cryptography is implemented.
- Protects the OS-bound master secret via native OS credential storage:
    * Windows: DPAPI (`CryptProtectData` / `CryptUnprotectData`, `UI_FORBIDDEN`)
    * macOS: Keychain (`security add-generic-password` / `find-generic-password`)
    * Linux: Secret Service (`secret-tool` or `keyring` backed by SecretService/KWallet)
  Fails CLOSED (`VaultBackendUnavailableError`) whenever no supported OS credential
  storage backend is available.
- Requires owner authentication (passphrase or recovery key) to unlock.
- Supports automatic idle locking, recovery-key planning, encrypted backup/restore,
  and explicit secure deletion.
- NEVER exposes raw vault contents to any AI model or LLM tool call.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import config, secure

AI_ACCESS_PROHIBITED = True
VAULT_VERSION = 1
DEFAULT_AUTO_LOCK_SECONDS = 300
MIN_PASSPHRASE_LENGTH = 10

_SCRYPT_N = 2**15  # 32768 (~32 MB memory, strong interactive desktop KDF)
_SCRYPT_R = 8
_SCRYPT_P = 1

_CLOUD_SYNC_MARKERS = (
    "onedrive",
    "dropbox",
    "icloud",
    "mobile documents",
    "google drive",
    "googledrive",
    "box sync",
    "mega",
)

ALLOWED_RECORD_CATEGORIES = frozenset({
    "approved_name_alias",
    "email_address",
    "phone_number",
    "username_handle",
    "social_profile",
    "github_identity",
    "contact_address",
    "recovery_reference",
    "institution_contact",
    "incident_evidence_note",
})

# SSN storage is explicitly NOT required for monitoring and is discouraged.
RESTRICTED_IDENTIFIER_TYPES = frozenset({
    "full_ssn",
    "government_id_document",
    "banking_credential",
    "account_password",
})


class VaultError(RuntimeError):
    """Base error for Identity Vault operations."""


class VaultBackendUnavailableError(VaultError):
    """Raised when no supported OS credential storage backend is available (fail closed)."""


class VaultLockedError(PermissionError):
    """Raised when attempting sensitive vault access while locked."""


class VaultAuthError(PermissionError):
    """Raised on invalid owner authentication or unauthorized AI access."""


class VaultIsolationError(PermissionError):
    """Raised when a vault path violates isolation rules (Git repo, cloud sync, memory dir)."""


class OSKeyBackend(Protocol):
    """Interface for OS-native credential storage used to seal the vault's host key."""

    name: str

    def available(self) -> bool: ...
    def store(self, key_id: str, secret_bytes: bytes) -> None: ...
    def load(self, key_id: str) -> bytes | None: ...
    def delete(self, key_id: str) -> None: ...


class _WindowsDPAPIBackend:
    name = "windows_dpapi"

    def __init__(self, key_dir: Path) -> None:
        self._key_dir = key_dir

    def available(self) -> bool:
        return os.name == "nt" and hasattr(ctypes, "windll") and hasattr(ctypes.windll, "crypt32")

    def _blob_path(self, key_id: str) -> Path:
        safe = hashlib.sha256(key_id.encode("utf-8")).hexdigest()[:24]
        return self._key_dir / f".dpapi_{safe}.bin"

    def _dpapi_call(self, data: bytes, encrypt: bool) -> bytes:
        class _Blob(ctypes.Structure):
            _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        buf = ctypes.create_string_buffer(data, len(data))
        inp = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out = _Blob()
        crypt32 = ctypes.windll.crypt32
        UI_FORBIDDEN = 0x01
        if encrypt:
            ok = crypt32.CryptProtectData(
                ctypes.byref(inp),
                ctypes.c_wchar_p("JarvisSentinelVault"),
                None, None, None, UI_FORBIDDEN, ctypes.byref(out),
            )
        else:
            ok = crypt32.CryptUnprotectData(
                ctypes.byref(inp), None, None, None, None, UI_FORBIDDEN, ctypes.byref(out),
            )
        if not ok:
            raise ctypes.WinError()
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def store(self, key_id: str, secret_bytes: bytes) -> None:
        if not self.available():
            raise VaultBackendUnavailableError("Windows DPAPI is not available on this host.")
        self._key_dir.mkdir(parents=True, exist_ok=True)
        sealed = self._dpapi_call(secret_bytes, encrypt=True)
        secure.write_atomic(self._blob_path(key_id), sealed)

    def load(self, key_id: str) -> bytes | None:
        if not self.available():
            raise VaultBackendUnavailableError("Windows DPAPI is not available on this host.")
        p = self._blob_path(key_id)
        if not p.is_file():
            return None
        return self._dpapi_call(p.read_bytes(), encrypt=False)

    def delete(self, key_id: str) -> None:
        _secure_unlink(self._blob_path(key_id))


class _MacOSKeychainBackend:
    name = "macos_keychain"
    _SERVICE = "com.jarvis.sentinel.identity_vault"

    def available(self) -> bool:
        return platform.system() == "Darwin" and shutil.which("security") is not None

    def store(self, key_id: str, secret_bytes: bytes) -> None:
        if not self.available():
            raise VaultBackendUnavailableError("macOS Keychain (`security`) is unavailable.")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", key_id):
            raise ValueError("Invalid vault key name.")
        encoded = base64.b64encode(secret_bytes).decode("ascii")
        # The command is sent as input. Arguments would show the key to every program on this computer.
        subprocess.run(
            ["security", "-i"],
            input=f'add-generic-password -U -s "{self._SERVICE}" -a "{key_id}" -w "{encoded}"\n',
            capture_output=True, text=True, timeout=10, check=False,
        )
        # Interactive mode does not report a failed command, so read the key back.
        stored = self.load(key_id)
        if stored is None or not hmac.compare_digest(stored, secret_bytes):
            raise VaultBackendUnavailableError("Failed to store vault key in macOS Keychain.")

    def load(self, key_id: str) -> bytes | None:
        if not self.available():
            raise VaultBackendUnavailableError("macOS Keychain (`security`) is unavailable.")
        proc = subprocess.run(
            ["security", "find-generic-password", "-s", self._SERVICE, "-a", key_id, "-w"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if proc.returncode != 0:
            return None
        return base64.b64decode(proc.stdout.strip().encode("ascii"))

    def delete(self, key_id: str) -> None:
        if not self.available():
            return
        subprocess.run(
            ["security", "delete-generic-password", "-s", self._SERVICE, "-a", key_id],
            capture_output=True, text=True, timeout=10, check=False,
        )


class _LinuxSecretServiceBackend:
    name = "linux_secret_service"
    _ATTR_SERVICE = "jarvis-sentinel-vault"

    def available(self) -> bool:
        if platform.system() != "Linux":
            return False
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return False
        if shutil.which("secret-tool") is not None:
            try:
                proc = subprocess.run(
                    ["secret-tool", "lookup", "service", self._ATTR_SERVICE, "account", "__probe__"],
                    capture_output=True, text=True, timeout=3, check=False,
                )
                # Return code 0 (found) or 1 (not found) indicates working Secret Service daemon;
                # stderr with D-Bus / cannot autolaunch means unavailable.
                err = (proc.stderr or "").lower()
                if "cannot autolaunch" in err or "no such interface" in err or "failed to connect" in err:
                    return False
                return proc.returncode in (0, 1)
            except (OSError, subprocess.SubprocessError):
                return False
        try:
            import keyring
            kr = keyring.get_keyring()
            cls_name = type(kr).__name__.lower()
            if any(bad in cls_name for bad in ("fail", "null", "plaintext", "chainer")):
                return False
            return any(ok in cls_name for ok in ("secretservice", "kwallet", "libsecret"))
        except Exception:
            return False

    def store(self, key_id: str, secret_bytes: bytes) -> None:
        if not self.available():
            raise VaultBackendUnavailableError("Linux Secret Service is unavailable on this host.")
        encoded = base64.b64encode(secret_bytes).decode("ascii")
        if shutil.which("secret-tool") is not None:
            proc = subprocess.run(
                ["secret-tool", "store", "--label", "Jarvis Sentinel Identity Vault",
                 "service", self._ATTR_SERVICE, "account", key_id],
                input=encoded, capture_output=True, text=True, timeout=10, check=False,
            )
            if proc.returncode != 0:
                raise VaultBackendUnavailableError("Failed to store vault key in Linux Secret Service.")
            return
        import keyring
        keyring.set_password(self._ATTR_SERVICE, key_id, encoded)

    def load(self, key_id: str) -> bytes | None:
        if not self.available():
            raise VaultBackendUnavailableError("Linux Secret Service is unavailable on this host.")
        if shutil.which("secret-tool") is not None:
            proc = subprocess.run(
                ["secret-tool", "lookup", "service", self._ATTR_SERVICE, "account", key_id],
                capture_output=True, text=True, timeout=10, check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return None
            return base64.b64decode(proc.stdout.strip().encode("ascii"))
        import keyring
        val = keyring.get_password(self._ATTR_SERVICE, key_id)
        return base64.b64decode(val.encode("ascii")) if val else None

    def delete(self, key_id: str) -> None:
        if not self.available():
            return
        if shutil.which("secret-tool") is not None:
            subprocess.run(
                ["secret-tool", "clear", "service", self._ATTR_SERVICE, "account", key_id],
                capture_output=True, text=True, timeout=10, check=False,
            )
            return
        try:
            import keyring
            keyring.delete_password(self._ATTR_SERVICE, key_id)
        except Exception:
            pass


def detect_os_key_backend(vault_dir: Path | None = None) -> tuple[OSKeyBackend | None, dict[str, Any]]:
    """Detect the appropriate native OS credential storage backend.

    Returns (backend_or_None, status_dict). Never falls back to plaintext files.
    """
    target_dir = vault_dir or default_vault_dir()
    sys_name = platform.system()
    candidates: list[OSKeyBackend] = []
    if os.name == "nt":
        candidates.append(_WindowsDPAPIBackend(target_dir))
    elif sys_name == "Darwin":
        candidates.append(_MacOSKeychainBackend())
    elif sys_name == "Linux":
        candidates.append(_LinuxSecretServiceBackend())

    for backend in candidates:
        if backend.available():
            return backend, {
                "available": True,
                "backend": backend.name,
                "os": sys_name,
                "fail_closed": True,
                "detail": f"OS credential backend '{backend.name}' is available.",
            }
    return None, {
        "available": False,
        "backend": "none",
        "os": sys_name,
        "fail_closed": True,
        "detail": (
            f"No supported OS credential storage backend available on {sys_name} "
            "(requires Windows DPAPI, macOS Keychain, or Linux Secret Service). "
            "Identity Vault fails closed until a supported backend is active."
        ),
    }


def default_vault_dir() -> Path:
    return config.APP_DIR / "identity_vault"


def validate_vault_isolation(vault_dir: Path) -> Path:
    """Enforce strict filesystem isolation for the Identity Vault directory."""
    resolved = Path(vault_dir).expanduser().resolve()
    if resolved.is_symlink():
        raise VaultIsolationError("Identity vault directory cannot be a symbolic link.")

    # Never inside a Git repository
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise VaultIsolationError(
                "Identity vault cannot reside inside a Git repository."
            )

    # Never inside common cloud synchronization folders
    lower_path = str(resolved).replace("\\", "/").lower()
    for marker in _CLOUD_SYNC_MARKERS:
        if f"/{marker}/" in lower_path or lower_path.endswith(f"/{marker}"):
            raise VaultIsolationError(
                f"Identity vault cannot reside inside a cloud synchronization folder ({marker})."
            )

    # Never overlapping collective memory, notes, or general memory database file
    forbidden_names = {"memory.db", "collective-memory", "notes", "scrooge"}
    if resolved.name.lower() in forbidden_names:
        raise VaultIsolationError(
            f"Identity vault cannot share directory '{resolved.name}' with AI memory or Scrooge."
        )

    return resolved


def _derive_kek(secret_text: str, salt: bytes, *, n: int = _SCRYPT_N) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=n, r=_SCRYPT_R, p=_SCRYPT_P)
    return kdf.derive(secret_text.encode("utf-8"))


def _aead_encrypt(key: bytes, plaintext: bytes, aad: bytes) -> dict[str, str]:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, plaintext, aad)
    return {
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
    }


def _aead_decrypt(key: bytes, box: dict[str, str], aad: bytes) -> bytes:
    nonce = base64.b64decode(box["nonce"].encode("ascii"))
    ct = base64.b64decode(box["ciphertext"].encode("ascii"))
    return AESGCM(key).decrypt(nonce, ct, aad)


def _combine_host_and_user_key(host_key: bytes, user_key: bytes) -> bytes:
    """Bind user passphrase KEK with OS-stored host secret via HMAC-SHA256."""
    return hmac.new(host_key, user_key, hashlib.sha256).digest()


def _chmod_owner_only(path: Path, is_dir: bool = False) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, 0o700 if is_dir else 0o600)
    except OSError:
        pass


def _secure_unlink(path: Path) -> bool:
    """Overwrite file contents with random bytes before deleting."""
    if not path.exists() or not path.is_file():
        return False
    try:
        size = path.stat().st_size
        if size > 0:
            with path.open("r+b") as fh:
                fh.write(secrets.token_bytes(size))
                fh.flush()
                os.fsync(fh.fileno())
    except OSError:
        pass
    try:
        path.unlink()
        return True
    except OSError:
        return False


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def mask_identifier(value: str, category: str = "") -> str:
    """Redact sensitive identifiers for safe UI summaries, logs, and notifications."""
    raw = str(value or "").strip()
    if not raw:
        return "[empty]"
    if category == "email_address" or ("@" in raw and "." in raw.split("@")[-1]):
        local, _, domain = raw.partition("@")
        vis = local[:1] + "***" if local else "***"
        return f"{vis}@{domain}"
    if category == "phone_number" or sum(ch.isdigit() for ch in raw) >= 7:
        digits = "".join(ch for ch in raw if ch.isdigit())
        return f"***-***-{digits[-4:]}" if len(digits) >= 4 else "[redacted-phone]"
    if len(raw) <= 3:
        return "***"
    return raw[0] + ("*" * min(6, len(raw) - 2)) + raw[-1]


def reject_ai_vault_request(caller_role: str = "ai") -> None:
    """Hard code-level barrier: AI models/tools can NEVER read vault contents."""
    if str(caller_role or "").strip().lower() != "owner":
        secure.audit("sentinel_vault_ai_access_blocked", {"caller_role": str(caller_role)[:32]})
        raise VaultAuthError(
            "Identity Vault contents are strictly isolated and are NEVER exposed to AI models."
        )


class IdentityVault:
    """Separate encrypted identity vault with OS credential binding and auto-lock."""

    def __init__(
        self,
        vault_dir: Path | None = None,
        *,
        backend: OSKeyBackend | None = None,
        auto_lock_seconds: int = DEFAULT_AUTO_LOCK_SECONDS,
        scrypt_n: int = _SCRYPT_N,
    ) -> None:
        self.vault_dir = validate_vault_isolation(vault_dir or default_vault_dir())
        self._injected_backend = backend
        self.auto_lock_seconds = max(30, min(int(auto_lock_seconds), 3600))
        self._scrypt_n = int(scrypt_n)
        self._lock = threading.RLock()
        self._dek: bytearray | None = None
        self._last_activity: float = 0.0

    @property
    def _manifest_path(self) -> Path:
        return self.vault_dir / "vault.meta.json"

    @property
    def _records_path(self) -> Path:
        return self.vault_dir / "vault.records.enc"

    def _resolve_backend(self) -> OSKeyBackend:
        if self._injected_backend is not None:
            if not self._injected_backend.available():
                raise VaultBackendUnavailableError(
                    f"Credential backend '{self._injected_backend.name}' is unavailable."
                )
            return self._injected_backend
        backend, info = detect_os_key_backend(self.vault_dir)
        if backend is None:
            raise VaultBackendUnavailableError(info["detail"])
        return backend

    def backend_status(self) -> dict[str, Any]:
        if self._injected_backend is not None:
            avail = bool(self._injected_backend.available())
            return {
                "available": avail,
                "backend": self._injected_backend.name,
                "os": platform.system(),
                "fail_closed": True,
                "detail": (
                    f"Credential backend '{self._injected_backend.name}' is available."
                    if avail else f"Credential backend '{self._injected_backend.name}' unavailable."
                ),
            }
        _, info = detect_os_key_backend(self.vault_dir)
        return info

    def is_initialized(self) -> bool:
        return self._manifest_path.is_file() and self._records_path.is_file()

    def is_unlocked(self, *, now: float | None = None) -> bool:
        with self._lock:
            if self._dek is None:
                return False
            ts = time.monotonic() if now is None else float(now)
            if ts - self._last_activity > self.auto_lock_seconds:
                self._zero_dek()
                secure.audit("sentinel_vault_auto_locked", {})
                return False
            return True

    def _zero_dek(self) -> None:
        if self._dek is not None:
            for i in range(len(self._dek)):
                self._dek[i] = 0
            self._dek = None
            self._last_activity = 0.0

    def lock(self) -> dict[str, Any]:
        """Immediately zero the in-memory data encryption key and lock the vault."""
        with self._lock:
            was_unlocked = self._dek is not None
            self._zero_dek()
        secure.audit("sentinel_vault_locked", {"was_unlocked": was_unlocked})
        return {"locked": True, "was_unlocked": was_unlocked}

    def _touch(self) -> bytes:
        with self._lock:
            if not self.is_unlocked():
                raise VaultLockedError("Identity Vault is locked. Owner authentication is required.")
            self._last_activity = time.monotonic()
            return bytes(self._dek)

    def initialize(self, passphrase: str, *, caller_role: str = "owner") -> dict[str, Any]:
        """Initialize a new encrypted identity vault and return a one-time recovery key."""
        reject_ai_vault_request(caller_role)
        clean_pw = str(passphrase or "")
        if len(clean_pw) < MIN_PASSPHRASE_LENGTH:
            raise ValueError(f"Owner passphrase must be at least {MIN_PASSPHRASE_LENGTH} characters.")
        backend = self._resolve_backend()

        with self._lock:
            if self.is_initialized():
                raise VaultError("Identity Vault is already initialized. Unlock or explicitly delete it first.")
            self.vault_dir.mkdir(parents=True, exist_ok=True)
            _chmod_owner_only(self.vault_dir, is_dir=True)

            vault_id = f"vault-{secrets.token_hex(8)}"
            host_key = secrets.token_bytes(32)
            dek = secrets.token_bytes(32)
            pw_salt = secrets.token_bytes(16)
            rec_salt = secrets.token_bytes(16)

            # High-entropy printable recovery key (256 bits -> grouped base32-like hex)
            rec_raw = secrets.token_hex(32).upper()
            recovery_key = "-".join(rec_raw[i:i + 8] for i in range(0, len(rec_raw), 8))

            pw_kek = _combine_host_and_user_key(host_key, _derive_kek(clean_pw, pw_salt, n=self._scrypt_n))
            rec_kek = _derive_kek(recovery_key, rec_salt, n=self._scrypt_n)

            aad = f"jarvis-identity-vault:{VAULT_VERSION}:{vault_id}".encode("utf-8")
            wrapped_dek_pw = _aead_encrypt(pw_kek, dek, aad + b":pw")
            wrapped_dek_rec = _aead_encrypt(rec_kek, dek, aad + b":recovery")

            backend.store(vault_id, host_key)

            manifest = {
                "version": VAULT_VERSION,
                "vault_id": vault_id,
                "created_at": _now_iso(),
                "cipher": "AES-256-GCM",
                "kdf": "scrypt",
                "scrypt_n": self._scrypt_n,
                "os_backend": backend.name,
                "pw_salt": base64.b64encode(pw_salt).decode("ascii"),
                "rec_salt": base64.b64encode(rec_salt).decode("ascii"),
                "wrapped_dek_pw": wrapped_dek_pw,
                "wrapped_dek_rec": wrapped_dek_rec,
                "ai_access_prohibited": True,
                "record_count": 0,
                "last_backup_at": None,
            }
            self._write_records_locked(dek, vault_id, [])
            self._write_manifest(manifest)

            self._dek = bytearray(dek)
            self._last_activity = time.monotonic()

        secure.audit("sentinel_vault_initialized", {"backend": backend.name})
        return {
            "initialized": True,
            "vault_id": vault_id,
            "backend": backend.name,
            "cipher": "AES-256-GCM",
            "kdf": "scrypt",
            "recovery_key": recovery_key,
            "recovery_notice": (
                "Store this recovery key offline in a physically secure place. "
                "It is shown once and is never logged or shared with any AI model."
            ),
        }

    def unlock(self, passphrase: str, *, caller_role: str = "owner") -> dict[str, Any]:
        """Unlock the vault using the owner passphrase + OS credential backend."""
        reject_ai_vault_request(caller_role)
        if not self.is_initialized():
            raise VaultError("Identity Vault is not initialized.")
        backend = self._resolve_backend()

        with self._lock:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            vault_id = manifest["vault_id"]
            host_key = backend.load(vault_id)
            if not host_key:
                raise VaultBackendUnavailableError(
                    "OS credential backend does not hold the sealing key for this vault. "
                    "Use your offline recovery key to restore access."
                )
            pw_salt = base64.b64decode(manifest["pw_salt"].encode("ascii"))
            scrypt_n = int(manifest.get("scrypt_n", _SCRYPT_N))
            pw_kek = _combine_host_and_user_key(host_key, _derive_kek(str(passphrase or ""), pw_salt, n=scrypt_n))
            aad = f"jarvis-identity-vault:{manifest['version']}:{vault_id}".encode("utf-8")
            try:
                dek = _aead_decrypt(pw_kek, manifest["wrapped_dek_pw"], aad + b":pw")
            except InvalidTag:
                secure.audit("sentinel_vault_unlock_failed", {"reason": "invalid_passphrase"})
                raise VaultAuthError("Invalid vault passphrase or host key mismatch.") from None

            self._dek = bytearray(dek)
            self._last_activity = time.monotonic()

        secure.audit("sentinel_vault_unlocked", {"method": "passphrase"})
        return {"unlocked": True, "vault_id": vault_id, "auto_lock_seconds": self.auto_lock_seconds}

    def recover_with_key(self, recovery_key: str, new_passphrase: str, *, caller_role: str = "owner") -> dict[str, Any]:
        """Recover the vault DEK using the offline recovery key and re-seal with a new passphrase."""
        reject_ai_vault_request(caller_role)
        if not self.is_initialized():
            raise VaultError("Identity Vault is not initialized.")
        clean_pw = str(new_passphrase or "")
        if len(clean_pw) < MIN_PASSPHRASE_LENGTH:
            raise ValueError(f"New passphrase must be at least {MIN_PASSPHRASE_LENGTH} characters.")
        backend = self._resolve_backend()

        with self._lock:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            vault_id = manifest["vault_id"]
            rec_salt = base64.b64decode(manifest["rec_salt"].encode("ascii"))
            scrypt_n = int(manifest.get("scrypt_n", _SCRYPT_N))
            rec_kek = _derive_kek(str(recovery_key or "").strip().upper(), rec_salt, n=scrypt_n)
            aad = f"jarvis-identity-vault:{manifest['version']}:{vault_id}".encode("utf-8")
            try:
                dek = _aead_decrypt(rec_kek, manifest["wrapped_dek_rec"], aad + b":recovery")
            except InvalidTag:
                secure.audit("sentinel_vault_recovery_failed", {})
                raise VaultAuthError("Invalid recovery key.") from None

            new_pw_salt = secrets.token_bytes(16)
            # Keep a working host key. Replacing it first would break the old passphrase if saving failed after it.
            new_host_key = backend.load(vault_id)
            if not new_host_key:
                new_host_key = secrets.token_bytes(32)
                backend.store(vault_id, new_host_key)
            new_pw_kek = _combine_host_and_user_key(new_host_key, _derive_kek(clean_pw, new_pw_salt, n=scrypt_n))
            manifest["pw_salt"] = base64.b64encode(new_pw_salt).decode("ascii")
            manifest["wrapped_dek_pw"] = _aead_encrypt(new_pw_kek, dek, aad + b":pw")
            manifest["os_backend"] = backend.name
            manifest["recovered_at"] = _now_iso()
            self._write_manifest(manifest)

            self._dek = bytearray(dek)
            self._last_activity = time.monotonic()

        secure.audit("sentinel_vault_recovered", {"backend": backend.name})
        return {"recovered": True, "unlocked": True, "vault_id": vault_id}

    def _read_records_locked(self, dek: bytes, vault_id: str) -> list[dict[str, Any]]:
        box = json.loads(self._records_path.read_text(encoding="utf-8"))
        aad = f"jarvis-identity-vault-records:{VAULT_VERSION}:{vault_id}".encode("utf-8")
        raw = _aead_decrypt(dek, box, aad)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, list):
            raise VaultError("Vault records payload is corrupted.")
        return data

    def _write_manifest(self, manifest: dict[str, Any]) -> None:
        """Replace the manifest in one step. It holds both wrapped keys, so a partial write would lose the vault."""
        secure.write_atomic(self._manifest_path, json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"))

    def _write_records_locked(self, dek: bytes, vault_id: str, records: list[dict[str, Any]]) -> None:
        aad = f"jarvis-identity-vault-records:{VAULT_VERSION}:{vault_id}".encode("utf-8")
        plaintext = json.dumps(records, separators=(",", ":"), sort_keys=True).encode("utf-8")
        box = _aead_encrypt(dek, plaintext, aad)
        secure.write_atomic(self._records_path, json.dumps(box, indent=2, sort_keys=True).encode("utf-8"))

    def add_record(
        self,
        *,
        category: str,
        label: str,
        value: str,
        owner_authorized: bool = True,
        notes: str = "",
        caller_role: str = "owner",
    ) -> dict[str, Any]:
        """Store an encrypted personal identity record inside the isolated vault."""
        reject_ai_vault_request(caller_role)
        cat = str(category or "").strip().lower()
        if cat in RESTRICTED_IDENTIFIER_TYPES:
            raise ValueError(
                f"Category '{cat}' is restricted; Sentinel does not require storing SSNs, "
                "passwords, government ID documents, or banking credentials."
            )
        if cat not in ALLOWED_RECORD_CATEGORIES:
            raise ValueError(f"Unsupported vault category '{cat}'.")
        if not owner_authorized:
            raise PermissionError("Explicit owner authorization is required to store an identity record.")
        clean_label = str(label or "").strip()[:80]
        clean_val = str(value or "").strip()[:500]
        if not clean_label or not clean_val:
            raise ValueError("Both label and value are required.")

        dek = self._touch()
        with self._lock:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            vault_id = manifest["vault_id"]
            records = self._read_records_locked(dek, vault_id)
            rec_id = f"idrec-{secrets.token_hex(6)}"
            entry = {
                "id": rec_id,
                "category": cat,
                "label": clean_label,
                "value": clean_val,
                "notes": str(notes or "").strip()[:300],
                "owner_authorized": True,
                "created_at": _now_iso(),
            }
            records.append(entry)
            self._write_records_locked(dek, vault_id, records)
            manifest["record_count"] = len(records)
            self._write_manifest(manifest)

        secure.audit("sentinel_vault_record_added", {"category": cat, "id": rec_id})
        return {
            "id": rec_id,
            "category": cat,
            "label": clean_label,
            "masked_value": mask_identifier(clean_val, cat),
            "created_at": entry["created_at"],
        }

    def list_records(self, *, reveal: bool = False, caller_role: str = "owner") -> list[dict[str, Any]]:
        """List stored records. Sensitive values are redacted unless owner explicitly requests reveal."""
        reject_ai_vault_request(caller_role)
        dek = self._touch()
        with self._lock:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            records = self._read_records_locked(dek, manifest["vault_id"])
        out = []
        for rec in records:
            item = {
                "id": rec["id"],
                "category": rec["category"],
                "label": rec["label"],
                "masked_value": mask_identifier(rec["value"], rec["category"]),
                "created_at": rec["created_at"],
            }
            if reveal:
                item["value"] = rec["value"]
                item["notes"] = rec.get("notes", "")
            out.append(item)
        return out

    def delete_record(self, record_id: str, *, caller_role: str = "owner") -> bool:
        reject_ai_vault_request(caller_role)
        dek = self._touch()
        with self._lock:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            vault_id = manifest["vault_id"]
            records = self._read_records_locked(dek, vault_id)
            kept = [r for r in records if r.get("id") != record_id]
            if len(kept) == len(records):
                return False
            self._write_records_locked(dek, vault_id, kept)
            # A deleted record must not stay in the copy kept for undoing a restore.
            _secure_unlink(self._previous_records_path)
            manifest["record_count"] = len(kept)
            self._write_manifest(manifest)
        secure.audit("sentinel_vault_record_deleted", {"id": record_id})
        return True

    def create_encrypted_backup(
        self,
        backup_path: Path,
        backup_passphrase: str,
        *,
        caller_role: str = "owner",
    ) -> dict[str, Any]:
        """Create a standalone AES-256-GCM encrypted backup file (never plaintext)."""
        reject_ai_vault_request(caller_role)
        if len(str(backup_passphrase or "")) < MIN_PASSPHRASE_LENGTH:
            raise ValueError(f"Backup passphrase must be at least {MIN_PASSPHRASE_LENGTH} characters.")
        target = Path(backup_path).expanduser().resolve()
        # Backup must not be written inside a Git repository either
        for parent in (target.parent, *target.parent.parents):
            if (parent / ".git").exists():
                raise VaultIsolationError("Vault backups cannot be written inside a Git repository.")

        dek = self._touch()
        with self._lock:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            records = self._read_records_locked(dek, manifest["vault_id"])
            salt = secrets.token_bytes(16)
            bkey = _derive_kek(str(backup_passphrase), salt, n=self._scrypt_n)
            aad = f"jarvis-identity-vault-backup:{VAULT_VERSION}".encode("utf-8")
            payload = json.dumps({
                "vault_id": manifest["vault_id"],
                "exported_at": _now_iso(),
                "records": records,
            }, sort_keys=True).encode("utf-8")
            box = _aead_encrypt(bkey, payload, aad)
            envelope = {
                "kind": "jarvis-identity-vault-backup",
                "version": VAULT_VERSION,
                "cipher": "AES-256-GCM",
                "kdf": "scrypt",
                "scrypt_n": self._scrypt_n,
                "salt": base64.b64encode(salt).decode("ascii"),
                "box": box,
            }
            raw_bytes = json.dumps(envelope, indent=2, sort_keys=True).encode("utf-8")
            target.parent.mkdir(parents=True, exist_ok=True)
            secure.write_atomic(target, raw_bytes)
            digest = hashlib.sha256(raw_bytes).hexdigest()
            manifest["last_backup_at"] = _now_iso()
            self._write_manifest(manifest)

        secure.audit("sentinel_vault_backup_created", {"sha256_prefix": digest[:16], "records": len(records)})
        return {"ok": True, "path": str(target), "sha256": digest, "record_count": len(records)}

    def _open_backup(self, backup_path: Path, backup_passphrase: str) -> tuple[list[dict[str, Any]], str, str]:
        """Return the checked records, the export date, and a fingerprint of this exact file."""
        target = Path(backup_path).expanduser().resolve()
        if not target.is_file():
            raise FileNotFoundError("Backup file not found.")
        if target.stat().st_size > 20_000_000:
            raise ValueError("The backup file is too large.")
        raw_file = target.read_bytes()
        try:
            envelope = json.loads(raw_file)
            if envelope.get("kind") != "jarvis-identity-vault-backup":
                raise ValueError("File is not a valid Jarvis Identity Vault backup.")
            salt, box = base64.b64decode(envelope["salt"]), envelope["box"]
            scrypt_n = int(envelope.get("scrypt_n", _SCRYPT_N))
            if scrypt_n.bit_count() != 1 or not 2 <= scrypt_n <= 2**18:
                raise ValueError("The backup file asks for unsupported encryption settings.")
            key = _derive_kek(str(backup_passphrase or ""), salt, n=scrypt_n)
            plain = _aead_decrypt(key, box, f"jarvis-identity-vault-backup:{envelope['version']}".encode("utf-8"))
        except InvalidTag:
            raise VaultAuthError("Invalid backup passphrase or corrupted backup file.") from None
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("File is not a valid Jarvis Identity Vault backup.") from exc
        content = json.loads(plain)
        records = content.get("records") if isinstance(content, dict) else None
        needed = ("id", "category", "label", "value", "created_at")
        if not isinstance(records, list) or not all(
            isinstance(r, dict) and all(isinstance(r.get(k), str) for k in needed) and r["category"] in ALLOWED_RECORD_CATEGORIES
            for r in records
        ):
            raise VaultError("Backup records payload is malformed.")
        return records, str(content.get("exported_at") or "unknown"), hashlib.sha256(raw_file).hexdigest()

    def preview_restore(self, backup_path: Path, backup_passphrase: str, *, caller_role: str = "owner") -> dict[str, Any]:
        """Show what a restore would change. Changes nothing."""
        reject_ai_vault_request(caller_role)
        return self._compare_backup(*self._open_backup(backup_path, backup_passphrase))

    def _compare_backup(self, records: list[dict[str, Any]], exported_at: str, digest: str) -> dict[str, Any]:
        with self._lock:
            dek = self._touch()
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            now = self._read_records_locked(dek, manifest["vault_id"])
        new = {r["id"]: r for r in records}
        old = {r["id"]: r for r in now}
        return {
            "exported_at": exported_at,
            "records_now": len(now),
            "records_in_backup": len(records),
            "added": len(new.keys() - old.keys()),
            "removed": len(old.keys() - new.keys()),
            "changed": sum(1 for key in new.keys() & old.keys() if new[key] != old[key]),
            # Ties the confirmation to this file and to the records that the owner was told about.
            "confirmation": hashlib.sha256(f"{digest}:{json.dumps(now, sort_keys=True)}".encode("utf-8")).hexdigest()[:16],
        }

    def restore_encrypted_backup(
        self,
        backup_path: Path,
        backup_passphrase: str,
        *,
        confirmation: str = "",
        caller_role: str = "owner",
    ) -> dict[str, Any]:
        """Replace the records with a backup, after the owner confirmed the result of preview_restore.

        The records that were there are kept in an encrypted copy. undo_restore brings them back.
        """
        reject_ai_vault_request(caller_role)
        records, exported_at, digest = self._open_backup(backup_path, backup_passphrase)
        with self._lock:
            preview = self._compare_backup(records, exported_at, digest)
            if not hmac.compare_digest(preview["confirmation"], str(confirmation or "")):
                raise PermissionError(
                    f"Restoring replaces {preview['records_now']} saved record(s) with {preview['records_in_backup']} from the "
                    "backup. Review preview_restore and pass its confirmation value to continue. Nothing was changed."
                )
            dek = self._touch()
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            secure.write_atomic(self._previous_records_path, self._records_path.read_bytes())
            self._write_records_locked(dek, manifest["vault_id"], records)
            manifest["record_count"] = len(records)
            self._write_manifest(manifest)
        secure.audit("sentinel_vault_backup_restored", {"records": len(records), "replaced": preview["records_now"]})
        return {"ok": True, "record_count": len(records), "replaced_count": preview["records_now"], "undo_available": True}

    @property
    def _previous_records_path(self) -> Path:
        return self.vault_dir / "vault.records.before-restore.enc"

    def undo_restore(self, *, caller_role: str = "owner") -> dict[str, Any]:
        """Bring back the records that the last restore replaced."""
        reject_ai_vault_request(caller_role)
        with self._lock:
            dek = self._touch()
            if not self._previous_records_path.is_file():
                raise VaultError("There is no restore to undo.")
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            previous = self._previous_records_path.read_bytes()
            try:
                records = json.loads(_aead_decrypt(
                    dek, json.loads(previous), f"jarvis-identity-vault-records:{VAULT_VERSION}:{manifest['vault_id']}".encode("utf-8")))
            except (InvalidTag, ValueError, KeyError):
                raise VaultError("The earlier records could not be read. Nothing was changed.") from None
            secure.write_atomic(self._records_path, previous)
            manifest["record_count"] = len(records)
            self._write_manifest(manifest)
            _secure_unlink(self._previous_records_path)
        secure.audit("sentinel_vault_restore_undone", {"records": len(records)})
        return {"ok": True, "record_count": len(records)}

    def destroy_vault(self, *, confirm_phrase: str, caller_role: str = "owner") -> dict[str, Any]:
        """Explicitly and securely delete the entire vault and its OS sealing key."""
        reject_ai_vault_request(caller_role)
        if str(confirm_phrase or "").strip() != "DELETE IDENTITY VAULT":
            raise PermissionError("Explicit confirmation phrase 'DELETE IDENTITY VAULT' is required.")
        with self._lock:
            self._zero_dek()
            vault_id = ""
            if self._manifest_path.is_file():
                try:
                    vault_id = json.loads(self._manifest_path.read_text(encoding="utf-8")).get("vault_id", "")
                except (OSError, ValueError):
                    vault_id = ""
            if vault_id:
                try:
                    backend = self._resolve_backend()
                    backend.delete(vault_id)
                except VaultBackendUnavailableError:
                    pass
            removed_files = 0
            if self.vault_dir.is_dir():
                for item in list(self.vault_dir.iterdir()):
                    if item.is_file() and _secure_unlink(item):
                        removed_files += 1
        secure.audit("sentinel_vault_destroyed", {"files_removed": removed_files})
        return {"destroyed": True, "files_removed": removed_files}

    def status(self) -> dict[str, Any]:
        """Return safe, redacted vault metadata suitable for the Sentinel dashboard."""
        bstatus = self.backend_status()
        initialized = self.is_initialized()
        unlocked = self.is_unlocked()
        meta: dict[str, Any] = {}
        if initialized:
            try:
                raw = json.loads(self._manifest_path.read_text(encoding="utf-8"))
                meta = {
                    "cipher": raw.get("cipher", "AES-256-GCM"),
                    "kdf": raw.get("kdf", "scrypt"),
                    "record_count": int(raw.get("record_count", 0)),
                    "created_at": raw.get("created_at"),
                    "last_backup_at": raw.get("last_backup_at"),
                    "os_backend": raw.get("os_backend"),
                }
            except (OSError, ValueError):
                meta = {"error": "manifest_unreadable"}
        return {
            "initialized": initialized,
            "unlocked": unlocked,
            "locked": not unlocked,
            "auto_lock_seconds": self.auto_lock_seconds,
            "ai_access_prohibited": AI_ACCESS_PROHIBITED,
            "ssn_required": False,
            "isolated_from": [
                "general_ai_memory",
                "chat_histories",
                "embedding_databases",
                "collective_memory",
                "cloud_sync",
                "git_repositories",
                "diagnostic_reports",
                "application_logs",
                "scrooge_financial_records",
                "cap_and_university_records",
            ],
            "backend": bstatus,
            **meta,
        }
