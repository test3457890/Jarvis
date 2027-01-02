"""Start Jarvis.

    python -m jarvis            voice + on-screen HUD (default)
    python -m jarvis open       show the HUD of the Jarvis that is already running
    python -m jarvis --text     chat in this terminal
    python -m jarvis setup      your name, Canvas, email (secrets are encrypted)
    python -m jarvis doctor     check that everything is installed
    python -m jarvis briefing   speak a briefing and exit
    python -m jarvis owner-setup      set the owner passphrase (owner-change and owner-reset replace it)
    python -m jarvis connect-credentials  save a login for an outside notification service
    python -m jarvis secrets-recover  restore saved credentials that cannot be read
"""
import argparse
import contextlib
import datetime as dt
import getpass
import json
import os
import re
import secrets
import signal
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from . import platform_compat, pc_health, session_state, scrooge, watchdog

from . import (
    agents, appactions, assistants, bgtasks, browser_auto, clipboard, cloudprovider, companion, config, connections, connectors,
    desktop, documents, domains, extensions, fastpath, filejobs, geospatial, hardware, images, localprovider,
    macros, mcp_client, memextract, monitors, net, nomad, owner_auth, planner, pro_workspace, providers, recovery, secure,
    sentinel, setupwizard, skills, speech_engines, telemetry, undo, voice_profile, watchchecks, workflows,
)
from . import visual_events, vision
from .brain import Brain
from .memory import Memory


# Names that requests once used to claim the owner's permission. They are refused, so that no caller relies on them.
SELF_DECLARED_OWNER = frozenset({
    "owner_authorized", "owner_approved", "owner_authenticated", "owner_authorized_level5",
    "owner_approved_monetization", "caller", "actor",
})


