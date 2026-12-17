"""Tests for offline-first Meshtastic & MeshCore LoRa monitor and HUD integration."""

from pathlib import Path

import pytest

from jarvis import mesh_monitor


def test_validate_radio_endpoint_allows_local_serial_and_lan_blocks_public():
    assert mesh_monitor.validate_radio_endpoint("COM3") == "COM3"
    assert mesh_monitor.validate_radio_endpoint("/dev/ttyUSB0") == "/dev/ttyUSB0"
    assert mesh_monitor.validate_radio_endpoint("127.0.0.1:4403") == "127.0.0.1:4403"
    assert mesh_monitor.validate_radio_endpoint("192.168.1.50:4403") == "192.168.1.50:4403"

    with pytest.raises(PermissionError, match="loopback or private LAN"):
        mesh_monitor.validate_radio_endpoint("8.8.8.8:4403")
    with pytest.raises(ValueError):
        mesh_monitor.validate_radio_endpoint("evil.example.com:4403")


def test_register_ingest_fencing_and_lora_compact_outbox(tmp_path: Path):
    cfg = {"lockdown": False}
    node = mesh_monitor.register_radio_node(
        cfg, tmp_path, name="Heltec-Base", protocol="meshcore", endpoint="COM4", channel="LabMesh"
    )
    assert node["protocol"] == "meshcore"

    pkt = mesh_monitor.ingest_packet(
        tmp_path, protocol="meshcore", sender_id="!a1b2c3", text="Status check from field", rssi=-82, snr=7.5
    )
    assert "<<<UNTRUSTED_MESH_PACKET" in pkt["fenced_for_llm"]

    # Long text compacted cleanly to <= 200 UTF-8 bytes
    long_reply = "A" * 350
    compact = mesh_monitor.format_lora_reply(long_reply)
    assert len(compact.encode("utf-8")) <= mesh_monitor.MAX_LORA_BYTES
    assert compact.endswith("...")

    # Outbound requires approval and Lockdown OFF
    with pytest.raises(PermissionError, match="approval"):
        mesh_monitor.queue_outbound_message(cfg, tmp_path, protocol="meshcore", endpoint="COM4", text="ok", approved=False)
    with pytest.raises(PermissionError, match="Lockdown"):
        mesh_monitor.queue_outbound_message({"lockdown": True}, tmp_path, protocol="meshcore", endpoint="COM4", text="ok", approved=True)

    tx = mesh_monitor.queue_outbound_message(cfg, tmp_path, protocol="meshcore", endpoint="COM4", text=long_reply, approved=True)
    assert tx["byte_len"] <= mesh_monitor.MAX_LORA_BYTES
    assert tx["status"] == "queued_for_radio"


def test_ui_html_has_mesh_guardrail_and_voice_cadence_controls():
    ui_path = Path(__file__).resolve().parents[1] / "jarvis" / "ui.html"
    html = ui_path.read_text(encoding="utf-8")
    assert 'data-panel="mesh-panel"' in html
    assert 'id="mesh-panel"' in html
    assert 'id="bargein-cadence"' in html
    assert 'id="guardrail-list"' in html
    assert "loadMeshAndGuardrail" in html
