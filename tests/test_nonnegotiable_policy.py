import datetime as dt
import json
import sqlite3
from pathlib import Path
import pytest
from jarvis import (config, providers, hardware, platform_compat, portable, setupwizard,
                    cap_ai, scrooge, pc_health, session_state, watchdog, recovery)


@pytest.mark.parametrize("name",["qwen3:8b","deepseek-r1","glm4","chatglm","yi:6b","baichuan","internlm","minimax","kimi","moonshot","ernie","doubao","hunyuan","qwq","phi4-mini:random","someone/phi4-mini","nemotron-3.5-bolt:e4b-cloud",None])
def test_model_policy_denies_unknown(name):
    assert not providers.is_us_model(name)
    with pytest.raises(PermissionError):providers.require_us_model(name)
    with pytest.raises(PermissionError):cap_ai.verify_us_model(name)


def test_defaults_portable_allowlist():
    assert config.DEFAULTS["us_models_only"] is True
    assert config.DEFAULTS["dynamic_model_selection"] is True
    assert cap_ai.US_OPEN_MODELS == providers.US_OPEN_MODELS
    assert all(providers.is_us_model(m) for profile in setupwizard.PROFILE_DOWNLOADS.values() for m in profile["models"])
    assert portable.portable_model_bundle_plan(2000)["fits"]


@pytest.mark.parametrize("hw,expect",[
    ({"memory":{"total_gb":8,"available_gb":6},"gpus":[]},"phi4-mini"),
    ({"memory":{"total_gb":16,"available_gb":10},"gpus":[{"vram_total_gb":8,"vram_free_gb":7}]},"granite3.3:8b"),
    ({"memory":{"total_gb":32,"available_gb":26},"gpus":[],"inference_backend":{"backend":"apple_metal"}},"nemotron-3.5-lightning"),
])
def test_hardware_route(hw,expect):
    picks=providers.select_model_for_hardware(config.DEFAULTS,hw,["phi4-mini","granite3.3:8b","nemotron-3.5-lightning","qwen3:8b"],"review architecture","tuki")
    assert picks["model"]==expect
    assert picks["excluded_models"]["qwen3:8b"]=="not approved"
    assert picks["reason"]
    assert providers.select_model_for_hardware(config.DEFAULTS,{**hw,"pc_health":{"state":"thermal_pause"}},list(providers.US_OPEN_MODELS),"review architecture","tuki")["model"] is None


def test_route_fails_closed_without_installed_or_telemetry():
    assert providers.select_model_for_hardware(config.DEFAULTS,{},["phi4-mini"],"hi")["model"] is None
    assert providers.select_model_for_hardware(config.DEFAULTS,{"memory":{"total_gb":16,"available_gb":12}},[],"hi")["model"] is None


@pytest.mark.parametrize("system,arch,display", [("Windows","AMD64",None),("Darwin","arm64",None),("Darwin","x86_64",None),("Linux","x86_64","headless")])
def test_platforms(monkeypatch,system,arch,display):
    monkeypatch.setattr(platform_compat.platform,"system",lambda:system)
    monkeypatch.setattr(platform_compat.platform,"machine",lambda:arch)
    monkeypatch.delenv("DISPLAY",raising=False);monkeypatch.delenv("WAYLAND_DISPLAY",raising=False)
    assert platform_compat.host_info()["display"]==display
    assert platform_compat.host_info()["apple_silicon"]==(system=="Darwin" and arch=="arm64")
    if display=="headless":
        monkeypatch.setattr(platform_compat.webbrowser,"open",lambda _:pytest.fail("headless browser launched"))
        assert platform_compat.open_hud_url("http://127.0.0.1:8765") is False


def test_portable_launchers(tmp_path):
    result=portable.bootstrap_portable_ssd(tmp_path/"portable drive")
    assert set(result["launchers"])=={"windows","macos","linux"}
    for path in result["launchers"].values():
        text=Path(path).read_text()
        assert "JARVIS_PORTABLE_ROOT" in text and "OLLAMA_MODELS" in text
        assert str(tmp_path) not in text


def test_scrooge_local_and_lockdown(isolated_app):
    cfg,mem,_,_=isolated_app
    with pytest.raises(PermissionError):scrooge.list_ledger_entries(mem,cfg)
    cfg["domain_permissions"]={"finance":True}
    scrooge.record_ledger_entry(mem,cfg,"income",100,note="SSN 123-45-6789")
    scrooge.record_ledger_entry(mem,cfg,"expense",30,recurring=True)
    summary=scrooge.cashflow_summary(mem,cfg)
    assert summary["net_profit"]==70 and summary["tax_reserve"]==14
    assert "123-45-6789" not in scrooge.export_ledger_csv(mem,cfg)
    assert scrooge.import_budget_csv(mem,cfg,"kind,amount,category\nexpense,10,office")["imported"]==1
    order=scrooge.create_order(mem,cfg,"Print",2,2,10)
    assert order["break_even_price"]>2
    goal=scrooge.create_goal(mem,cfg,"SSD",100)
    scrooge.contribute_goal(mem,cfg,goal["id"],20)
    assert scrooge.list_goals(mem,cfg)[0]["progress_pct"]==20
    bill=scrooge.add_bill(mem,cfg,"Phone",20,1)
    assert scrooge.upcoming_bills(mem,cfg,today=dt.date(2026,12,27))[0]["overdue"]
    pid=scrooge.create_portfolio(mem,cfg,"Paper",1000)["id"]
    scrooge.simulate_trade(mem,cfg,pid,"TEST","BUY",2,10)
    scrooge.simulate_trade(mem,cfg,pid,"TEST","SELL",2,15)
    assert scrooge.portfolio_analytics(mem,cfg,pid)["realized_pnl"]==10
    cfg["lockdown"]=True
    with pytest.raises(PermissionError):scrooge.list_ledger_entries(mem,cfg)


