"""Scrooge Approval Center: centralized, single-use, exact-action owner approvals.

Invariants:
- The complete action is stored and shown. Nothing in it is shortened. Text that is too long is refused.
- Only the owner can approve, with the owner passphrase and the hash of the action that was shown.
- Nothing can be approved or used during a financial freeze.
- Each approval is bound to a SHA-256 `action_hash` of the exact canonical action. For spending, that includes the
  category, the project, and the purpose.
- An approval for spending is only used together with its reservation, in `scrooge_business.reserve_spending`.
- Blanket approvals are prohibited.
- Approvals expire and cannot be reused for materially different actions.
- Blocked during Lockdown or when Arbiter KILL switch is active.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import secrets
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator

from . import arbiter_bridge, config, domains, owner_auth, secure


class MismatchError(PermissionError):
    """The action is not the one that the owner approved."""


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

# Money that comes in is not spending. Every other amount counts against the owner's spending limits.
INCOMING_ACTIONS = frozenset({"accept_contract", "submit_deliverable"})
SPENDING_CATEGORY = {"purchase_software": "software_subscription", "enable_integration": "external_api"}
MAX_PURPOSE_CHARS = 120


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
            CREATE TABLE IF NOT EXISTS scrooge_approval_revocations (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                count INTEGER NOT NULL
            );
            INSERT OR IGNORE INTO scrooge_approval_revocations (id, count) VALUES (1, 0);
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


def _hides_characters(text: str) -> bool:
    return any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") and c not in "\n\t" for c in text)


def _exact(name: str, value: Any) -> str:
    """Return the text unchanged. Refuse text that could not be shown in full or that hides characters."""
    text = str(value or "").strip()
    if len(text) > _LIMITS[name]:
        raise ValueError(f"{name} is longer than {_LIMITS[name]} characters. Shorten it, so that all of it can be shown.")
    if _hides_characters(text):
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
    spending: dict[str, str] | None = None,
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
            "spending": spending or {},
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def spending_terms(action_type: str, platform: str, amount: Decimal, terms: dict[str, str] | None = None) -> dict[str, str]:
    """Say what money is for: category, project, and purpose. Empty when the action spends nothing."""
    if amount <= 0 or action_type in INCOMING_ACTIONS:
        if terms:
            raise ValueError("This action spends nothing, so it has no spending terms.")
        return {}
    terms = {} if terms is None else terms
    if not isinstance(terms, dict) or not set(terms) <= {"category", "project_id", "purpose"} or not all(
            isinstance(value, str) for value in terms.values()):
        raise ValueError("spending may name a category, a project_id, and a purpose.")
    category = terms.get("category") or SPENDING_CATEGORY.get(action_type, "marketplace_fee")
    purpose = (terms.get("purpose") or f"{action_type} on {platform}"[:MAX_PURPOSE_CHARS]).strip()
    if len(purpose) > MAX_PURPOSE_CHARS:
        raise ValueError(f"purpose is longer than {MAX_PURPOSE_CHARS} characters.")
    return {"category": category, "project_id": terms.get("project_id", "").strip(), "purpose": purpose}


def _revocations(db) -> int:
    """How often every open approval was revoked. Each Lockdown, freeze, and recovery adds one."""
    return db.execute("SELECT count FROM scrooge_approval_revocations WHERE id=1").fetchone()[0]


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
    spending: dict[str, str] | None = None,
    ttl_minutes: int = 30,
    blanket: bool = False,
) -> dict[str, Any]:
    """Create a pending exact-action approval request.

    Nothing is stored during a Lockdown or a freeze, or when one began after this call did, even if it is over by now.
    """
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        started = _revocations(mem.db)
    _require_usable(mem, cfg)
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
    _forget_old_details(mem)
    now = _now_utc()
    expires = now + dt.timedelta(minutes=ttl)
    amount = Decimal(str(financial_amount))
    if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal("0.01")):
        raise ValueError("financial_amount must be zero or more, in whole cents.")
    amt_str = str(amount.quantize(Decimal("0.01")))
    spending = spending_terms(action_type, platform, amount, spending)
    if spending:
        from . import scrooge_business
        scrooge_business._check_category(spending["category"], spending["project_id"])
    for value in spending.values():
        if _hides_characters(value):
            raise ValueError("spending contains hidden characters.")
    action_hash = compute_action_hash(
        action_type=action_type,
        recipient=recipient,
        platform=platform,
        financial_amount=amt_str,
        data_shared=data_shared,
        payload=payload,
        spending=spending,
    )
    req_id = f"apr-{secrets.token_hex(6)}"
    action_json = json.dumps(
        {"action_type": action_type, "recipient": recipient, "platform": platform, "financial_amount": amt_str,
         "data_shared": data_shared, "risks": risks, "payload": payload or {}, "spending": spending},
        sort_keys=True, ensure_ascii=True, allow_nan=False)
    if len(action_json) > MAX_ACTION_CHARS:
        raise ValueError("The action is too large to show in full. Split it into smaller actions.")
    with _transaction(mem):  # Revoking holds the same lock, so it comes either before these checks or after the insert.
        _refuse_when_frozen(mem, cfg)
        if _revocations(mem.db) != started:
            raise PermissionError("Blocked: approvals were revoked while this request was being prepared. Ask again.")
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
    mark_expired(mem, approval_id, cur_dt)
    with _transaction(mem):
        if approve:  # A freeze can start while the passphrase is being checked.
            _refuse_when_frozen(mem, cfg)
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
            raise PermissionError(f"Approval '{approval_id}' has expired.")
        new_status = "approved" if approve else "denied"
        changed = mem.db.execute(
            "UPDATE scrooge_approvals SET status=?, decided_at=? WHERE id=? AND status='pending' AND (?='' OR action_hash=?)",
            (new_status, cur_dt.strftime("%Y-%m-%dT%H:%M:%SZ"), approval_id, action_hash, action_hash),
        ).rowcount
        if changed != 1:
            raise PermissionError("This approval changed while it was being decided. Nothing was approved.")
    secure.audit("scrooge_approval_decided", {"id": approval_id, "approved": bool(approve)})
    return get_approval(mem, approval_id)


def mark_expired(mem, approval_id: str, now: dt.datetime | None = None) -> None:
    with mem._lock, mem.db:
        mem.db.execute("UPDATE scrooge_approvals SET status='expired' WHERE id=? AND status IN ('pending','approved') AND expires_at<=?",
                       (approval_id, (now or _now_utc()).strftime("%Y-%m-%dT%H:%M:%SZ")))


@contextlib.contextmanager
def _transaction(mem) -> Iterator[None]:
    """Hold the write lock of the database, also against a second JARVIS process. Any error undoes everything."""
    with mem._lock:
        mem.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            mem.db.commit()
        except BaseException:
            mem.db.rollback()
            raise


def _refuse_when_frozen(mem, cfg: dict[str, Any]) -> None:
    """The same check as `_require_usable`, for code that already holds the database. It also checks the permission again."""
    from . import scrooge_circuit_breaker
    if _arbiter_killed(cfg):
        raise PermissionError("Blocked: Arbiter KILL switch is active.")
    scrooge_circuit_breaker.require_not_frozen_now(mem.db, cfg)
    domains.check_domain_access(cfg, "finance", write=False)
    if config.saved_lockdown():
        raise PermissionError("Blocked: Lockdown is active.")


def use_in_transaction(mem, cfg: dict[str, Any], approval_id: str, action_hash: str, now: dt.datetime) -> None:
    """Use up an approval inside a transaction that the caller holds.

    If the caller's transaction fails later, the approval is still unused.
    """
    _refuse_when_frozen(mem, cfg)
    row = mem.db.execute(_SELECT_ONE, (approval_id,)).fetchone()
    if not row:
        raise PermissionError(f"Approval '{approval_id}' not found.")
    status, stored_hash, expires_at, risks, recipient, action_json = row
    if status != "approved":
        raise PermissionError(f"Approval '{approval_id}' is not approved (status='{status}').")
    if dt.datetime.fromisoformat(expires_at.replace("Z", "+00:00")) <= now:
        raise PermissionError(f"Approval '{approval_id}' expired at {expires_at}.")
    if stored_hash != action_hash:
        raise MismatchError("Approval cannot be reused for a different action, recipient, platform, amount, or payload.")
    if not _describe({"action_hash": stored_hash, "risks": risks, "recipient": recipient, "action_json": action_json})["complete"]:
        raise PermissionError("The approved action is missing or was changed.")
    used = mem.db.execute(
        "UPDATE scrooge_approvals SET status='consumed', used_at=? WHERE id=? AND status='approved' AND action_hash=?",
        (now.strftime("%Y-%m-%dT%H:%M:%SZ"), approval_id, action_hash),
    ).rowcount
    if used != 1:
        raise PermissionError(f"Approval '{approval_id}' was already used or withdrawn.")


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
    """Verify and use up a single-use approval for an exact action that spends nothing."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    _require_usable(mem, cfg)
    expected_hash = compute_action_hash(
        action_type=action_type,
        recipient=recipient,
        platform=platform,
        financial_amount=financial_amount,
        data_shared=data_shared,
        payload=payload,
    )
    if Decimal(str(financial_amount)) > 0 and action_type not in INCOMING_ACTIONS:
        raise PermissionError("An approval for spending is used only together with a reservation within the limits.")
    now = now or _now_utc()
    mark_expired(mem, approval_id, now)
    try:
        with _transaction(mem):
            use_in_transaction(mem, cfg, approval_id, expected_hash, now)
    except MismatchError:
        secure.audit("scrooge_approval_mismatch_blocked", {"id": approval_id, "action_type": action_type})
        raise
    secure.audit("scrooge_approval_consumed", {"id": approval_id, "action_type": action_type})
    return get_approval(mem, approval_id)


def revoke_all_pending(mem) -> int:
    """Revoke all pending/approved unused authorizations (used on Lockdown)."""
    init_db(mem)
    with _transaction(mem):
        count = mem.db.execute(
            "UPDATE scrooge_approvals SET status='revoked' WHERE status IN ('pending','approved')"
        ).rowcount
        mem.db.execute("UPDATE scrooge_approval_revocations SET count=count+1 WHERE id=1")
    secure.audit("scrooge_approvals_revoked", {"count": count})
    return count


_SELECT_ONE = """SELECT a.status, a.action_hash, a.expires_at, a.risks, a.recipient, d.action_json FROM scrooge_approvals a
                 LEFT JOIN scrooge_approval_actions d ON d.approval_id = a.id WHERE a.id=?"""
_SELECT = """SELECT a.*, d.action_json FROM scrooge_approvals a
             LEFT JOIN scrooge_approval_actions d ON d.approval_id = a.id"""


def _describe(row: dict[str, Any]) -> dict[str, Any]:
    """Add the complete stored action, and check that it is the one the hash stands for."""
    try:
        action = json.loads(row.pop("action_json") or "null")
        named = {key: action[key] for key in ("action_type", "recipient", "platform", "financial_amount", "data_shared", "payload", "spending")}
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
