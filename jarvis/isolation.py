"""OS-level network isolation, telemetry suppression, and restricted research boundary.

Provides:
- Hardened offline environment variables for local AI inference processes
  (loopback-only binding, zero telemetry, zero automatic updates/cloud pulls).
- Non-mutating Windows Firewall rule specification generator and read-only
  auditor (`netsh advfirewall firewall`) for blocking non-loopback outbound
  traffic from inference binaries. Permanent host firewall changes always
  require explicit owner/administrator approval.
- Separate restricted environment builder for explicitly authorized web research.
"""
from __future__ import annotations

import ipaddress
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import secure

FIREWALL_RULE_PREFIX = "Jarvis-Isolate-"
TELEMETRY_ENV_OVERRIDES = {
    "OLLAMA_NO_CLOUD": "1",
    "OLLAMA_FLASH_ATTENTION": "1",
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
    "ANONYMIZED_TELEMETRY": "false",
    "SCARF_NO_ANALYTICS": "true",
    "PIP_DISABLE_PIP_VERSION_CHECK": "1",
}
_PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def is_loopback_endpoint(url: str) -> bool:
    """Return True only when URL is HTTP/HTTPS on numeric loopback (127.0.0.1 or ::1)."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def verify_inference_isolation(cfg: dict) -> dict[str, Any]:
    """Fail-closed check that active inference endpoints are loopback-only when isolation is enabled."""
    require_isolation = bool(cfg.get("inference_network_isolation", True))
    endpoints = {
        "ollama_url": cfg.get("ollama_url", "http://127.0.0.1:11434"),
        "lmstudio_url": cfg.get("lmstudio_url", "http://127.0.0.1:1234"),
        "local_chat_url": cfg.get("local_chat_url", "http://127.0.0.1:8081"),
    }
    violations = [k for k, v in endpoints.items() if v and not is_loopback_endpoint(v)]
    if require_isolation and violations:
        secure.audit("inference_isolation_failed", {"violations": violations})
        raise PermissionError(
            f"Inference network isolation requires loopback endpoints; non-loopback configured: {', '.join(violations)}"
        )
    return {
        "isolated": not violations,
        "require_isolation": require_isolation,
        "violations": violations,
        "telemetry_disabled": bool(cfg.get("disable_telemetry", True)),
        "cloud_fallback_disabled": str(cfg.get("privacy_mode", "local")).lower() == "local"
        or not bool(cfg.get("allow_cloud_provider", False)),
    }


def inference_process_env(cfg: dict, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a sanitized environment for local inference processes with telemetry and proxies stripped."""
    verify_inference_isolation(cfg)
    env = dict(os.environ if base_env is None else base_env)
    for var in _PROXY_VARS:
        env.pop(var, None)
    env.update(TELEMETRY_ENV_OVERRIDES)
    ollama_url = urlparse(cfg.get("ollama_url", "http://127.0.0.1:11434"))
    host = ollama_url.hostname or "127.0.0.1"
    port = ollama_url.port or 11434
    env["OLLAMA_HOST"] = f"{host}:{port}"
    if cfg.get("portable_mode") and cfg.get("models_dir"):
        env["OLLAMA_MODELS"] = str(cfg["models_dir"])
    return env


def firewall_rule_specs(binary_paths: list[str | Path]) -> list[dict[str, Any]]:
    """Generate deterministic Windows Firewall outbound-block rule specs (non-mutating preview)."""
    specs = []
    for idx, raw in enumerate(binary_paths, start=1):
        exe = Path(raw)
        rule_name = f"{FIREWALL_RULE_PREFIX}{idx}-{exe.stem}"
        cmd = [
            "netsh", "advfirewall", "firewall", "add", "rule",
            f"name={rule_name}",
            "dir=out",
            "action=block",
            f"program={str(exe)}",
            "remoteip=0.0.0.0-126.255.255.255,128.0.0.0-255.255.255.255",
            "enable=yes",
            "profile=any",
        ]
        specs.append({
            "rule_name": rule_name,
            "program": str(exe),
            "exists_on_disk": exe.is_file(),
            "command": cmd,
            "command_preview": " ".join(f'"{c}"' if " " in c else c for c in cmd),
        })
    return specs


def audit_windows_firewall(rule_prefix: str = FIREWALL_RULE_PREFIX) -> dict[str, Any]:
    """Read-only inspection of whether Jarvis outbound isolation firewall rules are active."""
    if os.name != "nt":
        return {"supported": False, "active": False, "rules": [], "detail": "Windows Firewall check only applies on Windows."}
    netsh = shutil.which("netsh")
    if not netsh:
        return {"supported": False, "active": False, "rules": [], "detail": "netsh.exe not found on PATH."}
    try:
        res = subprocess.run(
            [netsh, "advfirewall", "firewall", "show", "rule", "name=all", "dir=out"],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        matched = []
        for line in (res.stdout or "").splitlines():
            if line.strip().lower().startswith("rule name:"):
                name = line.split(":", 1)[1].strip()
                if name.startswith(rule_prefix):
                    matched.append(name)
        return {
            "supported": True,
            "active": bool(matched),
            "rules": matched,
            "detail": f"{len(matched)} isolation rule(s) active." if matched else "No Jarvis-Isolate outbound rules installed (requires admin approval).",
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"supported": True, "active": False, "rules": [], "detail": str(exc)[:160]}


def research_subprocess_env(cfg: dict, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a restricted environment for a separate, explicitly authorized web-research process."""
    if cfg.get("lockdown"):
        raise PermissionError("Web research process is blocked during Lockdown.")
    if not cfg.get("allow_internet_tools"):
        raise PermissionError("Web research process requires allow_internet_tools=True.")
    env = dict(os.environ if base_env is None else base_env)
    # Strip local inference and secret environment variables from the research subprocess
    for key in list(env):
        if key.startswith(("JARVIS_", "OLLAMA_", "OPENAI_", "ANTHROPIC_", "GEMINI_")):
            env.pop(key, None)
    env["DO_NOT_TRACK"] = "1"
    env["JARVIS_RESEARCH_ISOLATED"] = "1"
    return env
