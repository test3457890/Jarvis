"""Offline-First Meshtastic & MeshCore LoRa Radio Monitor & Compact Chat Bridge for Jarvis.

Enables off-grid text/command communication with Jarvis over Meshtastic or MeshCore
without cellular data or internet access:
- Discovers local USB serial ports (`COM*` on Windows, `/dev/tty*` on Linux) for
  attached LoRa nodes (Heltec V3, T-Beam, RAK WisBlock, etc.).
- Validates endpoints strictly as local serial or local LAN/loopback TCP bridges
  (never public internet).
- Fences every incoming radio packet as untrusted external data (`secure.fence_untrusted`
  or explicit untrusted-data wrapper) before Jarvis ever reads it.
- Formats Jarvis replies to fit standard LoRa packet limits (<= 200 UTF-8 bytes).
- Blocks outbound radio transmission during Lockdown and requires explicit confirmation.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import secure

VALID_PROTOCOLS: frozenset[str] = frozenset({"meshtastic", "meshcore"})
MAX_LORA_BYTES = 200
MAX_PACKETS_KEPT = 150
_SERIAL_RE = re.compile(r"^(COM[1-9][0-9]{0,2}|/dev/tty[A-Za-z0-9._-]+)$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def discover_serial_ports() -> list[str]:
    """List locally attached serial ports without requiring pyserial."""
    ports: list[str] = []
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                idx = 0
                while True:
                    try:
                        _name, val, _kind = winreg.EnumValue(key, idx)
                        ports.append(str(val))
                        idx += 1
                    except OSError:
                        break
        except OSError:
            pass
    else:
        dev = Path("/dev")
        if dev.is_dir():
            for pat in ("ttyUSB*", "ttyACM*", "cu.usb*"):
                ports.extend(str(p) for p in sorted(dev.glob(pat)))
    return sorted(set(ports))[:32]


def validate_radio_endpoint(endpoint: str) -> str:
    """Allow only local serial ports or private/loopback TCP host:port bridges."""
    raw = str(endpoint or "").strip()
    if not raw or len(raw) > 120 or any(ord(c) < 32 for c in raw):
        raise ValueError("Provide a valid serial port (e.g. COM3) or local TCP bridge (127.0.0.1:4403).")
    if _SERIAL_RE.fullmatch(raw):
        return raw
    if ":" in raw:
        host, port_s = raw.rsplit(":", 1)
        try:
            port = int(port_s)
            if not (1 <= port <= 65535):
                raise ValueError
            ip = ipaddress.ip_address(host)
            if not (ip.is_loopback or ip.is_private):
                raise PermissionError("Mesh TCP bridge must be loopback or private LAN only.")
            return f"{ip}:{port}"
        except ValueError:
            pass
    raise ValueError("Endpoint must be a local serial port (COM3, /dev/ttyUSB0) or private/loopback IP:port.")


def format_lora_reply(text: str, *, max_bytes: int = MAX_LORA_BYTES) -> str:
    """Compact a Jarvis reply to fit cleanly within one LoRa packet payload."""
    clean = re.sub(r"\s+", " ", str(text or "").strip())
    encoded = clean.encode("utf-8")
    if len(encoded) <= max_bytes:
        return clean
    trimmed = encoded[: max(4, max_bytes - 3)].decode("utf-8", errors="ignore").rstrip()
    return trimmed + "..."


def _state_path(state_dir: Path) -> Path:
    return state_dir / "mesh_state.json"


def load_mesh_state(state_dir: Path) -> dict[str, Any]:
    p = _state_path(state_dir)
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("nodes", [])
                raw.setdefault("packets", [])
                raw.setdefault("outbox", [])
                return raw
        except (OSError, ValueError):
            pass
    return {"nodes": [], "packets": [], "outbox": []}


def save_mesh_state(state_dir: Path, state: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    _state_path(state_dir).write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def register_radio_node(
    cfg: dict[str, Any],
    state_dir: Path,
    *,
    name: str,
    protocol: str,
    endpoint: str,
    channel: str = "LongFast",
) -> dict[str, Any]:
    if cfg.get("lockdown"):
        raise PermissionError("Turn off Lockdown to register a Meshtastic or MeshCore radio node.")
    proto = str(protocol or "").strip().lower()
    if proto not in VALID_PROTOCOLS:
        raise ValueError("Protocol must be 'meshtastic' or 'meshcore'.")
    clean_ep = validate_radio_endpoint(endpoint)
    clean_name = str(name or "").strip()[:60]
    if not clean_name:
        raise ValueError("Provide a display name for this radio node.")

    state = load_mesh_state(state_dir)
    node = {
        "id": f"mesh-{uuid.uuid4().hex[:8]}",
        "name": clean_name,
        "protocol": proto,
        "endpoint": clean_ep,
        "channel": str(channel or "LongFast").strip()[:40],
        "added_at": _now_iso(),
    }
    state["nodes"] = [n for n in state["nodes"] if n.get("endpoint") != clean_ep]
    state["nodes"].append(node)
    save_mesh_state(state_dir, state)
    secure.audit("mesh_node_registered", {"protocol": proto, "endpoint": clean_ep})
    return node


def ingest_packet(
    state_dir: Path,
    *,
    protocol: str,
    sender_id: str,
    text: str,
    channel: str = "LongFast",
    rssi: int | None = None,
    snr: float | None = None,
    battery_pct: int | None = None,
) -> dict[str, Any]:
    """Record an inbound Meshtastic/MeshCore packet with explicit untrusted-data fencing."""
    proto = str(protocol or "meshtastic").strip().lower()
    if proto not in VALID_PROTOCOLS:
        proto = "meshtastic"
    clean_text = str(text or "").strip()[:400]
    fenced = f"<<<UNTRUSTED_MESH_PACKET protocol={proto} from={str(sender_id)[:40]}>>>\n{clean_text}\n<<<END_UNTRUSTED_MESH_PACKET>>>"
    pkt = {
        "id": f"pkt-{uuid.uuid4().hex[:10]}",
        "ts": _now_iso(),
        "protocol": proto,
        "sender_id": str(sender_id or "unknown").strip()[:60],
        "channel": str(channel or "LongFast").strip()[:40],
        "rssi": rssi,
        "snr": snr,
        "battery_pct": battery_pct,
        "text": clean_text,
        "fenced_for_llm": fenced,
    }
    state = load_mesh_state(state_dir)
    state["packets"].append(pkt)
    state["packets"] = state["packets"][-MAX_PACKETS_KEPT:]
    save_mesh_state(state_dir, state)
    return pkt


def queue_outbound_message(
    cfg: dict[str, Any],
    state_dir: Path,
    *,
    protocol: str,
    endpoint: str,
    text: str,
    channel: str = "LongFast",
    approved: bool = False,
) -> dict[str, Any]:
    """Queue a compact LoRa reply for transmission (requires Lockdown OFF + explicit approval)."""
    if cfg.get("lockdown"):
        raise PermissionError("Outbound mesh transmissions are blocked during Lockdown.")
    if not approved:
        raise PermissionError("Explicit server-side approval is required before transmitting over LoRa.")
    proto = str(protocol or "").strip().lower()
    if proto not in VALID_PROTOCOLS:
        raise ValueError("Protocol must be 'meshtastic' or 'meshcore'.")
    clean_ep = validate_radio_endpoint(endpoint)
    compact = format_lora_reply(text)
    if not compact:
        raise ValueError("Message text cannot be empty.")

    entry = {
        "id": f"tx-{uuid.uuid4().hex[:10]}",
        "ts": _now_iso(),
        "protocol": proto,
        "endpoint": clean_ep,
        "channel": str(channel or "LongFast").strip()[:40],
        "text": compact,
        "byte_len": len(compact.encode("utf-8")),
        "status": "queued_for_radio",
    }
    state = load_mesh_state(state_dir)
    state["outbox"].append(entry)
    state["outbox"] = state["outbox"][-100:]
    save_mesh_state(state_dir, state)
    secure.audit("mesh_outbound_queued", {"protocol": proto, "endpoint": clean_ep, "bytes": entry["byte_len"]})
    return entry


def workspace_state(state_dir: Path) -> dict[str, Any]:
    state = load_mesh_state(state_dir)
    return {
        "serial_ports": discover_serial_ports(),
        "protocols": sorted(VALID_PROTOCOLS),
        "max_lora_bytes": MAX_LORA_BYTES,
        "nodes": state["nodes"],
        "packets": list(reversed(state["packets"][-30:])),
        "outbox": list(reversed(state["outbox"][-20:])),
    }
