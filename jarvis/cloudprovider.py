"""Optional, explicitly consented cloud AI provider adapter (M03).

Rules:
- Disabled by default. Never used as a silent fallback when Ollama or a local server fails.
- Requires Internet ON, Lockdown OFF, an explicitly configured provider + model, and an API
  key stored in Windows DPAPI (never in config.json).
- Every request requires explicit per-request user confirmation showing the exact destination
  host, model name, and payload size before anything leaves this computer.
- Local document excerpts and room transcripts are excluded by default unless the user
  explicitly includes them in the confirmed prompt.
"""
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from . import net, secure
from .skills import skill

MAX_BYTES = 1_000_000
MAX_PROMPT_CHARS = 8000

PROVIDERS = {
    "openai": {
        "label": "OpenAI API",
        "host": "api.openai.com",
        "endpoint": "https://api.openai.com/v1/chat/completions",
        "secret_key": "cloud_openai_key",
        "default_model": "gpt-4o-mini",
    },
    "anthropic": {
        "label": "Anthropic API",
        "host": "api.anthropic.com",
        "endpoint": "https://api.anthropic.com/v1/messages",
        "secret_key": "cloud_anthropic_key",
        "default_model": "claude-3-5-haiku-latest",
    },
    "gemini": {
        "label": "Google Gemini API",
        "host": "generativelanguage.googleapis.com",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "secret_key": "cloud_gemini_key",
        "default_model": "gemini-2.0-flash",
    },
    "nvidia": {
        "label": "NVIDIA NIM API",
        "host": "integrate.api.nvidia.com",
        "endpoint": "https://integrate.api.nvidia.com/v1/chat/completions",
        "secret_key": "cloud_nvidia_key",
        "default_model": "meta/llama-3.3-70b-instruct",
    },
    "openrouter": {
        "label": "OpenRouter API",
        "host": "openrouter.ai",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "secret_key": "cloud_openrouter_key",
        "default_model": "openai/gpt-4o-mini",
    },
    "groq": {
        "label": "Groq API",
        "host": "api.groq.com",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "secret_key": "cloud_groq_key",
        "default_model": "llama-3.3-70b-versatile",
    },
}


def configured_provider(cfg: dict) -> tuple[str, dict] | None:
    name = str(cfg.get("cloud_provider") or "").strip().lower()
    if name == "custom_openai":
        raw_url = str(cfg.get("custom_cloud_url") or "").strip()
        ep = net._parse_endpoint(raw_url)
        if not ep or ep[0] != "https" or not secure.has_secret("cloud_custom_openai_key"):
            return None
        return name, {
            "label": "Custom OpenAI-Compatible API",
            "host": ep[1],
            "endpoint": raw_url,
            "secret_key": "cloud_custom_openai_key",
            "default_model": str(cfg.get("cloud_model") or "custom-model"),
        }
    if name not in PROVIDERS:
        return None
    spec = PROVIDERS[name]
    if not secure.has_secret(spec["secret_key"]):
        return None
    return name, spec


def ready(cfg: dict) -> bool:
    """US open-weight policy does not authorize remote inference."""
    return False


def status(cfg: dict) -> list:
    internet = bool(cfg.get("allow_internet_tools"))
    enabled = bool(cfg.get("allow_cloud_provider"))
    rows = []
    for key, spec in PROVIDERS.items():
        has_key = secure.has_secret(spec["secret_key"])
        state = "Blocked by mandatory US open-weight policy"
        rows.append({
            "id": key,
            "name": spec["label"],
            "host": spec["host"],
            "state": state,
            "configured": has_key,
            "active": False,
            "default_model": spec["default_model"],
        })
    return rows


def preview_request(cfg: dict, prompt: str) -> str:
    if not ready(cfg):
        raise ValueError("Cloud model inference is blocked by mandatory US open-weight policy.")
    found = configured_provider(cfg)
    if not found:
        raise ValueError("Configure a cloud provider and API key in Setup first.")
    name, spec = found
    model = str(cfg.get("cloud_model") or spec["default_model"]).strip()[:120]
    clean = str(prompt or "").strip()
    if not clean or len(clean) > MAX_PROMPT_CHARS:
        raise ValueError(f"Cloud prompt must be 1 to {MAX_PROMPT_CHARS} characters.")
    snippet = clean[:240] + ("..." if len(clean) > 240 else "")
    return (
        f"send this single prompt ({len(clean)} chars) to {spec['label']} ({spec['host']}) "
        f"using model '{model}'. No conversation history or local files are attached. "
        f"Prompt: \"{snippet}\""
    )


def ask(cfg: dict, prompt: str, timeout: int = 60) -> dict:
    """External model requests are prohibited by the mandatory US-only policy."""
    raise PermissionError("Cloud model inference is blocked by mandatory US open-weight policy.")


@skill(
    "Send a single explicitly approved prompt to a configured optional cloud AI provider.",
    params={"prompt": ("string", "Single prompt to send after approval", True)},
    risky=True,
    internet=True,
    untrusted=True,
    manual=True,
    available=ready,
    preview=lambda ctx, prompt: preview_request(ctx.cfg, prompt),
)
def cloud_ask(ctx, prompt):
    result = ask(ctx.cfg, prompt)
    return f"{result['provider']} ({result['model']}, {result['seconds']}s):\n{result['text']}"