def test_session_and_crash_breaker(isolated_app):
    cfg,mem,_,root=isolated_app
    session=session_state.SessionState(mem)
    session.mark_started()
    assert session.checkpoint(last_prompt="token=abcdef",mode="coding")
    assert not session.checkpoint(last_prompt="token=abcdef",mode="coding")
    assert "abcdef" not in (root/"session-state.json").read_text()
    second=session_state.SessionState(mem)
    assert second.mark_started()["mode"]=="coding"
    second.mark_clean_shutdown(True)
    assert (root/"watchdog.stop").exists()
    assert session_state.SessionState(mem).mark_started() is None
    policy=watchdog.RestartPolicy()
    assert [policy.next_delay(i) for i in range(6)]==[2,4,8,16,32,None]


def test_pc_health_and_wal(isolated_app):
    cfg,mem,_,root=isolated_app
    assert pc_health.evaluate_health(cfg,{})["gpu_temp_c"] is None
    assert pc_health.evaluate_health(cfg,{"gpus":[{"temperature_c":78}]})["state"]=="thermal_throttle"
    assert pc_health.evaluate_health(cfg,{"gpus":[{"temperature_c":84}]})["pause_background"]
    assert pc_health.evaluate_health(cfg,{"battery":{"percent":100,"plugged":True}})["charge_advisory"]
    assert pc_health.effective_keep_alive({"performance_profile":"low-memory"},"5m")==0
    assert mem.db.execute("PRAGMA journal_mode").fetchone()[0]=="wal"
    name=recovery.backup(mem)
    copy=sqlite3.connect(":memory:")
    copy.deserialize((root/"backups"/name).read_bytes())
    assert copy.execute("PRAGMA integrity_check").fetchone()==("ok",)
    copy.close()


