"""Scrooge Approval Center: centralized, single-use, exact-action owner approvals.

Invariants:
- Approvals identify exact action_type, recipient, platform, financial_amount, data_shared, risks, and expires_at.
- Each approval is bound to a SHA-256 `action_hash` of the exact canonical payload.
- Blanket approvals are prohibited.
- Approvals expire and cannot be reused for materially different actions.
- Blocked during Lockdown or when Arbiter KILL switch is active.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import arbiter_bridge, domains, secure

APPROVAL_ACTION_TYPES = frozenset({
    "apply_freelance",
    "contact_client",
    "accept_contract",
    "submit_deliverable",
    "publish_product",
    "change_product_price",
    "share_personal_info",
    "upload_external_file",
    "purchase_software",
    "pay_platform_fee",
    "enable_integration",
    "approve_foreign_market",
})


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_approvals (
                id TEXT PRIMARY KEY,
                action_type TEXT NOT NULL,
                recipient TEXT NOT NULL,
                platform TEXT NOT NULL,
                financial_amount TEXT NOT NULL,
                data_shared TEXT NOT NULL,
                risks TEXT NOT NULL,
                action_hash TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                decided_at TEXT,
                used_at TEXT
            );
            """
        )
        mem.db.commit()


def _now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def compute_action_hash(
    *,
    action_type: str,
    recipient: str,
    platform: str,
    financial_amount: str | float | Decimal,
    data_shared: str,
    payload: dict[str, Any] | None = None,
) -> str:
    try:
        amt = str(Decimal(str(financial_amount)).quantize(Decimal("0.01")))
    except (InvalidOperation, ValueError):
        raise ValueError("Invalid financial_amount for approval hash.")
    canonical = json.dumps(
        {
            "action_type": str(action_type).strip(),
            "recipient": str(recipient).strip(),
            "platform": str(platform).strip(),
            "financial_amount": amt,
            "data_shared": str(data_shared).strip(),
            "payload": payload or {},
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def request_approval(
    mem,
    cfg: dict[str, Any],
    *,
    action_type: str,
    recipient: str,
    platform: str,
    financial_amount: str | float | Decimal = "0.00",
    data_shared: str = "none",
    risks: str = "",
    payload: dict[str, Any] | None = None,
    ttl_minutes: int = 30,
    blanket: bool = False,
) -> dict[str, Any]:
    """Create a pending exact-action approval request."""
    domains.check_domain_access(cfg, "finance", write=False)
    if blanket:
        raise PermissionError("Blanket approvals are strictly prohibited by Scrooge security policy.")
    if action_type not in APPROVAL_ACTION_TYPES:
        raise ValueError(f"Unsupported approval action_type '{action_type}'.")
    if not str(recipient or "").strip() or not str(platform or "").strip():
        raise ValueError("Approval requires exact recipient and platform.")
    ttl = max(1, min(1440, int(ttl_minutes)))
    init_db(mem)
    now = _now_utc()
    expires = now + dt.timedelta(minutes=ttl)
    amt_str = str(Decimal(str(financial_amount)).quantize(Decimal("0.01")))
    action_hash = compute_action_hash(
        action_type=action_type,
        recipient=recipient,
        platform=platform,
        financial_amount=amt_str,
        data_shared=data_shared,
        payload=payload,
    )
    req_id = f"apr-{secrets.token_hex(6)}"
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_approvals
               (id, action_type, recipient, platform, financial_amount, data_shared, risks,
                action_hash, status, created_at, expires_at, decided_at, used_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                req_id,
                action_type,
                str(recipient).strip()[:160],
                str(platform).strip()[:120],
                amt_str,
                str(data_shared).strip()[:300],
                str(risks).strip()[:400],
                action_hash,
                "pending",
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                None,
                None,
            ),
        )
    secure.audit("scrooge_approval_requested", {"id": req_id, "action_type": action_type, "platform": platform})
    return get_approval(mem, req_id)


def _arbiter_killed(cfg: dict[str, Any]) -> bool:
    data_dir = arbiter_bridge.resolve_data_dir(cfg)
    return bool(data_dir and (data_dir / "KILL").exists())


def decide_approval(
    mem,
    cfg: dict[str, Any],
    approval_id: str,
    *,
    approve: bool,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Owner decision on a pending approval. Blocked in Lockdown or Arbiter KILL."""
    domains.check_domain_access(cfg, "finance", write=False)
    if approve and _arbiter_killed(cfg):
        raise PermissionError("Cannot approve Scrooge actions while Arbiter KILL switch is active.")
    init_db(mem)
    cur_dt = now or _now_utc()
    with mem._lock:
        row = mem.db.execute(
            "SELECT status, expires_at FROM scrooge_approvals WHERE id=?",
            (approval_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"Approval '{approval_id}' not found.")
        status, expires_at = row
        if status != "pending":
            raise ValueError(f"Approval '{approval_id}' is already '{status}'.")
        exp_dt = dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if exp_dt <= cur_dt:
            mem.db.execute("UPDATE scrooge_approvals SET status='expired' WHERE id=?", (approval_id,))
            mem.db.commit()
            raise PermissionError(f"Approval '{approval_id}' has expired.")
        new_status = "approved" if approve else "denied"
        mem.db.execute(
            "UPDATE scrooge_approvals SET status=?, decided_at=? WHERE id=?",
            (new_status, cur_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), approval_id),
        )
        mem.db.commit()
    secure.audit("scrooge_approval_decided", {"id": approval_id, "approved": bool(approve)})
    return get_approval(mem, approval_id)


def consume_approval(
    mem,
    cfg: dict[str, Any],
    approval_id: str,
    *,
    action_type: str,
    recipient: str,
    platform: str,
    financial_amount: str | float | Decimal = "0.00",
    data_shared: str = "none",
    payload: dict[str, Any] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Verify and consume a single-use approval for an exact action. Fails closed on any mismatch."""
    domains.check_domain_access(cfg, "finance", write=False)
    if _arbiter_killed(cfg):
        raise PermissionError("Execution blocked: Arbiter KILL switch is active.")
    init_db(mem)
    cur_dt = now or _now_utc()
    expected_hash = compute_action_hash(
        action_type=action_type,
        recipient=recipient,
        platform=platform,
        financial_amount=financial_amount,
        data_shared=data_shared,
        payload=payload,
    )
    with mem._lock:
        row = mem.db.execute(
            "SELECT status, action_hash, expires_at FROM scrooge_approvals WHERE id=?",
            (approval_id,),
        ).fetchone()
        if not row:
            raise PermissionError(f"Approval '{approval_id}' not found.")
        status, stored_hash, expires_at = row
        if status != "approved":
            raise PermissionError(f"Approval '{approval_id}' is not approved (status='{status}').")
        exp_dt = dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if exp_dt <= cur_dt:
            mem.db.execute("UPDATE scrooge_approvals SET status='expired' WHERE id=?", (approval_id,))
            mem.db.commit()
            raise PermissionError(f"Approval '{approval_id}' expired at {expires_at}.")
        if stored_hash != expected_hash:
            secure.audit("scrooge_approval_mismatch_blocked", {"id": approval_id, "action_type": action_type})
            raise PermissionError(
                "Approval cannot be reused for a different action, recipient, platform, amount, or payload."
            )
        mem.db.execute(
            "UPDATE scrooge_approvals SET status='consumed', used_at=? WHERE id=?",
            (cur_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), approval_id),
        )
        mem.db.commit()
    secure.audit("scrooge_approval_consumed", {"id": approval_id, "action_type": action_type})
    return get_approval(mem, approval_id)


def revoke_all_pending(mem) -> int:
    """Revoke all pending/approved unused authorizations (used on Lockdown)."""
    init_db(mem)
    with mem._lock, mem.db:
        cur = mem.db.execute(
            "UPDATE scrooge_approvals SET status='revoked' WHERE status IN ('pending','approved')"
        )
        count = cur.rowcount
    secure.audit("scrooge_approvals_revoked", {"count": count})
    return count


def get_approval(mem, approval_id: str) -> dict[str, Any]:
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_approvals WHERE id=?", (approval_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Approval '{approval_id}' not found.")
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))


def list_approvals(mem, status: str | None = None) -> list[dict[str, Any]]:
    init_db(mem)
    with mem._lock:
        if status:
            cur = mem.db.execute("SELECT * FROM scrooge_approvals WHERE status=? ORDER BY created_at DESC", (status,))
        else:
            cur = mem.db.execute("SELECT * FROM scrooge_approvals ORDER BY created_at DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
