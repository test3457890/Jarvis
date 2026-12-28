"""Scrooge Digital Asset Licensing & Micro-Software Product Development."""
from __future__ import annotations

import datetime as dt
import re
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, providers, scrooge_products, secure

MICRO_SOFTWARE_CATEGORIES = frozenset({
    "file_organization",
    "document_conversion",
    "spreadsheet_extensions",
    "productivity_utilities",
    "accessibility_tools",
    "local_data_processing",
    "defensive_cybersecurity",
    "business_reporting",
})

_PROTECTED_REPRODUCTION_RE = re.compile(
    r"(?:\bcopyrighted\s+(?:music|artwork|character|design)\b|\bthird[-_\s]?party\s+trademark\b|\bfan\s+art\s+resale\b|\bpirated\b)",
    re.I,
)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_licensed_assets (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                origin TEXT NOT NULL,
                creation_date TEXT NOT NULL,
                software_and_model TEXT NOT NULL,
                ai_disclosed INTEGER NOT NULL DEFAULT 1,
                commercial_rights_verified INTEGER NOT NULL DEFAULT 0,
                license_terms TEXT NOT NULL,
                version TEXT NOT NULL,
                sales_count INTEGER NOT NULL DEFAULT 0,
                refund_obligations TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_micro_software (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                github_repo TEXT NOT NULL DEFAULT '',
                ownership_verified INTEGER NOT NULL DEFAULT 0,
                license_verified INTEGER NOT NULL DEFAULT 0,
                contributor_rights_verified INTEGER NOT NULL DEFAULT 0,
                owner_approved INTEGER NOT NULL DEFAULT 0,
                stage TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def register_licensed_asset(
    mem,
    cfg: dict[str, Any],
    *,
    title: str,
    origin: str,
    software_and_model: str,
    license_terms: str,
    version: str = "1.0.0",
    commercial_rights_verified: bool = True,
    ai_disclosed: bool = True,
    refund_obligations: str = "14-day defective-file refund",
) -> dict[str, Any]:
    """Register an original digital asset for multi-customer licensing."""
    domains.check_domain_access(cfg, "finance", write=False)
    if _PROTECTED_REPRODUCTION_RE.search(f"{title}\n{origin}\n{license_terms}"):
        secure.audit("scrooge_protected_reproduction_blocked", {"title": title[:80]})
        raise PermissionError("Blocked: cannot reproduce protected music, artwork, characters, or third-party designs.")
    if not commercial_rights_verified:
        raise PermissionError("Blocked: cannot register or resell asset without verified commercial-use rights.")
    scrooge_products.validate_product_ip(title=title, description=license_terms, source_origin=origin)
    init_db(mem)
    aid = f"ast-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc)
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_licensed_assets
               (id, title, origin, creation_date, software_and_model, ai_disclosed,
                commercial_rights_verified, license_terms, version, sales_count, refund_obligations, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                aid, str(title)[:140], str(origin)[:120], now.date().isoformat(),
                str(software_and_model)[:140], int(bool(ai_disclosed)), 1,
                str(license_terms)[:200], str(version)[:24], 0,
                str(refund_obligations)[:160], now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            ),
        )
    return {"id": aid, "title": title, "version": version, "commercial_rights_verified": True}


def evaluate_micro_software(
    mem,
    cfg: dict[str, Any],
    *,
    name: str,
    category: str,
    description: str = "",
    github_repo: str = "",
    ownership_verified: bool = False,
    license_verified: bool = False,
    contributor_rights_verified: bool = False,
    owner_approved: bool = False,
    model_used: str = "granite-code:8b",
) -> dict[str, Any]:
    """Evaluate a micro-software product opportunity with strict repo & US-model checks."""
    domains.check_domain_access(cfg, "finance", write=False)
    if category not in MICRO_SOFTWARE_CATEGORIES:
        raise ValueError(f"Category must be one of {sorted(MICRO_SOFTWARE_CATEGORIES)}.")
    providers.require_us_model(model_used)
    scrooge_products.validate_product_ip(
        title=name,
        description=description,
        github_repo=github_repo,
        ownership_verified=ownership_verified,
        license_verified=license_verified,
        contributor_rights_verified=contributor_rights_verified,
        owner_approved_monetization=owner_approved,
    )
    init_db(mem)
    sid = f"msw-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_micro_software
               (id, name, category, github_repo, ownership_verified, license_verified,
                contributor_rights_verified, owner_approved, stage, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (sid, str(name)[:120], category, str(github_repo)[:140], int(ownership_verified), int(license_verified), int(contributor_rights_verified), int(owner_approved), "staged_prototype", now),
        )
    return {"id": sid, "name": name, "category": category, "stage": "staged_prototype", "model_used": model_used}
