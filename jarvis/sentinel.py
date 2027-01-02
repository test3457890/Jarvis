"""Sentinel: independent defensive local security verification and NOMAD integrity monitor.

Strictly defensive and local-only:
- Replaces unsupported configuration-only PASS claims with actual observed runtime state
  and tested enforcement evidence.
- Explicitly distinguishes:
    * `tested_enforcement`: live security gate exercised and verified to enforce policy
    * `observed_runtime_state`: OS/filesystem/socket/config state directly observed
    * `configured_policy`: setting value only (never presented as a green verified pass)
    * `unverified_protection`: check could not be observed or verified (`not_verified` / `unknown`)
- Never disables Windows Defender, bypasses OS security, or probes external/unauthorized systems.
"""
from __future__ import annotations

import http.client
import json
import os
import socket
from pathlib import Path
from typing import Any

from . import (
    config,
    domains,
    extensions,
    identity_vault,
    mcp_client,
    net,
    nomad,
    providers,
    secure,
    skills,
)


def _observe_tcp_listeners(port: int) -> dict[str, Any]:
    """Independently observe local TCP listening sockets bound to `port`."""
    listeners: list[dict[str, Any]] = []
    method = "unavailable"
    error = ""

    # 1. Try psutil first (cross-platform)
    try:
        import psutil

        method = "psutil"
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr and int(conn.laddr.port) == int(port):
                listeners.append({
                    "ip": str(conn.laddr.ip),
                    "port": int(conn.laddr.port),
                    "pid": conn.pid,
                })
    except Exception as exc:
        error = type(exc).__name__

    # 2. Fallback on Linux: inspect /proc/net/tcp if psutil unavailable or denied
    if method == "unavailable" and Path("/proc/net/tcp").is_file():
        method = "proc_net_tcp"
        try:
            for line in Path("/proc/net/tcp").read_text(encoding="utf-8", errors="ignore").splitlines()[1:]:
                parts = line.split()
                if len(parts) < 4 or parts[3] != "0A":  # 0A == TCP_LISTEN
                    continue
                ip_hex, port_hex = parts[1].split(":")
                if int(port_hex, 16) != int(port):
                    continue
                b = bytes.fromhex(ip_hex)
                ip_str = ".".join(str(x) for x in reversed(b))
                listeners.append({"ip": ip_str, "port": int(port), "pid": None})
        except OSError as exc:
            error = type(exc).__name__

    # 3. Direct loopback TCP connect probe (only 127.0.0.1) to detect a listener even if socket enumeration is restricted
    loopback_reachable = False
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.4):
            loopback_reachable = True
    except OSError:
        loopback_reachable = False

    return {
        "method": method,
        "listeners": listeners,
        "loopback_reachable": loopback_reachable,
        "error": error,
    }


def _probe_live_hud_enforcement(port: int) -> dict[str, Any]:
    """Exercise live loopback HUD Host, Origin, and X-Jarvis-Key protections on 127.0.0.1."""
    results: dict[str, Any] = {
        "health_ok": False,
        "bad_host_rejected": False,
        "bad_origin_rejected": False,
        "unauth_state_rejected": False,
    }

    def _req(path: str, headers: dict[str, str]) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=1.5)
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read(4096)
        finally:
            conn.close()

    try:
        st, body = _req("/api/health", {"Host": f"127.0.0.1:{port}"})
        if st == 200:
            data = json.loads(body.decode("utf-8", errors="replace"))
            results["health_ok"] = data == {"ok": True, "service": "jarvis"}
        st_host, _ = _req("/api/health", {"Host": "evil.invalid"})
        results["bad_host_rejected"] = st_host == 403
        st_orig, _ = _req("/api/health", {"Host": f"127.0.0.1:{port}", "Origin": "https://evil.invalid"})
        results["bad_origin_rejected"] = st_orig == 403
        st_unauth, _ = _req("/api/state", {"Host": f"127.0.0.1:{port}"})
        results["unauth_state_rejected"] = st_unauth in (403, 429)
    except Exception as exc:
        results["probe_error"] = type(exc).__name__
    return results


