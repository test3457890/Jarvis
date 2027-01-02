"""Scrooge Financial Circuit Breaker & Persistent Kill Switch.

Persistent 9-state machine:
DISABLED -> PAPER_TRADING -> MONITORING -> NORMAL_REVIEW -> CAUTION -> RESTRICTED
-> FINANCIAL_FREEZE -> CRITICAL_LOCKDOWN -> RECOVERY_REVIEW

Persists across application restarts and system reboots.
Automatic checks can only make a freeze stricter. Only `scrooge_recovery`, with the owner passphrase, ends one.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Any

from . import config, domains, scrooge_approvals, scrooge_audit, secure

CIRCUIT_STATES = (
    "DISABLED",
    "PAPER_TRADING",
    "MONITORING",
    "NORMAL_REVIEW",
    "CAUTION",
    "RESTRICTED",
    "FINANCIAL_FREEZE",
    "CRITICAL_LOCKDOWN",
    "RECOVERY_REVIEW",
)

BLOCKED_EXECUTION_STATES = frozenset({"DISABLED", "FINANCIAL_FREEZE", "CRITICAL_LOCKDOWN", "RECOVERY_REVIEW"})

# A change to a state with a lower number is not allowed while a blocked state is active.
_STRICTNESS = {"DISABLED": 1, "RECOVERY_REVIEW": 1, "FINANCIAL_FREEZE": 2, "CRITICAL_LOCKDOWN": 3}


def _kill_file() -> Path:
    return config.APP_DIR / "scrooge_kill_switch"


def _freeze_file() -> Path:
    """Keeps a freeze active even when the database is lost or an older copy is restored."""
    return config.APP_DIR / "scrooge_freeze"


def stricter(first: str, second: str) -> str:
    """Return the stricter of two states. An unknown state counts as the strictest."""
    first, second = (s if s in CIRCUIT_STATES else "CRITICAL_LOCKDOWN" for s in (first, second))
    return first if _STRICTNESS.get(first, 0) >= _STRICTNESS.get(second, 0) else second


def _contain(mem, state: str, reason: str, *, kill: bool, equity: str = "N/A", principal: str = "N/A") -> tuple[str, bool]:
    """Save a new state, but never a less strict one than a blocked state that is already active."""
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    reason = str(reason)[:300]
    # Files first. A crash between the two steps leaves the stricter result.
    if state in ("FINANCIAL_FREEZE", "CRITICAL_LOCKDOWN"):
        config.APP_DIR.mkdir(parents=True, exist_ok=True)
        (_kill_file() if kill else _freeze_file()).write_text(f"{now}: {reason}\n", encoding="utf-8")
    with mem._lock:
        mem.db.execute("BEGIN IMMEDIATE")
        try:
            saved, saved_kill = mem.db.execute(
                "SELECT state, kill_switch_active FROM scrooge_circuit_state WHERE id=1").fetchone()
            if _kill_file().exists():
                saved, kill = stricter(saved, "CRITICAL_LOCKDOWN"), True
            elif _freeze_file().exists():
                saved = stricter(saved, "FINANCIAL_FREEZE")
            final = stricter(saved, state) if saved in _STRICTNESS or saved not in CIRCUIT_STATES else state
            kill = bool(kill or saved_kill or final == "CRITICAL_LOCKDOWN")
            mem.db.execute(
                "UPDATE scrooge_circuit_state SET state=?, kill_switch_active=?, incident_reason=?, updated_at=? WHERE id=1",
                (final, int(kill), reason, now),
            )
            mem.db.execute(
                "INSERT INTO scrooge_incidents (ts, state, equity_usd, principal_usd, reason) VALUES (?,?,?,?,?)",
                (now, final, equity, principal, reason),
            )
            mem.db.commit()
        except BaseException:
            mem.db.rollback()
            raise
    return final, kill


def last_incident(mem) -> int:
    init_db(mem)
    with mem._lock:
        return mem.db.execute("SELECT COALESCE(MAX(id), 0) FROM scrooge_incidents").fetchone()[0]


def release(mem, target_state: str, seen_incident: int) -> None:
    """End a freeze. Only `scrooge_recovery` calls this, after the owner passphrase was checked."""
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock:
        mem.db.execute("BEGIN IMMEDIATE")
        try:
            if mem.db.execute("SELECT COALESCE(MAX(id), 0) FROM scrooge_incidents").fetchone()[0] != seen_incident:
                raise PermissionError("Recovery blocked: a new incident was recorded. Review it first.")
            mem.db.execute(
                "UPDATE scrooge_circuit_state SET state=?, kill_switch_active=0, incident_reason='', updated_at=? WHERE id=1",
                (target_state, now),
            )
            for path in (_kill_file(), _freeze_file()):
                path.unlink(missing_ok=True)
            mem.db.commit()
        except BaseException:
            mem.db.rollback()
            raise


def require_not_frozen(mem, cfg: dict[str, Any] | None = None) -> None:
    """Raise while a freeze, a lockdown, or an unfinished recovery is active."""
    init_db(mem)
    with mem._lock:
        require_not_frozen_now(mem.db, cfg)


def require_not_frozen_now(db, cfg: dict[str, Any] | None = None) -> None:
    """The same check for code that already holds the database, so that no freeze can start in between."""
    current = _read_state(db, cfg)
    if current["kill_switch_active"] or current["state"] in BLOCKED_EXECUTION_STATES:
        raise PermissionError(
            f"Blocked: Scrooge is in {current['state']}. Only the owner can end this, with Financial Recovery.")


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_circuit_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                state TEXT NOT NULL DEFAULT 'PAPER_TRADING',
                kill_switch_active INTEGER NOT NULL DEFAULT 0,
                incident_reason TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                state TEXT NOT NULL,
                equity_usd TEXT NOT NULL,
                principal_usd TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            """
        )
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        mem.db.execute("INSERT OR IGNORE INTO scrooge_circuit_state (id, updated_at) VALUES (1, ?)", (now,))
        mem.db.commit()


