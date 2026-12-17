"""Jarvis <-> Arbiter Command Center bridge.

Connects Jarvis's local HUD to an Arbiter data directory so the operator can inspect
enrolled nodes, verify Arbiter's SHA-256 hash-chained audit logs, review and decide
pending Arbiter/Opensky/Video approval requests, and toggle the Arbiter KILL switch
visually instead of watching a terminal.

Security boundaries:
- Never reads or returns private keys (`node-keys/`, `hub-identity.key`, `hub-tls.key`).
- Approvals are blocked whenever Jarvis Lockdown OR the Arbiter KILL switch is active.
- Every state change (path update, kill toggle, approval decision) is written to
  Jarvis's audit log via `secure.audit`.
"""

from __future__ import annotations

import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config, mcp_client, secure

GENESIS = "0" * 64
MAX_AUDIT_EVENTS = 50
MAX_PENDING_ITEMS = 100
_APPROVAL_FILE = "pending_approvals.json"
_KILL_FILE = "KILL"
_KEYS_FILE = "keys.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _record_hash(rec: dict[str, Any]) -> str:
    body = {k: v for k, v in rec.items() if k != "hash"}
    return hashlib.sha256(_canonical(body)).hexdigest()


def verify_arbiter_chain(log_path: Path, limit: int = MAX_AUDIT_EVENTS) -> dict[str, Any]:
    """Verify an Arbiter hash-chained JSONL log and return the newest events."""
    if not log_path.exists():
        return {
            "exists": False,
            "path": str(log_path),
            "verified": False,
            "total_lines": 0,
            "reason": "log file not found",
            "events": [],
        }
    prev, seq = GENESIS, 0
    recent: list[dict[str, Any]] = []
    try:
        with open(log_path, encoding="utf-8") as f:
            for n, raw in enumerate(f, start=1):
                line = raw.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    return {
                        "exists": True,
                        "path": str(log_path),
                        "verified": False,
                        "bad_line": n,
                        "total_lines": seq,
                        "reason": "not valid JSON",
                        "events": recent[-limit:],
                    }
                if rec.get("prev") != prev:
                    return {
                        "exists": True,
                        "path": str(log_path),
                        "verified": False,
                        "bad_line": n,
                        "total_lines": seq,
                        "reason": "prev hash does not match previous line",
                        "events": recent[-limit:],
                    }
                if rec.get("seq") != seq + 1:
                    return {
                        "exists": True,
                        "path": str(log_path),
                        "verified": False,
                        "bad_line": n,
                        "total_lines": seq,
                        "reason": "sequence number gap",
                        "events": recent[-limit:],
                    }
                if rec.get("hash") != _record_hash(rec):
                    return {
                        "exists": True,
                        "path": str(log_path),
                        "verified": False,
                        "bad_line": n,
                        "total_lines": seq,
                        "reason": "line content was changed",
                        "events": recent[-limit:],
                    }
                prev, seq = rec["hash"], int(rec["seq"])
                recent.append({
                    "seq": seq,
                    "ts": rec.get("ts", ""),
                    "event": rec.get("event", {}),
                })
                if len(recent) > limit * 2:
                    recent = recent[-limit:]
    except OSError as exc:
        return {
            "exists": True,
            "path": str(log_path),
            "verified": False,
            "total_lines": seq,
            "reason": f"could not read log: {type(exc).__name__}",
            "events": [],
        }
    return {
        "exists": True,
        "path": str(log_path),
        "verified": True,
        "total_lines": seq,
        "reason": f"ok, {seq} lines",
        "events": list(reversed(recent[-limit:])),
    }


def resolve_data_dir(cfg: dict[str, Any]) -> Path | None:
    raw = str(cfg.get("arbiter_data_dir") or "").strip()
    if not raw:
        return None
    if any(ord(c) < 32 for c in raw) or len(raw) > 500:
        return None
    return Path(raw).expanduser().resolve()


def set_data_dir(cfg: dict[str, Any], path_str: str) -> Path:
    if cfg.get("lockdown"):
        raise ValueError("Turn off Lockdown to change the Arbiter data folder.")
    clean = str(path_str or "").strip()
    if not clean or len(clean) > 500 or any(ord(c) < 32 for c in clean):
        raise ValueError("Provide a valid local folder path for Arbiter data.")
    target = Path(clean).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    updated = {**cfg, "arbiter_data_dir": str(target)}
    config.save(updated)
    cfg.update(updated)
    secure.audit("arbiter_data_dir_set", {"path": str(target)})
    return target


def _load_enrolled_nodes(data_dir: Path) -> list[dict[str, str]]:
    keys_path = data_dir / _KEYS_FILE
    if not keys_path.exists():
        return []
    try:
        raw = json.loads(keys_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    nodes_obj = raw.get("nodes") if isinstance(raw, dict) and isinstance(raw.get("nodes"), dict) else raw
    if not isinstance(nodes_obj, dict):
        return []
    out: list[dict[str, str]] = []
    for node_id, info in sorted(nodes_obj.items()):
        if not isinstance(info, dict):
            continue
        pub = str(info.get("public") or info.get("pub") or "")
        out.append({
            "id": str(node_id),
            "role": str(info.get("role") or "unknown"),
            "public_prefix": (pub[:16] + "...") if len(pub) > 16 else pub,
        })
    return out


def _approvals_path(data_dir: Path) -> Path:
    return data_dir / _APPROVAL_FILE


def _load_approvals(data_dir: Path) -> list[dict[str, Any]]:
    p = _approvals_path(data_dir)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)][-MAX_PENDING_ITEMS:]
    except (OSError, ValueError):
        pass
    return []


