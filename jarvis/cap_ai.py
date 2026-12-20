"""CAP AI — Civil Air Patrol Dedicated Assistant Module (Isolated & US-Compliant).

Designed as an extractable module (can be moved to its own GitHub repository) with:
- US-only local model allowlist (no non-US model weights permitted).
- Read-only / audited personnel record handling with PII redaction.
- Deterministic CAP assessment/exam grading (reproducible scores & feedback).
- CSV/Excel-compatible squadron readiness analysis & report export.
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from . import secure

US_OPEN_MODELS = frozenset({
    "phi4-mini",
    "phi4",
    "granite3.3:8b",
    "granite-code:8b",
    "nemotron-mini:4b",
    "nemotron-3-nano",
    "gpt-oss:20b",
    "olmo2:7b",
})

_CAP_PII_RE = (
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN-REDACTED]"),
    (re.compile(r"(?i)\b(capid|ssn|dob)\s*[:=]\s*\S+"), r"\1=[REDACTED]"),
)


def verify_us_model(model_id: str) -> str:
    """Fail closed if a non-US or unapproved model is requested for CAP AI."""
    clean = str(model_id or "").strip()
    if clean not in US_OPEN_MODELS:
        secure.audit("cap_ai_model_blocked", {"model": clean})
        raise PermissionError(f"CAP AI only permits approved US models; '{clean}' is blocked.")
    return clean


def redact_personnel_text(text: str) -> str:
    """Redact SSNs and sensitive personnel identifiers before logging or display."""
    out = secure.redact(str(text or ""))
    for pat, repl in _CAP_PII_RE:
        out = pat.sub(repl, out)
    return out


def grade_assessment(
    answer_key: dict[str, str],
    submissions: dict[str, str],
    *,
    passing_percent: float = 80.0,
) -> dict[str, Any]:
    """Deterministically grade a CAP exam/test against an official answer key."""
    if not answer_key:
        raise ValueError("Answer key cannot be empty.")
    total = len(answer_key)
    correct = 0
    missed = []
    for qid, expected in answer_key.items():
        actual = str(submissions.get(qid, "")).strip().upper()
        exp = str(expected).strip().upper()
        if actual == exp:
            correct += 1
        else:
            missed.append({"question": qid, "expected": exp, "submitted": actual or "(blank)"})
    score_pct = round((correct / total) * 100.0, 2)
    return {
        "total": total,
        "correct": correct,
        "score_percent": score_pct,
        "passed": score_pct >= float(passing_percent),
        "passing_percent": float(passing_percent),
        "missed": missed,
    }


def analyze_personnel_csv(csv_text: str) -> dict[str, Any]:
    """Analyze squadron personnel readiness CSV without persisting raw PII."""
    reader = csv.DictReader(io.StringIO(csv_text or ""))
    rows = list(reader)
    if not rows:
        return {"members": 0, "ready_count": 0, "expiring_or_incomplete": []}
    ready = 0
    incomplete = []
    for row in rows:
        name = redact_personnel_text(row.get("name") or row.get("member") or "Member")
        status = str(row.get("status") or row.get("training_status") or "").strip().lower()
        if status in ("complete", "completed", "current", "active", "ready"):
            ready += 1
        else:
            incomplete.append({"member": name[:60], "status": status or "unknown"})
    return {
        "members": len(rows),
        "ready_count": ready,
        "readiness_percent": round((ready / len(rows)) * 100.0, 2),
        "expiring_or_incomplete": incomplete[:50],
    }


def export_excel_csv(rows: list[dict[str, Any]], out_path: str | Path) -> Path:
    """Write a UTF-8-BOM CSV file that opens cleanly in Microsoft Excel."""
    if not rows:
        raise ValueError("No rows to export.")
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    headers = list(rows[0].keys())
    with target.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: redact_personnel_text(row.get(k, "")) for k in headers})
    return target
