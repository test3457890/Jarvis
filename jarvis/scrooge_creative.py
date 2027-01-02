"""Scrooge Creative Studio: local-first creative production, provenance, QC, and staging.

- Integrates with PC Health to pause intensive creative workloads on thermal/battery/memory limits or Lockdown.
- Maintains provenance records for generated assets.
- Runs quality-control checks (dimensions, format, accessibility contrast, PII exposure, licensing, AI disclosure).
- Keeps all deliverables in a local staging area until owner-approved.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import secrets
from pathlib import Path
from typing import Any

from . import config, domains, images, memory, pc_health, scrooge_approvals, scrooge_risk, secure

SUPPORTED_ASSET_TYPES = frozenset({
    "youtube_thumbnail",
    "social_graphic",
    "presentation_template",
    "infographic",
    "business_card",
    "flyer",
    "poster",
    "website_graphic",
    "icon",
    "original_illustration",
    "video_captions",
    "video_edit",
    "photo_enhancement",
    "document_formatting",
    "spreadsheet_template",
    "resume_template",
    "marketing_material",
    "authorized_audio",
})

_IMPERSONATION_RE = re.compile(
    r"(?:\bclone\s+voice\s+of\b|\bimpersonate\b|\bfake\s+endorsement\b|\bdeepfake\b|"
    r"\bunauthorized\s+trademark\b|\bmisleading\s+ad\b)",
    re.I,
)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_creative_assets (
                id TEXT PRIMARY KEY,
                asset_type TEXT NOT NULL,
                title TEXT NOT NULL,
                staging_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                tool_used TEXT NOT NULL,
                license_info TEXT NOT NULL,
                ai_assisted INTEGER NOT NULL DEFAULT 1,
                qc_passed INTEGER NOT NULL DEFAULT 0,
                qc_report TEXT NOT NULL,
                approved_for_export INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def staging_dir() -> Path:
    d = config.APP_DIR / "scrooge_staging"
    d.mkdir(parents=True, exist_ok=True)
    return d


def check_workload_allowed(cfg: dict[str, Any], *, health_snapshot: dict[str, Any] | None = None, owner_paused: bool = False) -> dict[str, Any]:
    """Pause intensive creative workloads on thermal/battery/memory limits, owner pause, or Lockdown."""
    domains.check_domain_access(cfg, "finance", write=False)
    if owner_paused:
        raise PermissionError("Creative workload paused by owner request.")
    health = pc_health.evaluate_health(cfg, snapshot=health_snapshot)
    if health.get("pause_background") or health.get("state") in ("thermal_pause", "resting"):
        raise PermissionError(f"Creative workload paused by PC Health ({health.get('state')}).")
    return health


def run_quality_control(
    *,
    title: str,
    text_content: str = "",
    width: int = 1280,
    height: int = 720,
    file_format: str = "PNG",
    license_info: str = "owner_original_commercial",
    ai_assisted: bool = True,
    ai_disclosed: bool = True,
    contrast_ratio: float = 7.0,
) -> dict[str, Any]:
    """Run deterministic QC checks on a staged creative deliverable."""
    issues: list[str] = []
    if _IMPERSONATION_RE.search(f"{title}\n{text_content}"):
        issues.append("Prohibited impersonation, fake endorsement, or unauthorized trademark detected.")
    if text_content and memory.redact(text_content) != text_content:
        issues.append("Potential personal information (PII/card/secret) exposure detected in text.")
    if width <= 0 or height <= 0:
        issues.append("Invalid image dimensions.")
    if file_format.upper() not in ("PNG", "JPEG", "WEBP", "SVG", "PDF", "CSV", "XLSX", "DOCX", "SRT", "VTT", "WAV", "MP4"):
        issues.append(f"Unsupported deliverable format '{file_format}'.")
    if contrast_ratio < 4.5:
        issues.append(f"Accessibility contrast ratio {contrast_ratio} is below WCAG AA 4.5:1.")
    if not str(license_info or "").strip():
        issues.append("Missing commercial license / provenance metadata.")
    if ai_assisted and not ai_disclosed:
        issues.append("AI-assisted asset requires AI disclosure metadata.")
    return {"passed": len(issues) == 0, "issues": issues}


def create_staged_thumbnail(
    mem,
    cfg: dict[str, Any],
    *,
    title: str,
    subtitle: str = "",
    filename: str | None = None,
    license_info: str = "owner_original_pillow",
    health_snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a local staged thumbnail with provenance and QC checks."""
    check_workload_allowed(cfg, health_snapshot=health_snapshot)
    qc = run_quality_control(title=title, text_content=subtitle, width=1280, height=720, file_format="PNG", license_info=license_info, ai_assisted=False, ai_disclosed=True)
    if not qc["passed"]:
        raise ValueError(f"Creative QC failed: {'; '.join(qc['issues'])}")
    init_db(mem)
    fname = filename or f"staged_{secrets.token_hex(4)}.png"
    out_path = images.generate_thumbnail(title, subtitle, filename=fname)
    staged_path = staging_dir() / Path(out_path).name
    if Path(out_path).resolve() != staged_path.resolve():
        staged_path.write_bytes(Path(out_path).read_bytes())
    digest = hashlib.sha256(staged_path.read_bytes()).hexdigest()
    aid = f"art-{secrets.token_hex(5)}"
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_creative_assets
               (id, asset_type, title, staging_path, sha256, tool_used, license_info, ai_assisted, qc_passed, qc_report, approved_for_export, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (aid, "youtube_thumbnail", str(title)[:140], str(staged_path), digest, "local_pillow", license_info, 0, 1, "ok", 0, now_iso),
        )
    return {"id": aid, "staging_path": str(staged_path), "sha256": digest, "qc_passed": True, "staged_only": True}


def approve_deliverable_upload(
    mem,
    cfg: dict[str, Any],
    asset_id: str,
    *,
    platform: str,
    recipient: str,
    approval_id: str,
) -> dict[str, Any]:
    """Block unauthorized external uploads; require supervised_execution + exact single-use approval."""
    scrooge_risk.check_mode_permission(cfg, requires_network=True, requires_external_action=True)
    init_db(mem)
    with mem._lock:
        row = mem.db.execute("SELECT title, sha256, qc_passed FROM scrooge_creative_assets WHERE id=?", (asset_id,)).fetchone()
    if not row:
        raise ValueError(f"Creative asset '{asset_id}' not found.")
    title, sha, qc_ok = row
    if not qc_ok:
        raise PermissionError("Cannot upload asset that failed quality control.")
    scrooge_approvals.consume_approval(
        mem,
        cfg,
        approval_id,
        action_type="upload_external_file",
        recipient=recipient,
        platform=platform,
        financial_amount="0.00",
        data_shared="creative_deliverable",
        payload={"asset_id": asset_id, "sha256": sha},
    )
    with mem._lock, mem.db:
        mem.db.execute("UPDATE scrooge_creative_assets SET approved_for_export=1 WHERE id=?", (asset_id,))
    return {"id": asset_id, "title": title, "approved_for_export": True}


def list_staged_assets(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_creative_assets ORDER BY created_at DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
