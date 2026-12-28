"""Opt-in offline project planning workspace with manual approval and rollback.

Disabled by default. Performs zero network requests and never modifies saved
plans until an explicit, single-use, non-expired manual approval is confirmed.
"""
from __future__ import annotations

import copy
import json
import re
import secrets
import time
from typing import Any

from . import secure

VALID_STATUSES = frozenset({"open", "in_progress", "done", "blocked"})
PROPOSAL_TTL_SECONDS = 300
_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(all\s+)?previous\s+instructions|system\s+prompt|execute\s+shell|powershell\s+-enc)",
    re.IGNORECASE,
)


def _init_tables(memory) -> None:
    with memory._lock, memory.db as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS project_plan_kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS project_plans (
                project_name TEXT PRIMARY KEY,
                revision INTEGER NOT NULL,
                actions_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS project_plan_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_name TEXT NOT NULL,
                revision INTEGER NOT NULL,
                actions_json TEXT NOT NULL,
                saved_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS project_plan_proposals (
                proposal_id TEXT PRIMARY KEY,
                project_name TEXT NOT NULL,
                actions_json TEXT NOT NULL,
                base_actions_json TEXT NOT NULL,
                diff_summary TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            );
            """
        )


def is_enabled(memory) -> bool:
    """Return True only if the user explicitly opted into the workspace."""
    _init_tables(memory)
    with memory._lock:
        row = memory.db.execute(
            "SELECT value FROM project_plan_kv WHERE key='enabled'"
        ).fetchone()
    return bool(row and json.loads(row[0]) is True)


def set_enabled(memory, enabled: bool) -> dict[str, Any]:
    """Explicitly opt in or out of the offline project planning workspace."""
    _init_tables(memory)
    flag = bool(enabled)
    with memory._lock:
        memory.db.execute(
            "INSERT OR REPLACE INTO project_plan_kv(key, value) VALUES ('enabled', ?)",
            (json.dumps(flag),),
        )
        memory.db.commit()
    secure.audit("project_plan_toggle", {"enabled": flag, "network_enabled": False})
    return {"enabled": flag, "network_enabled": False}


def _clean_text(value: Any, field: str, max_len: int) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} cannot be empty.")
    if len(text) > max_len:
        raise ValueError(f"{field} exceeds maximum length ({max_len}).")
    if "\x00" in text or any(ord(ch) < 32 and ch not in ("\n", "\t") for ch in text):
        raise ValueError(f"{field} contains unsupported control characters.")
    if _INJECTION_PATTERNS.search(text):
        raise ValueError(f"{field} blocked by instruction-injection guard.")
    return text


def _validate_source_ref(ref: Any) -> str:
    text = _clean_text(ref, "source_ref", 200)
    normalized = text.replace("\\", "/")
    if ".." in normalized.split("/") or normalized.startswith("/") or re.match(r"^[a-zA-Z]:", normalized):
        raise ValueError(f"source_ref cannot use traversal or absolute paths: {text}")
    return text


def validate_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate structured next actions and local source references."""
    if not isinstance(actions, list) or not actions:
        raise ValueError("actions must be a non-empty list.")
    if len(actions) > 50:
        raise ValueError("actions exceeds maximum of 50 items.")
    cleaned: list[dict[str, Any]] = []
    for raw in actions:
        if not isinstance(raw, dict):
            raise ValueError("Each action must be a dictionary.")
        title = _clean_text(raw.get("title"), "title", 140)
        status = str(raw.get("status", "open")).strip().lower()
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status {status!r}; expected one of {sorted(VALID_STATUSES)}.")
        priority = raw.get("priority", 2)
        if not isinstance(priority, int) or isinstance(priority, bool) or not (1 <= priority <= 3):
            raise ValueError("priority must be an integer between 1 and 3.")
        rationale = _clean_text(raw.get("rationale", "Planned engineering step."), "rationale", 400)
        raw_refs = raw.get("source_refs", [])
        if not isinstance(raw_refs, list):
            raise ValueError("source_refs must be a list of relative doc paths or labels.")
        source_refs = [_validate_source_ref(r) for r in raw_refs[:10]]
        cleaned.append({
            "title": title,
            "status": status,
            "priority": priority,
            "rationale": rationale,
            "source_refs": source_refs,
        })
    return cleaned


def fictional_demo_plan() -> dict[str, Any]:
    """Return synthetic non-confidential engineering demo data."""
    return {
        "project_name": "Demo Local Notes Cleanup",
        "fictional_demo": True,
        "actions": [
            {
                "title": "Review keyboard focus order across settings controls",
                "status": "open",
                "priority": 1,
                "rationale": "Improve screen-reader navigation using fictional local settings fixtures.",
                "source_refs": ["docs/Architecture.md", "docs/Capabilities.md"],
            },
            {
                "title": "Record 8 GB Windows baseline benchmark timings",
                "status": "blocked",
                "priority": 2,
                "rationale": "Requires physical 8 GB Windows hardware outside CI.",
                "source_refs": ["docs/Benchmarks.md"],
            },
        ],
    }


def _get_saved_row(memory, project_name: str):
    return memory.db.execute(
        "SELECT project_name, revision, actions_json, updated_at FROM project_plans WHERE project_name=?",
        (project_name,),
    ).fetchone()


def get_saved_plan(memory, project_name: str) -> dict[str, Any]:
    _init_tables(memory)
    name = _clean_text(project_name, "project_name", 100)
    with memory._lock:
        row = _get_saved_row(memory, name)
    if not row:
        return {"project_name": name, "revision": 0, "actions": [], "updated_at": None}
    return {
        "project_name": row[0],
        "revision": int(row[1]),
        "actions": json.loads(row[2]),
        "updated_at": float(row[3]),
    }


def _format_diff_summary(project_name: str, old_actions: list[dict[str, Any]], new_actions: list[dict[str, Any]]) -> str:
    old_titles = [a["title"] for a in old_actions]
    new_titles = [a["title"] for a in new_actions]
    added = [t for t in new_titles if t not in old_titles]
    removed = [t for t in old_titles if t not in new_titles]
    parts = [
        f"Proposal for '{project_name}': {len(old_actions)} existing action(s) -> {len(new_actions)} proposed action(s).",
    ]
    if added:
        parts.append("Added: " + "; ".join(added))
    if removed:
        parts.append("Removed: " + "; ".join(removed))
    if not added and not removed:
        parts.append("Updated fields on existing action titles.")
    return " ".join(parts)


def stage_plan_update(
    memory,
    project_name: str,
    actions: list[dict[str, Any]],
    *,
    now: float | None = None,
    ttl_seconds: int = PROPOSAL_TTL_SECONDS,
) -> dict[str, Any]:
    """Stage a pending update requiring explicit manual approval before saving."""
    if not is_enabled(memory):
        raise PermissionError("Project planning workspace is disabled. Enable it explicitly first.")
    name = _clean_text(project_name, "project_name", 100)
    validated = validate_actions(actions)
    ts = time.time() if now is None else float(now)
    expires_at = ts + max(1, min(int(ttl_seconds), 3600))
    proposal_id = secrets.token_hex(8)
    current = get_saved_plan(memory, name)
    summary = _format_diff_summary(name, current["actions"], validated)
    with memory._lock:
        memory.db.execute(
            """INSERT INTO project_plan_proposals
               (proposal_id, project_name, actions_json, base_actions_json, diff_summary,
                created_at, expires_at, used)
               VALUES (?, ?, ?, ?, ?, ?, ?, 0)""",
            (proposal_id, name, json.dumps(validated), json.dumps(current["actions"]),
             summary, ts, expires_at),
        )
        memory.db.commit()
    return {
        "proposal_id": proposal_id,
        "project_name": name,
        "diff_summary": summary,
        "requires_manual_approval": True,
        "expires_at": expires_at,
        "network_enabled": False,
        "proposed_actions": copy.deepcopy(validated),
    }


def approve_plan_update(
    memory,
    proposal_id: str,
    *,
    confirmed: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Apply a staged proposal only when manually confirmed, unused, and unexpired."""
    if not is_enabled(memory):
        raise PermissionError("Project planning workspace is disabled. Enable it explicitly first.")
    if confirmed is not True:
        raise PermissionError("Explicit manual confirmation (confirmed=True) is required to save plan changes.")
    ts = time.time() if now is None else float(now)
    with memory._lock:
        row = memory.db.execute(
            """SELECT proposal_id, project_name, actions_json, base_actions_json, expires_at, used
               FROM project_plan_proposals WHERE proposal_id=?""",
            (str(proposal_id),),
        ).fetchone()
        if not row:
            raise KeyError("Unknown proposal_id.")
        _, project_name, actions_json, base_actions_json, expires_at, used = row
        if used:
            raise PermissionError("Proposal has already been consumed.")
        if ts > float(expires_at):
            raise PermissionError("Proposal expired; stage a new update and review it again.")

        prev = _get_saved_row(memory, project_name)
        # Compare content, not revision numbers: a rollback reuses old numbers.
        saved_actions = json.loads(prev[2]) if prev else []
        if saved_actions != json.loads(base_actions_json):
            raise PermissionError(
                "The saved plan changed after this proposal was staged; "
                "stage a new update and review it again."
            )
        new_revision = (int(prev[1]) + 1) if prev else 1
        if prev:
            memory.db.execute(
                """INSERT INTO project_plan_history(project_name, revision, actions_json, saved_at)
                   VALUES (?, ?, ?, ?)""",
                (prev[0], int(prev[1]), prev[2], float(prev[3])),
            )
        memory.db.execute(
            """INSERT OR REPLACE INTO project_plans(project_name, revision, actions_json, updated_at)
               VALUES (?, ?, ?, ?)""",
            (project_name, new_revision, actions_json, ts),
        )
        memory.db.execute(
            "UPDATE project_plan_proposals SET used=1 WHERE proposal_id=?",
            (str(proposal_id),),
        )
        memory.db.commit()
    secure.audit("project_plan_saved", {"project": project_name, "revision": new_revision, "proposal_id": proposal_id})
    return {
        "project_name": project_name,
        "revision": new_revision,
        "actions": json.loads(actions_json),
        "updated_at": ts,
    }


def rollback_plan_update(memory, project_name: str, *, now: float | None = None) -> dict[str, Any]:
    """Restore the most recent prior revision from local history."""
    if not is_enabled(memory):
        raise PermissionError("Project planning workspace is disabled. Enable it explicitly first.")
    name = _clean_text(project_name, "project_name", 100)
    ts = time.time() if now is None else float(now)
    with memory._lock:
        hist = memory.db.execute(
            """SELECT id, revision, actions_json FROM project_plan_history
               WHERE project_name=? ORDER BY id DESC LIMIT 1""",
            (name,),
        ).fetchone()
        if not hist:
            raise ValueError("No prior revision is available to roll back.")
        hist_id, prev_rev, prev_actions_json = hist
        memory.db.execute(
            """INSERT OR REPLACE INTO project_plans(project_name, revision, actions_json, updated_at)
               VALUES (?, ?, ?, ?)""",
            (name, int(prev_rev), prev_actions_json, ts),
        )
        memory.db.execute("DELETE FROM project_plan_history WHERE id=?", (int(hist_id),))
        memory.db.commit()
    secure.audit("project_plan_rolled_back", {"project": name, "restored_revision": int(prev_rev)})
    return {
        "project_name": name,
        "revision": int(prev_rev),
        "actions": json.loads(prev_actions_json),
        "restored": True,
    }


def accessible_workflow_review(memory, project_name: str) -> str:
    """Return a plain-language, screen-reader-friendly summary of workspace state and boundaries."""
    enabled = is_enabled(memory)
    name = _clean_text(project_name, "project_name", 100)
    if not enabled:
        return (
            f"Project planning workspace for {name}: Disabled (opt-in required). "
            "Permission boundary: offline only, manual confirmation required, no autonomous actions."
        )
    plan = get_saved_plan(memory, name)
    with memory._lock:
        pending = memory.db.execute(
            "SELECT COUNT(*) FROM project_plan_proposals WHERE project_name=? AND used=0",
            (name,),
        ).fetchone()[0]
    lines = [
        f"Project planning workspace for {name} (Enabled, Offline Only).",
        "Permission boundary: external tools disabled; manual approval required before saving; rollback available.",
        f"Saved revision: {plan['revision']}. Saved actions: {len(plan['actions'])}. Pending proposals: {pending}.",
    ]
    for idx, act in enumerate(plan["actions"], 1):
        refs = ", ".join(act["source_refs"]) if act["source_refs"] else "none"
        lines.append(
            f"Action {idx}: {act['title']} (status: {act['status']}, priority: {act['priority']}). "
            f"Rationale: {act['rationale']} Sources: {refs}."
        )
    return "\n".join(lines)
