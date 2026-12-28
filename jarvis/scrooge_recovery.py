"""Scrooge Financial Recovery: owner-controlled incident investigation and post-freeze recovery.

Scrooge cannot automatically unlock itself.
Recovery requires:
- Reconciliation with authoritative account records
- Incident investigation notes
- Verification of security controls (Sentinel)
- Review of market data reliability
- Explicit owner authorization
- Compliance review where applicable
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from . import config, domains, scrooge_audit, scrooge_circuit_breaker, scrooge_compliance, secure, sentinel


def recover_from_freeze(
    mem,
    cfg: dict[str, Any],
    *,
    caller: str = "scrooge",
    owner_authorized: bool = False,
    reconciliation_verified: bool = False,
    investigation_notes: str = "",
    market_data_reviewed: bool = False,
    compliance_reviewed: bool = False,
    target_state: str = "PAPER_TRADING",
) -> dict[str, Any]:
    """Unlock from FINANCIAL_FREEZE / CRITICAL_LOCKDOWN only when all owner & security gates pass."""
    domains.check_domain_access(cfg, "finance", write=False)
    if caller.lower() in ("scrooge", "ai", "agent", "llm", "model") or not owner_authorized:
        secure.audit("scrooge_self_unlock_blocked", {"caller": caller})
        raise PermissionError("Scrooge cannot automatically unlock itself; explicit owner authorization is required.")
    if target_state not in ("PAPER_TRADING", "MONITORING", "RECOVERY_REVIEW"):
        raise ValueError("Target recovery state must be PAPER_TRADING, MONITORING, or RECOVERY_REVIEW.")
    if not reconciliation_verified:
        raise PermissionError("Recovery blocked: authoritative account reconciliation must be verified first.")
    if not str(investigation_notes or "").strip():
        raise PermissionError("Recovery blocked: incident investigation notes are required.")
    if not market_data_reviewed:
        raise PermissionError("Recovery blocked: market data reliability must be reviewed.")
    if not compliance_reviewed:
        raise PermissionError("Recovery blocked: compliance posture must be reviewed.")

    posture = sentinel.audit_posture(cfg)
    if posture.get("lockdown"):
        raise PermissionError("Recovery blocked: JARVIS global Lockdown is still active.")
    scrooge_compliance.load_verified_policy()

    scrooge_circuit_breaker.init_db(mem)
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    kill_path = config.APP_DIR / "scrooge_kill_switch"
    if kill_path.exists():
        kill_path.unlink(missing_ok=True)
    with mem._lock, mem.db:
        mem.db.execute(
            "UPDATE scrooge_circuit_state SET state=?, kill_switch_active=0, incident_reason='', updated_at=? WHERE id=1",
            (target_state, now),
        )
    scrooge_audit.record_audit(
        mem,
        "financial_recovery_completed",
        {"target_state": target_state, "notes": investigation_notes[:200]},
        actor="owner",
    )
    return {
        "recovered": True,
        "state": target_state,
        "kill_switch_active": False,
        "sentinel_checks": len(posture.get("checks", [])),
    }
