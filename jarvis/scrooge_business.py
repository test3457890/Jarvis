"""Scrooge Business: active projects, zero-default spending controls, and break-even analysis.

No money moves here. The records only count simulated or planned spending against the owner's limits.
- An amount is reserved before it is used. Reserved and settled amounts both count.
- One database transaction uses up the owner's approval, checks every limit, and saves the reservation.
  Two requests cannot share the same room or the same approval, and a refused request uses up nothing.
- `daily` and `monthly` cover all spending together. `per_project` covers one project for its whole life.
  Every other category counts per calendar month.
- Every limit starts at $0.00. Only the owner can change one.
"""
from __future__ import annotations

import datetime as dt
import secrets
import sys
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from . import domains, memory, owner_auth, scrooge_approvals, scrooge_audit, scrooge_circuit_breaker, scrooge_treasury, secure

SPEND_CATEGORIES = frozenset({
    "daily",
    "monthly",
    "per_project",
    "software_subscription",
    "external_api",
    "advertising",
    "cloud_computing",
    "marketplace_fee",
})


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                budget_usd TEXT NOT NULL,
                spent_usd TEXT NOT NULL DEFAULT '0.00',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_spending_limits (
                category TEXT PRIMARY KEY,
                limit_usd TEXT NOT NULL DEFAULT '0.00',
                spent_usd TEXT NOT NULL DEFAULT '0.00',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_spending (
                id TEXT PRIMARY KEY,
                approval_id TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL,
                project_id TEXT NOT NULL DEFAULT '',
                purpose TEXT NOT NULL,
                reserved_usd TEXT NOT NULL,
                actual_usd TEXT,
                status TEXT NOT NULL CHECK (status IN ('reserved','settled','released')),
                day TEXT NOT NULL,
                created_at TEXT NOT NULL,
                closed_at TEXT,
                action_hash TEXT NOT NULL DEFAULT ''
            );
            """
        )
        if "action_hash" not in {row[1] for row in mem.db.execute("PRAGMA table_info(scrooge_spending)")}:
            mem.db.execute("ALTER TABLE scrooge_spending ADD COLUMN action_hash TEXT NOT NULL DEFAULT ''")
            # Earlier previews released a refused reservation but left it in the way of its approval.
            mem.db.execute("UPDATE scrooge_spending SET approval_id=approval_id || ' (released ' || id || ')' WHERE status='released'")
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for cat in SPEND_CATEGORIES:
            mem.db.execute(
                "INSERT OR IGNORE INTO scrooge_spending_limits (category, limit_usd, spent_usd, updated_at) VALUES (?,?,?,?)",
                (cat, "0.00", "0.00", now),
            )
        mem.db.commit()


def _dec(val: Any) -> Decimal:
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid decimal amount: {val!r}") from exc
    if not d.is_finite() or d < Decimal("0"):
        raise ValueError("Amount must be finite and non-negative.")
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# These limits are totals. An amount is never spent "as" daily or monthly.
TOTALS = frozenset({"daily", "monthly"})


def _uptime() -> float:
    """Seconds on a clock that nobody can set, and that also counts while the computer sleeps."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    if sys.platform == "darwin":
        return time.clock_gettime(time.CLOCK_MONOTONIC_RAW)
    return time.monotonic()


_STARTED = time.time(), _uptime(), dt.datetime.now().astimezone().tzinfo
CLOCK_SLACK_SECONDS = 600


def _today() -> str:
    """The local date. Moving the clock or time zone forward while JARVIS runs does not start a new day or month."""
    wall, uptime, zone = _STARTED
    latest = wall + (_uptime() - uptime) + CLOCK_SLACK_SECONDS
    return dt.datetime.fromtimestamp(min(time.time(), latest), zone).date().isoformat()


def _used(mem, *, since: str = "", category: str = "", project_id: str = "") -> Decimal:
    """Add up reserved and settled amounts. Call with `mem._lock` held.

    `since` has no upper end, so turning the computer's clock back does not free any room.
    """
    rows = mem.db.execute(
        """SELECT status, reserved_usd, actual_usd FROM scrooge_spending
           WHERE status != 'released' AND day >= ? AND (?='' OR category=?) AND (?='' OR project_id=?)""",
        (since, category, category, project_id, project_id),
    ).fetchall()
    return sum((Decimal(actual if status == "settled" else reserved) for status, reserved, actual in rows), Decimal("0.00"))


def _limits(mem) -> dict[str, tuple[Decimal, str]]:
    rows = mem.db.execute("SELECT category, limit_usd, updated_at FROM scrooge_spending_limits").fetchall()
    return {category: (_dec(limit), updated) for category, limit, updated in rows}


def _rooms(mem, category: str, project_id: str) -> list[tuple[str, Decimal, Decimal]]:
    """Every limit that applies, as (name, limit, used). Call with `mem._lock` held."""
    limits = _limits(mem)
    day = _today()
    month = day[:7] + "-01"
    rooms = [
        ("daily", limits["daily"][0], _used(mem, since=day)),
        ("monthly", limits["monthly"][0], _used(mem, since=month)),
    ]
    if category != "per_project":
        rooms.append((category, limits[category][0], _used(mem, since=month, category=category)))
    if project_id:
        row = mem.db.execute("SELECT budget_usd FROM scrooge_projects WHERE id=?", (project_id,)).fetchone()
        if not row:
            raise ValueError("Unknown project.")
        used = _used(mem, project_id=project_id)
        rooms += [("per_project", limits["per_project"][0], used), ("project budget", _dec(row[0]), used)]
    return rooms


def _check_rooms(rooms: list[tuple[str, Decimal, Decimal]], amount: Decimal) -> Decimal:
    for name, limit, used in rooms:
        if used + amount > limit:
            raise PermissionError(
                f"Spending limit exceeded for '{name}': limit=${limit}, already reserved or spent=${used}, requested=${amount}.")
    return min(limit - used - amount for _, limit, used in rooms)


def _check_category(category: str, project_id: str) -> None:
    if category not in SPEND_CATEGORIES:
        raise ValueError(f"Unknown spending category '{category}'.")
    if category in TOTALS:
        raise ValueError(f"'{category}' is a total for all spending. Choose what the money is for.")
    if category == "per_project" and not project_id:
        raise ValueError("Project spending needs a project_id.")


def get_spending_limits(mem, cfg: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Show each limit with what is used now. For `per_project`, this is the total over all projects."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    day = _today()
    month = day[:7] + "-01"
    with mem._lock:
        used = {"daily": _used(mem, since=day), "monthly": _used(mem, since=month)}
        out = {}
        for category, (limit, updated) in _limits(mem).items():
            spent = used.get(category)
            if spent is None:
                spent = _used(mem, category=category, since="" if category == "per_project" else month)
            out[category] = {"limit_usd": str(limit), "spent_usd": str(spent), "updated_at": updated}
    return out


def set_spending_limit(
    mem,
    cfg: dict[str, Any],
    category: str,
    limit_usd: str | float | Decimal,
    *,
    owner_passphrase: str = "",
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    if category not in SPEND_CATEGORIES:
        raise ValueError(f"Unknown spending category '{category}'.")
    init_db(mem)
    lim = _dec(limit_usd)
    owner_auth.require_owner(owner_passphrase, "scrooge_spending_limit")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            "UPDATE scrooge_spending_limits SET limit_usd=?, updated_at=? WHERE category=?",
            (str(lim), now, category),
        )
    scrooge_audit.record_audit(mem, "spending_limit_updated", {"category": category, "limit_usd": str(lim)}, actor="owner")
    return {"category": category, "limit_usd": str(lim)}


def check_spending_allowed(
    mem,
    cfg: dict[str, Any],
    *,
    category: str,
    amount_usd: str | float | Decimal,
    project_id: str = "",
) -> dict[str, Any]:
    """Check an estimate against the limits. This reserves nothing and is not a permission to spend."""
    domains.check_domain_access(cfg, "finance", write=False)
    _check_category(category, project_id)
    init_db(mem)
    amount = _dec(amount_usd)
    with mem._lock:
        rooms = _rooms(mem, category, project_id)
    remaining = _check_rooms(rooms, amount) if amount > 0 else min(limit - used for _, limit, used in rooms)
    return {"within_limits": True, "authorized": False, "category": category, "amount_usd": str(amount),
            "remaining_usd": str(max(remaining, Decimal("0.00")))}


def reserve_spending(
    mem,
    cfg: dict[str, Any],
    *,
    approval_id: str,
    action_type: str,
    recipient: str,
    platform: str,
    amount_usd: str | float | Decimal,
    data_shared: str = "none",
    payload: dict[str, Any] | None = None,
    spending: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Use the owner's approval and reserve its amount, both or neither.

    The action must be exactly the approved one, including the category, project, and purpose in `spending`.
    When anything is refused, the approval stays usable for the action it was given for.
    """
    domains.check_domain_access(cfg, "finance", write=False)
    amount = Decimal(str(amount_usd))
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
        raise ValueError("Reserve an amount above zero, in whole cents.")
    amount = amount.quantize(Decimal("0.01"))
    terms = scrooge_approvals.spending_terms(action_type, platform, amount, spending)
    if not terms:
        raise ValueError(f"'{action_type}' does not spend money.")
    category, project_id = terms["category"], terms["project_id"]
    _check_category(category, project_id)
    action_hash = scrooge_approvals.compute_action_hash(
        action_type=action_type, recipient=recipient, platform=platform, financial_amount=amount,
        data_shared=data_shared, payload=payload, spending=terms)
    scrooge_treasury.load_treasury_policy()
    scrooge_approvals.init_db(mem)
    scrooge_circuit_breaker.require_not_frozen(mem, cfg)
    init_db(mem)
    scrooge_approvals.mark_expired(mem, approval_id)
    rid = f"spd-{secrets.token_hex(6)}"
    try:
        with scrooge_approvals._transaction(mem):
            now = dt.datetime.now(dt.timezone.utc)
            scrooge_approvals.use_in_transaction(mem, cfg, approval_id, action_hash, now)
            remaining = _check_rooms(_rooms(mem, category, project_id), amount)
            mem.db.execute(
                """INSERT INTO scrooge_spending
                   (id, approval_id, action_hash, category, project_id, purpose, reserved_usd, status, day, created_at)
                   VALUES (?,?,?,?,?,?,?,'reserved',?,?)""",
                (rid, approval_id, action_hash, category, project_id, terms["purpose"], str(amount), _today(),
                 now.strftime("%Y-%m-%dT%H:%M:%SZ")),
            )
    except PermissionError as exc:
        mismatch = isinstance(exc, scrooge_approvals.MismatchError)
        secure.audit("scrooge_approval_mismatch_blocked" if mismatch else "scrooge_spend_blocked",
                     {"id": approval_id, "category": category, "amount": str(amount)})
        raise
    secure.audit("scrooge_approval_consumed", {"id": approval_id, "action_type": action_type})
    scrooge_audit.record_audit(mem, "spending_reserved", {"id": rid, "category": category, "amount_usd": str(amount)})
    return {"id": rid, "approval_id": approval_id, "action_hash": action_hash, "category": category,
            "reserved_usd": str(amount), "status": "reserved", "remaining_usd": str(remaining)}


def _close(mem, reservation_id: str, status: str, actual: Decimal | None) -> dict[str, Any]:
    init_db(mem)
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        row = mem.db.execute("SELECT reserved_usd FROM scrooge_spending WHERE id=?", (reservation_id,)).fetchone()
        if not row:
            raise ValueError("Unknown spending reservation.")
        if actual is not None and actual > Decimal(row[0]):
            raise PermissionError(f"The amount is above the ${row[0]} that was reserved. Ask for a new approval.")
        done = mem.db.execute(
            "UPDATE scrooge_spending SET status=?, actual_usd=?, closed_at=? WHERE id=? AND status='reserved'",
            (status, None if actual is None else str(actual), now, reservation_id)).rowcount
        if done != 1:
            raise PermissionError("This reservation is already closed.")
    scrooge_audit.record_audit(mem, f"spending_{status}", {"id": reservation_id, "actual_usd": None if actual is None else str(actual)})
    return {"id": reservation_id, "status": status, "actual_usd": None if actual is None else str(actual)}


def settle_spending(mem, cfg: dict[str, Any], reservation_id: str, actual_usd: str | float | Decimal) -> dict[str, Any]:
    """Record what was really used. The rest of the reservation becomes free again."""
    domains.check_domain_access(cfg, "finance", write=False)
    return _close(mem, reservation_id, "settled", _dec(actual_usd))


def release_spending(mem, cfg: dict[str, Any], reservation_id: str) -> dict[str, Any]:
    """Cancel a reservation that was certainly not used. When unsure, leave it reserved.

    Its approval stays used. Trying again needs a new approval.
    """
    domains.check_domain_access(cfg, "finance", write=False)
    return _close(mem, reservation_id, "released", None)


def list_spending(mem, cfg: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_spending ORDER BY rowid DESC LIMIT ?", (max(1, min(500, int(limit))),))
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def break_even_analysis(
    fixed_cost: str | float | Decimal,
    unit_revenue: str | float | Decimal,
    unit_variable_cost: str | float | Decimal = "0.00",
) -> dict[str, Any]:
    """Calculate exact Decimal break-even units and revenue before recommending paid services."""
    fc = _dec(fixed_cost)
    rev = _dec(unit_revenue)
    vc = _dec(unit_variable_cost)
    contribution = rev - vc
    if contribution <= Decimal("0.00"):
        return {
            "viable": False,
            "contribution_margin": str(contribution),
            "break_even_units": None,
            "break_even_revenue": None,
            "reason": "Unit revenue does not exceed unit variable cost.",
        }
    units = (fc / contribution).to_integral_value(rounding="ROUND_CEILING")
    be_rev = (units * rev).quantize(Decimal("0.01"))
    return {
        "viable": True,
        "fixed_cost": str(fc),
        "contribution_margin": str(contribution),
        "break_even_units": int(units),
        "break_even_revenue": str(be_rev),
    }


def create_project(mem, cfg: dict[str, Any], name: str, budget_usd: str | float | Decimal = "0.00") -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    clean = memory.redact(str(name or "").strip())[:100]
    if not clean:
        raise ValueError("Project name is required.")
    pid = f"prj-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    budget = _dec(budget_usd)
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT INTO scrooge_projects (id, name, status, budget_usd, spent_usd, created_at) VALUES (?,?,?,?,?,?)",
            (pid, clean, "active", str(budget), "0.00", now),
        )
    return {"id": pid, "name": clean, "status": "active", "budget_usd": str(budget)}


def list_projects(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_projects ORDER BY created_at DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
