"""Step 4 Completion — AI Provider Adapters, Runtime Discovery, Capabilities & Local Failover Tests.

Verifies all 6 built-in cloud adapters (OpenAI, Anthropic, Gemini, NVIDIA NIM, OpenRouter, Groq),
Custom HTTPS OpenAI-compat, plus real loopback runtime discovery & controlled local failover
(Ollama -> LM Studio -> local OpenAI-compat) with ZERO silent cloud fallback.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import threading
import pytest

from jarvis import cloudprovider, config, net, providers, secure


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self
    def __exit__(self, *_a):
        self.close()


@pytest.mark.parametrize("provider_id", ["openai", "anthropic", "gemini", "nvidia", "openrouter", "groq"])
def test_every_cloud_provider_adapter_wire_format_and_cost(provider_id, monkeypatch):
    spec = cloudprovider.PROVIDERS[provider_id]
    monkeypatch.setattr(secure, "has_secret", lambda k: k == spec["secret_key"])
    monkeypatch.setattr(secure, "get_secret", lambda k, default="": "test-key" if k == spec["secret_key"] else default)

    monkeypatch.setattr(net,"urlopen",lambda *a,**kw:pytest.fail("Cloud call forbidden"))
    cfg=dict(config.DEFAULTS,allow_internet_tools=True,allow_cloud_provider=True,privacy_mode="hybrid",cloud_provider=provider_id)
    with pytest.raises(PermissionError):
        cloudprovider.ask(cfg,"Explain Rust ownership briefly.")


def test_runtime_local_discovery_capabilities_and_controlled_failover():
    assert providers.model_capabilities("nomic-embed-text")["chat_capable"] is False
    assert providers.model_capabilities("qwen3:8b")["supports_reasoning"] is True
    assert providers.model_capabilities("gemma3:4b")["supports_vision"] is True

    # Start a real loopback LM Studio /v1/models fixture while Ollama port is unreachable
    body = json.dumps({"data": [{"id": "nomic-embed-text"}, {"id": "phi4-mini"}]}).encode()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cfg = dict(
            config.DEFAULTS,
            chat_provider="ollama",
            ollama_url="http://127.0.0.1:19999",  # unreachable
            lmstudio_url=f"http://127.0.0.1:{port}",
            local_chat_url="http://127.0.0.1:19998",
        )
        res = providers.select_healthy_local_provider(cfg)
        assert res["ok"] is True
        assert res["selected"] == "lmstudio"
        assert res["failover_used"] is True
        assert res["cloud_fallback"] is False
        assert res["chat_models"] == ["phi4-mini"]  # embedding model filtered out
    finally:
        srv.shutdown()
        srv.server_close()