def test_real_loopback_policy_boundaries(isolated_app,monkeypatch):
    import socket,urllib.request,urllib.error,re
    from jarvis.__main__ import App
    from jarvis.webui import serve
    cfg,_,_,_=isolated_app
    monkeypatch.setattr(setupwizard,"installed_ollama",lambda cfg:{"qwen3:8b":1,"granite3.3:8b":2})
    app=App(cfg,use_voice=False,start_watchdog=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
    server=serve(app,port)
    base=f"http://127.0.0.1:{port}"
    def call(path,data=None,headers=None):
        req=urllib.request.Request(base+path,data=json.dumps(data).encode() if data is not None else None,headers={"Content-Type":"application/json",**(headers or {})})
        try:
            with urllib.request.urlopen(req,timeout=5) as resp:return resp.status,json.loads(resp.read())
        except urllib.error.HTTPError as exc:return exc.code,json.loads(exc.read())
    try:
        assert call("/api/health")== (200,{"ok":True,"service":"jarvis"})
        assert call("/api/health",headers={"Host":"other.invalid"})[0]==403
        assert call("/api/health",headers={"Origin":"https://other.invalid"})[0]==403
        assert watchdog.probe(base,"/api/health",cfg)
        assert not watchdog.probe("http://example.invalid:80","/api/health",cfg)
        for path in ("/api/scrooge","/api/session","/api/pc-health"):
            assert call(path)[0]==403
            assert call(path,{"action":"unknown"})[0]==403
        html=urllib.request.urlopen(server.open_url(),timeout=5).read().decode()
        token=re.search(r'const KEY = "([^"]+)"',html).group(1)
        auth={"X-Jarvis-Key":token,"Origin":base}
        assert call("/api/wellbeing",{"card":"grounding","consent":True})[0]==403
        assert call("/api/wellbeing",{"card":"grounding","consent":False},auth)[0]==403
        assert call("/api/wellbeing",{"card":"appointment","consent":True},auth)[0]==200
        assert call("/api/wellbeing",{"card":"appointment","consent":"yes"},auth)[0]==400
        assert call("/api/wellbeing",{"card":"appointment","consent":True,"text":"unexpected"},auth)[0]==400
        assert not app.cfg.get("domain_permissions",{}).get("health")
        app.cfg["lockdown"]=True
        assert call("/api/wellbeing",{"card":"grounding","consent":True},auth)[0]==403
        assert "988" in call("/api/wellbeing",{"card":"crisis","consent":False},auth)[1]["text"]
        app.cfg["lockdown"]=False
        assert call("/api/scrooge",headers=auth)==(200,{"enabled":False})
        assert call("/api/scrooge",{"action":"enable"},auth)[0]==200
        assert call("/api/scrooge",{"action":"record_ledger_entry","args":{"kind":"income","amount":5}},auth)[0]==200
        assert call("/api/scrooge",headers=auth)[1]["cashflow"]["income"]==5
        assert call("/api/session",{"action":"checkpoint","workspace_tab":"scrooge-panel"},auth)[0]==200
        assert call("/api/pc-health",headers=auth)[0]==200
        assert call("/api/models",headers=auth)[1]["models"]==[{"name":"granite3.3:8b","disk_bytes":2}]
        assert call("/api/models",{"role":"model","name":"qwen3:8b"},auth)[0]!=200
    finally:
        server.shutdown();server.server_close();app.shutdown();app.memory.db.close()


def test_brain_denies_unapproved_before_network(isolated_app,monkeypatch):
    from jarvis.brain import Brain,OllamaError
    from jarvis import net
    cfg,mem,_,_=isolated_app
    monkeypatch.setattr(net,"urlopen",lambda *a,**k:pytest.fail("Prohibited model invoked"))
    brain=Brain(cfg,mem)
    cfg["us_models_only"]=False
    with pytest.raises(OllamaError):brain._post("/api/chat",{"model":"qwen3:8b"})


def test_scrooge_paper_lab(isolated_app):
    cfg,mem,_,_=isolated_app
    cfg["domain_permissions"]={"finance":True}
    pid=scrooge.create_portfolio(mem,cfg,"paper",1000)["id"]
    # The synthetic marker cannot accidentally occur in a random hexadecimal record ID.
    secret = "fixture-secret-redaction-marker"
    scrooge.add_trade_journal(mem,cfg,pid,"token="+secret,"risk note","outcome")
    journal = scrooge.list_trade_journal(mem,cfg,pid)
    assert secret not in str(journal)
    assert journal[0]["thesis"] == "token=[removed]"
    assert journal[0]["risk"] == "risk note" and journal[0]["outcome"] == "outcome"
    scrooge.upsert_watchlist(mem,cfg,"TEST",10,15)
    assert scrooge.list_watchlist(mem,cfg)[0]["symbol"]=="TEST"
    scrooge.remove_watchlist(mem,cfg,"TEST")
    assert not scrooge.list_watchlist(mem,cfg)
    assert scrooge.calculate_position_size(1000,1,10,8)["quantity"]==5
    csv="date,close\n"+"\n".join(f"2026-12-{i:02d},{10+i}" for i in range(1,28))
    result=scrooge.backtest_sma_csv(mem,cfg,csv,short=2,long=4)
    assert result["simulated"] and result["final_equity"]>10000
    with pytest.raises(ValueError):scrooge.record_ledger_entry(mem,cfg,"income",float("nan"))
    with pytest.raises(PermissionError):scrooge.add_trade_journal(mem,cfg,pid,"connect bank")


def test_health_unload_and_maintenance(isolated_app,monkeypatch):
    import io
    from jarvis import net
    cfg,mem,_,root=isolated_app
    requests=[]
    def fake(req,cfg,**kw):
        requests.append((req.full_url,req.data,kw))
        return io.BytesIO(b'{"models":[{"name":"phi4-mini:latest"}]}' if req.full_url.endswith("/api/ps") else b'{}')
    monkeypatch.setattr(net,"urlopen",fake)
    assert pc_health.unload_ollama_models(cfg)["unloaded"]==["phi4-mini:latest"]
    assert json.loads(requests[1][1])["keep_alive"]==0 and not requests[1][2]["allow_redirects"]
    with pytest.raises(ValueError):
        pc_health.unload_ollama_models({**cfg,"ollama_url":"http://example.invalid:11434"})
    assert len(requests)==2
    for i in range(3):recovery.backup(mem)
    cfg["pc_health_max_backups"]=1
    cfg["pc_health_max_audit_mb"]=1
    (root/"actions.log").write_text("x"*(1024*1024+1))
    result=pc_health.enforce_ssd_hygiene(cfg)
    assert len(result["backups_removed"])==2 and result["audit_rotated"]
    assert (root/"actions.log.1").is_file()


def test_watchdog_active_hours_and_kill(isolated_app,tmp_path):
    cfg,_,_,_=isolated_app
    cfg.update(pc_health_respect_active_hours=True,pc_health_active_hours=[22,6],arbiter_data_dir=str(tmp_path))
    assert pc_health.active_now(cfg,23) and pc_health.active_now(cfg,3)
    assert not pc_health.active_now(cfg,12)
    flag=tmp_path/"KILL"
    flag.write_text("owner stop")
    assert watchdog.arbiter_stopped(cfg)
    assert flag.read_text()=="owner stop"
