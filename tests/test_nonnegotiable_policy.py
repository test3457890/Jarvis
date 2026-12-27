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
