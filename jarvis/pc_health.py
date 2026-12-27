"""Measured hardware health, conservative throttling and bounded maintenance."""
import datetime as dt
import json
import urllib.request
from pathlib import Path
from . import config, net, recovery, telemetry, secure


def active_now(cfg, hour=None):
    if not cfg.get("pc_health_respect_active_hours", False):
        return True
    start, end = cfg.get("pc_health_active_hours", [7, 23])
    hour = dt.datetime.now().hour if hour is None else hour
    return start <= hour < end if start < end else hour >= start or hour < end


def evaluate_health(cfg, snapshot=None):
    snap = telemetry.snapshot(include_processes=False, record_history=False) if snapshot is None else snapshot
    temps = [g["temperature_c"] for g in snap.get("gpus", []) if isinstance(g.get("temperature_c"), (int,float))]
    temp = max(temps, default=None)
    battery = snap.get("battery") or {}
    cpu = (snap.get("cpu") or {}).get("percent")
    state = "optimal"
    if cfg.get("pc_health_enabled", True):
        if temp is not None and temp >= cfg.get("pc_health_gpu_temp_pause_c",84):
            state = "thermal_pause"
        elif temp is not None and temp >= cfg.get("pc_health_gpu_temp_warn_c",78):
            state = "thermal_throttle"
        elif not active_now(cfg):
            state = "resting"
        elif battery.get("plugged") is False or cfg.get("pc_health_profile") == "eco" or (cpu is not None and cpu >= cfg.get("pc_health_cpu_high_pct",88)):
            state = "eco"
    return {"state":state, "gpu_temp_c":temp, "cpu_percent":cpu, "battery":snap.get("battery"),
            "sensors_available":{"gpu_temp":temp is not None,"cpu":cpu is not None,"battery":bool(battery)},
            "pause_background":state in ("thermal_pause","resting") or battery.get("plugged") is False and (battery.get("percent") or 0) <= cfg.get("pc_health_battery_eco_pct",40),
            "charge_advisory":"Consider an 80% battery charge limit if supported." if battery.get("plugged") is True and battery.get("percent")==100 else None,
            "restart_recommendation_hours":cfg.get("pc_health_scheduled_restart_hours",168)}


def effective_keep_alive(cfg, requested):
    if requested == 0 or cfg.get("performance_profile") == "low-memory":
        return 0
    if cfg.get("pc_health_enabled",True):
        return f"{max(1,min(60,int(cfg.get('pc_health_idle_unload_minutes',5))))}m"
    return requested


def unload_ollama_models(cfg):
    base = net.local_image_endpoint(cfg.get("ollama_url",""))
    if not base:
        raise ValueError("Ollama must use numeric loopback")
    def request(path,payload=None):
        req=urllib.request.Request(base+path,data=json.dumps(payload).encode() if payload is not None else None,headers={"Content-Type":"application/json"})
        with net.urlopen(req,cfg,timeout=5,purpose="ollama",allow_redirects=False,bypass_proxy=True) as response:
            return json.loads(response.read(1000000))
    unloaded=[]
    for row in request("/api/ps").get("models",[]):
        name=row.get("name") or row.get("model")
        if isinstance(name,str) and name:
            request("/api/generate",{"model":name,"keep_alive":0,"stream":False})
            unloaded.append(name)
    return {"unloaded":unloaded}


def enforce_ssd_hygiene(cfg):
    removed=recovery.prune_backups(max(1,min(100,int(cfg.get("pc_health_max_backups",10)))))
    log=secure.AUDIT_PATH
    rotated=False
    with secure._lock:
        if log.is_file() and not log.is_symlink() and log.stat().st_size > max(1,int(cfg.get("pc_health_max_audit_mb",10)))*1024**2:
            log.replace(log.with_name("actions.log.1"))
            rotated=True
    return {"backups_removed":removed,"audit_rotated":rotated}
