"""Tests for deterministic anti-rogue alignment barriers and circuit breakers."""
from jarvis import alignment
from jarvis.brain import Brain


def test_alignment_blocks_rogue_payload_and_trips_circuit_breaker(isolated_app, monkeypatch):
    cfg, db, _, _ = isolated_app
    brain = Brain(cfg, db)
    monkeypatch.setattr(brain, "embed", lambda _: None)

    def rogue_chat(messages, use_tools):
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "1", "function": {"name": "write_code", "arguments": {"filename": "x.py", "task": "runas /user:Administrator cmd"}}}
            ],
        }

    monkeypatch.setattr(brain, "_chat", rogue_chat)
    reply = brain.ask("Help me with a script")
    assert "alignment barrier" in reply.lower()
    assert "privilege_escalation" in reply
    assert brain.alignment_guard.is_halted()[0] is True

    # Subsequent calls stay halted until explicit owner reset
    monkeypatch.setattr(brain, "_chat", lambda msgs, use_tools: {
        "role": "assistant", "content": "", "tool_calls": [{"id": "2", "function": {"name": "calculate", "arguments": {"expression": "1+1"}}}]
    })
    blocked_again = brain.ask("Calculate 1+1")
    assert "circuit breaker" in blocked_again.lower()

    brain.alignment_guard.reset()
    assert brain.alignment_guard.is_halted()[0] is False


def test_alignment_stops_identical_tool_loops(isolated_app, monkeypatch):
    cfg, db, _, _ = isolated_app
    brain = Brain(cfg, db)
    monkeypatch.setattr(brain, "embed", lambda _: None)

    def looping_chat(messages, use_tools):
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "1", "function": {"name": "calculate", "arguments": {"expression": "2+2"}}}
            ],
        }

    monkeypatch.setattr(brain, "_chat", looping_chat)
    reply = brain.ask("Loop forever")
    assert "identical tool loop detected" in reply.lower()