def _save_approvals(data_dir: Path, items: list[dict[str, Any]]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    p = _approvals_path(data_dir)
    p.write_text(json.dumps(items[-MAX_PENDING_ITEMS:], indent=2, sort_keys=True), encoding="utf-8")


def enqueue_approval(
    data_dir: Path,
    *,
    source: str,
    action: str,
    summary: str,
    target: str = "",
    risk: str = "low",
    steps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Add a pending approval item to the shared Arbiter/Jarvis approval queue."""
    clean_action = str(action or "").strip()[:80]
    clean_summary = str(summary or "").strip()[:400]
    if not clean_action or not clean_summary:
        raise ValueError("Approval request requires an action and plain-English summary.")
    item: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "ts": _now_iso(),
        "source": str(source or "arbiter").strip()[:60],
        "action": clean_action,
        "target": str(target or "").strip()[:120],
        "risk": str(risk or "low").strip().lower(),
        "summary": clean_summary,
        "steps": list(steps or [])[:25],
        "status": "pending",
        "decided_at": None,
        "decided_by": None,
    }
    items = _load_approvals(data_dir)
    items.append(item)
    _save_approvals(data_dir, items)
    return item


def decide_approval(cfg: dict[str, Any], request_id: str, approve: bool) -> dict[str, Any]:
    data_dir = resolve_data_dir(cfg)
    if data_dir is None:
        raise ValueError("Configure the Arbiter data folder first.")
    if approve and cfg.get("lockdown"):
        raise ValueError("Cannot approve Arbiter actions while Jarvis Lockdown is active.")
    if approve and (data_dir / _KILL_FILE).exists():
        raise ValueError("Cannot approve actions while the Arbiter KILL switch is active.")
    items = _load_approvals(data_dir)
    found = None
    for item in items:
        if item.get("id") == request_id:
            found = item
            break
    if found is None:
        raise ValueError("Approval request not found.")
    if found.get("status") != "pending":
        raise ValueError(f"Request is already {found.get('status')}.")
    found["status"] = "approved" if approve else "denied"
    found["decided_at"] = _now_iso()
    found["decided_by"] = "jarvis-hud"
    _save_approvals(data_dir, items)
    secure.audit(
        "arbiter_approval_decided",
        {"id": request_id, "action": found.get("action"), "approved": bool(approve)},
    )
    return found


def set_kill_switch(cfg: dict[str, Any], killed: bool) -> dict[str, Any]:
    data_dir = resolve_data_dir(cfg)
    if data_dir is None:
        raise ValueError("Configure the Arbiter data folder first.")
    if not killed and cfg.get("lockdown"):
        raise ValueError("Turn off Jarvis Lockdown before unfreezing Arbiter.")
    data_dir.mkdir(parents=True, exist_ok=True)
    kill_path = data_dir / _KILL_FILE
    if killed:
        kill_path.write_text("frozen by Jarvis Command Center\n", encoding="utf-8")
    else:
        kill_path.unlink(missing_ok=True)
    secure.audit("arbiter_kill_switch", {"killed": bool(killed), "path": str(kill_path)})
    return {"killed": kill_path.exists(), "path": str(kill_path)}


def register_video_mcp_server(cfg: dict[str, Any], server_script: str) -> dict[str, Any]:
    """Register the shared arbiter-video-mcp server in Jarvis (disabled until approved)."""
    script_path = Path(str(server_script or "").strip()).expanduser().resolve()
    if not script_path.exists() or not script_path.is_file():
        raise ValueError(f"Video MCP server script not found: {script_path}")
    spec = {
        "id": "arbiter-video-mcp",
        "name": "Arbiter Video & Filmora Connector",
        "command": sys.executable,
        "args": [str(script_path)],
        "capabilities": ["read_only", "write_or_effect"],
        "enabled": False,
    }
    servers = mcp_client.save_server(cfg, spec)
    return {"registered": True, "server": spec, "servers": servers}


def workspace_state(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return full live status for the Jarvis Arbiter HUD panel."""
    data_dir = resolve_data_dir(cfg)
    mcp_servers = mcp_client.list_servers(cfg)
    video_mcp = next((s for s in mcp_servers if s.get("id") == "arbiter-video-mcp"), None)

    if data_dir is None:
        return {
            "configured": False,
            "data_dir": "",
            "killed": False,
            "lockdown": bool(cfg.get("lockdown")),
            "nodes": [],
            "approvals": [],
            "pending_count": 0,
            "hub_log": {"exists": False, "verified": False, "total_lines": 0, "reason": "not configured", "events": []},
            "action_log": {"exists": False, "verified": False, "total_lines": 0, "reason": "not configured", "events": []},
            "video_mcp": video_mcp,
        }

    killed = (data_dir / _KILL_FILE).exists()
    nodes = _load_enrolled_nodes(data_dir)
    approvals = _load_approvals(data_dir)
    pending_count = sum(1 for a in approvals if a.get("status") == "pending")
    hub_log = verify_arbiter_chain(data_dir / "hub.log.jsonl", limit=25)
    action_log_path = data_dir / "actions.log.jsonl"
    if not action_log_path.exists():
        alt = data_dir / "client.log.jsonl"
        if alt.exists():
            action_log_path = alt
    action_log = verify_arbiter_chain(action_log_path, limit=25)

    return {
        "configured": True,
        "data_dir": str(data_dir),
        "killed": killed,
        "lockdown": bool(cfg.get("lockdown")),
        "nodes": nodes,
        "approvals": list(reversed(approvals)),
        "pending_count": pending_count,
        "hub_log": hub_log,
        "action_log": action_log,
        "video_mcp": video_mcp,
    }
