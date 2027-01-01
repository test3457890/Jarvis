"""Scrooge Financial Recovery: the only way to end a financial freeze.

Scrooge cannot unlock itself. A flag in a request proves nothing, so recovery needs the owner passphrase.
It also needs:
- No account whose latest reconciliation failed (read from the records, not from the request)
- Investigation notes
- The owner's statement that account records, market data, and compliance were reviewed
- No active JARVIS Lockdown, and trusted compliance and treasury policies
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from . import (
    domains,
    owner_auth,
    scrooge_approvals,
    scrooge_audit,
    scrooge_circuit_breaker,
    scrooge_compliance,
    scrooge_reconciliation,
    scrooge_treasury,
    sentinel,
)


def recover_from_freeze(
    mem,
    cfg: dict[str, Any],
    *,
    owner_passphrase: str = "",
    reconciliation_verified: bool = False,
    investigation_notes: str = "",
    market_data_reviewed: bool = False,
    compliance_reviewed: bool = False,
    target_state: str = "PAPER_TRADING",
) -> dict[str, Any]:
    """End a freeze as the owner, only when every check passes."""
    domains.check_domain_access(cfg, "finance", write=False)
    before = scrooge_circuit_breaker.get_circuit_state(mem, cfg)
    seen = scrooge_circuit_breaker.last_incident(mem)
    if target_state not in ("PAPER_TRADING", "MONITORING", "RECOVERY_REVIEW"):
        raise ValueError("Target recovery state must be PAPER_TRADING, MONITORING, or RECOVERY_REVIEW.")
    if reconciliation_verified is not True:
        raise PermissionError("Recovery blocked: authoritative account reconciliation must be verified first.")
    notes = str(investigation_notes or "").strip()
    if not notes:
        raise PermissionError("Recovery blocked: incident investigation notes are required.")
    if market_data_reviewed is not True:
        raise PermissionError("Recovery blocked: market data reliability must be reviewed.")
    if compliance_reviewed is not True:
        raise PermissionError("Recovery blocked: compliance posture must be reviewed.")
    open_accounts = scrooge_reconciliation.unresolved_accounts(mem)
    if open_accounts:
        raise PermissionError(
            f"Recovery blocked: the latest reconciliation failed for {', '.join(open_accounts)}. Reconcile again first.")
    posture = sentinel.audit_posture(cfg)
    if posture.get("lockdown"):
        raise PermissionError("Recovery blocked: JARVIS global Lockdown is still active.")
    scrooge_compliance.load_verified_policy()
    scrooge_treasury.load_treasury_policy()

    owner_auth.require_owner(owner_passphrase, "scrooge_financial_recovery")
    scrooge_approvals.revoke_all_pending(mem)
    scrooge_circuit_breaker.release(mem, target_state, seen)
    scrooge_audit.record_audit(
        mem, "financial_recovery_completed",
        {"from_state": before["state"], "target_state": target_state, "notes": notes[:200]}, actor="owner")
    return {
        "recovered": target_state not in scrooge_circuit_breaker.BLOCKED_EXECUTION_STATES,
        "state": target_state,
        "kill_switch_active": False,
        "sentinel_checks": len(posture.get("checks", [])),
    }
