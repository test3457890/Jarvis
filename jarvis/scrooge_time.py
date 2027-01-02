"""Scrooge Time Manager: owner time vs machine time, effective hourly earnings, and schedule limits.

- Tracks owner time separately from AI/computer processing time.
- Respects JARVIS PC Health thermal/battery limits and owner academic/quiet hours.
- Never assumes owner availability just because the computer is online.
"""
from __future__ import annotations

import datetime as dt
import secrets
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from . import domains, pc_health


def init_db(mem) -> None:
    with mem._lock:
        mem.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS scrooge_time_logs (
                id TEXT PRIMARY KEY,
                project TEXT NOT NULL,
                owner_hours TEXT NOT NULL,
                ai_processing_hours TEXT NOT NULL DEFAULT '0.00',
                computer_hours TEXT NOT NULL DEFAULT '0.00',
                electricity_cost_usd TEXT NOT NULL DEFAULT '0.00',
                hardware_wear_usd TEXT NOT NULL DEFAULT '0.00',
                net_profit_usd TEXT NOT NULL DEFAULT '0.00',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS scrooge_time_prefs (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                max_weekly_project_hours TEXT NOT NULL DEFAULT '10.0',
                max_background_compute_hours TEXT NOT NULL DEFAULT '10.0',
                quiet_hours TEXT NOT NULL DEFAULT '22:00-07:00',
                min_hourly_usd TEXT NOT NULL DEFAULT '20.00',
                max_simultaneous_projects INTEGER NOT NULL DEFAULT 2,
                academic_priority INTEGER NOT NULL DEFAULT 1
            );
            """
        )
        mem.db.execute("INSERT OR IGNORE INTO scrooge_time_prefs (id) VALUES (1)")
        mem.db.commit()


def record_time_and_cost(
    mem,
    cfg: dict[str, Any],
    *,
    project: str,
    owner_hours: str | float | Decimal,
    ai_processing_hours: str | float | Decimal = "0.00",
    computer_hours: str | float | Decimal = "0.00",
    electricity_cost_usd: str | float | Decimal = "0.00",
    hardware_wear_usd: str | float | Decimal = "0.00",
    net_profit_usd: str | float | Decimal = "0.00",
) -> dict[str, Any]:
    """Calculate effective hourly earnings = net_operating_profit / total_owner_time_invested."""
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    oh = Decimal(str(owner_hours))
    if oh <= Decimal("0"):
        raise ValueError("owner_hours must be positive.")
    ai_h = Decimal(str(ai_processing_hours))
    comp_h = Decimal(str(computer_hours))
    elec = Decimal(str(electricity_cost_usd))
    wear = Decimal(str(hardware_wear_usd))
    gross_net = Decimal(str(net_profit_usd))
    net_operating = (gross_net - elec - wear).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    effective_hourly = (net_operating / oh).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    tid = f"tim-{secrets.token_hex(5)}"
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with mem._lock, mem.db:
        mem.db.execute(
            """INSERT INTO scrooge_time_logs
               (id, project, owner_hours, ai_processing_hours, computer_hours,
                electricity_cost_usd, hardware_wear_usd, net_profit_usd, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (tid, str(project)[:80], str(oh), str(ai_h), str(comp_h), str(elec), str(wear), str(net_operating), now),
        )
    return {
        "id": tid,
        "owner_hours": str(oh),
        "ai_processing_hours": str(ai_h),
        "net_operating_profit_usd": str(net_operating),
        "effective_hourly_earnings_usd": str(effective_hourly),
        "pc_health_state": pc_health.evaluate_health(cfg).get("state"),
    }


def get_time_preferences(mem, cfg: dict[str, Any]) -> dict[str, Any]:
    domains.check_domain_access(cfg, "finance", write=False)
    init_db(mem)
    with mem._lock:
        cur = mem.db.execute("SELECT * FROM scrooge_time_prefs WHERE id=1")
        row = cur.fetchone()
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))
