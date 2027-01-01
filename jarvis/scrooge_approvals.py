"""Scrooge Approval Center: centralized, single-use, exact-action owner approvals.

Invariants:
- The complete action is stored and shown. Nothing in it is shortened. Text that is too long is refused.
- Only the owner can approve, with the owner passphrase and the hash of the action that was shown.
- Nothing can be approved or used during a financial freeze.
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
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import arbiter_bridge, domains, owner_auth, secure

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
            CREATE TABLE IF NOT EXISTS scrooge_approval_actions (
                approval_id TEXT PRIMARY KEY,
                action_json TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def _now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


DETAIL_DAYS = 30


def _forget_old_details(mem) -> None:
    """Remove what was asked, and from whom, 30 days after a request expired. The hash and the dates stay."""
    cutoff = (_now_utc() - dt.timedelta(days=DETAIL_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute("DELETE FROM scrooge_approval_actions WHERE approval_id IN"
                       " (SELECT id FROM scrooge_approvals WHERE expires_at < ?)", (cutoff,))
        mem.db.execute("UPDATE scrooge_approvals SET recipient='', data_shared='', risks='',"
                       " status=CASE WHEN status IN ('pending','approved') THEN 'expired' ELSE status END"
                       " WHERE expires_at < ? AND recipient != ''", (cutoff,))


MAX_ACTION_CHARS = 20_000
_LIMITS = {"recipient": 160, "platform": 120, "data_shared": 300, "risks": 400}


def _exact(name: str, value: Any) -> str:
    """Return the text unchanged. Refuse text that could not be shown in full or that hides characters."""
    text = str(value or "").strip()
    if len(text) > _LIMITS[name]:
        raise ValueError(f"{name} is longer than {_LIMITS[name]} characters. Shorten it, so that all of it can be shown.")
    if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") and c not in "\n\t" for c in text):
        raise ValueError(f"{name} contains hidden characters.")
    return text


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
        allow_nan=False,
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
    recipient, platform = _exact("recipient", recipient), _exact("platform", platform)
    data_shared, risks = _exact("data_shared", data_shared), _exact("risks", risks)
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload must be an object.")
    ttl = max(1, min(1440, int(ttl_minutes)))
    init_db(mem)
    _forget_old_details(mem)
    now = _now_utc()
    expires = now + dt.timedelta(minutes=ttl)
    amount = Decimal(str(financial_amount))
    if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal("0.01")):
        raise ValueError("financial_amount must be zero or more, in whole cents.")
    amt_str = str(amount.quantize(Decimal("0.01")))
    action_hash = compute_action_hash(
        action_type=action_type,
        recipient=recipient,
        platform=platform,
        financial_amount=amt_str,
        data_shared=data_shared,
        payload=payload,
    )
    req_id = f"apr-{secrets.token_hex(6)}"
    action_json = json.dumps(
        {"action_type": action_type, "recipient": recipient, "platform": platform, "financial_amount": amt_str,
         "data_shared": data_shared, "risks": risks, "payload": payload or {}},
        sort_keys=True, ensure_ascii=True, allow_nan=False)
    if len(action_json) > MAX_ACTION_CHARS:
        raise ValueError("The action is too large to show in full. Split it into smaller actions.")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_approvals
               (id, action_type, recipient, platform, financial_amount, data_shared, risks,
                action_hash, status, created_at, expires_at, decided_at, used_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                req_id,
                action_type,
                recipient,
                platform,
                amt_str,
                data_shared,
                risks,
                action_hash,
                "pending",
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                None,
                None,
            ),
        )
        mem.db.execute("INSERT INTO scrooge_approval_actions (approval_id, action_json) VALUES (?,?)", (req_id, action_json))
    secure.audit("scrooge_approval_requested", {"id": req_id, "action_type": action_type, "platform": platform})
    return get_approval(mem, req_id)


def _arbiter_killed(cfg: dict[str, Any]) -> bool:
    data_dir = arbiter_bridge.resolve_data_dir(cfg)
    return bool(data_dir and (data_dir / "KILL").exists())


def _require_usable(mem, cfg: dict[str, Any]) -> None:
    from . import scrooge_circuit_breaker
    if _arbiter_killed(cfg):
        raise PermissionError("Blocked: Arbiter KILL switch is active.")
    scrooge_circuit_breaker.require_not_frozen(mem, cfg)


def decide_approval(
    mem,
    cfg: dict[str, Any],
    approval_id: str,
    *,
    approve: bool,
    owner_passphrase: str = "",
    action_hash: str = "",
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Decide on a pending approval. Anyone may deny. Approving needs the owner and the hash of the shown action."""
    domains.check_domain_access(cfg, "finance", write=False)
    if type(approve) is not bool:
        raise ValueError("approve must be true or false.")
    init_db(mem)
    if approve:
        _require_usable(mem, cfg)
        shown = get_approval(mem, approval_id)
        if shown["status"] != "pending":
            raise ValueError(f"Approval '{approval_id}' is already '{shown['status']}'.")
        if not shown["complete"]:
            raise PermissionError(shown["problem"])
        if action_hash != shown["action_hash"]:
            raise PermissionError("Send the action_hash of the action that was shown, so that exactly this action is approved.")
        owner_auth.require_owner(owner_passphrase, "scrooge_approval")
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
        changed = mem.db.execute(
            "UPDATE scrooge_approvals SET status=?, decided_at=? WHERE id=? AND status='pending' AND (?='' OR action_hash=?)",
            (new_status, cur_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), approval_id, action_hash, action_hash),
        ).rowcount
        mem.db.commit()
        if changed != 1:
            raise PermissionError("This approval changed while it was being decided. Nothing was approved.")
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
    init_db(mem)
    _require_usable(mem, cfg)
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
        # The condition also stops a second JARVIS process from using the same approval.
        used = mem.db.execute(
            "UPDATE scrooge_approvals SET status='consumed', used_at=? WHERE id=? AND status='approved' AND action_hash=?",
            (cur_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), approval_id, expected_hash),
        ).rowcount
        mem.db.commit()
        if used != 1:
            raise PermissionError(f"Approval '{approval_id}' was already used or withdrawn.")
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


