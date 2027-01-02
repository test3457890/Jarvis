"""Scrooge Digital Products: research, packaging, IP guardrails, and staged listing preparation.

- Candidate marketplaces: Etsy, Gumroad, Payhip, Ko-fi, Creative Market, Adobe Stock.
- Blocks commercializing confidential, university, Civil Air Patrol, client, or proprietary third-party data.
- Blocks monetizing GitHub projects without verified ownership, licensing, contributor rights, and owner approval.
- Never automatically publishes or sells products.
"""
from __future__ import annotations

import datetime as dt
import re
import secrets
from typing import Any

from . import domains, owner_auth, scrooge_approvals, scrooge_risk, secure

CANDIDATE_MARKETPLACES = ("etsy", "gumroad", "payhip", "ko-fi", "creative_market", "adobe_stock")

_RESTRICTED_SOURCE_RE = re.compile(
    r"(?:\bcivil\s+air\s+patrol\b|\bcapr\b|\buniversity\s+(?:restricted|exam|assignment|courseware)\b|"
    r"\bconfidential\b|\bclient\s+(?:private|nda|proprietary)\b|\bproprietary\s+third[-_\s]?party\b)",
    re.I,
)


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_digital_products (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                product_type TEXT NOT NULL,
                marketplace TEXT NOT NULL,
                price_usd TEXT NOT NULL,
                license_type TEXT NOT NULL,
                source_origin TEXT NOT NULL,
                stage TEXT NOT NULL,
                published INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def validate_product_ip(
    *,
    title: str,
    description: str,
    source_origin: str = "original_owner",
    github_repo: str = "",
    ownership_verified: bool = False,
    license_verified: bool = False,
    contributor_rights_verified: bool = False,
    owner_passphrase: str = "",
) -> dict[str, Any]:
    """Enforce strict IP and confidentiality boundaries before creating or packaging a digital product."""
    combined = f"{title}\n{description}\n{source_origin}"
    if _RESTRICTED_SOURCE_RE.search(combined):
        secure.audit("scrooge_product_ip_blocked", {"title": title[:80], "reason": "restricted_source"})
        raise PermissionError(
            "Blocked: cannot commercialize confidential, university-restricted, Civil Air Patrol, client, or proprietary third-party materials."
        )
    if github_repo:
        # The passphrase shows that these statements come from the owner.
        if not (ownership_verified is license_verified is contributor_rights_verified is True):
            secure.audit("scrooge_github_monetize_blocked", {"repo": github_repo[:120]})
            raise PermissionError(
                "Blocked: monetizing a GitHub project requires verified ownership, license, contributor rights, and owner approval."
            )
        owner_auth.require_owner(owner_passphrase, "scrooge_monetize_project")
    return {"cleared": True, "source_origin": source_origin}


def prepare_product_draft(
    mem,
    cfg: dict[str, Any],
    *,
    title: str,
    product_type: str,
    marketplace: str,
    price_usd: str | float,
    license_type: str = "commercial_single_user",
    description: str = "",
    source_origin: str = "original_owner",
    github_repo: str = "",
    ownership_verified: bool = False,
    license_verified: bool = False,
    contributor_rights_verified: bool = False,
    owner_passphrase: str = "",
) -> dict[str, Any]:
    """Prepare a staged digital product draft locally (never auto-publishes)."""
    domains.check_domain_access(cfg, "finance", write=False)
    validate_product_ip(
        title=title,
        description=description,
        source_origin=source_origin,
        github_repo=github_repo,
        ownership_verified=ownership_verified,
        license_verified=license_verified,
        contributor_rights_verified=contributor_rights_verified,
        owner_passphrase=owner_passphrase,
    )
    init_db(mem)
    pid = f"prd-{secrets.token_hex(5)}"
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_digital_products
               (id, title, product_type, marketplace, price_usd, license_type, source_origin, stage, published, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (pid, str(title)[:140], str(product_type)[:60], str(marketplace).lower()[:40], str(price_usd), str(license_type)[:60], str(source_origin)[:80], "staged_listing_prep", 0, now_iso),
        )
    return {"id": pid, "title": title, "marketplace": marketplace, "stage": "staged_listing_prep", "published": False}


def publish_product(
    mem,
    cfg: dict[str, Any],
    product_id: str,
    *,
    approval_id: str,
) -> dict[str, Any]:
    """Requires supervised_execution mode and exact single-use owner approval; marks approved locally without external auto-sell."""
    scrooge_risk.check_mode_permission(cfg, requires_network=True, requires_external_action=True)
    init_db(mem)
    with mem._lock:
        row = mem.db.execute("SELECT title, marketplace, price_usd FROM scrooge_digital_products WHERE id=?", (product_id,)).fetchone()
    if not row:
        raise ValueError(f"Product '{product_id}' not found.")
    title, marketplace, price_usd = row
    scrooge_approvals.consume_approval(
        mem,
        cfg,
        approval_id,
        action_type="publish_product",
        recipient=marketplace,
        platform=marketplace,
        financial_amount="0.00",
        data_shared="product_listing",
        payload={"product_id": product_id, "title": title, "price_usd": price_usd},
    )
    with mem._lock, mem.db:
        mem.db.execute("UPDATE scrooge_digital_products SET stage='owner_approved_ready' WHERE id=?", (product_id,))
    return {"id": product_id, "stage": "owner_approved_ready", "auto_published": False}


def list_products(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_digital_products ORDER BY created_at DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