def get_circuit_state(mem, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    init_db(mem)
    with mem._lock:
        return _read_state(mem.db, cfg)


def _read_state(db, cfg: dict[str, Any] | None) -> dict[str, Any]:
    row = db.execute(
        "SELECT state, kill_switch_active, incident_reason, updated_at FROM scrooge_circuit_state WHERE id=1"
    ).fetchone()
    state, ks_db, reason, updated = row
    ks_file = _kill_file().exists()
    if state not in CIRCUIT_STATES or ks_file or (cfg and cfg.get("lockdown")):
        state = "CRITICAL_LOCKDOWN"
    elif _freeze_file().exists():
        state = stricter(state, "FINANCIAL_FREEZE")
    return {
        "state": state,
        "kill_switch_active": bool(ks_db or ks_file or (cfg and cfg.get("lockdown"))),
        "incident_reason": reason,
        "updated_at": updated,
    }


def evaluate_equity_thresholds(
    mem,
    cfg: dict[str, Any],
    *,
    current_equity_usd: str | float | Decimal,
    protected_principal_usd: str | float | Decimal,
    early_warning_usd: str | float | Decimal = "775.00",
    restricted_usd: str | float | Decimal = "750.00",
    freeze_usd: str | float | Decimal = "700.00",
    critical_lockdown_usd: str | float | Decimal = "600.00",
) -> dict[str, Any]:
    """Evaluate account equity against configurable warning and shutdown thresholds."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    eq = Decimal(str(current_equity_usd))
    prin = Decimal(str(protected_principal_usd))
    w_thr = Decimal(str(early_warning_usd))
    r_thr = Decimal(str(restricted_usd))
    f_thr = Decimal(str(freeze_usd))
    c_thr = Decimal(str(critical_lockdown_usd))
    if not all(value.is_finite() for value in (eq, prin, w_thr, r_thr, f_thr, c_thr)):
        raise ValueError("Equity, principal, and thresholds must be finite amounts.")
    if not w_thr >= r_thr >= f_thr >= c_thr:
        raise ValueError("Thresholds must go down from warning to restricted, freeze, and critical.")

    cur = get_circuit_state(mem, cfg)
    if cur["kill_switch_active"] or cur["state"] == "CRITICAL_LOCKDOWN":
        return {**cur, "warning": True, "capital_incident": eq <= prin}

    new_state = cur["state"]
    reason = ""
    warning = False
    incident = False

    if eq <= prin:
        new_state = "CRITICAL_LOCKDOWN"
        reason = f"Capital protection incident: equity ${eq} at or below protected principal ${prin}."
        warning = True
        incident = True
    elif eq <= c_thr:
        new_state = "CRITICAL_LOCKDOWN"
        reason = f"Critical equity threshold breached (${eq} <= ${c_thr})."
        warning = True
    elif eq <= f_thr:
        new_state = "FINANCIAL_FREEZE"
        reason = f"Financial freeze threshold breached (${eq} <= ${f_thr})."
        warning = True
    elif eq <= r_thr:
        new_state = "RESTRICTED"
        reason = f"Restricted threshold breached (${eq} <= ${r_thr}); new risk proposals restricted."
        warning = True
    elif eq <= w_thr:
        new_state = "CAUTION"
        reason = f"Early warning threshold breached (${eq} <= ${w_thr}); review losses and exposure."
        warning = True

    kill = bool(cur["kill_switch_active"])
    if cur["state"] in _STRICTNESS and stricter(cur["state"], new_state) != new_state:
        new_state = cur["state"]
        reason = f"{cur['state']} stays active until the owner ends it. {reason}".strip()
    if warning and new_state != cur["state"]:
        new_state, kill = _contain(mem, new_state, reason, kill=new_state == "CRITICAL_LOCKDOWN",
                                   equity=str(eq), principal=str(prin))
        if new_state in BLOCKED_EXECUTION_STATES:
            scrooge_approvals.revoke_all_pending(mem)
        scrooge_audit.record_audit(mem, "circuit_breaker_transition", {"state": new_state, "equity": str(eq), "reason": reason})

    return {
        "state": new_state,
        "kill_switch_active": kill,
        "warning": warning,
        "capital_incident": incident,
        "reason": reason,
    }


def trigger_freeze_or_kill(
    mem,
    cfg: dict[str, Any],
    *,
    state: str = "FINANCIAL_FREEZE",
    reason: str = "Manual or automated freeze",
    kill_switch: bool = False,
) -> dict[str, Any]:
    """Persistently freeze financial operations or activate the financial kill switch."""
    if state not in ("FINANCIAL_FREEZE", "CRITICAL_LOCKDOWN"):
        raise ValueError("State must be FINANCIAL_FREEZE or CRITICAL_LOCKDOWN.")
    init_db(mem)
    final, kill = _contain(mem, state, reason, kill=bool(kill_switch or state == "CRITICAL_LOCKDOWN"))
    revoked = scrooge_approvals.revoke_all_pending(mem)
    scrooge_audit.record_audit(mem, "financial_kill_switch", {"state": final, "kill_switch": kill, "revoked": revoked, "reason": str(reason)[:300]})
    return {"state": final, "kill_switch_active": kill, "revoked_approvals": revoked, "reason": reason}


def list_incidents(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_incidents ORDER BY id DESC LIMIT 50")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
