"""Scrooge Financial Circuit Breaker & Persistent Kill Switch.

Persistent 9-state machine:
DISABLED -> PAPER_TRADING -> MONITORING -> NORMAL_REVIEW -> CAUTION -> RESTRICTED
-> FINANCIAL_FREEZE -> CRITICAL_LOCKDOWN -> RECOVERY_REVIEW

Persists across application restarts and system reboots.
Scrooge cannot automatically unlock itself.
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


def _kill_file() -> Path:
    return config.APP_DIR / "scrooge_kill_switch"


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
        row = mem.db.execute(
            "SELECT state, kill_switch_active, incident_reason, updated_at FROM scrooge_circuit_state WHERE id=1"
        ).fetchone()
    state, ks_db, reason, updated = row
    ks_file = _kill_file().exists()
    if ks_file and not ks_db:
        state = "CRITICAL_LOCKDOWN"
    if cfg and cfg.get("lockdown"):
        state = "CRITICAL_LOCKDOWN"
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

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if new_state != cur["state"] or incident:
        ks = 1 if new_state == "CRITICAL_LOCKDOWN" else 0
        with mem._lock, mem.db:
            mem.db.execute(
                "UPDATE scrooge_circuit_state SET state=?, kill_switch_active=?, incident_reason=?, updated_at=? WHERE id=1",
                (new_state, ks, reason, now),
            )
            if warning:
                mem.db.execute(
                    "INSERT INTO scrooge_incidents (ts, state, equity_usd, principal_usd, reason) VALUES (?,?,?,?,?)",
                    (now, new_state, str(eq), str(prin), reason),
                )
        if new_state in ("FINANCIAL_FREEZE", "CRITICAL_LOCKDOWN"):
            scrooge_approvals.revoke_all_pending(mem)
        if ks:
            config.APP_DIR.mkdir(parents=True, exist_ok=True)
            _kill_file().write_text(f"{now}: {reason}\n", encoding="utf-8")
        scrooge_audit.record_audit(mem, "circuit_breaker_transition", {"state": new_state, "equity": str(eq), "reason": reason})

    return {
        "state": new_state,
        "kill_switch_active": new_state == "CRITICAL_LOCKDOWN",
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
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ks = 1 if (kill_switch or state == "CRITICAL_LOCKDOWN") else 0
    with mem._lock, mem.db:
        mem.db.execute(
            "UPDATE scrooge_circuit_state SET state=?, kill_switch_active=?, incident_reason=?, updated_at=? WHERE id=1",
            (state, ks, str(reason)[:300], now),
        )
        mem.db.execute(
            "INSERT INTO scrooge_incidents (ts, state, equity_usd, principal_usd, reason) VALUES (?,?,?,?,?)",
            (now, state, "N/A", "N/A", str(reason)[:300]),
        )
    revoked = scrooge_approvals.revoke_all_pending(mem)
    if ks:
        config.APP_DIR.mkdir(parents=True, exist_ok=True)
        _kill_file().write_text(f"{now}: {reason}\n", encoding="utf-8")
    scrooge_audit.record_audit(mem, "financial_kill_switch", {"state": state, "kill_switch": bool(ks), "revoked": revoked, "reason": reason})
    return {"state": state, "kill_switch_active": bool(ks), "revoked_approvals": revoked, "reason": reason}


def list_incidents(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_incidents ORDER BY id DESC LIMIT 50")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