_SELECT = """SELECT a.*, d.action_json FROM scrooge_approvals a
             LEFT JOIN scrooge_approval_actions d ON d.approval_id = a.id"""


def _describe(row: dict[str, Any]) -> dict[str, Any]:
    """Add the complete stored action, and check that it is the one the hash stands for."""
    try:
        action = json.loads(row.pop("action_json") or "null")
        named = {key: action[key] for key in ("action_type", "recipient", "platform", "financial_amount", "data_shared", "payload")}
        complete = compute_action_hash(**named) == row["action_hash"] and action["risks"] == row["risks"]
    except (ValueError, TypeError, KeyError):
        action, complete = None, False
    if not row["recipient"]:  # Every request names a recipient, so the details were removed.
        return {**row, "action": None, "complete": False, "problem": "The details were removed 30 days after this request expired."}
    problem = "" if complete else "The complete action is missing or was changed. Deny this request and ask again."
    return {**row, "action": action if complete else None, "complete": complete, "problem": problem}


def get_approval(mem, approval_id: str) -> dict[str, Any]:
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute(_SELECT + " WHERE a.id=?", (approval_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Approval '{approval_id}' not found.")
        cols = [d[0] for d in cur.description]
    return _describe(dict(zip(cols, row)))


def list_approvals(mem, status: str | None = None) -> list[dict[str, Any]]:
    init_db(mem)
    _forget_old_details(mem)
    with mem._lock:
        cur = mem.db.execute(_SELECT + " WHERE ? IS NULL OR a.status=? ORDER BY a.created_at DESC", (status or None, status))
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return [_describe(row) for row in rows]
