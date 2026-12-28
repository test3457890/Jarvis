"""Scrooge Skill Marketplace: local service catalog mapped to US-only models and hardware."""
from __future__ import annotations

import re
from typing import Any

from . import domains, providers, secure

_PROHIBITED_SERVICE_RE = re.compile(
    r"(?:\bcopyrighted\s+reproduction\b|\bcounterfeit\b|\bfake\s+review\b|\bdeceptive\s+impersonation\b|\bacademic\s+cheating\b)",
    re.I,
)

SERVICE_CATALOG: list[dict[str, Any]] = [
    {"id": "youtube_thumbnails", "name": "YouTube Thumbnails", "required_model": "nemotron-3.5-bolt:e4b", "software": "Pillow (local)", "est_hours": 1.0, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "1280x720, contrast >=4.5:1, AI/IP check"},
    {"id": "graphic_design", "name": "Original Graphic Designs", "required_model": "gemma3:4b", "software": "Pillow / SVG", "est_hours": 2.0, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "Trademark, license, dimensions"},
    {"id": "presentations", "name": "Presentations", "required_model": "nemotron-3.5-bolt:e4b", "software": "Local Markdown/HTML/PPTX", "est_hours": 2.5, "est_expenses_usd": "0.00", "human_involvement": "medium", "qc": "Spelling, citations, accessibility"},
    {"id": "website_templates", "name": "Website Templates", "required_model": "granite-code:8b", "software": "Local HTML/CSS/JS", "est_hours": 4.0, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "a11y, CSP, responsive"},
    {"id": "document_formatting", "name": "Document Formatting", "required_model": "nemotron-3.5-bolt:e4b", "software": "python-docx / pypdf", "est_hours": 1.0, "est_expenses_usd": "0.00", "human_involvement": "medium", "qc": "PII redaction, layout"},
    {"id": "spreadsheet_automation", "name": "Spreadsheet Automation", "required_model": "granite3.3:8b", "software": "Python CSV/XLSX", "est_hours": 2.0, "est_expenses_usd": "0.00", "human_involvement": "medium", "qc": "Formula-injection safety, Decimal accuracy"},
    {"id": "data_visualization", "name": "Data Visualization", "required_model": "granite3.3:8b", "software": "SVG / HTML charts", "est_hours": 2.0, "est_expenses_usd": "0.00", "human_involvement": "medium", "qc": "Data provenance, clear labels"},
    {"id": "educational_resources", "name": "Original Educational Resources", "required_model": "granite3.3:8b", "software": "Local Markdown/PDF", "est_hours": 3.0, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "Fact check, no university/CAP restricted data"},
    {"id": "software_utilities", "name": "Software Utilities", "required_model": "granite-code:8b", "software": "Python / Rust", "est_hours": 5.0, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "Unit tests, license, security audit"},
    {"id": "technical_docs", "name": "Technical Documentation", "required_model": "granite3.3:8b", "software": "Markdown", "est_hours": 2.0, "est_expenses_usd": "0.00", "human_involvement": "medium", "qc": "Accuracy, reproducible commands"},
    {"id": "3d_printable_designs", "name": "Original 3D-Printable Designs", "required_model": "granite-code:8b", "software": "Local CAD/STL scripts", "est_hours": 3.0, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "Manifold geometry, original IP"},
    {"id": "authorized_cybersec_edu", "name": "Authorized Cybersecurity Education & Testing", "required_model": "granite3.3:8b", "software": "Local sandbox", "est_hours": 3.0, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "Explicit written target authorization"},
    {"id": "original_photography", "name": "Original Photography & Image Assets", "required_model": "gemma3:4b", "software": "Pillow", "est_hours": 1.5, "est_expenses_usd": "0.00", "human_involvement": "high", "qc": "EXIF/PII strip, model release if applicable"},
]


def list_skill_services(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    out = []
    for svc in SERVICE_CATALOG:
        # Enforce US-only model policy on every listed service
        providers.require_us_model(svc["required_model"])
        out.append({**svc, "auto_install_tools": False, "auto_download_models": False})
    return out


def validate_service_request(description: str) -> dict[str, Any]:
    if _PROHIBITED_SERVICE_RE.search(description or ""):
        secure.audit("scrooge_prohibited_service_blocked", {"desc": description[:120]})
        raise PermissionError("Prohibited service: copyrighted reproductions, counterfeits, fake reviews, impersonations, and academic cheating are blocked.")
    return {"allowed": True}
