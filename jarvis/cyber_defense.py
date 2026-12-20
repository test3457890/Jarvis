"""TUKI Defensive Cybersecurity Partner & PC-Security-Toolkit Bridge.

Strictly defensive, read-only local diagnostics and triage:
- Ingests exported PC-Security-Toolkit JSON reports, redacts sensitive details,
  prioritizes findings, and maps them to MITRE ATT&CK / NIST CSF controls.
- Audits local listening ports (loopback vs wildcard exposure) via psutil.
- Scans text/configs for leaked credentials or suspicious command patterns.
- Triages Windows Event / firewall / connection log lines for anomalies.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import secure
from .skills import skill

_SEVERITY_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}

_FRAMEWORK_MAP: tuple[tuple[re.Pattern[str], dict[str, str]], ...] = (
    (
        re.compile(r"firewall|port|rdp|smb|winrm|listening", re.I),
        {"mitre": "T1021 (Remote Services)", "nist": "PR.AC-5 (Network Integrity)", "action": "Restrict listening port to loopback or block inbound via Windows Firewall."},
    ),
    (
        re.compile(r"defender|antivirus|tamper|edr|realtime", re.I),
        {"mitre": "T1562.001 (Impair Defenses)", "nist": "DE.CM-4 (Malicious Code Detection)", "action": "Verify Microsoft Defender real-time protection and tamper protection are enabled."},
    ),
    (
        re.compile(r"bitlocker|encrypt|tpm|credential|password|token|secret", re.I),
        {"mitre": "T1552 (Unsecured Credentials)", "nist": "PR.DS-1 (Data-at-Rest Protection)", "action": "Enable BitLocker/DPAPI protection and rotate any exposed credentials."},
    ),
    (
        re.compile(r"uac|privilege|admin|sudo|scheduled\s*task|persistence|startup", re.I),
        {"mitre": "T1053 / T1547 (Persistence & Privilege)", "nist": "PR.AC-4 (Least Privilege)", "action": "Review startup/scheduled tasks and enforce standard-user day-to-day execution."},
    ),
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("Generic Secret Assignment", re.compile(r"(?i)\b(?:api[_-]?key|secret|token|password)\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+=]{12,}")),
)

_LOG_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("Failed Logon (4625)", "T1110 (Brute Force)", re.compile(r"\b4625\b|failed\s+logon|authentication\s+failure", re.I)),
    ("Special Privileges Assigned (4672)", "T1078 (Valid Accounts)", re.compile(r"\b4672\b|special\s+privileges", re.I)),
    ("New Service Installed (7045)", "T1543.003 (Windows Service)", re.compile(r"\b7045\b|service\s+was\s+installed", re.I)),
    ("Encoded PowerShell", "T1059.001 (PowerShell)", re.compile(r"powershell[^\n]*(?:-enc\b|-encodedcommand\b)", re.I)),
    ("Firewall Block / Drop", "Network Telemetry", re.compile(r"\b(?:BLOCK|DROP|DENY)\b", re.I)),
)


def _map_finding(text: str) -> dict[str, str]:
    for pat, mapping in _FRAMEWORK_MAP:
        if pat.search(text):
            return dict(mapping)
    return {
        "mitre": "T1082 (System Information Discovery)",
        "nist": "ID.RA-1 (Asset Vulnerabilities)",
        "action": "Review finding details in PC-Security-Toolkit Owner Mode before applying any fix.",
    }


def ingest_pcst_report(source: str | Path | dict[str, Any]) -> dict[str, Any]:
    """Parse and prioritize an exported PC-Security-Toolkit JSON report."""
    if isinstance(source, (str, Path)):
        data = json.loads(Path(source).read_text(encoding="utf-8", errors="replace"))
    elif isinstance(source, dict):
        data = source
    else:
        raise TypeError("source must be a file path or parsed dict")

    raw_findings = data.get("findings") or data.get("checks") or data.get("results") or []
    prioritized: list[dict[str, Any]] = []
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        sev = str(item.get("severity") or item.get("risk") or "info").strip().lower()
        status = str(item.get("status") or "").strip().lower()
        if status in ("pass", "ok", "clean"):
            continue
        title = secure.redact(str(item.get("title") or item.get("name") or item.get("id") or "Unnamed finding"))
        detail = secure.redact(str(item.get("detail") or item.get("summary") or item.get("message") or ""))
        mapping = _map_finding(f"{title} {detail}")
        prioritized.append({
            "severity": sev,
            "score": _SEVERITY_ORDER.get(sev, 0),
            "title": title[:160],
            "detail": detail[:300],
            **mapping,
        })

    prioritized.sort(key=lambda x: x["score"], reverse=True)
    return {
        "toolkit": str(data.get("toolkit") or "PC-Security-Toolkit"),
        "mode": str(data.get("mode") or "guest"),
        "total_actionable": len(prioritized),
        "critical_or_high": sum(1 for f in prioritized if f["score"] >= 3),
        "findings": prioritized,
    }


def audit_local_listening_ports() -> dict[str, Any]:
    """Read-only audit of local TCP listening sockets (loopback vs wildcard exposure)."""
    exposed: list[dict[str, Any]] = []
    loopback: list[dict[str, Any]] = []
    try:
        import psutil
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                continue
            ip = conn.laddr.ip
            entry = {"ip": ip, "port": conn.laddr.port, "pid": conn.pid}
            if ip in ("127.0.0.1", "::1"):
                loopback.append(entry)
            else:
                exposed.append(entry)
        backend = "psutil"
    except ImportError:
        import subprocess
        backend = "netstat"
        proc = subprocess.run(["netstat", "-an"], capture_output=True, text=True, check=False, timeout=5)
        for line in proc.stdout.splitlines():
            if "LISTEN" not in line.upper():
                continue
            parts = line.split()
            for tok in parts:
                if ":" in tok and not tok.startswith("["):
                    ip, _, port_s = tok.rpartition(":")
                    if port_s.isdigit():
                        entry = {"ip": ip, "port": int(port_s), "pid": None}
                        if ip in ("127.0.0.1", "::1"):
                            loopback.append(entry)
                        else:
                            exposed.append(entry)
                        break
    return {
        "backend": backend,
        "loopback_count": len(loopback),
        "wildcard_or_lan_count": len(exposed),
        "exposed_ports": exposed[:50],
        "loopback_ports": loopback[:50],
    }


def scan_text_for_secrets(text: str) -> list[dict[str, Any]]:
    """Scan local text/config for leaked credentials without returning raw secret values."""
    hits: list[dict[str, Any]] = []
    for lineno, line in enumerate(str(text or "").splitlines(), start=1):
        for label, pat in _SECRET_PATTERNS:
            if pat.search(line):
                hits.append({
                    "line": lineno,
                    "type": label,
                    "preview": secure.redact(line.strip())[:120],
                })
    return hits


def triage_security_log(lines: list[str] | str) -> dict[str, Any]:
    """Triage Windows Event / firewall / connection log lines locally."""
    raw_lines = lines.splitlines() if isinstance(lines, str) else list(lines or [])
    alerts: list[dict[str, Any]] = []
    for idx, line in enumerate(raw_lines, start=1):
        clean = secure.redact(str(line or "").strip())
        if not clean:
            continue
        for rule_name, mitre, pat in _LOG_RULES:
            if pat.search(clean):
                alerts.append({
                    "line": idx,
                    "rule": rule_name,
                    "mitre": mitre,
                    "excerpt": clean[:200],
                })
                break
    return {
        "lines_scanned": len(raw_lines),
        "alert_count": len(alerts),
        "alerts": alerts[:100],
    }


@skill(
    "Triage an exported PC-Security-Toolkit JSON report and map findings to MITRE ATT&CK / NIST CSF.",
    params={"report_path": ("string", "Path to PC-Security-Toolkit JSON report", True)},
)
def tuki_triage_pcst_report(report_path: str) -> dict[str, Any]:
    return ingest_pcst_report(report_path)


@skill("Read-only audit of local listening TCP ports (loopback vs LAN/wildcard exposure).")
def tuki_audit_listening_ports() -> dict[str, Any]:
    return audit_local_listening_ports()


@skill(
    "Triage security or firewall log lines locally for anomalies and MITRE ATT&CK indicators.",
    params={"log_text": ("string", "Raw log lines to triage locally", True)},
)
def tuki_triage_logs(log_text: str) -> dict[str, Any]:
    return triage_security_log(log_text)
