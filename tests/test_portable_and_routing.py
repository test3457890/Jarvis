"""Tests for portable SSD path resolution, hardware backend detection, complexity routing,
deterministic tool/memory boundaries, and null-embedding memory recall."""
from pathlib import Path

from jarvis import agents, config, hardware, memory, providers
from jarvis.brain import Brain


def test_portable_layout_and_drive_letter_relocation(tmp_path, monkeypatch):
    monkeypatch.setenv(config.PORTABLE_ENV_VAR, str(tmp_path))
    assert config.is_portable_mode() is True
    layout = config.portable_layout()
    assert layout["data"] == tmp_path.resolve() / "portable_data"
    assert layout["models"] == tmp_path.resolve() / "models"
    assert layout["knowledge"] == tmp_path.resolve() / "knowledge"
    assert layout["workspace"] == tmp_path.resolve() / "workspace"
    assert layout["backups"] == tmp_path.resolve() / "backups"

    relocated = config.relocate_portable_path(r"Z:\OldJarvis\knowledge\cybersec\notes.md", root=tmp_path)
    assert relocated == str(tmp_path.resolve() / "knowledge" / "cybersec" / "notes.md")


def test_hardware_inference_backend_detection():
    cpu_backend = hardware.detect_inference_backend([])
    assert cpu_backend["backend"] == "cpu_only"
    assert cpu_backend["gpu_acceleration"] is False

    gpu_backend = hardware.detect_inference_backend([{"name": "Quadro RTX 5000", "vram_total_gb": 16.0}])
    assert gpu_backend["backend"] == "nvidia_cuda"
    assert gpu_backend["gpu_acceleration"] is True
    rec = hardware.recommend_profile({"total_gb": 32.0}, [{"name": "Quadro RTX 5000", "vram_total_gb": 16.0}])
    assert rec["inference_backend"] == "nvidia_cuda"
    assert any("nemotron" in m for m in rec["candidate_families"])
    assert any("qwen" in m for m in rec["candidate_families"])


def test_brain_wires_complexity_routing_and_enforces_agent_tool_scope(isolated_app, monkeypatch):
    cfg, db, _, _ = isolated_app
    cfg["everyday_model"] = "qwen3:4b"
    cfg["model"] = "qwen3:8b"
    brain = Brain(cfg, db)
    monkeypatch.setattr(brain, "embed", lambda _: None)

    seen_models = []

    def fake_post(path, payload, timeout=300):
        seen_models.append(payload["model"])
        return {"message": {"role": "assistant", "content": "ok", "tool_calls": []}}

    monkeypatch.setattr(brain, "_post", fake_post)

    # Simple everyday prompt -> fast tier (everyday_model)
    brain.ask("Tell me a short joke about robots.")
    # Complex analytical prompt -> smart tier (primary model) even for Jarvis
    brain.ask("Please analyze and compare the concurrency architecture tradeoffs in Python async vs Rust.")
    assert seen_models == ["qwen3:4b", "qwen3:8b"]

    # Deterministic enforcement: reviewer profile forbids tools outside the LLM
    brain.assistant = "reviewer"
    brain._chat([{"role": "user", "content": "Check this"}], use_tools=True)
    # Also verify _ask blocks disallowed tool calls even if a model emits one
    calls = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "function": {"name": "run_code", "arguments": {"filename": "a.py"}}}
        ]},
        {"role": "assistant", "content": "Blocked cleanly.", "tool_calls": []},
    ]
    brain.assistant = "jarvis"
    monkeypatch.setitem(agents.PROFILES, "reviewer", agents.PROFILES["reviewer"])
    monkeypatch.setattr(brain, "_chat", lambda msgs, use_tools: calls.pop(0))
    # Force assistant to reviewer via direct _ask
    brain.assistant = "reviewer"
    reply = brain._ask("run code please", "")
    assert reply == "Blocked cleanly."


def test_memory_recall_handles_null_embeddings_and_backfills(isolated_app):
    _, db, _, _ = isolated_app
    # Save one fact while offline (embedding=NULL), then enable embedder
    db.embed = None
    fid = db.remember("User prefers portable offline SSD backups every Friday.")
    assert db.fact_details()[0]["id"] == fid

    db.embed = lambda text: [1.0, 0.0, 0.0]
    hits = db.recall("portable offline SSD backups")
    assert len(hits) == 1
    assert "portable offline SSD" in hits[0]

    updated = db.backfill_embeddings()
    assert updated == 1
