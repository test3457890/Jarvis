"""Scrooge Financial Readiness Levels (Level 0 to Level 5).

No readiness level grants real-money trading authority.
Advancement depends on deterministic evidence, passing tests, and owner authorization.
"""
from __future__ import annotations

from typing import Any

from . import owner_auth, scrooge_audit, scrooge_circuit_breaker, scrooge_compliance, scrooge_treasury, sentinel

READINESS_LEVELS = {
    0: "Level 0: Disabled",
    1: "Level 1: Local bookkeeping and education",
    2: "Level 2: Verified research and opportunity discovery",
    3: "Level 3: Assisted production and business simulation",
    4: "Level 4: Validated treasury and risk simulation",
    5: "Level 5: Independently reviewed, owner-supervised production readiness",
}


def assess_readiness(
    mem,
    cfg: dict[str, Any],
    *,
    tests_passed: bool = False,
    independent_review_passed: bool = False,
    owner_passphrase: str = "",
) -> dict[str, Any]:
    """Assess financial readiness level 0..5.

    `tests_passed` and `independent_review_passed` are statements, not evidence that JARVIS can check.
    They count only when the owner makes them, with the owner passphrase.
    """
    if tests_passed or independent_review_passed:
        owner_auth.require_owner(owner_passphrase, "scrooge_readiness")
    enabled = bool((cfg.get("domain_permissions") or {}).get("finance")) and not cfg.get("lockdown")
    if not enabled:
        return {
            "level": 0,
            "label": READINESS_LEVELS[0],
            "real_money_trading_authority": False,
            "evidence": ["Finance domain disabled or Lockdown active."],
        }

    evidence: list[str] = ["Finance domain enabled (read-only)."]
    level = 1

    try:
        scrooge_compliance.load_verified_policy()
        posture = sentinel.audit_posture(cfg)
        if not posture.get("lockdown"):
            level = 2
            evidence.append("Compliance policy trusted and Sentinel posture checked.")
    except Exception:
        return {"level": level, "label": READINESS_LEVELS[level], "real_money_trading_authority": False, "evidence": evidence}

    audit = scrooge_audit.verify_audit_chain(mem)
    if audit.get("verified"):
        level = 3
        evidence.append("Hash-chained Scrooge audit log verified.")

    try:
        scrooge_treasury.load_treasury_policy()
        cb = scrooge_circuit_breaker.get_circuit_state(mem, cfg)
        if level >= 3 and tests_passed and not cb["kill_switch_active"] and cb["state"] not in scrooge_circuit_breaker.BLOCKED_EXECUTION_STATES:
            level = 4
            evidence.append("Treasury policy verified, circuit breaker clear. The owner states that the automated tests passed.")
    except Exception:
        pass

    if level == 4 and independent_review_passed:
        level = 5
        evidence.append("The owner states that an independent review passed.")

    return {
        "level": level,
        "label": READINESS_LEVELS[level],
        "real_money_trading_authority": False,
        "evidence": evidence,
    }