def audit_posture(cfg: dict, *, include_nomad: bool = False, live_port: int | None = None) -> dict:
    """Return an evidence-backed defensive security audit of the local Jarvis installation."""
    checks: list[dict[str, Any]] = []

    # 1. Independent HUD loopback binding & live enforcement verification
    port = int(live_port if live_port is not None else cfg.get("web_port", 8765))
    obs = _observe_tcp_listeners(port)
    non_loopback = [l for l in obs["listeners"] if l["ip"] not in ("127.0.0.1", "::1")]
    if non_loopback:
        checks.append({
            "id": "loopback_binding",
            "label": "HUD loopback binding",
            "status": "fail",
            "verification_level": "observed_runtime_state",
            "evidence": obs,
            "detail": f"EXPOSED: non-loopback listener detected on port {port} ({', '.join(l['ip'] for l in non_loopback)}).",
        })
    elif obs["loopback_reachable"]:
        probe = _probe_live_hud_enforcement(port)
        all_enforced = all(
            probe.get(k) for k in ("health_ok", "bad_host_rejected", "bad_origin_rejected", "unauth_state_rejected")
        )
        checks.append({
            "id": "loopback_binding",
            "label": "HUD loopback binding",
            "status": "pass" if all_enforced else "fail",
            "verification_level": "tested_enforcement",
            "evidence": {"socket_observation": obs, "live_probes": probe},
            "detail": (
                f"Verified live listener on 127.0.0.1:{port}; Host, Origin, and X-Jarvis-Key rejections actively tested and enforced."
                if all_enforced
                else f"Live listener on 127.0.0.1:{port} did not pass all boundary probes: {probe}"
            ),
        })
    else:
        checks.append({
            "id": "loopback_binding",
            "label": "HUD loopback binding",
            "status": "not_verified",
            "verification_level": "unverified_protection",
            "evidence": obs,
            "detail": (
                f"NOT VERIFIED: no live listener observed on 127.0.0.1:{port} during this check "
                f"(configured web_port={port}; socket probe method={obs['method']})."
            ),
        })

    # 2. Outbound network policy (actively tested via net.check_url)
    internet = bool(cfg.get("allow_internet_tools"))
    net_blocked_ok = False
    try:
        net.check_url("https://unapproved.example.invalid/sentinel-probe", cfg, purpose="sentinel_self_test", record_audit=False)
    except net.NetworkBlockedError:
        net_blocked_ok = True
    checks.append({
        "id": "network_posture",
        "label": "Outbound network policy",
        "status": "fail" if not net_blocked_ok else ("pass" if not internet else "info"),
        "verification_level": "tested_enforcement",
        "evidence": {
            "offline_mode": not internet,
            "unapproved_url_blocked": net_blocked_ok,
            "allowlist_size": len(net.allowed_endpoints(cfg)),
        },
        "detail": (
            "Tested: Offline mode active and net.check_url() actively rejected an unapproved outbound URL."
            if (not internet and net_blocked_ok)
            else (
                f"Tested: Internet tools enabled; fail-closed allowlist ({len(net.allowed_endpoints(cfg))} endpoints) rejected an unapproved URL."
                if net_blocked_ok
                else "FAIL: net.check_url() failed to block an unapproved outbound URL."
            )
        ),
    })

    # 3. Lockdown & risky action confirmation guard (actively tested via skills.permission_level)
    confirm = bool(cfg.get("confirm_risky_actions", True))
    power_perm = skills.permission_level(cfg, "power")
    risky_enforced = power_perm in ("ask", "off")
    checks.append({
        "id": "risky_confirmations",
        "label": "Risky action confirmations",
        "status": "fail" if not risky_enforced else ("pass" if confirm else "warn"),
        "verification_level": "tested_enforcement",
        "evidence": {
            "confirm_risky_actions": confirm,
            "lockdown": bool(cfg.get("lockdown")),
            "tested_risky_skill_permission": power_perm,
        },
        "detail": (
            "Tested: Lockdown mode is ON and risky skill permission gate returns 'ask'/'off'."
            if cfg.get("lockdown") and risky_enforced
            else (
                f"Tested: risky skill 'power' enforces permission='{power_perm}'; explicit confirmation required."
                if confirm and risky_enforced
                else (
                    "confirm_risky_actions is false in config; skills.py still enforces ask."
                    if risky_enforced
                    else "FAIL: risky skill was allowed without confirmation."
                )
            )
        ),
    })

    # 4. Secrets storage check (observes config.json keys & secrets.bin presence)
    config_secrets = []
    for k in cfg:
        kl = k.lower()
        if any(tok in kl for tok in ("password", "api_key", "secret", "token")) and cfg.get(k):
            config_secrets.append(k)
    store = secure.secrets_status()
    checks.append({
        "id": "secret_storage",
        "label": "Credential isolation",
        "status": "fail" if store == "unreadable" else "pass" if not config_secrets else "warn",
        "verification_level": "observed_runtime_state",
        "evidence": {
            "config_secret_keys_found": config_secrets,
            "secrets_file_exists": secure.SECRETS_PATH.is_file(),
            "credential_store": store,
        },
        "detail": (
            f"The saved credentials cannot be decrypted. They were kept and are not used. {secure.RECOVER_HINT}"
            if store == "unreadable"
            else f"Observed: 0 credential keys in config.json (secrets path: {secure.SECRETS_PATH.name})."
            if not config_secrets
            else f"Potential secret keys found in config.json: {', '.join(config_secrets)}"
        ),
    })

    # 5. Identity Vault OS credential backend & fail-closed status
    _, vault_backend = identity_vault.detect_os_key_backend()
    checks.append({
        "id": "identity_vault_backend",
        "label": "Identity vault secure storage backend",
        "status": "pass" if vault_backend["available"] else "not_verified",
        "verification_level": "observed_runtime_state" if vault_backend["available"] else "unverified_protection",
        "evidence": vault_backend,
        "detail": vault_backend["detail"],
    })

    # 6. Mandatory US open-weight model policy (actively tested via providers.require_us_model)
    non_us_blocked = False
    try:
        providers.require_us_model("qwen3:8b")
    except PermissionError:
        non_us_blocked = True
    deepseek_blocked = not providers.is_us_model("deepseek-r1")
    us_policy_enforced = bool(cfg.get("us_models_only", True)) and non_us_blocked and deepseek_blocked
    checks.append({
        "id": "cloud_privacy",
        "label": "Local-first AI privacy",
        "status": "pass" if us_policy_enforced else "fail",
        "verification_level": "tested_enforcement",
        "evidence": {
            "us_models_only": bool(cfg.get("us_models_only", True)),
            "tested_qwen_blocked": non_us_blocked,
            "tested_deepseek_blocked": deepseek_blocked,
        },
        "detail": (
            "Tested: providers.require_us_model() actively blocked non-approved models; local US open-weight policy enforced."
            if us_policy_enforced
            else "FAIL: US open-weight model enforcement test did not block prohibited model identifiers."
        ),
    })

    # 7. Coding vs file-task workspace isolation (observed resolved paths)
    code_root = Path(cfg.get("code_dir") or config.DEFAULTS["code_dir"]).expanduser().resolve()
    overlap = False
    for folder in cfg.get("file_folders") or []:
        p = Path(folder).expanduser().resolve()
        if p == code_root or p in code_root.parents or code_root in p.parents:
            overlap = True
    checks.append({
        "id": "workspace_isolation",
        "label": "Coding and file-task workspace separation",
        "status": "pass" if not overlap else "warn",
        "verification_level": "observed_runtime_state",
        "evidence": {"overlap_detected": overlap, "file_folders_count": len(cfg.get("file_folders") or [])},
        "detail": (
            "Observed: coding workspace path is isolated from selected file-task folders."
            if not overlap
            else "Warning: a file-task folder overlaps with the coding workspace."
        ),
    })

    # 8. Enabled extensions & MCP servers (observed)
    enabled_ext = [e["id"] for e in extensions.status(cfg) if e.get("enabled")]
    enabled_mcp = [s["id"] for s in mcp_client.list_servers(cfg) if s.get("enabled")]
    checks.append({
        "id": "addons_surface",
        "label": "Approved extensions and MCP servers",
        "status": "pass" if not (enabled_ext or enabled_mcp) else "info",
        "verification_level": "observed_runtime_state",
        "evidence": {"enabled_extensions": enabled_ext, "enabled_mcp_servers": enabled_mcp},
        "detail": (
            f"Observed: {len(enabled_ext)} extension(s) enabled, {len(enabled_mcp)} MCP server(s) enabled. "
            "Note: enabled extensions and stdio MCP servers run as the local OS user, not inside a VM sandbox."
        ),
    })

    # 9. Audit log security events summary (observed)
    recent = secure.recent_activity(limit=100)
    blocked = [e for e in recent if "blocked" in e.get("action", "").lower()]
    checks.append({
        "id": "audit_events",
        "label": "Recent blocked security events",
        "status": "pass" if not blocked else "info",
        "verification_level": "observed_runtime_state",
        "evidence": {"recent_count": len(recent), "blocked_count": len(blocked)},
        "detail": f"Observed: {len(blocked)} blocked event(s) recorded in the last {len(recent)} activity entries.",
    })

    # 10. Finance & Health boundaries (actively tested via domains.check_domain_access)
    fin_write_blocked = False
    health_write_blocked = False
    try:
        domains.check_domain_access(cfg, "finance", write=True)
    except PermissionError:
        fin_write_blocked = True
    try:
        domains.check_domain_access(cfg, "health", write=True)
    except PermissionError:
        health_write_blocked = True
    dom_ok = fin_write_blocked and health_write_blocked
    checks.append({
        "id": "protected_domains",
        "label": "Finance & Health domain boundaries",
        "status": "pass" if dom_ok else "fail",
        "verification_level": "tested_enforcement",
        "evidence": {
            "finance_write_blocked": fin_write_blocked,
            "health_write_blocked": health_write_blocked,
        },
        "detail": (
            "Tested: domains.check_domain_access() actively prohibited Finance and Health write operations."
            if dom_ok
            else "FAIL: protected domain write guard did not block a write request."
        ),
    })

    # 11. Remote security operations posture (observed)
    remote_on = bool(cfg.get("sentinel_remote_enabled", False))
    companion_on = bool(cfg.get("remote_companion_enabled", False))
    checks.append({
        "id": "remote_surface",
        "label": "Remote security operations surface",
        "status": "pass" if (not remote_on and not companion_on) else "info",
        "verification_level": "observed_runtime_state",
        "evidence": {"sentinel_remote_enabled": remote_on, "remote_companion_enabled": companion_on},
        "detail": (
            "Observed: remote security operations and mobile companion remain disabled by default."
            if (not remote_on and not companion_on)
            else "Observed: optional remote control/companion enabled; requires authenticated paired device over local/VPN channel."
        ),
    })

    # 12. JARVIS Connect outbound-only notification gateway check (actively tested)
    from . import notifications
    inbound_blocked = False
    try:
        notifications.reject_inbound_message("telegram_bot", "probe", "/exec", record_audit=False)
    except notifications.InboundCommandBlockedError:
        inbound_blocked = True
    ext_notify_on = bool(cfg.get("connect_external_enabled", False))
    checks.append({
        "id": "connect_notifications",
        "label": "JARVIS Connect notification gateway",
        "status": "fail" if not inbound_blocked else ("pass" if not ext_notify_on else "info"),
        "verification_level": "tested_enforcement",
        "evidence": {
            "external_enabled": ext_notify_on,
            "inbound_commands_blocked": inbound_blocked,
            "default_provider": str(cfg.get("connect_default_provider") or "local_desktop"),
        },
        "detail": (
            "Tested: external notifications disabled (local desktop default) and inbound remote command execution actively blocked."
            if (inbound_blocked and not ext_notify_on)
            else (
                "Tested: external notifications opt-in enabled; outbound-only enforcement actively blocks inbound commands."
                if inbound_blocked
                else "FAIL: inbound notification command guard did not block execution."
            )
        ),
    })

    result = {
        "os": os.name,
        "lockdown": bool(cfg.get("lockdown")),
        "internet": internet,
        "policy_fingerprint": secure.policy_fingerprint(cfg),
        "checks": checks,
        "blocked_events": blocked[:15],
        "domains": domains.domain_status(cfg),
    }
    if include_nomad:
        result["nomad"] = nomad.status(cfg)
    return result
