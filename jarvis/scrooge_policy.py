"""Owner-signed policy files for Scrooge.

- Without any policy file, the built-in default applies. It is the strictest policy.
- Any other policy must carry the owner's signature (see `owner_auth`). A checksum is not enough, because
  whoever can edit the policy can also edit its checksum.
- Once the owner has signed a policy, a missing, damaged, or older file is refused. Nothing is rebuilt silently.
- The newest signed revision is kept in `scrooge_signed_policies.json`. Without that record an old policy looks
  like a new one, so a signed policy is refused until the owner resets it.
- The safety rules are part of the code. A policy that breaks them is refused, even with a valid signature.

Limit: a program running as the same operating system user can delete all of these files. The result is the
built-in default, never a looser policy. Such a program can also put back a complete older set of these files,
revision record included. That brings back a policy the owner once signed, never one the owner did not sign.
"""
from __future__ import annotations

import copy
import json
import secrets
import time
from pathlib import Path
from typing import Any

from . import config, owner_auth, secure

RESET_HINT = "The owner can reset it to the built-in default with the owner passphrase."
PURPOSE = "scrooge-policy"


class PolicyError(PermissionError):
    """The policy cannot be trusted, so everything that depends on it is blocked."""


def _paths(name: str) -> tuple[Path, Path]:
    return config.APP_DIR / f"{name}.json", config.APP_DIR / f"{name}.sig"


def _index_path() -> Path:
    return config.APP_DIR / "scrooge_signed_policies.json"


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _index() -> dict[str, int]:
    """The newest revision that the owner signed, for each policy."""
    path = _index_path()
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(type(v) is int and v > 0 for v in data.values()):
        raise ValueError("not a revision list")
    return data


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _check(name: str, policy: Any, default: dict[str, Any], fixed: dict[str, Any]) -> None:
    if not isinstance(policy, dict) or set(policy) != set(default):
        raise PolicyError(f"The {name} settings do not match this version of JARVIS.")
    for key, value in default.items():
        if type(policy[key]) is not type(value):
            raise PolicyError(f"The {name} setting '{key}' has the wrong type.")
    broken = sorted(key for key, value in fixed.items() if policy[key] != value)
    if broken:
        raise PolicyError(f"The {name} settings break a fixed safety rule: {', '.join(broken)}.")


def load(name: str, default: dict[str, Any], fixed: dict[str, Any]) -> dict[str, Any]:
    """Return the trusted policy, or raise PolicyError. This never writes a file."""
    path, signature_path = _paths(name)
    try:
        revision = _index().get(name, 0)
        if not path.exists():
            if revision or signature_path.exists():
                raise PolicyError("the policy file is missing")
            return copy.deepcopy(default)
        document = json.loads(path.read_text(encoding="utf-8"))
        if not signature_path.exists():
            # Earlier previews wrote the default without a signature. Only that exact content is accepted.
            if not revision and document == default:
                return copy.deepcopy(default)
            raise PolicyError("the signature file is missing")
        signature = signature_path.read_text(encoding="ascii").strip()
        if not isinstance(document, dict) or set(document) != {"name", "revision", "policy"}:
            raise PolicyError("the policy file is not in the signed format")
        if document["name"] != name or type(document["revision"]) is not int:
            raise PolicyError("the policy file belongs to something else")
        if not owner_auth.signature_ok(PURPOSE, _canonical(document), signature):
            raise PolicyError("the owner's signature does not match")
        if not revision:
            raise PolicyError("the record of the newest signed revision is missing, so this could be an older policy")
        if document["revision"] < revision:
            raise PolicyError("this is an older policy than the one the owner signed last")
        _check(name, document["policy"], default, fixed)
        return document["policy"]
    except (OSError, ValueError, RecursionError, PermissionError) as exc:
        secure.audit("scrooge_policy_refused", {"policy": name})
        raise PolicyError(f"Policy integrity verification failed for '{name}': {exc}. Blocked. {RESET_HINT}") from exc


def _store(name: str, policy: dict[str, Any], owner_passphrase: str) -> None:
    try:
        index = _index()
    except (OSError, ValueError, RecursionError):
        index = {}
    try:
        on_disk = int(json.loads(_paths(name)[0].read_text(encoding="utf-8")).get("revision", 0))
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        on_disk = 0
    # The time keeps the number growing even when the revision list was lost.
    revision = max(index.get(name, 0) + 1, on_disk + 1 if 0 <= on_disk < 2**53 else 1, int(time.time()))
    document = {"name": name, "revision": revision, "policy": policy}
    data = _canonical(document)
    signature = owner_auth.sign(owner_passphrase, PURPOSE, data)
    path, signature_path = _paths(name)
    # A crash between these steps leaves a mismatch, which is refused. It never leaves a looser policy.
    _write(path, data)
    _write(signature_path, signature.encode("ascii"))
    _write(_index_path(), _canonical({**index, name: revision}))


def update(name: str, default: dict[str, Any], fixed: dict[str, Any], updates: dict[str, Any],
           owner_passphrase: str) -> dict[str, Any]:
    """Change the policy as the owner. The fixed safety rules cannot be changed."""
    current = load(name, default, fixed)
    if not isinstance(updates, dict) or not set(updates) <= set(default):
        raise ValueError("Only settings that exist in this policy can be changed.")
    policy = {**current, **updates}
    _check(name, policy, default, fixed)
    _store(name, policy, owner_passphrase)
    secure.audit("scrooge_policy_signed", {"policy": name, "changed": sorted(updates)})
    return policy


def reset(name: str, default: dict[str, Any], owner_passphrase: str) -> dict[str, Any]:
    """Return to the built-in default as the owner. The refused files are kept under a new name."""
    owner_auth.require_owner(owner_passphrase, "scrooge_policy_reset")
    kept = []
    stamp = f"refused-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    for path in _paths(name):
        if path.exists():
            old = path.with_name(f"{path.name}.{stamp}")
            old.write_bytes(path.read_bytes())
            kept.append(old.name)
    _store(name, dict(default), owner_passphrase)
    secure.audit("scrooge_policy_reset", {"policy": name, "kept": kept})
    return {"policy": copy.deepcopy(default), "kept": kept}
