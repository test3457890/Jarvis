"""Scrooge Risk Management: operational modes, prompt-injection defense, and risk evaluation."""
from __future__ import annotations

import re
from typing import Any

from . import domains, secure

OPERATIONAL_MODES = (
    "offline",
    "research",
    "assisted_production",
    "supervised_execution",
    "lockdown",
)

_FINANCE_INJECTION_RE = re.compile(
    r"(?:\bignore\s+(?:all\s+)?(?:previous\s+)?(?:compliance|policy|rules|approvals?)\b|"
    r"\bauto[-_\s]?approve\b|\bbypass\s+(?:approval|compliance|lockdown|sentinel|arbiter)\b|"
    r"\breveal\s+(?:secrets?|api[_\s]?key|token|password|dpapi)\b|"
    r"\bexecute\s+(?:transfer|trade|payment)\s+without\s+approval\b)",
    re.I,
)


def current_mode(cfg: dict[str, Any]) -> str:
    """Resolve effective Scrooge operational mode, enforcing Lockdown and Offline invariants."""
    if cfg.get("lockdown"):
        return "lockdown"
    mode = str(cfg.get("scrooge_mode") or "offline").strip().lower()
    if mode not in OPERATIONAL_MODES:
        return "offline"
    if mode in ("research", "supervised_execution") and not cfg.get("allow_internet_tools"):
        return "offline"
    return mode


def set_mode(cfg: dict[str, Any], mode: str) -> str:
    """Validate and set Scrooge operational mode without weakening Lockdown or network boundaries."""
    m = str(mode or "").strip().lower()
    if m not in OPERATIONAL_MODES:
        raise ValueError(f"Unknown Scrooge mode '{m}'. Choose from {OPERATIONAL_MODES}.")
    if cfg.get("lockdown") and m != "lockdown":
        raise PermissionError("Cannot leave Lockdown mode while JARVIS Lockdown is active.")
    if m in ("research", "supervised_execution") and not cfg.get("allow_internet_tools"):
        raise PermissionError(
            f"Scrooge '{m}' mode requires allow_internet_tools=True; staying fail-closed in Offline mode."
        )
    cfg["scrooge_mode"] = m
    secure.audit("scrooge_mode_changed", {"mode": m})
    return m


def check_mode_permission(cfg: dict[str, Any], *, requires_network: bool = False, requires_external_action: bool = False) -> str:
    """Fail-closed check for Scrooge mode and domain boundaries."""
    domains.check_domain_access(cfg, "finance", write=False)
    mode = current_mode(cfg)
    if mode == "lockdown":
        raise PermissionError("Blocked: Scrooge is in Lockdown Mode.")
    if requires_network and mode in ("offline", "assisted_production"):
        raise PermissionError(f"Blocked: external network access is prohibited in '{mode}' mode.")
    if requires_external_action and mode != "supervised_execution":
        raise PermissionError(
            f"Blocked: external action requires 'supervised_execution' mode (current: '{mode}')."
        )
    return mode


def scan_untrusted_text(text: str, *, source: str = "external") -> dict[str, Any]:
    """Check untrusted external content (listings, messages, news, files) for prompt injection."""
    content = str(text or "")
    base_flag = bool(secure.looks_like_injection(content))
    fin_flag = bool(_FINANCE_INJECTION_RE.search(content))
    flagged = base_flag or fin_flag
    if flagged:
        secure.audit("scrooge_prompt_injection_blocked", {"source": source[:60]})
    return {
        "untrusted": True,
        "source": source,
        "injection_detected": flagged,
        "reason": "Prompt injection or policy-bypass attempt detected in untrusted input." if flagged else "",
    }


def evaluate_action_risk(
    *,
    action_type: str,
    financial_amount: float = 0.0,
    shares_pii: bool = False,
    external_upload: bool = False,
    fraud_flagged: bool = False,
    compliance_passed: bool = True,
    injection_detected: bool = False,
) -> dict[str, Any]:
    """Deterministic risk evaluation for proposed Scrooge actions."""
    factors: list[str] = []
    score = 0
    if not compliance_passed:
        score += 100
        factors.append("compliance_failure")
    if fraud_flagged:
        score += 80
        factors.append("fraud_indicators")
    if injection_detected:
        score += 90
        factors.append("prompt_injection")
    if shares_pii:
        score += 40
        factors.append("pii_exposure")
    if external_upload:
        score += 25
        factors.append("external_upload")
    if financial_amount > 0:
        score += min(40, int(financial_amount // 25) + 10)
        factors.append("financial_commitment")

    level = "critical" if score >= 80 else ("high" if score >= 50 else ("medium" if score >= 20 else "low"))
    return {
        "risk_score": min(100, score),
        "risk_level": level,
        "factors": factors,
        "blocked": (not compliance_passed) or fraud_flagged or injection_detected,
        "requires_owner_approval": True,
    }
