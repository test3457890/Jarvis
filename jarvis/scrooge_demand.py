"""Scrooge Customer Demand Intelligence & Repeat Business Retention.

- Prioritizes permitted evidence over speculative trends.
- Never scrapes restricted platforms or collects private customer PII.
- Never sends unsolicited bulk messages, creates recurring charges, or fabricates testimonials/reviews.
"""
from __future__ import annotations

import datetime as dt
import secrets
from typing import Any

from . import domains, memory, scrooge_approvals, secure


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_demand_research (
                id TEXT PRIMARY KEY,
                service_topic TEXT NOT NULL,
                source_url TEXT NOT NULL,
                evidence_summary TEXT NOT NULL,
                competition_level TEXT NOT NULL,
                uncertainty TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_retention_plans (
                id TEXT PRIMARY KEY,
                customer_label TEXT NOT NULL,
                offer_type TEXT NOT NULL,
                draft_message TEXT NOT NULL,
                approval_required INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            """
        )
        mem.db.commit()


def record_demand_signal(
    mem,
    cfg: dict[str, Any],
    *,
    service_topic: str,
    source_url: str,
    evidence_summary: str,
    competition_level: str = "medium",
    uncertainty: str = "medium",
    scraped_restricted: bool = False,
) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    if scraped_restricted:
        secure.audit("scrooge_demand_scrape_blocked", {"url": source_url[:100]})
        raise PermissionError("Blocked: scraping restricted platforms or collecting private customer PII is prohibited.")
    if not str(source_url or "").strip():
        raise ValueError("Evidence source_url is required.")
    init_db(mem)
    did = f"dem-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_summary = memory.redact(str(evidence_summary or "").strip())[:500]
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT INTO scrooge_demand_research (id, service_topic, source_url, evidence_summary, competition_level, uncertainty, created_at) VALUES (?,?,?,?,?,?,?)",
            (did, str(service_topic)[:120], str(source_url)[:300], clean_summary, str(competition_level)[:30], str(uncertainty)[:30], now),
        )
    return {"id": did, "service_topic": service_topic, "uncertainty": uncertainty}


def prepare_outreach_or_retention_draft(
    mem,
    cfg: dict[str, Any],
    *,
    customer_label: str,
    offer_type: str,
    draft_message: str,
    is_bulk: bool = False,
    fake_review: bool = False,
) -> dict[str, Any]:
    """Prepare a personalized outreach/retention draft requiring owner approval (no bulk spam or fake reviews)."""
    domains.check_domain_access(cfg, "finance", write=False)
    if is_bulk:
        secure.audit("scrooge_bulk_outreach_blocked", {})
        raise PermissionError("Unsolicited bulk messaging is strictly prohibited.")
    if fake_review:
        secure.audit("scrooge_fake_review_blocked", {})
        raise PermissionError("Manipulating customer reviews or fabricating testimonials is strictly prohibited.")
    if offer_type not in ("personalized_outreach", "maintenance_package", "product_update", "follow_up_reminder", "support_agreement", "new_version"):
        raise ValueError("Unsupported offer_type.")
    init_db(mem)
    rid = f"ret-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    clean_msg = memory.redact(str(draft_message or "").strip())
    if len(clean_msg) > 600:
        raise ValueError("The message is longer than 600 characters. Shorten it, so that nothing is cut off.")
    # The approval comes first. When it is refused, no plan is stored. The owner sees the whole message.
    apr = scrooge_approvals.request_approval(
        mem,
        cfg,
        action_type="contact_client",
        recipient=customer_label,
        platform="owner_outreach_draft",
        financial_amount="0.00",
        data_shared="outreach_message_draft",
        risks="External client communication requires owner review.",
        payload={"retention_id": rid, "offer_type": offer_type, "message": clean_msg},
    )
    with mem._lock, mem.db:
        mem.db.execute(
            "INSERT INTO scrooge_retention_plans (id, customer_label, offer_type, draft_message, approval_required, created_at) VALUES (?,?,?,?,?,?)",
            (rid, memory.redact(str(customer_label)[:80]), offer_type, clean_msg, 1, now),
        )
    return {"id": rid, "approval_id": apr["id"], "sent": False, "auto_charge_enabled": False}