class App:
    def __init__(self, cfg, use_voice=True, start_watchdog=None):
        from .webui import EventBus
        self.cfg = cfg
        self.bus = EventBus()
        self.memory = Memory()
        watchchecks.init_db(self.memory)
        self.brain = Brain(cfg, self.memory)
        workflows.init_db(self.memory)
        recovered = bgtasks.recover_interrupted(self.memory)
        scrooge.init_db(self.memory)
        self.session = session_state.SessionState(self.memory)
        if start_watchdog or use_voice:
            self.session.mark_started(len(recovered))
        monitors.init_db(self.memory)
        macros.init_db(self.memory)
        self._workflow_cancelled = threading.Event()
        self._vision_cancel = threading.Event()
        self._vision_lock = threading.Lock()
        self._workflow_lock = threading.Lock()
        self._settings_lock = threading.Lock()
        self._turn_lock = threading.Lock()
        self._sensitive_lock = threading.Lock()
        self._sensitive_pending = None
        self._session_manager = None
        self._identity_vault = None
        self._sentinel_shield = None
        self._notifications = None
        self._watchdog_stop = threading.Event()
        self._watchdog_thread = None
        self._stream_spoken = 0
        self._allow_stream_speech = False
        self.echo_guard = voice_profile.EchoGuard()
        self.brain.on_stream = self._stream_reply
        self.brain.on_metrics = lambda values: self.emit("metrics", values)
        self._image_job = threading.Lock()
        self.brain.ctx.on_images = lambda cards: self.emit("image_results", cards)
        self.memory.embed = self.brain.embed
        try:
            extensions.register(cfg)
        except Exception as error:  # A broken extension folder must not stop Jarvis.
            print(f"[extensions] {error}")
        self.brain.ctx.on_pending = lambda p: self.emit(
            "pending", {"text": p["preview"], "id": p["id"]} if p else None)
        # An edited or restored settings file must not end an incident lockdown.
        self._keep_contained()
        self.speaker = None
        self.listener = None
        self.voice_error = ""
        self.status = "idle"
        self._sys_cache = (0, {})
        self._nomad_cache = (0, {})
        try:
            from .voice import Speaker
            self.speaker = Speaker(cfg)
        except Exception as e:
            print(f"[voice] Speaker unavailable: {e}")
        if use_voice:
            threading.Thread(target=self._start_listener, daemon=True, name="listener").start()
        should_start_watchdog = use_voice if start_watchdog is None else bool(start_watchdog)
        if should_start_watchdog:
            self._watchdog_thread = threading.Thread(target=self._watchdog, daemon=True, name="watchdog")
            self._watchdog_thread.start()

    # ------------------------------------------------------------ plumbing
    def emit(self, kind, data):
        if kind == "status":
            self.status = data
        self.bus.publish(kind, data)

    def notify(self, text, speak=True):
        print(f"\n[jarvis] {text}")
        self.emit("system", text)
        if speak and self.speaker and self.cfg.get("speak_replies", True) and self.cfg.get("mode") != "talk":
            self.speaker.say(text)

    def state(self):
        pending = self.brain.ctx.pending
        return {"status": self.status, "speak_replies": bool(self.cfg.get("speak_replies")),
                "mic_on": bool(self.listener and not self.listener.paused.is_set()),
                "voice_available": self.listener is not None, "voice_error": self.voice_error,
                "voice_input_mode": self.cfg.get("voice_input_mode", "wake"),
                "lockdown": bool(self.cfg.get("lockdown")),
                "incident": bool(self.cfg.get("lockdown")) and self._incident_active(),
                "internet": bool(self.cfg.get("allow_internet_tools")),
                "web_search": bool(self.cfg.get("allow_web_search") and secure.has_secret("brave_search_key")),
                "image_generator": bool(net.local_image_endpoint(self.cfg.get("image_generation_url"))),
                "github_upload": bool(self.cfg.get("github_upload_repo") and secure.has_secret("github_upload_token")),
                "pending": {"text": pending["preview"], "id": pending.get("id")} if pending else None,
                "model": self.cfg.get("local_chat_model") if self.cfg.get("chat_provider") == "openai_local" else
                ((self.cfg.get("coder_model") or self.cfg["model"]) if self.cfg.get("mode") == "coding" else self.cfg["model"]),
                "chat_provider": self.cfg.get("chat_provider", "ollama"),
                "mode": self.cfg.get("mode", "everyday"), "theme": self.cfg.get("theme", "hud"),
                "workspace_view": self.cfg.get("workspace_view", "classic"),
                "assistant": self.cfg.get("assistant", "auto"),
                "active_assistant": self.brain.assistant,
                "voice_choice": self.cfg.get("voice_choice", "auto"),
                "tuki_voice_choice": self.cfg.get("tuki_voice_choice", "auto"),
                "sapi_voice_contains": self.cfg.get("sapi_voice_contains", ""),
                "tuki_sapi_voice_contains": self.cfg.get("tuki_sapi_voice_contains", ""),
                "tuki_piper_available": bool(self.cfg.get("tuki_piper_model")),
                "piper_available": bool(self.cfg.get("piper_model")),
                "speech_rate": int(self.cfg.get("speech_rate", 185)),
                "tuki_speech_rate": int(self.cfg.get("tuki_speech_rate", 200)),
                "temporary_chat": bool(self.cfg.get("temporary_chat", False)),
                "active_project": self.cfg.get("active_project", ""),
                "conversation_id": self.brain.conversation_id,
                "cloud_provider_ready": cloudprovider.ready(self.cfg),
                "honorific": self.cfg.get("honorific", "sir"),
                "first_run": not self.cfg.get("setup_complete")}

    def dashboard(self):
        now = time.time()
        if now - self._sys_cache[0] > 5:
            self._sys_cache = (now, _system_stats())
        if now - self._nomad_cache[0] > 60:
            self._nomad_cache = (now, nomad.status(self.cfg))
        data = planner.dashboard(self.memory)
        data["system"] = self._sys_cache[1]
        data["nomad"] = self._nomad_cache[1]
        data["state"] = self.state()
        return data

    def activity_operation(self):
        return secure.recent_activity()

    def connections_operation(self, data=None):
        if data is not None:
            with self.brain._lock, self._settings_guard():
                if self.cfg.get('lockdown'):
                    raise ValueError('Turn off Lockdown to change connections.')
                service = data.get('service')
                if data.get('action') == 'disconnect_oauth' and data.get('confirmed') is True:
                    connectors.disconnect_oauth(str(data.get('connector') or ''))
                elif data.get('action') == 'revoke' and data.get('confirmed') is True and service in connections.REVOCABLE:
                    secure.set_secret(connections.REVOCABLE[service], '')
                    if service == 'Canvas calendar feed':
                        planner.CANVAS_CACHE.unlink(missing_ok=True)
                    secure.audit('connection_revoked', {'service': service})
                else:
                    raise ValueError('Choose a supported connection and confirm credential removal.')
        return connectors.all_connector_summary(self.cfg)

    def hardware_operation(self):
        return hardware.summary()

    def audio_devices_operation(self):
        from . import voice
        return {
            **voice.audio_devices(),
            "selected_mic": self.cfg.get("mic_device"),
            "selected_speaker": self.cfg.get("speaker_device"),
        }

    def attach_session_manager(self, manager):
        self._session_manager = manager
        if self._sentinel_shield is not None:
            self._sentinel_shield._session_invalidator = manager.revoke_all

    def _get_sentinel_shield(self):
        from . import identity_vault, sentinel_shield
        if self._identity_vault is None:
            self._identity_vault = identity_vault.IdentityVault(
                auto_lock_seconds=int(self.cfg.get("sentinel_vault_auto_lock_seconds", 300)),
            )
        if self._sentinel_shield is None:
            def _revoke_app_pending():
                count = 0
                if self.brain.ctx.pending:
                    self.brain.ctx.pending = None
                    count += 1
                with self._sensitive_lock:
                    if self._sensitive_pending:
                        self._sensitive_pending = None
                        count += 1
                from . import scrooge_approvals
                return count + scrooge_approvals.revoke_all_pending(self.memory)

            self._sentinel_shield = sentinel_shield.SentinelShield(
                vault=self._identity_vault,
                session_invalidator=(self._session_manager.revoke_all if self._session_manager else None),
                approval_revoker=_revoke_app_pending,
            )
        return self._sentinel_shield

    def _incident_active(self):
        """True while Sentinel contains an incident. Only owner recovery may end that."""
        from . import sentinel_shield
        if self._sentinel_shield is None and not sentinel_shield.database_path().exists():
            return False
        try:
            return self._get_sentinel_shield().containment_active()
        except (OSError, sqlite3.Error):
            return True  # An unreadable incident record keeps the protection on.

    def _keep_contained(self):
        if self._incident_active() and not (self.cfg.get("lockdown") and not self.cfg.get("allow_internet_tools")):
            self.cfg["lockdown"] = True
            self.cfg["allow_internet_tools"] = False
            config.save(self.cfg)

    @contextlib.contextmanager
    def _settings_guard(self):
        """Change settings one at a time. A change that began before an incident cannot undo its lockdown."""
        with self._settings_lock:
            try:
                yield
            finally:
                self._keep_contained()

    def security_operation(self, include_nomad=False, live_port=None):
        return sentinel.audit_posture(self.cfg, include_nomad=include_nomad, live_port=live_port)

    def agents_operation(self):
        return {
            "profiles": agents.list_profiles(),
            "active": self.cfg.get("assistant", "auto"),
            "last_trace": (
                {"task": self.brain.last_trace.task, "steps": self.brain.last_trace.steps,
                 "cancelled": self.brain.last_trace.cancelled}
                if self.brain.last_trace else None
            ),
        }

    def mcp_operation(self, data=None):
        with self.brain._lock, self._settings_guard():
            if data is not None:
                action = data.get("action")
                if action == "save":
                    mcp_client.save_server(self.cfg, data.get("server"))
                elif action == "enable":
                    mcp_client.set_enabled(self.cfg, str(data.get("id", "")), True, data.get("capabilities"))
                elif action == "disable":
                    mcp_client.set_enabled(self.cfg, str(data.get("id", "")), False)
                elif action == "remove" and data.get("confirmed") is True:
                    mcp_client.remove_server(self.cfg, str(data.get("id", "")))
                elif action == "discover":
                    return {"tools": mcp_client.discover_tools(self.cfg, str(data.get("id", "")))}
                else:
                    raise ValueError("Choose save, enable, disable, discover, or confirmed remove.")
            return {"servers": mcp_client.list_servers(self.cfg), "capabilities": mcp_client.CAPABILITIES}

    def feeds_operation(self, data=None):
        with self.brain._lock, self._settings_guard():
            if data is not None:
                action = data.get("action")
                if action == "add":
                    connectors.add_feed(self.cfg, data.get("name"), data.get("url"), bool(data.get("include_in_briefing")))
                elif action == "remove":
                    connectors.remove_feed(self.cfg, str(data.get("url") or ""))
                else:
                    raise ValueError("Choose add or remove for feed subscriptions.")
            return {"feeds": connectors.list_feeds(self.cfg)}

    def conversations_operation(self, data=None):
        with self.brain._lock:
            if data is not None:
                action = data.get("action")
                if action == "create":
                    scope = self.cfg.get("active_project", "") or ""
                    if data.get("project", scope) != scope:
                        raise ValueError("Select the intended project before creating a conversation.")
                    created = self.memory.create_conversation(data.get("title"), scope)
                    if self.brain.ctx.pending:
                        self.brain.confirm_pending(False)
                    self.brain.conversation_id = created["id"]
                    self.brain._scope_conversation_id = created["id"]
                    self.brain.history = []
                    return {"active": created["id"], "conversations": self.memory.list_conversations()}
                if action == "switch":
                    cid = str(data.get("id") or "default")[:64]
                    if self.memory.conversation_project(cid) != (self.cfg.get("active_project", "") or ""):
                        raise ValueError("Select the conversation's project before opening it.")
                    if self.brain.ctx.pending:
                        self.brain.confirm_pending(False)
                    self.brain.conversation_id = cid
                    self.brain._scope_conversation_id = cid
                    self.brain.history = self.memory.recent_messages(self.cfg.get("history_turns", 12), conversation_id=cid)
                    return {"active": cid, "messages": self.brain.history, "conversations": self.memory.list_conversations()}
                if action == "rename":
                    if not self.memory.rename_conversation(str(data.get("id") or ""), data.get("title")):
                        raise ValueError("Conversation not found.")
                elif action == "delete" and data.get("confirmed") is True:
                    cid = str(data.get("id") or "")
                    if cid == "default":
                        raise ValueError("Use Clear conversation history to clear the default conversation.")
                    if not self.memory.delete_conversation(cid):
                        raise ValueError("Conversation not found.")
                    if self.brain.conversation_id == cid:
                        self.brain.conversation_id = "default"
                        self.brain.history = self.memory.recent_messages(self.cfg.get("history_turns", 12), conversation_id="default")
                elif action == "search":
                    q = str(data.get("query") or "").strip()[:300]
                    return {"matches": self.memory.search_diary(q, limit=15, project=self.cfg.get('active_project', ''))}
                else:
                    raise ValueError("Choose create, switch, rename, search, or confirmed delete.")
            return {"active": self.brain.conversation_id, "conversations": self.memory.list_conversations()}

    def projects_operation(self, data=None):
        with self.brain._lock, self._settings_guard():
            if data is not None:
                if self.cfg.get("lockdown"):
                    raise ValueError("Turn off Lockdown to modify projects.")
                action = data.get("action")
                if action == "save":
                    self.memory.save_project(
                        data.get("name"), data.get("description", ""),
                        data.get("code_dir", ""), data.get("document_folders", []),
                    )
                elif action == "delete" and data.get("confirmed") is True:
                    if not self.memory.delete_project(str(data.get("name") or "")):
                        raise ValueError("Project not found.")
                elif action == "activate":
                    name = str(data.get("name") or "").strip()[:60]
                    updated = {**self.cfg, "active_project": name}
                    config.save(updated)
                    self.cfg.update(updated)
                    self.brain.ensure_conversation_scope(force_project=True)
                    self.emit("toggles", self.state())
                else:
                    raise ValueError("Choose save, activate, or confirmed delete.")
            return {"active": self.cfg.get("active_project", ""), "projects": self.memory.list_projects()}

    def document_preview_operation(self, data):
        """Safely preview a dropped/uploaded local text, Markdown, or PDF file in memory without saving."""
        import base64
        import binascii
        import io
        if self.cfg.get("mode") == "talk" or self.cfg.get("lockdown"):
            raise ValueError("Document preview is unavailable in Talk or Lockdown.")
        name = str(data.get("name") or "").strip()
        encoded = data.get("content_base64")
        if not name or not isinstance(encoded, str) or len(encoded) > 4_000_000:
            raise ValueError("Provide a text, Markdown, or PDF file up to 3 MB.")
        suffix = os.path.splitext(name)[1].lower()
        if suffix not in (".txt", ".md", ".pdf", ".json", ".csv", ".py", ".js"):
            raise ValueError("Supported preview formats: .txt, .md, .pdf, .json, .csv, .py, .js.")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("Invalid base64 file content.") from None
        if len(raw) > 3 * 1024 * 1024:
            raise ValueError("File exceeds the 3 MB preview limit.")
        if suffix == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            if reader.is_encrypted:
                raise ValueError("Encrypted PDF requires an unlocked copy.")
            pages = [(p.extract_text() or "") for p in reader.pages[:20]]
            text = "\n\n".join(pages)
        else:
            text = raw.decode("utf-8-sig", errors="replace")
        injection = secure.looks_like_injection(text)
        return {
            "name": os.path.basename(name)[:120],
            "chars": len(text),
            "preview": text[:12_000],
            "truncated": len(text) > 12_000,
            "injection_flagged": injection,
        }

    def wellbeing_operation(self, data):
        from . import wellbeing
        if set(data) != {"card", "consent"} or not isinstance(data["card"], str) or type(data["consent"]) is not bool:
            raise ValueError("Select a listed card and one-use consent; no personal details.")
        return {"text": wellbeing.card(self.cfg, data["card"], consent=data["consent"])}

    def scrooge_operation(self,data=None):
        if data and data.get("action") in ("enable","disable"):
            if self.cfg.get("lockdown") and data["action"]=="enable":
                raise PermissionError("Finance is blocked in Lockdown.")
            self.cfg["domain_permissions"]={**(self.cfg.get("domain_permissions") or {}),"finance":data["action"]=="enable"}
            config.save(self.cfg)
            return {"enabled":self.cfg["domain_permissions"]["finance"]}
        if not data:
            enabled=bool((self.cfg.get("domain_permissions") or {}).get("finance")) and not self.cfg.get("lockdown")
            if not enabled:return {"enabled":False}
            dash=scrooge.dashboard_state(self.memory,self.cfg)
            return {"enabled":True,"cashflow":dash["cashflow"],"orders":dash["orders"],"bills":dash["bills"],"goals":dash["goals"],"portfolios":dash["portfolios_simulated"],"dashboard":dash}
        actions={name:getattr(scrooge,name) for name in ("record_ledger_entry","list_ledger_entries","delete_ledger_entry","cashflow_summary","export_ledger_csv","import_budget_csv","create_order","update_order_status","list_orders","create_goal","contribute_goal","list_goals","add_bill","mark_bill_paid","list_bills","upcoming_bills","create_portfolio","simulate_trade","portfolio_summary","portfolio_analytics","list_portfolios","add_trade_journal","list_trade_journal","upsert_watchlist","remove_watchlist","list_watchlist","backtest_sma_csv","dashboard_state","activate_scrooge_lockdown","execute_supervised_workflow")}
        from . import (
            scrooge_accounting,
            scrooge_allocation,
            scrooge_approvals,
            scrooge_assets,
            scrooge_audit,
            scrooge_business,
            scrooge_capital,
            scrooge_circuit_breaker,
            scrooge_compliance,
            scrooge_contracts,
            scrooge_creative,
            scrooge_demand,
            scrooge_freelance,
            scrooge_intel_verify,
            scrooge_lab,
            scrooge_market_intel,
            scrooge_markets,
            scrooge_microbusiness,
            scrooge_payment_guard,
            scrooge_performance,
            scrooge_products,
            scrooge_readiness,
            scrooge_reconciliation,
            scrooge_recovery,
            scrooge_recurring,
            scrooge_risk,
            scrooge_savings,
            scrooge_scout,
            scrooge_sentinel_guard,
            scrooge_sim30,
            scrooge_skill_market,
            scrooge_tax,
            scrooge_time,
            scrooge_treasury,
        )
        action=data.get("action")
        args=data.get("args") or {}
        if not isinstance(args,dict):raise ValueError("Arguments must be an object.")
        claimed=sorted(SELF_DECLARED_OWNER&set(args))
        if claimed:
            raise PermissionError(f"A request cannot state that it comes from the owner ({', '.join(claimed)}). Use the owner passphrase.")
        if action=="set_mode":
            domains.check_domain_access(self.cfg,"finance",write=False)
            mode=scrooge_risk.set_mode(self.cfg,args.get("mode","offline"))
            config.save(self.cfg)
            return {"result":{"mode":mode}}
        if action=="lockdown":
            return {"result":scrooge.activate_scrooge_lockdown(self.memory,self.cfg)}
        if action=="financial_kill_switch":
            return {"result":scrooge_circuit_breaker.trigger_freeze_or_kill(self.memory,self.cfg,state="CRITICAL_LOCKDOWN",reason=str(args.get("reason","Owner financial kill switch")),kill_switch=True)}
        domains.check_domain_access(self.cfg,"finance",write=False)
        if action=="upcoming_bills" and "today" in args:raise ValueError("Use current date.")
        if action=="calculate_position_size":return scrooge.calculate_position_size(**args)
        ext_actions={
            "record_accounting": lambda m, c, **kw: scrooge_accounting.record_entry(m, c, **kw),
            "accounting_summary": lambda m, c, **kw: scrooge_accounting.accounting_summary(m, c),
            "export_accounting_csv": lambda m, c, **kw: scrooge_accounting.export_accounting_csv(m, c),
            "estimate_tax_reserve": lambda m, c, **kw: scrooge_tax.estimate_tax_reserve(m, c, **kw),
            "list_tax_obligations": lambda m, c, **kw: scrooge_tax.list_tax_obligations(m, c),
            "set_spending_limit": lambda m, c, **kw: scrooge_business.set_spending_limit(m, c, **kw),
            "break_even_analysis": lambda m, c, **kw: scrooge_business.break_even_analysis(**kw),
            "create_project": lambda m, c, **kw: scrooge_business.create_project(m, c, **kw),
            "check_market_eligibility": lambda m, c, **kw: scrooge_markets.check_market_eligibility(m, c, **kw),
            "ingest_opportunity": lambda m, c, **kw: scrooge_freelance.ingest_opportunity(m, c, **kw),
            "prepare_product_draft": lambda m, c, **kw: scrooge_products.prepare_product_draft(m, c, **kw),
            "create_staged_thumbnail": lambda m, c, **kw: scrooge_creative.create_staged_thumbnail(m, c, **kw),
            "request_approval": lambda m, c, **kw: scrooge_approvals.request_approval(m, c, **kw),
            "decide_approval": lambda m, c, **kw: scrooge_approvals.decide_approval(m, c, **kw),
            "create_checkpoint": lambda m, c, **kw: scrooge_audit.create_checkpoint(m, **kw),
            "rollback_checkpoint": lambda m, c, **kw: scrooge_audit.rollback_checkpoint(m, **kw),
            "treasury_waterfall": lambda m, c, **kw: scrooge_treasury.compute_waterfall(**kw),
            "record_owner_contribution": lambda m, c, **kw: scrooge_treasury.record_owner_contribution(m, c, **kw),
            "record_owner_withdrawal": lambda m, c, **kw: scrooge_treasury.record_owner_withdrawal(m, c, **kw),
            "evaluate_equity_thresholds": lambda m, c, **kw: scrooge_circuit_breaker.evaluate_equity_thresholds(m, c, **kw),
            "verify_financial_claim": lambda m, c, **kw: scrooge_intel_verify.verify_financial_claim(m, **kw),
            "reconcile_statement": lambda m, c, **kw: scrooge_reconciliation.reconcile_statement(m, c, **kw),
            "recover_from_freeze": lambda m, c, **kw: scrooge_recovery.recover_from_freeze(m, c, **kw),
            "run_stress_simulation": lambda m, c, **kw: scrooge_market_intel.run_stress_simulation(**kw),
            "record_scout_opportunity": lambda m, c, **kw: scrooge_scout.record_scout_opportunity(m, c, **kw),
            "analyze_savings": lambda m, c, **kw: scrooge_savings.analyze_savings(m, c, **kw),
            "create_recurring_stream": lambda m, c, **kw: scrooge_recurring.create_recurring_stream(m, c, **kw),
            "record_time_and_cost": lambda m, c, **kw: scrooge_time.record_time_and_cost(m, c, **kw),
            "review_contract": lambda m, c, **kw: scrooge_contracts.review_contract(m, c, **kw),
            "simulate_business_idea": lambda m, c, **kw: scrooge_lab.simulate_business_idea(c, **kw),
            "list_skill_services": lambda m, c, **kw: scrooge_skill_market.list_skill_services(c),
            "performance_report": lambda m, c, **kw: scrooge_performance.performance_report(m, c, **kw),
            "recommend_surplus_allocation": lambda m, c, **kw: scrooge_allocation.recommend_surplus_allocation(c, **kw),
            "create_invoice": lambda m, c, **kw: scrooge_payment_guard.create_invoice(m, c, **kw),
            "assess_readiness": lambda m, c, **kw: scrooge_readiness.assess_readiness(m, c, **kw),
            "run_30_day_simulation": lambda m, c, **kw: scrooge_sim30.run_30_day_simulation(m, c),
            "start_microbiz_job": lambda m, c, **kw: scrooge_microbusiness.start_microbiz_job(m, c, **kw),
            "run_zero_cost_experiment": lambda m, c, **kw: scrooge_microbusiness.run_zero_cost_experiment(m, c, **kw),
            "evaluate_stopping_rule": lambda m, c, **kw: scrooge_microbusiness.evaluate_stopping_rule(**kw),
            "register_licensed_asset": lambda m, c, **kw: scrooge_assets.register_licensed_asset(m, c, **kw),
            "evaluate_micro_software": lambda m, c, **kw: scrooge_assets.evaluate_micro_software(m, c, **kw),
            "prepare_outreach_draft": lambda m, c, **kw: scrooge_demand.prepare_outreach_or_retention_draft(m, c, **kw),
            "sentinel_check_deliverable": lambda m, c, **kw: scrooge_sentinel_guard.inspect_and_sanitize_deliverable(c, **kw),
            "update_treasury_policy": lambda m, c, **kw: scrooge_treasury.update_treasury_policy(**kw),
            "reset_treasury_policy": lambda m, c, **kw: scrooge_treasury.reset_treasury_policy(**kw),
            "update_compliance_policy": lambda m, c, **kw: scrooge_compliance.update_compliance_policy(**kw),
            "reset_compliance_policy": lambda m, c, **kw: scrooge_compliance.reset_compliance_policy(**kw),
        }
        if action in ext_actions:
            return {"result":ext_actions[action](self.memory,self.cfg,**args)}
        if action not in actions:raise ValueError("Unknown local finance action.")
        return {"result":actions[action](self.memory,self.cfg,**args)}

    def _checkpoint(self,**extras):
        return self.session.checkpoint(active_assistant=self.brain.assistant,assistant_setting=self.cfg.get("assistant","auto"),mode=self.cfg.get("mode","everyday"),conversation_id=self.brain.conversation_id,active_project=self.cfg.get("active_project",""),**extras)

    def session_operation(self,data=None):
        action=(data or {}).get("action")
        if action=="checkpoint":
            self._checkpoint(workspace_tab=str(data.get("workspace_tab",""))[:60])
        elif action=="dismiss":
            self.session.offer=None
        elif action=="resume":
            offer=self.session.offer or {}
            with self.brain._lock,self._settings_guard():
                if offer.get("mode") in config.MODES:self.cfg["mode"]=offer["mode"]
                if offer.get("assistant_setting") in assistants.CHOICES:self.cfg["assistant"]=offer["assistant_setting"]
                cid=offer.get("conversation_id")
                if cid and any(c.get("id")==cid for c in self.memory.list_conversations()):
                    self.brain.conversation_id=cid
                    self.brain.history=self.memory.recent_messages(self.cfg.get("history_turns",12),conversation_id=cid)
                self.brain.ctx.pending=None
                config.save(self.cfg)
            self.session.offer=None
            return {"resumed":True,"workspace_tab":offer.get("workspace_tab",""),"mode":self.cfg["mode"]}
        elif action=="intentional_stop":
            self.session.mark_clean_shutdown(True)
        elif action=="clear_stop":
            self.session.clear_stop()
        elif action is not None:
            raise ValueError("Unknown session operation.")
        return {"resume_offer":self.session.offer,"intentional_stop":self.session.stop_path.exists()}

    def pc_health_operation(self,data=None):
        action=(data or {}).get("action")
        if action=="unload_vram":
            if self._turn_lock.locked():raise ValueError("Stop current work before unloading.")
            return pc_health.unload_ollama_models(self.cfg)
        if action=="ssd_hygiene":
            if self.cfg.get("lockdown"):raise PermissionError("Maintenance blocked during Lockdown.")
            return pc_health.enforce_ssd_hygiene(self.cfg)
        if action=="save":
            profile=data.get("profile")
            if profile not in ("balanced","eco","performance"):raise ValueError("Unknown health profile.")
            self.cfg["pc_health_profile"]=profile
            config.save(self.cfg)
        elif action is not None:
            raise ValueError("Unknown PC health action.")
        return pc_health.evaluate_health(self.cfg)

    def models_operation(self, data=None):
        """Inspect locally installed Ollama models and assign one to an assistant role."""
        with self.brain._lock, self._settings_guard():
            installed = setupwizard.installed_ollama(self.cfg)
            if data is not None:
                if self.cfg.get('lockdown'):
                    raise ValueError('Turn off Lockdown to change models.')
                role, name = data.get('role'), data.get('name')
                if role not in ('everyday_model', 'model', 'coder_model') or not isinstance(name, str):
                    raise ValueError('Choose a model role and an installed model.')
                if installed is None:
                    raise ValueError('Ollama is unavailable. Start it and refresh models.')
                providers.require_us_model(name, {'everyday_model':'everyday', 'model':'reasoning', 'coder_model':'coding'}[role])
                if name not in installed:
                    raise ValueError('Choose a model reported as installed by Ollama.')
                config.save({**self.cfg, role: name})
                self.cfg[role] = name
            return {'reachable': installed is not None,
                    'models': [{'name': name, 'disk_bytes': size} for name, size in sorted((installed or {}).items())
                               if providers.is_us_model(name) and not name.endswith(':latest')][:50],
                    'selected': {key:self.cfg.get(key) for key in ('everyday_model', 'model', 'coder_model', 'embed_model')},
                    'profile': self.cfg.get('performance_profile'), 'context_tokens': self.cfg.get('num_ctx'),
                    'selection': getattr(self.brain,'model_selection',None),
                    'note': 'Only approved model names are selectable; runtime RAM/VRAM fit is estimated, not guaranteed.'}

    def provider_operation(self, data=None):
        with self.brain._lock, self._settings_guard():
            extra = {}
            if data is not None:
                if data.get("action") == "save":
                    if self.cfg.get("lockdown"):
                        raise ValueError("Turn off Lockdown to change the chat provider.")
                    provider = data.get("provider")
                    if provider not in ("ollama", "openai_local"):
                        raise ValueError("Choose Ollama or a loopback chat-completions server.")
                    candidate = {**self.cfg, "chat_provider":provider}
                    if "url" in data:
                        candidate["local_chat_url"] = data["url"]
                    candidate["local_chat_url"] = localprovider.endpoint(candidate)
                    if "model" in data:
                        candidate["local_chat_model"] = data["model"]
                    if "stream" in data:
                        candidate["local_chat_stream"] = bool(data["stream"])
                    if provider == "openai_local":
                        candidate["local_chat_model"] = localprovider.model_name(candidate.get("local_chat_model"))
                        providers.require_us_model(candidate["local_chat_model"])
                    config.save(candidate)
                    self.cfg.update(candidate)
                    self.brain._missing_models.clear()
                    self.brain._no_tools.clear()
                    self.brain._no_think.clear()
                    self.brain._embed_ok = True
                    self.emit("toggles", self.state())
                elif data.get("action") == "models":
                    if self.cfg.get("chat_provider") == "openai_local":
                        extra["models"] = [m for m in localprovider.models(self.cfg) if providers.is_us_model(m)]
                    else:
                        extra["models"] = sorted(m for m in (setupwizard.installed_ollama(self.cfg) or {}) if providers.is_us_model(m))[:100]
                else:
                    raise ValueError("Choose Save provider or List active provider models.")
            return {"provider":self.cfg.get("chat_provider", "ollama"),
                    "url":self.cfg.get("local_chat_url"), "model":self.cfg.get("local_chat_model"),
                    "stream":bool(self.cfg.get("local_chat_stream", False)), **extra}

    def toggle(self, what):
        with self._settings_guard():
            return self._toggle(what)

    def _refuse_during_incident(self, action, *, loosens):
        if loosens and self._incident_active():
            secure.audit("lockdown_release_blocked", {"action": action})
            raise PermissionError(f"Sentinel is containing an incident, so JARVIS cannot {action}. Use owner recovery in the Sentinel panel.")

    def _toggle(self, what):
        if what == "speak":
            self.cfg["speak_replies"] = not self.cfg.get("speak_replies")
            config.save(self.cfg)
        elif what == "mic" and self.listener:
            if self.listener.paused.is_set():
                self.listener.resume()
            else:
                self.listener.pause()
                self.emit("heard", "")
        elif what == "internet":
            self._refuse_during_incident("turn on the internet", loosens=not self.cfg.get("allow_internet_tools"))
            self.cfg["allow_internet_tools"] = not self.cfg.get("allow_internet_tools")
            config.save(self.cfg)
        elif what == "lockdown":
            self._refuse_during_incident("turn off Lockdown", loosens=bool(self.cfg.get("lockdown")))
            self.cfg["lockdown"] = not self.cfg.get("lockdown")
            companion.cancel_pairing()
            if self._sentinel_shield:
                self._sentinel_shield.cancel_pairing()
            config.save(self.cfg)
            if self.cfg["lockdown"] and self.brain.ctx.pending:
                self.brain.ctx.pending = None
                self.brain.ctx.on_pending(None)
            if self.cfg["lockdown"]:
                from . import scrooge_approvals
                scrooge_approvals.revoke_all_pending(self.memory)
            secure.audit("lockdown_toggled", {"enabled": self.cfg["lockdown"]})
        elif what == "temporary_chat":
            self.cfg["temporary_chat"] = not self.cfg.get("temporary_chat", False)
            config.save(self.cfg)
            if self.cfg["temporary_chat"]:
                self.brain.history = []
        st = self.state()
        self.emit("toggles", st)
        return st

    def set_preference(self, key, value):
        choices = {"mode": config.MODES, "theme": config.THEMES, "assistant": assistants.CHOICES,
                   "voice_choice": config.VOICE_CHOICES, "tuki_voice_choice": config.VOICE_CHOICES,
                   "voice_input_mode": ("wake", "manual"), "workspace_view": config.WORKSPACE_VIEWS}
        if key in ("sapi_voice_contains", "tuki_sapi_voice_contains"):
            from .voice import installed_voice_names
            if not isinstance(value, str) or (value and value not in installed_voice_names()):
                raise ValueError("Choose an installed system voice or Automatic.")
            with self.brain._lock, self._settings_guard():
                config.save({**self.cfg, key: value})
                self.cfg[key] = value
                state = self.state()
            self.emit("toggles", state)
            return state
        if key not in choices or value not in choices[key]:
            raise ValueError("Unknown setting.")
        if key == "voice_choice" and value == "piper" and not self.cfg.get("piper_model"):
            raise ValueError("Set your local Piper voice model in Jarvis setup first.")
        if key == "tuki_voice_choice" and value == "piper" and not self.cfg.get("tuki_piper_model"):
            raise ValueError("Set TUKI's Piper voice model in setup first.")
        with self.brain._lock, self._settings_guard():
            config.save({**self.cfg, key: value})
            self.cfg[key] = value
            if key == "voice_input_mode" and self.listener:
                paused = self.listener.paused.is_set()
                self.listener.pause()
                if not paused:
                    self.listener.resume()
            if key == "mode" and value == "talk" and self.brain.ctx.pending:
                self.brain.confirm_pending(False)
            state = self.state()
        self.emit("toggles", state)
        return state

    def image_operation(self, kind, data):
        if self.cfg.get("mode") == "talk" or self.cfg.get("lockdown"):
            raise ValueError("Image tools are unavailable in Talk or Lockdown.")
        if not self._image_job.acquire(blocking=False):
            raise ValueError("An image task is already running.")
        try:
            if kind == "lookup":
                if data.get("source") == "screen":
                    # The user chose and previewed this capture. Record that it was sent, not its content.
                    secure.audit("screen_capture_described", {"question_chars": len(str(data.get("question") or ""))})
                return images.describe(self.cfg, data.get("image"), data.get("question"))
            return images.generate(self.cfg, data.get("prompt"), data.get("quality"))
        finally:
            self._image_job.release()

    def stop(self):
        self._vision_cancel.set()
        self.brain.cancelled.set()
        self._workflow_cancelled.set()
        with self._sensitive_lock:
            self._sensitive_pending = None
        if self.listener:
            self.listener.cancel_manual()
        if self.speaker:
            self.speaker.stop()
        self.brain.ctx.pending = None
        self.emit("pending", None)
        self.emit("stream", "")
        return {"ok": True}

    def shutdown(self):
        """Stop background work before the owning application closes its memory database."""
        self._watchdog_stop.set()
        self.stop()
        if self._identity_vault is not None:
            try:
                self._identity_vault.lock()
            except Exception:
                pass
        if self._sentinel_shield is not None:
            try:
                self._sentinel_shield.close()
            except Exception:
                pass
        if self._notifications is not None:
            try:
                self._notifications.close()
            except Exception:
                pass
        self.session.mark_clean_shutdown(self.session.stop_path.exists())
        if self._watchdog_thread and self._watchdog_thread is not threading.current_thread():
            self._watchdog_thread.join(timeout=5)

    def dictation_operation(self, data):
        if not self.listener:
            raise ValueError("Voice input is unavailable. Check microphone setup first.")
        action = data.get("action")
        if action == "start":
            return self.listener.begin_manual()
        if action == "finish" and isinstance(data.get("id"), str):
            return self.listener.finish_manual(data["id"])
        if action == "cancel":
            self.listener.cancel_manual()
            return {"ok": True}
        raise ValueError("Choose start, finish or cancel recording.")

    def workflows_operation(self, data=None):
        with self._workflow_lock:
            if data is not None:
                action = data.get("action")
                key = data.get("id")
                if action == "save":
                    workflows.save_template(self.memory, data.get("name"), data.get("steps"))
                elif action in ("delete", "delete_run") and data.get("confirmed") is True:
                    workflows.delete(self.memory, "workflows" if action == "delete" else "workflow_runs", key)
                elif action in ("run", "resume"):
                    if self.cfg.get("lockdown"):
                        raise ValueError("Turn off Lockdown before running a workflow.")
                    if data.get("confirmed") is not True:
                        raise ValueError("Review every step and confirm the workflow preview.")
                    if not isinstance(key, str):
                        raise ValueError("Choose a saved workflow or run.")
                    if not self._turn_lock.acquire(blocking=False):
                        raise ValueError("Jarvis is working. Use Stop and wait for the current task to end.")
                    run_id = None
                    try:
                        if action == "run":
                            run_id = workflows.create_run(self.memory, key, data.get("revision"))
                        else:
                            run = workflows.get_run(self.memory, key)
                            if run["state"] not in ("cancelled", "interrupted", "failed", "blocked"):
                                raise ValueError("Only an interrupted or blocked run can be resumed.")
                            if data.get("revision") != run["revision"]:
                                raise ValueError("Review the current run preview before resuming.")
                            run_id = key
                            workflows.update(self.memory, run_id, state="running", error="")
                        self._workflow_cancelled.clear()
                        self.emit("status", "working")
                        threading.Thread(target=self._run_workflow, args=(run_id,), daemon=True).start()
                    except BaseException:
                        if run_id:
                            workflows.update(self.memory, run_id, state="failed", error="Could not start the workflow worker.")
                        self._turn_lock.release()
                        raise
                else:
                    raise ValueError("Choose a workflow action and confirm deletion or execution.")
            return {"templates": workflows.list_templates(self.memory), "runs": workflows.list_runs(self.memory)}

    def _run_workflow(self, run_id):
        try:
            # Recovery and model operations already share this lock. A restore cannot
            # replace the run database halfway through a workflow step.
            with self.brain._lock:
                workflows.execute(self.memory, self.cfg, run_id, self._workflow_cancelled,
                                  lambda: self.emit("workflow", {"id": run_id}))
        finally:
            self._turn_lock.release()
            self.emit("status", "listening" if self.listener else "idle")

    def _stream_reply(self, text):
        self.emit("stream", text)
        if self._allow_stream_speech and self.speaker and not self.brain.cancelled.is_set():
            # Speech starts early only in Talk mode, which has no action tools.
            tail = text[self._stream_spoken:]
            sentences, remaining = voice_profile.stream_sentences(tail)
            if sentences:
                consumed = len(tail) - len(remaining)
                for sentence in sentences:
                    self.echo_guard.note_speaking(sentence)
                    self.speaker.say(sentence, self.brain.assistant)
                self._stream_spoken += consumed

    def settings_operation(self, data=None):
        with self.brain._lock, self._settings_guard():
            if data is not None:
                if self.cfg.get("lockdown"):
                    raise ValueError("Turn off Lockdown to change setup.")
                from pathlib import Path
                updated = dict(self.cfg)
                if "profile" in data:
                    updated = config.apply_profile(updated, data["profile"])
                if "document_folders" in data:
                    folders = data["document_folders"]
                    if not isinstance(folders, list) or len(folders) > 20 or any(
                        not isinstance(item, str) or not item.strip() for item in folders
                    ):
                        raise ValueError("Enter up to 20 folder paths, one per line.")
                    folders = [str(Path(item).expanduser().resolve()) for item in folders]
                    if any(not Path(item).is_dir() for item in folders):
                        raise ValueError("Every selected document folder must exist.")
                    updated["document_folders"] = folders
                if "file_folders" in data:
                    updated = setupwizard.apply_choices(updated, {"file_folders": data["file_folders"]})
                if "ocr_enabled" in data:
                    updated["ocr_enabled"] = bool(data["ocr_enabled"])
                if "document_index_enabled" in data:
                    if type(data["document_index_enabled"]) is not bool:
                        raise ValueError("Choose whether to enable the local document index.")
                    updated["document_index_enabled"] = data["document_index_enabled"]
                if "briefing_time" in data:
                    if not isinstance(data["briefing_time"], str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', data["briefing_time"]):
                        raise ValueError('Choose a daily briefing time in HH:MM format.')
                    updated["briefing_time"] = data["briefing_time"]
                for key in ('briefing_enabled', 'briefing_speak', 'local_chat_stream'):
                    if key in data:
                        if type(data[key]) is not bool:
                            raise ValueError('Choose whether the daily briefing is on and spoken.')
                        updated[key] = data[key]
                for rate_key in ('speech_rate', 'tuki_speech_rate'):
                    if rate_key in data:
                        val = data[rate_key]
                        if type(val) is not int or not 100 <= val <= 320:
                            raise ValueError('Speech rate must be an integer between 100 and 320 WPM.')
                        updated[rate_key] = val
                for dev_key in ('mic_device', 'speaker_device'):
                    if dev_key in data:
                        val = data[dev_key]
                        if val is not None and (type(val) is not int or val < 0):
                            raise ValueError('Choose a valid audio device index or OS default.')
                        updated[dev_key] = val
                for key, limit in config.VOICE_LIMITS.items():
                    if key in data:
                        value = data[key]
                        if type(value) is not int or not 0 <= value <= limit:
                            raise ValueError(f"Invalid {key} option.")
                        updated[key] = value
                if (not updated["document_index_enabled"] or
                    updated.get("document_folders") != self.cfg.get("document_folders") or
                    updated.get("ocr_enabled") != self.cfg.get("ocr_enabled")):
                    from . import docindex
                    docindex.delete()
                config.save(updated)
                self.cfg.update(updated)
                if self.listener and not updated["room_context_seconds"]:
                    self.listener.clear_context()
            return {"profile": self.cfg.get("performance_profile", "standard"),
                    "document_folders": self.cfg.get("document_folders", []),
                    "file_folders": self.cfg.get("file_folders", []),
                    "ocr_enabled": bool(self.cfg.get("ocr_enabled")),
                    "document_index_enabled": bool(self.cfg.get("document_index_enabled")),
                    "briefing_time": self.cfg.get("briefing_time", "08:00"),
                    "briefing_enabled": bool(self.cfg.get("briefing_enabled", True)),
                    "briefing_speak": bool(self.cfg.get("briefing_speak", True)),
                    "follow_up_seconds": self.cfg.get("follow_up_seconds", 8),
                    "room_context_seconds": self.cfg.get("room_context_seconds", 120),
                    "speech_rate": int(self.cfg.get("speech_rate", 185)),
                    "tuki_speech_rate": int(self.cfg.get("tuki_speech_rate", 200)),
                    "mic_device": self.cfg.get("mic_device"),
                    "speaker_device": self.cfg.get("speaker_device"),
                    "local_chat_stream": bool(self.cfg.get("local_chat_stream", False)),
                    "ocr_available": bool(documents.tesseract_path({**self.cfg, "ocr_enabled": True})),
                    "model": self.cfg["model"], "coder_model": self.cfg.get("coder_model")}

    def recovery_operation(self, data=None):
        with self.brain._lock:
            result = {}
            if data is not None:
                if self.cfg.get("lockdown"):
                    raise ValueError("Turn off Lockdown to use recovery actions.")
                if data.get("action") == "backup":
                    result["saved"] = recovery.backup(self.memory)
                elif data.get("action") == "restore" and data.get("confirmed") is True:
                    result["rescue_backup"] = recovery.restore(self.memory, data.get("name"))
                    self.brain.history = self.memory.recent_messages(self.cfg.get("history_turns", 10))
                    self.brain.ctx.pending = None
                    self.brain.ctx.code_proposal = None
                    self.brain.ctx.applied_code = None
                    self.emit("pending", None)
                else:
                    raise ValueError("Choose Backup or confirm a selected restore.")
            return {**result, "backups": recovery.list_backups()}

    def watches_operation(self, data=None):
        if data is None:
            return watchchecks.list_watches(self.memory)
        if data.get('action') == 'add':
            if not self.cfg.get('document_folders'):
                raise ValueError('Choose document folders in Setup first.')
            if skills.permission_level(self.cfg, 'search_documents') != 'allowed':
                raise ValueError('Allow automatic document search in skill permissions first.')
        return watchchecks.operate(self.memory, data)

    def repository_operation(self, data=None):
        """Explicitly grant one existing local Git repository as the coding workspace."""
        from pathlib import Path
        from . import coder
        with self.brain._lock, self._settings_guard():
            if data is not None:
                if self.cfg.get('lockdown'):
                    raise ValueError('Turn off Lockdown to change the coding workspace.')
                if data.get('action') not in ('select', 'reset'):
                    raise ValueError('Choose select or reset.')
                if data['action'] == 'select':
                    value = data.get('path')
                    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
                        raise ValueError('Enter an existing local repository folder.')
                    path = Path(value).expanduser()
                    if not path.is_absolute() or not path.is_dir() or path.is_symlink() or getattr(os.path, 'isjunction', lambda p: False)(path):
                        raise ValueError('Choose an existing absolute repository folder, not a link.')
                    path = path.resolve()
                    marker = path / '.git'
                    if not marker.is_dir() and not (marker.is_file() and marker.stat().st_size < 1000 and
                                                    marker.read_text(encoding='utf-8', errors='replace').startswith('gitdir: ')):
                        raise ValueError('This folder is not a Git repository or worktree.')
                    for item in self.cfg.get('file_folders', []):
                        other = Path(item).resolve()
                        if path == other or path in other.parents or other in path.parents:
                            raise ValueError('Keep the coding repository separate from file-task folders.')
                else:
                    path = Path(config.DEFAULTS['code_dir']).expanduser().resolve()
                if str(path) != str(coder.code_dir(self.cfg).resolve()):
                    coder.preserve_legacy_undo(self.brain.ctx)
                    config.save({**self.cfg, 'code_dir': str(path)})
                    self.cfg['code_dir'] = str(path)
                    self.brain.ctx.code_proposal = None
                    self.brain.ctx.applied_code = None
                    self.brain.ctx.last_test_output = ''
                    self.brain.ctx.last_test_root = ''
                    self.brain.ctx.last_test_file = ''
                    self.brain.ctx.last_test_failed = False
                    self.brain.ctx.last_test_kind = ''
                    self.brain.ctx.pending = None
                    self.brain.ctx.on_pending(None)
            root = coder.code_dir(self.cfg).resolve()
            summary = coder.project_context(self.cfg, root)
            return {'path': str(root), 'is_repository': (root / '.git').exists(), **summary}

    def memory_operation(self, data=None):
        with self.brain._lock:
            if data is not None:
                if self.cfg.get("lockdown"):
                    raise ValueError("Turn off Lockdown to change remembered facts.")
                if data.get("action") == "clear_history" and data.get("confirmed") is True:
                    with self.memory._lock, self.memory.db:
                        self.memory.db.execute("DELETE FROM messages")
                    self.brain.history = []
                    return {"facts": self.memory.fact_details()}
                if data.get("action") == "find_duplicates":
                    return {"duplicates": self.memory.find_duplicate_facts(), "facts": self.memory.fact_details()}
                if data.get("action") == "deduplicate" and data.get("confirmed") is True:
                    removed = self.memory.deduplicate_facts()
                    return {"removed": removed, "facts": self.memory.fact_details()}
                if data.get("action") == "import":
                    added = self.memory.import_facts(data.get("facts"), project=self.cfg.get("active_project", ""))
                    secure.audit("memory_imported", {"added": added})
                    return {"added": added, "facts": self.memory.fact_details()}
                fact_id = data.get("id")
                if type(fact_id) is not int or fact_id < 1:
                    raise ValueError("Choose a remembered fact.")
                if data.get("action") == "edit":
                    changed = self.memory.edit_fact(fact_id, data.get("text"))
                elif data.get("action") == "delete" and data.get("confirmed") is True:
                    changed = self.memory.delete_fact(fact_id)
                elif data.get("action") == "expire":
                    if 'expires' not in data or data['expires'] is None:
                        raise ValueError('Choose a future expiration date.')
                    changed = self.memory.set_fact_expiry(fact_id, data.get('expires'))
                elif data.get("action") == "clear_expiry":
                    changed = self.memory.set_fact_expiry(fact_id, None)
                else:
                    raise ValueError("Choose Edit or confirm deletion.")
                if not changed:
                    raise ValueError("This remembered fact has already been removed. Refresh the list.")
            return {"facts": self.memory.fact_details()}

    def files_operation(self, data):
        """Selected-folder file tasks for the HUD. Changes always go through a confirmation."""
        action = data.get("action")
        if self.cfg.get("mode") == "talk" or self.cfg.get("lockdown"):
            raise ValueError("File tasks are unavailable in Talk or Lockdown.")
        if action == "roots":
            return {"roots": [str(root) for root in filejobs.folder_roots(self.cfg)],
                    "limits": filejobs.LIMITS_TEXT}
        index = data.get("root", 0)
        if action == "browse":
            return filejobs.browse(self.cfg, index, data.get("path", ""))
        if action == "search":
            return filejobs.search(self.cfg, index, data.get("query"), data.get("path", ""))
        with self.brain._lock:
            ctx = self.brain.ctx
            if action == "jobs":
                return {"jobs": [{"id": job["id"], "state": job["state"], "action": job["action"],
                                  "root": job["root"], "steps": len(job["steps"]),
                                  "done": sum(step["state"] == "done" for step in job["steps"]),
                                  "error": next((step.get("error") for step in job["steps"] if step.get("error")), ""),
                                  "summary": filejobs.describe_steps(job["steps"], limit=5)}
                                 for job in filejobs.folder_jobs(ctx)]}
            if action == "prepare":
                spec = data.get("spec") or {}
                if not isinstance(spec, dict):
                    raise ValueError("Expected file task details.")
                result = filejobs.prepare_folder_task(ctx, index, data.get("task"), spec)
                result["pending"] = {"text": ctx.pending["preview"], "id": ctx.pending["id"]} if ctx.pending else None
                return result
            if action in ("resume", "undo"):
                tool = "execute_folder_job" if action == "resume" else "undo_folder_job"
                message = skills.run(ctx, tool, {"job_id": data.get("job_id")})
                return {"message": message,
                        "pending": {"text": ctx.pending["preview"], "id": ctx.pending["id"]} if ctx.pending else None}
        raise ValueError("Unknown file task action.")

    def apps_operation(self, data=None):
        """Approved app actions. Running one always goes through the confirmation banner."""
        if data is None:
            return {"actions": appactions.actions(self.cfg), "running": appactions.running(),
                    "roots": [str(root) for root in filejobs.folder_roots(self.cfg)]}
        action = data.get("action")
        if action == "stop":
            return {"stopped": appactions.stop_all(), "running": appactions.running()}
        if self.cfg.get("lockdown") or self.cfg.get("mode") == "talk":
            raise ValueError("App actions are unavailable in Talk or Lockdown.")
        with self.brain._lock, self._settings_guard():
            if action == "save":
                items = data.get("actions")
                if not isinstance(items, list):
                    raise ValueError("Expected a list of app actions.")
                appactions.save_actions(self.cfg, items)
                return self.apps_operation()
            if action == "run":
                ctx = self.brain.ctx
                message = skills.run(ctx, "run_app_action", {"name": str(data.get("name", "")),
                                                            "file": str(data.get("file", ""))})
                return {"message": message,
                        "pending": {"text": ctx.pending["preview"], "id": ctx.pending["id"]} if ctx.pending else None}
        raise ValueError("Choose save, run or stop.")

    def extensions_operation(self, data=None):
        if data is None:
            return {"extensions": extensions.status(self.cfg), "folder": str(extensions.folder()),
                    "permissions": extensions.PERMISSIONS}
        if self.cfg.get("lockdown"):
            raise ValueError("Turn off Lockdown to change extensions.")
        ext_id = str(data.get("id", ""))
        with self.brain._lock, self._settings_guard():
            if data.get("action") == "enable":
                rows = extensions.set_enabled(self.cfg, ext_id, True, data.get("permissions"))
            elif data.get("action") == "disable":
                rows = extensions.set_enabled(self.cfg, ext_id, False)
            elif data.get("action") == "test":
                passed, failed, details = extensions.run_tests(self.cfg, ext_id)
                return {"passed": passed, "failed": failed, "details": details}
            else:
                raise ValueError("Choose enable, disable or test.")
        return {"extensions": rows}

    def wizard_operation(self, data=None):
        """First-run setup wizard. GET returns status; POST saves choices or starts downloads."""
        if data is None:
            return setupwizard.summary(self.cfg)
        if self.cfg.get("lockdown"):
            raise ValueError("Turn off Lockdown to change setup.")
        action = data.get("action")
        choices = data.get("choices") or {}
        if not isinstance(choices, dict):
            raise ValueError("Expected setup choices.")
        if action == "plan":
            return setupwizard.plan(self.cfg, choices)
        with self.brain._lock, self._settings_guard():
            if action == "start":
                setupwizard.start(self.cfg, choices)
            elif action == "finish":
                setupwizard.finish_without_downloads(self.cfg, choices)
            else:
                raise ValueError("Choose plan, start or finish.")
        self.emit("toggles", self.state())
        return setupwizard.summary(self.cfg)

    def vision_ocr_operation(self, data):
        """OCR one explicitly captured frame, locally, with Stop cancellation."""
        import uuid
        if self.cfg.get("lockdown"):
            raise ValueError("Lockdown blocks camera frame analysis.")
        if not isinstance(data, dict) or data.get("action") != "ocr":
            raise ValueError("Choose the local OCR action.")
        if not self._vision_lock.acquire(blocking=False):
            raise ValueError("One local frame analysis is already running.")
        try:
            self._vision_cancel.clear()
            result = vision.ocr_frame(self.cfg, data.get("image_base64"), cancel=self._vision_cancel)
            if result["text"] and not self._vision_cancel.is_set():
                self.emit("visual_result", {"id": uuid.uuid4().hex, "kind": "observation",
                                            "title": "Local OCR observation", "text": result["text"],
                                            "provenance": "machine-observation"})
            return result
        finally:
            self._vision_lock.release()

    def vitals_operation(self):
        snapshot = telemetry.snapshot()
        for card in visual_events.vitals_cards(snapshot):
            self.emit("visual_result", card)
        return snapshot

    def providers_operation(self, data=None):
        if data is None:
            return providers.health_summary(self.cfg, probe_local=False)
        action = str(data.get("action") or "").strip().lower()
        if action == "probe":
            return providers.health_summary(self.cfg, probe_local=True)
        if action == "privacy_mode":
            if self.cfg.get("lockdown"):
                raise ValueError("Turn off Lockdown to change privacy mode.")
            mode = str(data.get("privacy_mode") or "").strip().lower()
            if mode not in providers.PRIVACY_MODES:
                raise ValueError("Choose local, hybrid, or cloud privacy mode.")
            with self.brain._lock, self._settings_guard():
                updated = {**self.cfg, "privacy_mode": mode}
                config.save(updated)
                self.cfg["privacy_mode"] = mode
            secure.audit("privacy_mode_changed", {"privacy_mode": mode})
            return providers.health_summary(self.cfg, probe_local=False)
        raise ValueError("Choose probe or privacy_mode.")

    def tool_history_operation(self):
        return {
            "total_skills": len(skills.SKILLS),
            "history": skills.recent_tool_history(limit=40),
        }

    def dry_run_operation(self, data):
        if not isinstance(data, dict) or not isinstance(data.get("tool"), str) or not data["tool"].strip():
            raise ValueError("Provide a tool name to inspect.")
        args = data.get("args")
        if args is not None and not isinstance(args, dict):
            raise ValueError("Tool args must be a JSON object.")
        return skills.dry_run(self.brain.ctx, data["tool"].strip(), args or {})

    def undo_operation(self):
        return {"entries": undo.JOURNAL.list_entries(limit=40)}

    def bgtasks_operation(self, data=None):
        if data is None:
            return {"tasks": bgtasks.list_tasks(self.memory)}
        action = str(data.get("action") or "").strip().lower()
        if action == "create":
            task = bgtasks.create_task(self.memory, data.get("title", ""), data.get("steps") or [], kind=data.get("kind", "sequential"))
            return {"task": task, "tasks": bgtasks.list_tasks(self.memory)}
        if action == "run":
            task = bgtasks.execute_task(self.memory, self.brain.ctx, str(data.get("id") or ""))
            return {"task": task, "tasks": bgtasks.list_tasks(self.memory)}
        if action == "cancel":
            task = bgtasks.cancel_task(self.memory, str(data.get("id") or ""))
            return {"task": task, "tasks": bgtasks.list_tasks(self.memory)}
        if action == "delete":
            bgtasks.delete_task(self.memory, str(data.get("id") or ""))
            return {"tasks": bgtasks.list_tasks(self.memory)}
        raise ValueError("Choose create, run, cancel, or delete.")

    def monitors_operation(self, data=None):
        if data is None:
            return {"monitors": monitors.list_monitors(self.memory), "metrics": monitors.METRICS}
        action = str(data.get("action") or "").strip().lower()
        if action == "create":
            mon = monitors.create_monitor(
                self.memory, name=data.get("name", ""), metric=data.get("metric", ""),
                operator=data.get("operator", ">"), threshold=data.get("threshold", 90),
            )
            return {"monitor": mon, "monitors": monitors.list_monitors(self.memory)}
        if action in ("pause", "resume"):
            rows = monitors.set_enabled(self.memory, str(data.get("id") or ""), action == "resume")
            return {"monitors": rows}
        if action == "delete":
            return {"monitors": monitors.delete_monitor(self.memory, str(data.get("id") or ""))}
        if action == "evaluate":
            alerts = monitors.evaluate_all(self.memory)
            return {"alerts": alerts, "monitors": monitors.list_monitors(self.memory)}
        raise ValueError("Choose create, pause, resume, delete, or evaluate.")

    def macros_operation(self, data=None):
        if data is None:
            return {"macros": macros.list_macros(self.memory), "recording": macros.recording_status()}
        action = str(data.get("action") or "").strip().lower()
        if action == "save":
            m = macros.save_macro(self.memory, name=data.get("name", ""), steps=data.get("steps") or [],
                                  description=data.get("description", ""), macro_id=data.get("id"))
            return {"macro": m, "macros": macros.list_macros(self.memory)}
        if action == "delete":
            macros.delete_macro(self.memory, str(data.get("id") or ""))
            return {"macros": macros.list_macros(self.memory)}
        if action == "preview":
            return macros.preview_macro(self.memory, self.brain.ctx, str(data.get("id") or ""))
        if action == "replay":
            return macros.replay_macro(self.memory, self.brain.ctx, str(data.get("id") or ""))
        if action == "record_start":
            return {"recording": macros.start_recording(data.get("name", ""), data.get("description", ""))}
        if action == "record_step":
            return {"recording": macros.record_step(data.get("tool", ""), data.get("args") or {})}
        if action == "record_stop":
            return macros.stop_recording(self.memory, save=bool(data.get("save", True)))
        raise ValueError("Choose save, delete, preview, replay, record_start, record_step, or record_stop.")

    def daily_summary_operation(self, data=None):
        if data and data.get("action") == "extract":
            existing = [f[1] for f in self.memory.all_facts()]
            raw_text = str(data.get("text") or "").strip()
            if not raw_text:
                raw_text = "\n".join(
                    m.get("content", "") for m in self.memory.recent_messages(limit=20)
                    if m.get("role") == "user"
                )
            return {"candidates": memextract.extract_candidates(raw_text, existing_facts=existing)}
        if data and data.get("action") == "approve":
            saved = memextract.approve_candidate(self.memory, data.get("text", ""), project=self.cfg.get("active_project", ""))
            return {"saved": saved}
        return memextract.daily_summary(self.memory, self.cfg)

    def pro_operation(self, data=None):
        if data is None:
            return {"uat": pro_workspace.uat_list(self.memory), "cases": pro_workspace.case_list(self.memory)}
        action = str(data.get("action") or "").strip().lower()
        if action == "csv_variance":
            return pro_workspace.compare_csv_tables(
                data.get("baseline", ""), data.get("actual", ""),
                key_col=str(data.get("key_col") or "item"), value_col=str(data.get("value_col") or "amount"),
            )
        if action == "xlsx_variance":
            import base64
            try:
                base_raw = base64.b64decode(str(data.get("baseline_b64") or ""), validate=True)
                act_raw = base64.b64decode(str(data.get("actual_b64") or ""), validate=True)
            except Exception as exc:
                raise ValueError("Invalid base64 XLSX payload.") from exc
            return pro_workspace.compare_xlsx_tables(
                base_raw, act_raw,
                key_col=str(data.get("key_col") or "item"), value_col=str(data.get("value_col") or "amount"),
            )
        if action == "doc_diff":
            return pro_workspace.compare_revisions(
                data.get("text_a", ""), data.get("text_b", ""),
                label_a=str(data.get("label_a") or "Revision A"), label_b=str(data.get("label_b") or "Revision B"),
            )
        if action == "uat_add":
            item = pro_workspace.uat_add(
                self.memory, req_id=data.get("req_id", ""), title=data.get("title", ""),
                status=data.get("status", "pending"), evidence=data.get("evidence", ""),
            )
            return {"item": item, "uat": pro_workspace.uat_list(self.memory)}
        if action == "case_create":
            c = pro_workspace.case_create(self.memory, title=data.get("title", ""), category=data.get("category", "general"), note=data.get("note", ""))
            return {"case": c, "cases": pro_workspace.case_list(self.memory)}
        if action == "finance_summary":
            return pro_workspace.finance_budget_summary(self.cfg, data.get("transactions") or [])
        raise ValueError("Choose csv_variance, doc_diff, uat_add, case_create, or finance_summary.")

    def companion_operation(self, data=None):
        if data is None:
            return companion.list_devices(self.memory, self.cfg)
        action = str(data.get("action") or "").strip().lower()
        if action == "pair_code":
            return companion.create_pairing_code(self.cfg, owner_passphrase=str(data.get("owner_passphrase") or ""))
        if action == "complete_pair":
            return companion.complete_pairing(
                self.memory, self.cfg,
                code=str(data.get("code") or ""),
                device_name=str(data.get("device_name") or ""),
                platform=str(data.get("platform") or "android"),
            )
        if action == "device_status":
            tok = str(data.get("token") or "")
            dev = companion.verify_device_token(self.memory, self.cfg, tok)
            if not dev:
                raise PermissionError("Unauthorized, expired, or revoked companion device token.")
            return {
                "device": dev,
                "vitals": telemetry.snapshot(include_processes=False),
                "tasks": bgtasks.list_tasks(self.memory, limit=10),
                "notifications": companion.recent_notifications(10),
            }
        if action == "command":
            return companion.execute_approved_command(
                self.memory, self.brain.ctx,
                token=str(data.get("token") or ""),
                tool=str(data.get("tool") or ""),
                args=data.get("args") if isinstance(data.get("args"), dict) else {},
            )
        if action == "revoke":
            companion.revoke_device(self.memory, str(data.get("id") or ""))
            return companion.list_devices(self.memory, self.cfg)
        raise ValueError("Choose pair_code, complete_pair, device_status, command, or revoke.")

    def geospatial_operation(self, data=None):
        if data is None:
            return geospatial.workspace_status(self.cfg, self.memory)
        action = str(data.get("action") or "").strip().lower()
        if action == "sar_grid":
            return geospatial.sar_search_grid(
                float(data.get("lat", 0.0)), float(data.get("lon", 0.0)),
                radius_km=float(data.get("radius_km", 5.0)), spacing_km=float(data.get("spacing_km", 1.0)),
            )
        if action == "distance":
            km = geospatial.haversine_km(data["lat1"], data["lon1"], data["lat2"], data["lon2"])
            brg = geospatial.initial_bearing_deg(data["lat1"], data["lon1"], data["lat2"], data["lon2"])
            return {"distance_km": km, "bearing_deg": brg}
        if action == "feed":
            return geospatial.fetch_public_feed(self.cfg, str(data.get("feed_id") or ""))
        if action == "add_annotation":
            return geospatial.add_annotation(
                self.memory, str(data.get("label") or "Waypoint"),
                float(data.get("lat", 0.0)), float(data.get("lon", 0.0)),
                category=str(data.get("category") or "note"), notes=str(data.get("notes") or ""),
            )
        if action == "delete_annotation":
            return geospatial.delete_annotation(self.memory, int(data.get("id") or 0))
        if action == "orbital_track":
            return geospatial.estimate_orbital_track(str(data.get("name") or "ISS (Estimated)"))
        if action == "voice_nav":
            return geospatial.parse_voice_navigation(str(data.get("command") or ""))
        raise ValueError("Choose sar_grid, distance, feed, add_annotation, delete_annotation, orbital_track, or voice_nav.")

    def preview_voice(self, assistant="jarvis"):
        if not self.speaker:
            return {"error": "Speech is unavailable."}
        if assistant == "tuki":
            text = f"{assistants.TUKI_NAME} here. I check sources, maths and code, and I say when I'm unsure."
        else:
            assistant = "jarvis"
            honorific = self.cfg.get("honorific") or "sir"
            text = f"At your service, {honorific}. Shall we get started?"
        self.speaker.say(text, assistant)
        describe = getattr(self.speaker, "describe", None)
        return {"ok": True, "voice": describe(assistant) if describe else ""}

    def voice_studio_operation(self, data=None):
        """Dedicated Voice Studio backend: profiles, independent Jarvis/TUKI engines, pronunciation, storage & previews."""
        if data is None:
            return speech_engines.studio_state(self.cfg)
        action = str(data.get("action") or "").strip().lower()
        if action == "save":
            if self.cfg.get("lockdown"):
                raise ValueError("Turn off Lockdown to change Voice Studio settings.")
            with self.brain._lock, self._settings_guard():
                updated = dict(self.cfg)
                prof = str(data.get("profile") or updated.get("voice_performance_profile", "balanced")).strip().lower()
                if prof not in speech_engines.VOICE_PERFORMANCE_PROFILES:
                    raise ValueError("Choose cinematic, balanced, performance, or compatibility.")
                updated["voice_performance_profile"] = prof
                dev = str(data.get("compute_device") or updated.get("voice_compute_device", "auto")).strip().lower()
                if dev not in ("auto", "cpu", "gpu"):
                    raise ValueError("Compute device must be auto, cpu, or gpu.")
                updated["voice_compute_device"] = dev
                for key in ("jarvis_speech_engine", "tuki_speech_engine"):
                    if key in data:
                        val = str(data[key] or "auto").strip().lower()
                        if val == "qwen3_tts":
                            raise ValueError("Qwen TTS is prohibited by US-only policy.")
                        if val != "auto" and val not in speech_engines.ENGINES:
                            raise ValueError(f"Unknown speech engine '{val}'.")
                        updated[key] = val
                for key in ("jarvis_neural_voice", "tuki_neural_voice"):
                    if key in data:
                        updated[key] = str(data[key] or "").strip()[:80]
                for key, lo, hi in (("speech_rate", 100, 320), ("tuki_speech_rate", 100, 320)):
                    if key in data:
                        r = int(data[key])
                        if not lo <= r <= hi:
                            raise ValueError(f"{key} must be between {lo} and {hi} WPM.")
                        updated[key] = r
                for key in ("jarvis_voice_pitch", "tuki_voice_pitch"):
                    if key in data:
                        p = float(data[key])
                        if not 0.5 <= p <= 1.5:
                            raise ValueError("Voice pitch multiplier must be between 0.5 and 1.5.")
                        updated[key] = round(p, 2)
                if "pronunciations" in data:
                    pmap = data["pronunciations"]
                    if not isinstance(pmap, dict) or len(pmap) > 100:
                        raise ValueError("Pronunciations must be a dictionary of up to 100 terms.")
                    updated["voice_pronunciations"] = {
                        str(k).strip()[:60]: str(v).strip()[:80]
                        for k, v in pmap.items() if str(k).strip() and str(v).strip()
                    }
                config.save(updated)
                self.cfg.update(updated)
            secure.audit("voice_studio_saved", {"profile": prof, "device": dev})
            return speech_engines.studio_state(self.cfg)
        if action == "preview":
            who = "tuki" if str(data.get("assistant") or "").lower() == "tuki" else "jarvis"
            sentence = str(data.get("text") or "").strip()[:400]
            if not sentence:
                sentence = (
                    "TUKI online. Checking SQLite telemetry, VRAM budgets, and independent verification."
                    if who == "tuki"
                    else "Good evening, sir. All local neural systems are calibrated and awaiting your instruction."
                )
            res = speech_engines.synthesize_to_wav(self.cfg, sentence, assistant=who)
            if self.speaker and data.get("speak"):
                self.speaker.say(sentence, who)
            # Clean up temp wav unless explicitly kept
            try:
                Path(res["wav_path"]).unlink(missing_ok=True)
            except OSError:
                pass
            return {k: v for k, v in res.items() if k != "wav_path"}
        if action == "reset":
            if self.cfg.get("lockdown"):
                raise ValueError("Turn off Lockdown to reset Voice Studio settings.")
            with self.brain._lock, self._settings_guard():
                updated = dict(self.cfg)
                for k in (
                    "voice_performance_profile", "voice_compute_device", "jarvis_speech_engine",
                    "jarvis_neural_voice", "jarvis_voice_pitch", "tuki_speech_engine",
                    "tuki_neural_voice", "tuki_voice_pitch", "speech_rate", "tuki_speech_rate",
                    "voice_pronunciations",
                ):
                    updated[k] = config.DEFAULTS[k]
                config.save(updated)
                self.cfg.update(updated)
            secure.audit("voice_studio_reset", {})
            return speech_engines.studio_state(self.cfg)
        if action == "delete_pack":
            if self.cfg.get("lockdown"):
                raise ValueError("Turn off Lockdown to delete voice packs.")
            return {"storage": speech_engines.delete_voice_pack(str(data.get("pack_id") or ""))}
        if action == "cancel":
            from . import voice_runtime
            voice_runtime.CLIENT.cancel()
            if self.speaker:
                self.speaker.stop()
            return {"ok": True, "cancelled": True}
        if action == "install_runtime":
            if self.cfg.get("lockdown"):
                raise ValueError("Turn off Lockdown to install the neural speech runtime.")
            from . import voice_runtime
            res = voice_runtime.install_runtime(cfg=self.cfg)
            voice_runtime.CLIENT.health(force=True)
            return {**res, "studio": speech_engines.studio_state(self.cfg)}
        if action == "download_pack":
            if self.cfg.get("lockdown"):
                raise ValueError("Turn off Lockdown to download voice packs.")
            from . import voice_runtime
            res = voice_runtime.download_voice_pack(str(data.get("pack_id") or ""), cfg=self.cfg)
            return {**res, "studio": speech_engines.studio_state(self.cfg)}
        raise ValueError("Choose save, preview, cancel, reset, install_runtime, download_pack, or delete_pack.")

    def uia_operation(self, data=None):
        """Computer Control (Phase 3): Windows UIA accessibility tree, app discovery & approved actions."""
        from . import uia_control
        if data is None:
            return uia_control.workspace_state()
        action = str(data.get("action") or "").strip().lower()
        if action == "inspect":
            return uia_control.inspect_accessibility_tree(str(data.get("window") or ""), int(data.get("max_nodes") or 35))
        if action == "preview":
            return uia_control.preview_desktop_action(
                str(data.get("desktop_action") or ""),
                target=str(data.get("target") or ""),
                value=str(data.get("value") or ""),
                is_password=bool(data.get("is_password", False)),
            )
        if action == "execute":
            desktop_action = str(data.get("desktop_action") or "")
            target = str(data.get("target") or "")
            value = str(data.get("value") or "")
            is_password = bool(data.get("is_password", False))
            preview = uia_control.preview_desktop_action(desktop_action, target=target, value=value, is_password=is_password)
            if self.cfg.get("lockdown") or preview["blocked"]:
                raise PermissionError(preview["reason"] if preview["blocked"] else "Desktop automation is blocked during Lockdown.")
            return self._queue_sensitive_action(
                f"Desktop {desktop_action}: {target or value}",
                lambda: uia_control.execute_approved_action(
                    self.cfg, desktop_action, target=target, value=value,
                    approved=True, is_password=is_password),
            )
        if action == "opensky_preview":
            return uia_control.preview_opensky_plan(
                str(data.get("app") or ""),
                list(data.get("steps") or []),
                dry_run=bool(data.get("dry_run", True)),
                step_delay_ms=int(data.get("step_delay_ms") or 500),
            )
        if action == "opensky_execute":
            app_name = str(data.get("app") or "")
            steps = list(data.get("steps") or [])
            dry_run = bool(data.get("dry_run", True))
            delay_ms = int(data.get("step_delay_ms") or 500)
            plan = uia_control.preview_opensky_plan(app_name, steps, dry_run=dry_run, step_delay_ms=delay_ms)
            if self.cfg.get("lockdown") or plan["blocked"]:
                raise PermissionError(plan["reason"] if plan["blocked"] else "Opensky automation is blocked during Lockdown.")
            mode = "dry-run" if dry_run else "live"
            return self._queue_sensitive_action(
                f"Opensky ({mode}) on {plan['app']} ({len(plan['steps'])} step(s))",
                lambda: uia_control.execute_opensky_plan(
                    self.cfg, plan["app"], steps, dry_run=dry_run, step_delay_ms=delay_ms, approved=True
                ),
            )
        if action == "cancel":
            return uia_control.cancel_active()
        raise ValueError("Choose inspect, preview, execute, opensky_preview, opensky_execute, or cancel.")

    def smarthome_operation(self, data=None):
        """Smart Home & Authorized Camera Center (Phase 5)."""
        from . import smarthome
        if data is None:
            return smarthome.workspace_state(self.memory)
        action = str(data.get("action") or "").strip().lower()
        if action == "register":
            if not data.get("owner_authorized"):
                raise PermissionError("Explicit owner authorization is required to register a device.")
            if self.cfg.get("lockdown"):
                raise PermissionError("Cannot register devices during Lockdown.")
            device_id = str(data.get("id") or "")
            name = str(data.get("name") or "")
            kind = str(data.get("kind") or "")
            endpoint = smarthome._validate_endpoint(kind, str(data.get("endpoint") or ""))
            zone = str(data.get("zone") or "General")
            credential = str(data.get("credential") or "")
            return self._queue_sensitive_action(
                f"Register {kind} device {name or device_id} at {endpoint}",
                lambda: smarthome.register_device(
                    self.memory, self.cfg, device_id=device_id, name=name, kind=kind,
                    endpoint=endpoint, zone=zone, owner_authorized=True, credential=credential),
            )
        if action == "remove":
            device_id = str(data.get("id") or "")
            dev = smarthome.get_device(self.memory, device_id)
            if self.cfg.get("lockdown"):
                raise PermissionError("Cannot remove devices during Lockdown.")
            return self._queue_sensitive_action(
                f"Remove device {dev['name']} ({device_id})",
                lambda: smarthome.remove_device(self.memory, self.cfg, device_id),
            )
        if action == "recording":
            device_id = str(data.get("id") or "")
            enabled = bool(data.get("enabled", False))
            dev = smarthome.get_device(self.memory, device_id)
            if self.cfg.get("lockdown") or dev["kind"] == "public_webcam":
                raise PermissionError("Camera recording control is unavailable for this device or mode.")
            return self._queue_sensitive_action(
                f"{'Enable' if enabled else 'Disable'} recording on {dev['name']}",
                lambda: smarthome.set_recording(self.memory, self.cfg, device_id, enabled, approved=True),
            )
        if action == "event":
            ev = smarthome.record_event(
                self.memory, str(data.get("id") or ""), str(data.get("kind") or "motion"), str(data.get("summary") or ""),
            )
            return {"event": ev, "workspace": smarthome.workspace_state(self.memory)}
        raise ValueError("Choose register, remove, recording, or event.")

    def sentinel_ops_operation(self, data=None):
        """Sentinel Defensive Cybersecurity Workspace (Phase 6)."""
        from . import sentinel_ops
        if data is None:
            return sentinel_ops.workspace_state(self.memory)
        action = str(data.get("action") or "").strip().lower()
        if action == "fim_verify":
            return sentinel_ops.fim_verify(self.memory)
        if action == "secret_scan":
            root = str(data.get("path") or self.cfg.get("code_dir") or ".")
            return sentinel_ops.scan_secrets(root)
        if action == "firewall_preview":
            return sentinel_ops.preview_defensive_firewall_rule(
                str(data.get("name") or "JarvisDefensiveBlock"),
                str(data.get("remote_ip") or ""),
                direction=str(data.get("direction") or "Inbound"),
                action=str(data.get("rule_action") or "Block"),
            )
        if action == "export_evidence":
            return sentinel_ops.export_incident_evidence(self.memory, title=str(data.get("title") or "incident"))
        raise ValueError("Choose fim_verify, secret_scan, firewall_preview, or export_evidence.")

    def sentinel_shield_operation(self, data=None):
        """Sentinel Privacy Shield: identity protection, breach intel, footprint, vault, GitHub privacy, containment."""
        from . import github_privacy, sentinel_shield

        shield = self._get_sentinel_shield()
        if data is None:
            snap = shield.dashboard_snapshot(self.cfg)
            snap["github_hardening"] = github_privacy.github_hardening_report()
            snap["supply_chain"] = github_privacy.audit_supply_chain(config.REPO_ROOT, self.cfg)
            snap["credential_security"] = {
                "os_backend": snap["vault_status"]["backend"],
                "session_ttl_seconds": int(self.cfg.get("session_ttl_seconds", 14400)),
                "active_hud_sessions": self._session_manager.active_count() if self._session_manager else 0,
                "policy_fingerprint": secure.policy_fingerprint(self.cfg)[:16],
            }
            return snap

        action = str(data.get("action") or "").strip().lower()
        if action in ("register_identity", "approve_removal") or (action == "decide_pending_action" and data.get("approve") is True):
            # A flag in the request is not proof, so the owner's passphrase is checked here.
            owner_auth.require_owner(str(data.get("owner_passphrase") or ""), f"sentinel_{action}")
        if action == "register_identity":
            return shield.register_monitored_identity(
                identity_type=str(data.get("identity_type") or ""),
                label=str(data.get("label") or ""),
                value=str(data.get("value") or ""),
                owner_authorized=True,
                authorization_note=str(data.get("authorization_note") or "owner_self"),
            )
        if action == "remove_identity":
            return {"removed": shield.remove_monitored_identity(str(data.get("id") or ""))}
        if action == "toggle_monitoring":
            enabled = bool(data.get("enabled", False))
            if enabled and self.cfg.get("lockdown"):
                raise PermissionError("Cannot enable monitoring while Lockdown is active.")
            self.cfg["sentinel_monitoring_enabled"] = enabled
            config.save(self.cfg)
            return shield.monitoring_coverage_status(self.cfg)
        if action == "configure_schedule":
            return shield.configure_schedule(self.cfg, str(data.get("schedule") or ""), bool(data.get("enabled", False)))
        if action == "run_check":
            return shield.run_scheduled_check(self.cfg, str(data.get("schedule") or "manual"))
        if action == "record_breach":
            return shield.record_breach_finding(
                source=str(data.get("source") or ""),
                breach_date=str(data.get("breach_date") or "unknown"),
                affected_categories=list(data.get("affected_categories") or []),
                confidence=str(data.get("confidence") or "unverified"),
                supporting_evidence=str(data.get("supporting_evidence") or ""),
                recommended_measures=list(data.get("recommended_measures") or []),
                source_verified=data.get("source_verified") is True,
                affects_owner_requested=bool(data.get("affects_owner", False)),
            )
        if action == "create_removal":
            return shield.create_removal_request(
                workflow_type=str(data.get("workflow_type") or ""),
                target_site=str(data.get("target_site") or ""),
                subject_label=str(data.get("subject_label") or ""),
                procedure_summary=str(data.get("procedure_summary") or ""),
                target_url=str(data.get("target_url") or ""),
                requires_id_doc=bool(data.get("requires_id_doc", False)),
                follow_up_date=str(data.get("follow_up_date") or ""),
            )
        if action == "approve_removal":
            return shield.approve_removal_request(
                self.cfg,
                str(data.get("id") or ""),
                owner_approved=True,
                approve_id_doc=data.get("approve_id_doc") is True,
            )
        if action == "update_removal":
            return shield.update_removal_status(
                str(data.get("id") or ""),
                status=str(data.get("status") or ""),
                follow_up_date=data.get("follow_up_date"),
                rejection_reason=str(data.get("rejection_reason") or ""),
                verification_evidence=str(data.get("verification_evidence") or ""),
            )
        if action == "recovery_playbook":
            return shield.get_recovery_playbook(str(data.get("scenario") or ""))
        if action == "create_recovery_checklist":
            return shield.prepare_recovery_checklist(
                str(data.get("scenario") or ""),
                str(data.get("incident_summary") or ""),
            )
        if action == "vault_lock":
            return self._identity_vault.lock()
        if action == "vault_status":
            return self._identity_vault.status()
        if action == "github_privacy_scan":
            approved = list(self.cfg.get("sentinel_approved_scan_workspaces") or [])
            if self.cfg.get("code_dir"):
                approved.append(self.cfg["code_dir"])
            approved.append(str(config.REPO_ROOT))
            target = str(data.get("path") or self.cfg.get("code_dir") or config.REPO_ROOT)
            return github_privacy.scan_workspace_privacy(
                target,
                approved_workspaces=approved,
                scan_history_commits=int(data.get("history_commits", 10)),
            )
        if action == "github_hardening":
            return github_privacy.github_hardening_report(data.get("repos"))
        if action == "supply_chain_audit":
            return github_privacy.audit_supply_chain(config.REPO_ROOT, self.cfg)
        if action == "kill_switch":
            res = shield.transition_incident_state(
                self.cfg,
                "LOCKDOWN",
                reason=str(data.get("reason") or "Security kill switch used in the HUD"),
                actor="hud",
            )
            self.emit("toggles", self.state())
            return res
        if action == "transition_incident":
            # Nothing in the request proves who sent it. Recovery works only with a token from owner_recovery_check.
            res = shield.transition_incident_state(
                self.cfg,
                str(data.get("target_state") or ""),
                reason=str(data.get("reason") or ""),
                actor="hud",
                recovery_token=str(data.get("recovery_token") or ""),
            )
            self.emit("toggles", self.state())
            return res
        if action == "owner_recovery_check":
            return shield.issue_recovery_challenge(
                owner_passphrase=str(data.get("owner_passphrase") or ""),
                target_state=str(data.get("target_state") or ""),
            )
        if action == "revoke_remote_device":
            return {"revoked": shield.revoke_remote_device(str(data.get("device_id") or ""))}
        if action == "decide_pending_action":
            return shield.decide_pending_action(
                self.cfg,
                str(data.get("id") or ""),
                approve=data.get("approve") is True,
                nonce=str(data.get("nonce") or ""),
                actor="owner" if data.get("approve") is True else "hud",
            )
        raise ValueError("Unsupported sentinel-shield action.")

    def _get_notifications(self):
        from . import notifications
        if self._notifications is None:
            self._notifications = notifications.NotificationGateway(
                local_sink=lambda payload: self.emit("notification", payload),
            )
        return self._notifications

    def dispatch_notification(self, assistant: str, priority: str, title: str, body: str, *, event: str = "review",
                              values: dict | None = None, provider: str | None = None, recipient_id: str | None = None):
        """Shared assistant entry point into JARVIS Connect notifications. The title and body stay on this computer."""
        gw = self._get_notifications()
        return gw.send_notification(
            self.cfg,
            assistant=assistant,
            priority=priority,
            title=title,
            body=body,
            event=event,
            values=values,
            provider=provider,
            recipient_id=recipient_id,
        )

    def notifications_operation(self, data=None):
        """JARVIS Connect: centralized remote notification gateway settings & delivery controls."""
        from . import notifications
        gw = self._get_notifications()
        if data is None:
            return gw.dashboard_state(self.cfg)

        action = str(data.get("action") or "").strip().lower()
        if action == "disable_all_external":
            return gw.disable_all_external(self.cfg)
        if action == "configure_provider":
            if self.cfg.get("lockdown"):
                raise PermissionError("Cannot change notification provider settings while Lockdown is active.")
            prov = str(data.get("provider") or "").strip().lower()
            if prov not in notifications.PROVIDER_CATALOG:
                raise ValueError(f"Unknown notification provider '{prov}'.")
            enabled = bool(data.get("enabled", False))
            if prov != "local_desktop" and (enabled or data.get("set_default") or data.keys() & {
                    "monthly_budget_usd", "cost_per_message_usd", "ntfy_server_url"}):
                # These settings let messages leave this computer or cost money. Turning a provider off needs no passphrase.
                owner_auth.require_owner(str(data.get("owner_passphrase") or ""), "connect_provider_settings")
            if prov != "local_desktop":
                provs = dict(self.cfg.get("connect_enabled_providers") or {})
                provs[prov] = enabled
                self.cfg["connect_enabled_providers"] = provs
                if enabled:
                    self.cfg["connect_external_enabled"] = True
                if "monthly_budget_usd" in data and notifications.PROVIDER_CATALOG[prov]["requires_payment"]:
                    bud = max(0.0, min(float(data.get("monthly_budget_usd") or 0.0), 500.0))
                    budgets = dict(self.cfg.get("connect_monthly_budget_usd") or {})
                    budgets[prov] = bud
                    self.cfg["connect_monthly_budget_usd"] = budgets
                if "cost_per_message_usd" in data and notifications.PROVIDER_CATALOG[prov]["requires_payment"]:
                    costs = dict(self.cfg.get("connect_cost_per_message_usd") or {})
                    costs[prov] = max(0.0, min(float(data.get("cost_per_message_usd") or 0.0), 100.0))
                    self.cfg["connect_cost_per_message_usd"] = costs
                if prov == "ntfy_authenticated" and data.get("ntfy_server_url"):
                    self.cfg["connect_ntfy_server_url"] = str(data.get("ntfy_server_url")).strip()[:200]
            if data.get("set_default"):
                self.cfg["connect_default_provider"] = prov
            config.save(self.cfg)
            return gw.dashboard_state(self.cfg)
        if action == "configure_assistant":
            if self.cfg.get("lockdown"):
                raise PermissionError("Cannot change assistant notification permissions while Lockdown is active.")
            asst = str(data.get("assistant") or "").strip().lower()
            if asst not in notifications.ASSISTANTS:
                raise ValueError(f"Unknown assistant '{asst}'.")
            amap = dict(self.cfg.get("connect_enabled_assistants") or {})
            amap[asst] = bool(data.get("enabled", True))
            self.cfg["connect_enabled_assistants"] = amap
            config.save(self.cfg)
            return gw.dashboard_state(self.cfg)
        if action == "configure_quiet_hours":
            if self.cfg.get("lockdown"):
                raise PermissionError("Cannot change quiet hours while Lockdown is active.")
            self.cfg["connect_quiet_hours_enabled"] = bool(data.get("enabled", False))
            start_h = int(data.get("start_hour", 22)) % 24
            end_h = int(data.get("end_hour", 7)) % 24
            self.cfg["connect_quiet_hours"] = [start_h, end_h]
            if "allow_critical" in data:
                self.cfg["connect_quiet_hours_allow_critical"] = bool(data.get("allow_critical"))
            config.save(self.cfg)
            return gw.dashboard_state(self.cfg)
        if action == "register_recipient":
            return gw.register_recipient(
                self.cfg,
                provider=str(data.get("provider") or ""),
                label=str(data.get("label") or ""),
                destination=str(data.get("destination") or ""),
                owner_passphrase=str(data.get("owner_passphrase") or ""),
                metadata=data.get("metadata") if isinstance(data.get("metadata"), dict) else None,
            )
        if action == "verify_recipient":
            return gw.verify_recipient(
                self.cfg,
                str(data.get("recipient_id") or ""),
                str(data.get("code") or ""),
            )
        if action == "confirm_live_test":
            return gw.confirm_live_test(self.cfg, str(data.get("recipient_id") or ""), str(data.get("code") or ""))
        if action == "revoke_recipient":
            return {"revoked": gw.revoke_recipient(str(data.get("recipient_id") or ""))}
        if action == "send_test":
            return gw.send_notification(
                self.cfg,
                assistant=str(data.get("assistant") or "jarvis"),
                priority=str(data.get("priority") or "normal"),
                title=str(data.get("title") or "JARVIS Connect Test Notification"),
                body=str(data.get("body") or "Manually approved test alert from JARVIS Connect."),
                provider=str(data.get("provider") or "local_desktop"),
                recipient_id=data.get("recipient_id"),
                is_test=True,
                manual_approval=data.get("manual_approval") is True,
            )
        if action == "send":
            return gw.send_notification(
                self.cfg,
                assistant=str(data.get("assistant") or "jarvis"),
                priority=str(data.get("priority") or "normal"),
                title=str(data.get("title") or ""),
                body=str(data.get("body") or ""),
                event=str(data.get("event") or "review"),
                values=data.get("values") if isinstance(data.get("values"), dict) else None,
                provider=data.get("provider"),
                recipient_id=data.get("recipient_id"),
            )
        raise ValueError("Unsupported notifications action.")

    def containers_operation(self, data=None):
        """Hardened Container & Isolated Execution Manager (Phase 7)."""
        from . import containers
        if data is None:
            return containers.workspace_state()
        action = str(data.get("action") or "").strip().lower()
        if action == "preview_run":
            args = containers.build_hardened_run_args(
                str(data.get("image") or "python:3.12-slim"),
                list(data.get("command") or ["python", "--version"]),
                memory_mb=int(data.get("memory_mb") or 512),
                cpus=float(data.get("cpus") or 1.0),
                allow_network=bool(data.get("allow_network", False)),
            )
            return {"ok": True, "dry_run": True, "command": args}
        if action == "run":
            if self.cfg.get("lockdown"):
                raise PermissionError("Container actions are blocked during Lockdown.")
            image = str(data.get("image") or "python:3.12-slim")
            command = list(data.get("command") or ["python", "--version"])
            memory_mb = int(data.get("memory_mb") or 512)
            cpus = float(data.get("cpus") or 1.0)
            timeout_s = int(data.get("timeout_s") or 30)
            # Validate hardened arguments up front before queueing confirmation.
            containers.build_hardened_run_args(
                image, command, memory_mb=memory_mb, cpus=cpus, allow_network=bool(data.get("allow_network", False))
            )
            return self._queue_sensitive_action(
                f"Run hardened container {image} ({' '.join(str(c) for c in command[:4])})",
                lambda: containers.run_hardened_container(
                    self.cfg, image, command, memory_mb=memory_mb, cpus=cpus, timeout_s=timeout_s, approved=True
                ),
            )
        if action == "kill":
            container_id = str(data.get("id") or "")
            if self.cfg.get("lockdown"):
                raise PermissionError("Container actions are blocked during Lockdown.")
            if not containers._SAFE_NAME_RE.fullmatch(container_id):
                raise ValueError("Invalid container ID or name.")
            return self._queue_sensitive_action(
                f"Kill container {container_id}",
                lambda: containers.emergency_kill_container(self.cfg, container_id, approved=True),
            )
        raise ValueError("Choose preview_run, run, or kill.")

    def coop_agents_operation(self, data=None):
        """Cooperative Jarvis + TUKI Multi-Agent Planner & Visual Automation Builder (Phase 8)."""
        from . import coop_agents
        if data is None:
            return coop_agents.workspace_state(self.memory)
        action = str(data.get("action") or "").strip().lower()
        if action == "create_plan":
            plan = coop_agents.create_plan(
                self.memory, str(data.get("title") or "Cooperative Plan"),
                str(data.get("goal") or ""), list(data.get("steps") or []),
                depth=int(data.get("depth") or 0),
            )
            return {"plan": plan, "workspace": coop_agents.workspace_state(self.memory)}
        if action == "advance":
            plan = coop_agents.advance_step(
                self.memory, str(data.get("plan_id") or ""), str(data.get("step_id") or ""),
                outcome=str(data.get("outcome") or ""), approve=bool(data.get("approve", False)),
                verify=bool(data.get("verify", False)),
            )
            return {"plan": plan, "workspace": coop_agents.workspace_state(self.memory)}
        if action == "cancel":
            plan = coop_agents.cancel_plan(self.memory, str(data.get("plan_id") or ""))
            return {"plan": plan, "workspace": coop_agents.workspace_state(self.memory)}
        if action == "save_automation":
            auto = coop_agents.save_automation(
                self.memory, self.cfg,
                name=str(data.get("name") or "Routine"),
                trigger_type=str(data.get("trigger_type") or "manual"),
                trigger_spec=str(data.get("trigger_spec") or ""),
                condition_expr=str(data.get("condition_expr") or ""),
                action_spec=str(data.get("action_spec") or ""),
                enabled=bool(data.get("enabled", False)),
            )
            return {"automation": auto, "workspace": coop_agents.workspace_state(self.memory)}
        raise ValueError("Choose create_plan, advance, cancel, or save_automation.")

    def office_operation(self, data=None):
        """Professional Document Generation, Citations & Knowledge Graph (Phase 9)."""
        from . import office_docs
        if data is None:
            result = {
                "citations": office_docs.list_citations(self.memory),
                "knowledge_graph": office_docs.query_knowledge_graph(self.memory),
                "export_dir": str(office_docs.output_docs_dir(self.cfg)),
            }
            for card in visual_events.citation_cards(result["citations"]):
                self.emit("visual_result", card)
            return result
        action = str(data.get("action") or "").strip().lower()
        if action == "generate_docx":
            return office_docs.generate_docx(
                self.cfg, str(data.get("filename") or "report.docx"),
                str(data.get("title") or "Jarvis Report"), list(data.get("paragraphs") or []),
            )
        if action == "generate_pptx":
            return office_docs.generate_pptx(
                self.cfg, str(data.get("filename") or "deck.pptx"), list(data.get("slides") or []),
            )
        if action == "add_citation":
            c = office_docs.add_citation(
                self.memory, str(data.get("cite_key") or "ref"), str(data.get("authors") or ""),
                str(data.get("year") or "2026"), str(data.get("title") or ""),
                venue=str(data.get("venue") or ""), url=str(data.get("url") or ""),
            )
            return {"citation": c, "citations": office_docs.list_citations(self.memory)}
        if action == "add_edge":
            e = office_docs.add_knowledge_edge(
                self.memory, str(data.get("subject") or ""), str(data.get("relation") or ""),
                str(data.get("object") or ""), source=str(data.get("source") or "user"),
            )
            return {"edge": e, "knowledge_graph": office_docs.query_knowledge_graph(self.memory)}
        raise ValueError("Choose generate_docx, generate_pptx, add_citation, or add_edge.")

    def catalogue_operation(self, data=None):
        """Searchable MCP & Connector Catalogue (Phase 11)."""
        if data is None:
            return {"items": connectors.search_catalogue()}
        action = str(data.get("action") or "search").strip().lower()
        if action == "preview":
            return connectors.preview_catalogue_install(str(data.get("id") or ""))
        return {"items": connectors.search_catalogue(str(data.get("query") or ""), str(data.get("category") or ""))}

    def tools_catalogue_operation(self):
        """Searchable live skill/tool catalogue for the Command Center HUD."""
        from . import skills
        tools = []
        for name, spec in sorted(skills.SKILLS.items()):
            tools.append({
                "name": name,
                "description": spec.get("description", ""),
                "risky": bool(spec.get("risky")),
                "tier": skills.risk_tier(name),
            })
        return {"count": len(tools), "tools": tools}

    def arbiter_operation(self, data=None):
        """Arbiter hub bridge: status, hash-chained audit logs, approvals, kill switch, and Video MCP."""
        from . import arbiter_bridge
        with self._settings_guard():
            if data is None:
                return arbiter_bridge.workspace_state(self.cfg)
            action = str(data.get("action") or "").strip().lower()
            if action == "set_dir":
                arbiter_bridge.set_data_dir(self.cfg, str(data.get("path") or ""))
                return arbiter_bridge.workspace_state(self.cfg)
            if action == "kill":
                res = arbiter_bridge.set_kill_switch(self.cfg, True)
                try:
                    self.stop()
                except Exception:
                    pass
                return {**arbiter_bridge.workspace_state(self.cfg), "kill_result": res}
            if action == "unkill":
                res = arbiter_bridge.set_kill_switch(self.cfg, False)
                return {**arbiter_bridge.workspace_state(self.cfg), "kill_result": res}
            if action in ("approve", "deny"):
                req_id = str(data.get("id") or "").strip()
                item = arbiter_bridge.decide_approval(self.cfg, req_id, approve=(action == "approve"))
                return {**arbiter_bridge.workspace_state(self.cfg), "decided": item}
            if action == "enqueue":
                data_dir = arbiter_bridge.resolve_data_dir(self.cfg)
                if data_dir is None:
                    raise ValueError("Configure the Arbiter data folder first.")
                item = arbiter_bridge.enqueue_approval(
                    data_dir,
                    source=str(data.get("source") or "jarvis-hud"),
                    action=str(data.get("req_action") or ""),
                    summary=str(data.get("summary") or ""),
                    target=str(data.get("target") or ""),
                    risk=str(data.get("risk") or "low"),
                    steps=data.get("steps") if isinstance(data.get("steps"), list) else [],
                )
                return {**arbiter_bridge.workspace_state(self.cfg), "queued": item}
            if action == "register_video_mcp":
                reg = arbiter_bridge.register_video_mcp_server(
                    self.cfg, str(data.get("script_path") or "")
                )
                return {**arbiter_bridge.workspace_state(self.cfg), "registration": reg}
            raise ValueError("Choose set_dir, kill, unkill, approve, deny, enqueue, or register_video_mcp.")

    def guardrail_operation(self, data=None):
        """Independent Safety Guardrail AI & Self-Improvement Gate."""
        from . import safety_guardrail
        state_dir = Path(config.APP_DIR) / "guardrail"
        repo_root = Path(__file__).resolve().parents[1]
        if data is None:
            return safety_guardrail.workspace_state(state_dir)
        action = str(data.get("action") or "").strip().lower()
        if action == "propose":
            prop = safety_guardrail.create_and_review_proposal(
                state_dir,
                title=str(data.get("title") or ""),
                rel_path=str(data.get("path") or ""),
                proposed_content=str(data.get("content") or ""),
                rationale=str(data.get("rationale") or ""),
                guardrail_model=str(self.cfg.get("guardrail_model") or ""),
            )
            if data.get("auto_apply_low_risk") is True and not self.cfg.get("lockdown"):
                return safety_guardrail.auto_apply_if_low_risk(self.cfg, repo_root, state_dir, prop["id"])
            return prop
        if action == "apply":
            if self.cfg.get("lockdown"):
                raise PermissionError("Self-improvement apply is blocked during Lockdown.")
            prop_id = str(data.get("id") or "").strip()
            return self._queue_sensitive_action(
                f"Apply Guardrail-approved self-improvement {prop_id}",
                lambda: safety_guardrail.apply_approved_proposal(
                    self.cfg, repo_root, state_dir, prop_id, approved=True
                ),
            )
        if action == "rollback":
            prop_id = str(data.get("id") or "").strip()
            return safety_guardrail.rollback_proposal(repo_root, state_dir, prop_id)
        raise ValueError("Choose propose, apply, or rollback.")

    def bargein_operation(self, data=None):
        """100% on-device natural voice cadence and interruptible barge-in controller."""
        from . import voice_bargein
        if not hasattr(self, "_bargein"):
            self._bargein = voice_bargein.BargeInController(
                cadence=str(self.cfg.get("voice_cadence") or "natural")
            )
        if data is None:
            return self._bargein.status()
        action = str(data.get("action") or "").strip().lower()
        if action == "interrupt":
            self._bargein.manual_interrupt()
            return self._bargein.status()
        if action == "cadence":
            name = str(data.get("cadence") or "natural")
            self._bargein.cadence = voice_bargein.natural_cadence_profile(name)
            return self._bargein.status()
        if action == "preview_chunks":
            return {"chunks": voice_bargein.split_natural_chunks(str(data.get("text") or ""))}
        raise ValueError("Choose interrupt, cadence, or preview_chunks.")

    def mesh_operation(self, data=None):
        """Offline-first Meshtastic & MeshCore LoRa radio monitor and compact chat bridge."""
        from . import mesh_monitor
        state_dir = Path(config.APP_DIR) / "mesh"
        if data is None:
            return mesh_monitor.workspace_state(state_dir)
        action = str(data.get("action") or "").strip().lower()
        if action == "register":
            mesh_monitor.register_radio_node(
                self.cfg,
                state_dir,
                name=str(data.get("name") or ""),
                protocol=str(data.get("protocol") or "meshtastic"),
                endpoint=str(data.get("endpoint") or ""),
                channel=str(data.get("channel") or "LongFast"),
            )
            return mesh_monitor.workspace_state(state_dir)
        if action == "ingest":
            mesh_monitor.ingest_packet(
                state_dir,
                protocol=str(data.get("protocol") or "meshtastic"),
                sender_id=str(data.get("sender_id") or "peer"),
                text=str(data.get("text") or ""),
                channel=str(data.get("channel") or "LongFast"),
                rssi=data.get("rssi"),
                snr=data.get("snr"),
                battery_pct=data.get("battery_pct"),
            )
            return mesh_monitor.workspace_state(state_dir)
        if action == "send":
            if self.cfg.get("lockdown"):
                raise PermissionError("Outbound mesh transmissions are blocked during Lockdown.")
            proto = str(data.get("protocol") or "meshtastic")
            ep = str(data.get("endpoint") or "")
            text = str(data.get("text") or "")
            channel = str(data.get("channel") or "LongFast")
            mesh_monitor.validate_radio_endpoint(ep)
            compact = mesh_monitor.format_lora_reply(text)
            return self._queue_sensitive_action(
                f"Transmit {proto} LoRa message ({len(compact.encode('utf-8'))}B) via {ep}",
                lambda: mesh_monitor.queue_outbound_message(
                    self.cfg, state_dir, protocol=proto, endpoint=ep, text=compact, channel=channel, approved=True
                ),
            )
        raise ValueError("Choose register, ingest, or send.")

    def confirm(self, yes: bool, expected_id: str):
        with self._sensitive_lock:
            pending = self._sensitive_pending
            if pending and pending["id"] == expected_id:
                self._sensitive_pending = None
            else:
                pending = None
        if pending:
            self.emit("pending", None)
            if not yes:
                return {"result": "Action cancelled."}
            if time.monotonic() > pending["expires_at"]:
                return {"result": "Approval expired. Preview the action again."}
            result = pending["execute"]()
            return {"result": result}
        # The question shows a moment before its turn ends. Let it end, so that the answer comes after the question.
        if self._turn_lock.acquire(timeout=0.5):
            self._turn_lock.release()
        result = self.brain.confirm_pending(yes, expected_id=expected_id)
        self.reply(result, speak=True)
        if self.speaker:
            self.speaker.wait()
        self.emit("status", "listening" if self.listener else "idle")
        return {"result": result}

    def _queue_sensitive_action(self, summary, execute):
        """Hold exact server-side action arguments for one user confirmation, for at most 60 seconds."""
        pending = {"id": secrets.token_urlsafe(18), "summary": summary[:180],
                   "expires_at": time.monotonic() + 60, "execute": execute}
        with self._sensitive_lock:
            self._sensitive_pending = pending
        if self._incident_active():  # Checked after storing it, so that an incident at the same moment cannot be missed.
            with self._sensitive_lock:
                self._sensitive_pending = None
            raise PermissionError("Blocked while an incident is contained.")
        self.emit("pending", {"id": pending["id"], "text": pending["summary"]})
        return {"pending": True, "id": pending["id"], "summary": pending["summary"]}

    def _start_listener(self):
        try:
            from .voice import Listener
            print("[voice] Loading speech recognition (first run can take a minute)...")
            self.listener = Listener(self.cfg, self.speaker, self._on_voice, self.emit)
            self.emit("toggles", self.state())
            print(f"[voice] Listening. Say \"{self.cfg.get('name', 'Jarvis')}\" followed by what you need.")
            self.listener.run()
        except Exception as e:
            self.listener = None
            self.voice_error = str(e)
            print(f"[voice] Voice input is off: {e}")
            self.emit("system", f"Voice input is off: {e}")
            self.emit("toggles", self.state())
            self.emit("status", "idle")

    # ------------------------------------------------------------ watchdog
    def _watchdog(self):
        """Runs in the background: reminders, event heads-ups, deadline nudges,
        the daily briefing, and Canvas syncing. This is what stops things slipping."""
        if self._watchdog_stop.wait(3):
            return
        self.greet()
        last_canvas = 0
        last_hygiene = 0
        while not self._watchdog_stop.is_set():
            try:
                for text in self.memory.pop_due_reminders():
                    self.notify(f"Reminder: {text}")
                self.memory.purge_expired()
                health=pc_health.evaluate_health(self.cfg)
                if time.time()-last_hygiene>21600:
                    pc_health.enforce_ssd_hygiene(self.cfg)
                    last_hygiene=time.time()
                if health["pause_background"]:
                    if health["state"]=="thermal_pause" and not self._turn_lock.locked():
                        pc_health.unload_ollama_models(self.cfg)
                    self._watchdog_stop.wait(30)
                    continue
                watchchecks.run_due(self.memory, self.cfg, lambda message: self.notify(message, speak=False))
                for alert in monitors.evaluate_all(self.memory):
                    self.notify(alert["message"], speak=False)
                self._event_heads_up()
                self._deadline_nudges()
                self._daily_briefing()
                if planner.canvas_configured() and time.time() - last_canvas > 3 * 3600:
                    last_canvas = time.time()
                    planner.sync_canvas_now(self.memory, self.cfg)
            except Exception as e:
                print(f"[watchdog] {e}")
            self._watchdog_stop.wait(30)

    def _event_heads_up(self):
        lead = self.cfg.get("event_heads_up_minutes", 15) * 60
        now = time.time()
        rows = planner._q(self.memory, "SELECT id, title, start, source FROM events WHERE nudged=0 AND start>? AND start<=?",
                          (now - 60, now + lead))
        for eid, title, start, source in rows:
            planner._q(self.memory, "UPDATE events SET nudged=1 WHERE id=?", (eid,))
            mins = max(1, round((start - now) / 60))
            if source == "plan":
                self.notify(f"In {mins} minutes it's time to {title[0].lower() + title[1:]}.")
            else:
                self.notify(f"Heads up, {title} starts in {mins} minutes.")

    def _deadline_nudges(self):
        now = time.time()
        for level, window in ((1, 24 * 3600), (2, 3 * 3600)):
            rows = planner._q(self.memory, "SELECT id, title, due FROM tasks WHERE status='open' AND due>? AND due<=? "
                                           "AND nudged<?", (now, now + window, level))
            for tid, title, due in rows:
                planner._q(self.memory, "UPDATE tasks SET nudged=? WHERE id=?", (level, tid))
                self.notify(f"{self._sir()}{title} is due {planner.fmt_ts(due)}. "
                            + ("Shall I find time for it?" if level == 1 else "This is your final warning."))

    def _daily_briefing(self):
        if not self.cfg.get('briefing_enabled', True):
            return
        hh, mm = map(int, self.cfg.get("briefing_time", "08:00").split(":"))
        now = dt.datetime.now()
        today = now.date().isoformat()
        if now.time() >= dt.time(hh, mm) and planner.kv_get(self.memory, "last_briefing") != today:
            planner.kv_set(self.memory, "last_briefing", today)
            self.notify(skills.briefing(self.brain.ctx), speak=self.cfg.get('briefing_speak', True))

    def _sir(self):
        h = self.cfg.get("honorific")
        return f"{h.capitalize()}, " if h else ""

    def greet(self):
        hour = dt.datetime.now().hour
        part = "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"
        r = planner.behind_report(self.memory)
        extra = ""
        if r["overdue"]:
            extra = f" {len(r['overdue'])} item{'s are' if len(r['overdue']) > 1 else ' is'} overdue."
        elif r["soon"]:
            extra = f" You have {len(r['soon'])} deadline{'s' if len(r['soon']) > 1 else ''} in the next 48 hours."
        h = self.cfg.get("honorific")
        self.notify(f"Good {part}{', ' + h if h else ''}. All systems are online.{extra}")

    # ------------------------------------------------------------ conversation
    def _on_voice(self, command, room_context):
        if command and self.echo_guard.is_barge_in_command(command):
            self.echo_guard.clear()
            self.stop()
            self.emit("system", "Speech interrupted by voice command.")
            return
        if command and self.echo_guard.is_self_echo(command):
            return
        if not command:  # only the name was said
            self.reply(f"Yes, {self.cfg.get('honorific') or 'sir'}?", speak=True)
            if self.speaker:
                self.speaker.wait()
            if self.listener:
                self.listener.keep_listening_for_follow_up()
            return
        self.handle(command, room_context, "voice")

    def submit_request(self, text):
        if text.strip().casefold().rstrip('.!?') in ("stop", "/stop", "cancel reply"):
            self.handle(text)
            return True
        # A reply shows a moment before its turn ends. Wait for that moment, so a quick next request is not refused.
        if not self._turn_lock.acquire(timeout=0.5):
            return False
        try:
            threading.Thread(target=self._run_handle, args=(text, "", "typed"), daemon=True).start()
        except BaseException:
            self._turn_lock.release()
            raise
        return True

    def handle(self, text, room_context="", via="typed"):
        if text.strip().casefold().rstrip('.!?') in ("stop", "/stop", "cancel reply"):
            self.stop()
            self.emit("system", "Stop requested. Any completed actions remain in task history.")
            return "Stop requested."
        if not self._turn_lock.acquire(blocking=False):
            self.emit("system", "Jarvis is working. Use Stop before starting another request.")
            return "Jarvis is working."
        return self._run_handle(text, room_context, via)

    def _run_handle(self, text, room_context, via):
        try:
            self._stream_spoken = 0
            self._allow_stream_speech = bool(self.cfg.get("mode") == "talk" and self.cfg.get("speak_replies"))
            return self._handle(text, room_context, via)
        finally:
            self._allow_stream_speech = False
            self.emit("stream", "")
            self.emit("status", "listening" if self.listener else "idle")
            self._turn_lock.release()

    def _handle(self, text, room_context="", via="typed"):
        if not self.cfg.get("temporary_chat"):
            self._checkpoint(last_prompt=text)
        self.emit("user", {"text": text, "via": via})
        self.emit("status", "thinking")
        switch = re.fullmatch(r"(?:jarvis[, :]+)?(?:switch to|turn on|use) (everyday|coding|briefing|talk)(?: mode)?[.!?]?",
                              text.strip(), re.IGNORECASE)
        assistant_switch = re.fullmatch(
            r"(?:jarvis[, :]+)?(?:switch to|use) (auto|jarvis|tuki)(?: assistant)?[.!?]?",
            text.strip(), re.IGNORECASE,
        )
        label = None
        model = None
        if assistant_switch:
            try:
                chosen = assistant_switch[1].lower()
                self.set_preference("assistant", chosen)
                answer = "Automatic routing is on." if chosen == "auto" else f"{assistants.display_name(chosen)} is selected."
            except OSError:
                answer = "I couldn't save that setting."
        elif switch:
            mode = switch[1].lower()
            try:
                self.set_preference("mode", mode)
                answer = f"{mode.title()} mode, {self.cfg.get('honorific') or 'sir'}."
            except OSError:
                answer = "I couldn't save that setting."
        else:
            with self.brain._lock:
                answer = self.brain.ask(text, room_context)
                label = assistants.display_name(self.brain.assistant)
                model = self.brain.model_used
        if self._stream_spoken and self.speaker and not self.brain.cancelled.is_set():
            self.speaker.say(answer[self._stream_spoken:], self.brain.assistant)
        if not self.cfg.get("temporary_chat"):
            self._checkpoint(last_reply_preview=answer)
        self.reply(answer, speak=(not self._stream_spoken and not self.brain.cancelled.is_set() and
                                 (via == "voice" or self.cfg.get("speak_replies"))), assistant=label, model=model)
        if self.speaker:
            self.speaker.wait()
        if via == "voice" and self.listener:
            self.listener.keep_listening_for_follow_up()
        self.emit("status", "listening" if self.listener else "idle")
        return answer

    def reply(self, text, speak, assistant=None, model=None):
        self.emit("reply", {"text": text, "assistant": assistant, "model": model} if assistant else text)
        if speak and self.speaker and self.cfg.get("speak_replies", True):
            self.emit("status", "speaking")
            spoken = text
            if spoken.startswith(("Preview only.", "Proposed edit for", "Brave search results.", "Fact-check based")):
                spoken = (spoken.split("\n", 1)[0] if not spoken.startswith(("Brave", "Fact-check")) else
                          "I've put the search results on screen.")
            elif self.cfg.get("mode") == "coding":
                spoken = spoken.split("\n\n", 1)[0].split("```", 1)[0].strip()[:350]
            voice = "tuki" if assistant == assistants.TUKI_NAME else "jarvis"
            spoken_text = spoken or "The details are on screen."
            self.echo_guard.note_speaking(spoken_text)
            self.speaker.say(spoken_text, voice)


def _system_stats():
    out = {}
    try:
        import psutil
        out["cpu"] = round(psutil.cpu_percent(interval=None))
        out["ram"] = round(psutil.virtual_memory().percent)
        bat = psutil.sensors_battery()
        if bat:
            out["battery"] = round(bat.percent)
            out["plugged"] = bool(bat.power_plugged)
    except Exception:
        pass
    if shutil.which("nvidia-smi"):
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
                                "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            util, used, total = [float(x) for x in r.stdout.split("\n")[0].split(",")]
            out["gpu"] = round(util)
            out["vram"] = round(100 * used / total)
        except Exception:
            pass
    return out


# ================================================================ commands
def setup(cfg):
    print("Jarvis setup. Press Enter to keep the current value.\n")

    def ask(label, key):
        cur = cfg.get(key, "")
        val = input(f"{label} [{cur}]: ").strip()
        if val:
            cfg[key] = val

    profile = input("Performance profile [Enter to keep current, standard, low-memory]: ").strip()
    if profile:
        updated = config.apply_profile(cfg, profile)
        config.save(updated)
        cfg.update(updated)
        print("Profile saved. Run install.ps1 -Profile " + profile + " to download its models.")

    folders = input("Document search folders (separate paths with |, Enter to keep, 'clear' to remove): ").strip()
    if folders:
        from pathlib import Path
        selected = [] if folders.casefold() == "clear" else [
            str(Path(value.strip()).expanduser().resolve()) for value in folders.split("|") if value.strip()
        ]
        if all(Path(value).is_dir() for value in selected):
            cfg["document_folders"] = selected
        else:
            print("One or more document folders do not exist. Current selection kept.")

    ask("Your name (used to sign emails)", "user_name")
    ask("What should Jarvis call you (sir, ma'am, boss, your name)", "honorific")
    ask("Daily briefing time (HH:MM)", "briefing_time")
    ask("Windows voice name (try George if installed)", "sapi_voice_contains")
    ask("Optional local Piper voice model (.onnx path)", "piper_model")
    ask("TUKI Windows voice name (try Zira or Aria; blank picks a different voice)", "tuki_sapi_voice_contains")
    ask("Optional Piper voice model for TUKI (.onnx path)", "tuki_piper_model")
    ask("Local vision model (optional, pull it in Ollama first)", "vision_model")
    ask("Local image generation API URL (optional, loopback only)", "image_generation_url")

    print("\nCANVAS. In Canvas open Calendar, click 'Calendar Feed' (bottom right), copy the link.")
    print(f"  Currently: {'connected' if secure.has_secret('canvas_feed_url') else 'not connected'}")
    feed = getpass.getpass("  Paste the Canvas calendar feed link (hidden, Enter to skip): ").strip()
    if feed:
        if not feed.startswith("https://") or ".ics" not in feed:
            print("  That doesn't look like a Canvas feed link (should start with https:// and contain .ics). Skipped.")
        else:
            secure.set_secret("canvas_feed_url", feed)
            print("  Saved (encrypted).")
    print("  Optional: a Canvas access token lets Jarvis see what you've already submitted.")
    print("  (Canvas > Account > Settings > New Access Token.) You can skip this.")
    tok = getpass.getpass("  Canvas access token (hidden, Enter to skip): ").strip()
    if tok:
        secure.set_secret("canvas_token", tok)
        print("  Saved (encrypted).")

    print("\nEMAIL. By default Jarvis writes emails and opens them in your mail app for you to send.")
    if input("  Also let Jarvis send emails directly after you say yes? (y/N): ").strip().lower() == "y":
        print("  For Gmail: turn on 2-step verification, then create an App Password at")
        print("  https://myaccount.google.com/apppasswords and use that here (not your real password).")
        user = input("  Your email address: ").strip()
        host = input("  SMTP server [smtp.gmail.com]: ").strip() or "smtp.gmail.com"
        pw = getpass.getpass("  App password (hidden): ").strip()
        if user and pw:
            secure.set_secret("smtp_user", user)
            secure.set_secret("smtp_host", host)
            secure.set_secret("smtp_password", pw)
            print("  Saved (encrypted).")
    print("\nONLINE TOOLS. Jarvis starts offline. Configure only the services you want to use.")
    brave = getpass.getpass("  Brave Search API key (hidden, Enter to keep current): ").strip()
    if brave:
        secure.set_secret("brave_search_key", brave)
        cfg["allow_web_search"] = True
        cfg["allow_internet_tools"] = True
    ask("GitHub upload repository (owner/repo)", "github_upload_repo")
    if cfg.get("github_upload_repo"):
        ask("GitHub upload branch", "github_upload_branch")
        token = getpass.getpass("  GitHub token for that repository (hidden, Enter to keep current): ").strip()
        if token:
            secure.set_secret("github_upload_token", token)
            cfg["allow_internet_tools"] = True
    config.save(cfg)
    print("\nDone. Your secrets are encrypted with your Windows account and never stored in config.json.")
    if secure.has_secret("canvas_feed_url"):
        m = Memory()
        Brain(cfg, m)
        print(planner.sync_canvas_now(m, cfg, force=True))
    return 0


def doctor(cfg):
    ok = True

    def line(good, label, hint="", optional=False):
        nonlocal ok
        if not optional:
            ok &= good
        mark = "OK" if good else ("--" if optional else "!!")
        print(f"  [{mark}] {label}" + (f"\n        -> {hint}" if hint and not good else ""))

    print("Jarvis doctor\n")
    hw = hardware.summary()
    mem = hw["memory"]
    print(f"  [HW] OS: {hw['os']}")
    print(f"  [HW] CPU: {hw['cpu']['processor']} ({hw['cpu']['physical_cores'] or '?'}C/{hw['cpu']['logical_cores']}T)")
    if mem["total_gb"] is not None:
        print(f"  [HW] RAM: {mem['total_gb']} GB total ({mem['available_gb']} GB available)")
    for gpu in hw["gpus"]:
        print(f"  [HW] GPU: {gpu['name']} ({gpu['vram_total_gb']} GB VRAM, {gpu['vram_free_gb']} GB free)")
    print(f"  [HW] Recommended profile: {hw['recommendation']['profile']} ({hw['recommendation']['tier']})\n")
    brain = Brain(cfg, Memory())
    try:
        models = brain.installed_models()
        line(True, f"Ollama is running ({len(models)} models installed)")
        has = lambda m: any(x == m or x == m + ":latest" for x in models)
        line(has(cfg["model"]), f"{assistants.TUKI_NAME} model {cfg['model']}", f"run: ollama pull {cfg['model']}")
        everyday = cfg.get("everyday_model") or cfg["model"]
        line(has(everyday), f"Jarvis model {everyday}", f"run: ollama pull {everyday}", optional=True)
        line(has(cfg["coder_model"]), f"Coding model {cfg['coder_model']}", f"run: ollama pull {cfg['coder_model']}",
             optional=True)
        line(has(cfg["embed_model"]), f"Memory model {cfg['embed_model']}", f"run: ollama pull {cfg['embed_model']}",
             optional=True)
    except Exception as e:
        line(False, "Ollama is running", f"start the Ollama app ({e})")
    for mod, label in [("faster_whisper", "Speech recognition"), ("sounddevice", "Microphone access"),
                       ("pyttsx3", "Text to speech"), ("psutil", "System monitor")]:
        try:
            __import__(mod)
            line(True, label)
        except Exception as e:
            line(False, label, str(e))
    try:
        import sounddevice as sd
        line(True, f"Microphone: {sd.query_devices(kind='input')['name']}")
    except Exception as e:
        line(False, "Microphone found", str(e))
    line(secure.secrets_status() != "unreadable", "Saved credentials can be read", secure.RECOVER_HINT)
    line(owner_auth.status()["set_up"], "Owner passphrase for incident recovery", owner_auth.SETUP_HINT, optional=True)
    line(secure.has_secret("canvas_feed_url"), "Canvas connected", "run: .venv\\Scripts\\python.exe -m jarvis setup", optional=True)
    line(secure.has_secret("smtp_password"), "Direct email sending", "optional; drafts work without it", optional=True)
    st = nomad.status(cfg)
    found = st["command center"] or st["library"]
    line(found, "Project NOMAD reachable" + (f" ({', '.join(k for k, v in st.items() if v)})" if found else ""),
         "install NOMAD or set nomad_url in config.json", optional=True)
    print(f"\n  Offline mode: {'OFF' if cfg.get('allow_internet_tools') else 'ON'}")
    print(f"  Settings: {config.CONFIG_PATH}")
    print(f"  Action log: {secure.AUDIT_PATH}")
    print(f"  Skills loaded: {len(skills.SKILLS)}")
    print("\nAll good." if ok else "\nFix the items marked !! above.")
    return 0 if ok else 1


def voice_check(cfg):
    """Exercise real input, transcription and output without storing the recording."""
    print("Jarvis voice check: a four-second microphone sample stays on this PC.")
    try:
        input("Press Enter when ready to speak (Ctrl+C to cancel): ")
    except (EOFError, KeyboardInterrupt):
        print("\nVoice check cancelled.")
        return 1
    try:
        import sounddevice as sd
        from .voice import RATE, Speaker, load_whisper

        audio = sd.rec(4 * RATE, samplerate=RATE, channels=1, dtype="float32")
        sd.wait()
        model = load_whisper(cfg)
        segments, _ = model.transcribe(audio[:, 0], language="en", beam_size=1,
                                        vad_filter=False, condition_on_previous_text=False)
        heard = " ".join(part.text for part in segments if part.no_speech_prob < 0.7).strip()
        if not heard:
            print("No speech recognized. Check the input device and microphone permission.")
            return 1
        print(f"Recognized: {heard}")
        print("Playing a test reply now.")
        speaker = Speaker(cfg)
        speaker.say("Jarvis voice check complete.")
        speaker.wait()
        print("If you heard the reply, input and output are ready. This command cannot verify audio quality.")
        return 0
    except Exception as exc:
        print(f"Voice check failed: {type(exc).__name__}: {exc}")
        return 1


def text_chat(app):
    name = app.cfg.get("name", "Jarvis")
    print(f"{name} is ready. Type your message (or 'quit').\n")
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in ("quit", "exit", "bye"):
            break
        if text:
            answer = app.handle(text)
            print(f"{assistants.display_name(app.brain.assistant)}: {answer}\n")


def _at_terminal():
    """True when a person can type a hidden passphrase here."""
    return bool(sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty())


def _new_passphrase():
    first = getpass.getpass("New owner passphrase (hidden): ")
    if first != getpass.getpass("Type it again: "):
        raise ValueError("The two passphrases are different. Nothing was changed.")
    return first


def owner_command(command):
    """Owner sign-in and credential recovery. These need a person at a terminal, so the HUD and AI cannot run them."""
    if not _at_terminal():
        print("Run this command yourself in a terminal on this computer.")
        return 1
    try:
        if command == "owner-setup":
            print("This passphrase protects incident and financial recovery, spending, and other owner-only actions. JARVIS cannot look it up.")
            key = owner_auth.enroll(_new_passphrase())
            print("\nRecovery key, shown only once. Write it down and keep it away from this computer:\n\n  " + key + "\n")
            return 0
        if command == "owner-change":
            old = getpass.getpass("Current owner passphrase (hidden): ")
            owner_auth.change_passphrase(old, _new_passphrase())
            print("The owner passphrase was changed.")
            return 0
        if command == "owner-reset":
            key = getpass.getpass("Recovery key (hidden): ")
            owner_auth.reset_with_recovery_key(key, _new_passphrase())
            print("The owner passphrase was changed.")
            return 0
        status = secure.secrets_status()
        if status != "unreadable":
            print("The saved credentials are readable. Nothing needs recovery.")
            return 0
        try:
            result = secure.recover_secrets()
        except secure.SecretsUnreadableError as error:
            print(f"{error}\nYou can start with no saved credentials. The unreadable files are kept.")
            if input("Type START EMPTY to continue: ").strip() != "START EMPTY":
                print("Nothing was changed.")
                return 1
            result = secure.recover_secrets(start_empty=True)
        print("Credentials restored from the backup." if result["result"] == "restored" else "Saved credentials are now empty. Add them again with setup.")
        if result["kept"]:
            print(f"Unreadable files kept in {secure.SECRETS_PATH.parent}: {result['kept']}")
        return 0
    except (PermissionError, ValueError, OSError) as error:
        print(str(error))
        return 1


# What each outside service needs: saved name, question, hidden while typing, and the accepted form.
CONNECT_CREDENTIALS = {
    "whatsapp_cloud": (("whatsapp_cloud_token", "Access token", True, r"\S+"),
                       ("whatsapp_phone_number_id", "Phone number ID", False, r"\d{6,24}")),
    "ntfy_authenticated": (("ntfy_access_token", "Access token", True, r"\S+"),),
    "telegram_bot": (("telegram_bot_token", "Bot token", True, r"\S+"),),
    "approved_email": (("smtp_user", "Email address", False, r"[^@\s]+@[^@\s]+"),
                       ("smtp_host", "SMTP server, such as smtp.gmail.com", False, r"[A-Za-z0-9.-]+"),
                       ("smtp_password", "App password", True, r".+")),
    "authorized_sms": (("twilio_account_sid", "Twilio Account SID", False, r"AC[0-9a-fA-F]{32}"),
                       ("twilio_auth_token", "Twilio auth token", True, r"\S+"),
                       ("twilio_from_number", "Twilio number, such as +15550100000", False, r"\+\d{8,15}")),
}


def connect_credentials(arguments):
    """Save or remove the login for one outside notification service. This never turns a service on."""
    parser = argparse.ArgumentParser(prog="jarvis connect-credentials", description=connect_credentials.__doc__)
    parser.add_argument("service", nargs="?", choices=tuple(CONNECT_CREDENTIALS))
    parser.add_argument("--remove", action="store_true", help="delete the saved login for this service")
    args = parser.parse_args(arguments)
    if not args.service:
        for service, fields in CONNECT_CREDENTIALS.items():
            print(f"{service}: {'saved' if all(secure.has_secret(field[0]) for field in fields) else 'not saved'}")
        return 0
    if not _at_terminal():
        print("Run this command yourself in a terminal on this computer.")
        return 1
    try:
        secure.protect("check")  # Stop before asking for anything when this system cannot encrypt it.
        owner_auth.require_owner(getpass.getpass("Owner passphrase (hidden): "), "connect_credentials")
        values = {}
        for name, question, hidden, form in CONNECT_CREDENTIALS[args.service]:
            if not args.remove:
                values[name] = (getpass.getpass(f"{question} (hidden): ") if hidden else input(f"{question}: ")).strip()
                if not re.fullmatch(form, values[name]):
                    print(f"{question}: this does not have the expected form. Nothing was saved.")
                    return 1
            else:
                values[name] = ""
        secure.set_secrets(values)
        secure.audit("connect_credentials_changed", {"service": args.service, "removed": args.remove})
    except (PermissionError, OSError) as error:
        print(str(error))
        return 1
    print("Removed." if args.remove else "Saved with encryption. The service stays off until you turn it on, and each recipient needs a new live test.")
    return 0


def open_evidence(name):
    """List saved incident evidence, or show one file after the owner passphrase."""
    from . import sentinel_shield
    shield = sentinel_shield.SentinelShield()
    try:
        if not name:
            for item in shield.list_evidence():
                print(f"{item['name']}  {item['ts']}  {item['state']}  ({item['protection']})")
            return 0
        if not _at_terminal():
            print("Run this command yourself in a terminal on this computer.")
            return 1
        print(json.dumps(shield.open_evidence(name, owner_passphrase=getpass.getpass("Owner passphrase (hidden): ")), indent=2))
        return 0
    except (PermissionError, ValueError, OSError) as error:
        print(str(error))
        return 1
    finally:
        shield.close()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "collective-memory":
        from . import collective_memory
        return collective_memory.cli(argv[1:])
    if argv and argv[0] in ("route", "wellbeing", "reference-sync"):
        from . import reference_routing, wellbeing, reference_notice
        return {"route": reference_routing, "wellbeing": wellbeing,
                "reference-sync": reference_notice}[argv[0]].cli(argv[1:])
    if argv and argv[0] == "sentinel-shield":
        import json as _json
        from pathlib import Path as _Path
        from . import github_privacy, sentinel_shield
        cfg = config.load()
        sub = argv[1] if len(argv) > 1 else "status"
        if sub == "evidence":
            return open_evidence(argv[2] if len(argv) > 2 else "")
        if sub == "scan-staged":
            target = _Path(argv[2] if len(argv) > 2 else ".").resolve()
            report = github_privacy.scan_workspace_privacy(target, scan_history_commits=0)
            if report["staged_commit_blocked"]:
                print(f"[SENTINEL BLOCKED] {report['staged_finding_count']} sensitive finding(s) detected in staged changes.")
                for f in report["findings"]:
                    if f["scope"] == "staged_changes":
                        print(f"  - {f['category']} ({f['severity']}) in {f['location']}:{f['line']} [fp:{f['fingerprint']}]")
                return 1
            if not report["is_git_repo"] or report["scan_errors"]:
                print("[SENTINEL BLOCKED] The staged changes could not be read, so they were not checked.")
                return 1
            print(f"[SENTINEL OK] No sensitive staged findings in {report['workspace']}.")
            return 0
        if sub == "supply-chain":
            report = github_privacy.audit_supply_chain(config.REPO_ROOT, cfg)
            print(_json.dumps(report, indent=2))
            return 0
        shield = sentinel_shield.SentinelShield()
        try:
            print(_json.dumps(shield.dashboard_snapshot(cfg), indent=2))
        finally:
            shield.close()
        return 0
    if argv and argv[0] == "connect-credentials":
        return connect_credentials(argv[1:])
    if argv and argv[0] in ("owner-setup", "owner-change", "owner-reset", "secrets-recover"):
        return owner_command(argv[0])
    if argv and argv[0] in ("reference", "knowledge"):
        from . import reference, knowledge
        return (reference if argv[0] == "reference" else knowledge).cli(argv[1:])
    p = argparse.ArgumentParser(prog="jarvis", description="Offline personal assistant")
    p.add_argument("command", nargs="?", default="run", choices=["run", "open", "doctor", "voice-check", "briefing", "setup", "security-audit", "watchdog"])
    p.add_argument("--text", action="store_true", help="chat in the terminal instead of by voice")
    p.add_argument("--no-voice", action="store_true", help="don't use the microphone")
    p.add_argument("--mode", choices=config.MODES, help="Start in this mode")
    p.add_argument("--theme", choices=config.THEMES, help="Start with this theme")
    p.add_argument("--no-browser", action="store_true", help="don't open the HUD window")
    p.add_argument("--native", action="store_true", help="open HUD in a native desktop WebView window (requires pywebview)")
    p.add_argument("--floating", action="store_true", help="open HUD as an always-on-top compact floating assistant (requires pywebview)")
    p.add_argument("--tray", action="store_true", help="enable Windows system tray icon")
    p.add_argument("--hotkeys", action="store_true", help="enable Windows global hotkeys (Ctrl+Alt+J summon, Ctrl+Alt+Backspace kill switch)")
    p.add_argument("--profile", choices=tuple(config.PERFORMANCE_PROFILES)+("portable-2tb",), help="Save a performance profile")
    args = p.parse_args(argv)
    # Speech models load from the local cache only. The setup wizard downloads them in a
    # separate process. This replaces the setting that Jarvis.bat used to provide.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    cfg = config.load()
    if args.profile:
        cfg = config.apply_profile(cfg, args.profile)
        config.save(cfg)
    if args.mode:
        cfg["mode"] = args.mode
    if args.theme:
        cfg["theme"] = args.theme
    elif args.mode == "talk":
        cfg["theme"] = "simple"

    if args.command == "watchdog":
        return watchdog.run(cfg,args.no_voice)
    if args.command == "doctor":
        return doctor(cfg)
    if args.command == "security-audit":
        report = sentinel.audit_posture(cfg, include_nomad=True)
        print("Jarvis Sentinel Local Security Audit\n")
        for chk in report["checks"]:
            st = chk["status"].upper().replace("_", " ")
            lvl = chk.get("verification_level", "observed_runtime_state")
            print(f"  [{st}] {chk['label']} ({lvl}): {chk['detail']}")
        return 0
    if args.command == "voice-check":
        return voice_check(cfg)
    if args.command == "setup":
        return setup(cfg)
    if args.command == "briefing":
        m = Memory()
        b = Brain(cfg, m)
        text = skills.briefing(b.ctx)
        print(text)
        try:
            from .voice import Speaker
            s = Speaker(cfg)
            s.say(text)
            s.wait()
        except Exception:
            pass
        return 0
    if args.text:
        cfg["speak_replies"] = False
        app = App(cfg, use_voice=False, start_watchdog=True)
        try:
            text_chat(app)
        finally:
            app.session.mark_clean_shutdown(True)
            app.shutdown()
        return 0

    from . import hud_access
    from .webui import serve
    port = cfg.get("web_port", 8765)

    def show(url):
        if (args.native or args.floating) and platform_compat.host_info()["display"] != "headless":
            from . import native_shell
            if native_shell.launch_native_window(url, floating=bool(args.floating)):
                return True
            print("[native] pywebview not installed; falling back to default browser HUD.")
        platform_compat.open_hud_url(url)
        return False

    if args.command == "open" or not args.no_browser:
        running = hud_access.signed_in_url(port)
        if running:
            print("Jarvis is already running. Opening it.")
            show(running)
            return 0
        if args.command == "open":
            print("Jarvis is not running. Start it with: python -m jarvis")
            return 1
    app = App(cfg, use_voice=not args.no_voice and cfg.get("voice_enabled", True), start_watchdog=True)
    server = serve(app, port)
    url = f"http://127.0.0.1:{port}"
    print(f"Jarvis HUD: {url}   (Ctrl+C to quit)")
    print("Open it again with: python -m jarvis open")
    hk_mgr = None
    tray_icon = None
    if args.hotkeys:
        from . import hotkeys
        hk_mgr = hotkeys.GlobalHotkeyManager(
            on_summon=lambda: platform_compat.open_hud_url(server.open_url()),
            on_kill_switch=app.stop,
        )
        hk_mgr.start()
    if args.tray:
        from . import tray
        tray_icon = tray.SystemTrayIcon(
            on_open=lambda: platform_compat.open_hud_url(server.open_url()),
            on_stop=app.stop,
        )
        tray_icon.start()
    if os.environ.get("JARVIS_WATCHDOG_CHILD") == "1" and os.name != "nt":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        if not args.no_browser and show(server.open_url()):
            return 0
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        app.session.mark_clean_shutdown(True)
        print("Goodbye.")
    finally:
        app.shutdown()
        if hk_mgr:
            hk_mgr.stop()
        if tray_icon:
            tray_icon.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
