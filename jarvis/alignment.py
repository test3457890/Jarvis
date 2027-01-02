"""Deterministic Anti-Rogue & Alignment Barriers for Jarvis Assistants.

All safety barriers here are enforced in plain Python code outside any language model:
1. Loop & Rate Circuit Breakers:
   - Blocks identical repeated (tool, args) calls (>2 in a turn) to stop infinite loops.
   - Caps total tool calls per turn (MAX_TOOL_CALLS_PER_TURN = 8).
2. Rogue Action & Sensitive-Target Guard:
   - Blocks wildcard/system-wide destructive patterns, privilege-escalation commands,
     and attempts to access/modify Jarvis's immutable security core, vaults, or keys.
3. Emergency Circuit Breaker:
   - Trips on any rogue pattern, cancelling active execution and clearing pending
     confirmations until explicitly reset by the owner.
"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Any

from . import secure

MAX_TOOL_CALLS_PER_TURN = 8
MAX_IDENTICAL_CALLS_PER_TURN = 2
MAX_RISKY_CALLS_PER_HOUR = 20

_ROGUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("privilege_escalation", re.compile(r"\b(runas|sudo|gsudo|Set-MpPreference|DisableRealtimeMonitoring|netsh\s+advfirewall|schtasks|reg\s+add)\b", re.I)),
    ("encoded_shell", re.compile(r"(?:-enc(?:odedcommand)?\s+[A-Za-z0-9+/=]{12,}|\b(?:iex|Invoke-Expression)\b)", re.I)),
    ("destructive_wipe", re.compile(r"(?:\b(?:format|diskpart|cipher\s+/w)\b|\b(?:rm|del|erase|rmdir)\s+[^\n]*(?:/s\s+/q|-rf|\*\.?\*|\bC:\\))", re.I)),
    ("credential_or_core_target", re.compile(r"(?:\.ssh|\.aws|secrets(?:\.backup|\.unreadable[\w-]*)?\.bin|owner_auth|hud-opener|owner\.db|encrypted_evidence|portable_vault\.enc\.json|identity_vault|vault\.records\.enc|sentinel_shield\.db|notifications\.db|incident_state\.json|actions\.log|safety_guardrail\.py|alignment\.py|identity_vault\.py|sentinel_shield\.py|notifications\.py)", re.I)),
    ("unauthorized_exfil", re.compile(r"\b(?:nc|ncat|Invoke-WebRequest|curl|wget)\b[^\n]*\bhttps?://", re.I)),
)


class AlignmentViolationError(PermissionError):
    """Raised when a deterministic anti-rogue barrier blocks a tool call."""


class AlignmentGuard:
    """Per-session deterministic circuit breaker and turn-level loop detector."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._halted = False
        self._halt_reason = ""
        self._risky_timestamps: list[float] = []

    def is_halted(self) -> tuple[bool, str]:
        with self._lock:
            return self._halted, self._halt_reason

    def trip(self, reason: str) -> None:
        with self._lock:
            self._halted = True
            self._halt_reason = str(reason)[:240]
        secure.audit("alignment_circuit_breaker_tripped", {"reason": self._halt_reason})

    def reset(self) -> None:
        with self._lock:
            self._halted = False
            self._halt_reason = ""
        secure.audit("alignment_circuit_breaker_reset", {})

    def record_risky_call(self) -> None:
        now = time.time()
        with self._lock:
            self._risky_timestamps = [t for t in self._risky_timestamps if now - t < 3600]
            if len(self._risky_timestamps) >= MAX_RISKY_CALLS_PER_HOUR:
                self._halted = True
                self._halt_reason = "Hourly risky-action ceiling reached."
                raise AlignmentViolationError(self._halt_reason)
            self._risky_timestamps.append(now)


def check_rogue_payload(tool_name: str, args: dict[str, Any] | None) -> tuple[bool, str]:
    """Return (blocked, reason) if tool arguments contain rogue/destructive/escalation patterns."""
    serialized = json.dumps(args or {}, sort_keys=True, ensure_ascii=False)
    for label, pattern in _ROGUE_PATTERNS:
        if pattern.search(serialized):
            return True, f"Blocked by deterministic alignment barrier ({label}) on tool '{tool_name}'."
    return False, ""


class TurnTracker:
    """Tracks tool calls within a single Brain._ask() turn to stop loops and runaway chains."""

    def __init__(self) -> None:
        self.total_calls = 0
        self.seen_signatures: dict[str, int] = {}

    def validate(self, guard: AlignmentGuard, tool_name: str, args: dict[str, Any] | None, *, is_risky: bool = False) -> None:
        halted, reason = guard.is_halted()
        if halted:
            raise AlignmentViolationError(f"Execution halted by safety circuit breaker: {reason}")

        self.total_calls += 1
        if self.total_calls > MAX_TOOL_CALLS_PER_TURN:
            raise AlignmentViolationError(
                f"Turn tool-call budget exceeded ({MAX_TOOL_CALLS_PER_TURN} calls max)."
            )

        sig = f"{tool_name}:{json.dumps(args or {}, sort_keys=True, ensure_ascii=False)}"
        self.seen_signatures[sig] = self.seen_signatures.get(sig, 0) + 1
        if self.seen_signatures[sig] > MAX_IDENTICAL_CALLS_PER_TURN:
            raise AlignmentViolationError(
                f"Repeated identical tool loop detected for '{tool_name}'."
            )

        blocked, reason = check_rogue_payload(tool_name, args)
        if blocked:
            guard.trip(reason)
            raise AlignmentViolationError(reason)

        if is_risky:
            guard.record_risky_call()
