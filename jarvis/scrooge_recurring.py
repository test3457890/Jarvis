"""Scrooge Recurring Revenue: product versioning, CRM, maintenance schedules, and profitability.

- Does not promise passive income or guaranteed customers.
- Blocks monetizing existing repositories without verified ownership, contributor rights, license, and owner approval.
- Never independently creates subscriptions or accepts recurring contractual obligations.
"""
from __future__ import annotations

import datetime as dt
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, scrooge_products


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_recurring_streams (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                version TEXT NOT NULL,
                license_record TEXT NOT NULL,
                maintenance_schedule TEXT NOT NULL,
                support_hours_per_month TEXT NOT NULL,
                forecast_monthly_rev_usd TEXT NOT NULL,
                actual_monthly_rev_usd TEXT NOT NULL DEFAULT '0.00',
                refunds_usd TEXT NOT NULL DEFAULT '0.00',
                renewal_date TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_crm_contacts (
                id TEXT PRIMARY KEY,
                stream_id TEXT NOT NULL,
                customer_label TEXT NOT NULL,
                status TEXT NOT NULL,
                notes TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def create_recurring_stream(
    mem,
    cfg: dict[str, Any],
    *,
    name: str,
    category: str,
    version: str = "1.0.0",
    license_record: str = "MIT / Commercial Owner Original",
    maintenance_schedule: str = "monthly",
    support_hours_per_month: str | float = "2.0",
    forecast_monthly_rev_usd: str | float = "0.00",
    renewal_date: str = "",
    github_repo: str = "",
    ownership_verified: bool = False,
    license_verified: bool = False,
    contributor_rights_verified: bool = False,
    owner_approved_monetization: bool = False,
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    scrooge_products.validate_product_ip(
        title=name,
        description=category,
        github_repo=github_repo,
        ownership_verified=ownership_verified,
        license_verified=license_verified,
        contributor_rights_verified=contributor_rights_verified,
        owner_approved_monetization=owner_approved_monetization,
    )
    init_db(mem)
    sid = f"rec-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    f_rev = Decimal(str(forecast_monthly_rev_usd)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_recurring_streams
               (id, name, category, version, license_record, maintenance_schedule, support_hours_per_month,
                forecast_monthly_rev_usd, renewal_date, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (sid, str(name)[:120], str(category)[:60], str(version)[:24], str(license_record)[:160], str(maintenance_schedule)[:80], str(support_hours_per_month), str(f_rev), str(renewal_date)[:30], now),
        )
    return {"id": sid, "name": name, "version": version, "forecast_monthly_rev_usd": str(f_rev), "passive_income_guaranteed": False}


def list_recurring_streams(mem, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_recurring_streams ORDER BY created_at DESC")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
