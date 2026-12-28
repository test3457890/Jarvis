"""Compare installed local model families (Alibaba Qwen, NVIDIA Nemotron) and concurrent workloads.

Usage:
    python -m scripts.benchmark_families
"""
from __future__ import annotations

import concurrent.futures
import json
import time
from pathlib import Path

from jarvis import config, hardware, memory, skills
from jarvis.brain import Brain


MODELS_TO_TEST = ("phi4-mini", "granite3.3:8b", "nemotron-3.5-bolt:e4b")


def _run_prompt(brain: Brain, model: str, prompt: str, *, use_tools: bool = False, think: bool = False) -> dict:
    brain.cfg["model"] = model
    brain.cfg["everyday_model"] = model
    brain.assistant = "tuki" if think else "jarvis"
    metrics = []
    brain.on_metrics = metrics.append
    started = time.perf_counter()
    try:
        msg = brain._chat([{"role": "user", "content": prompt}], use_tools=use_tools)
        elapsed = round(time.perf_counter() - started, 3)
        m = metrics[-1] if metrics else {}
        return {
            "ok": True,
            "model": model,
            "elapsed_seconds": elapsed,
            "first_token_seconds": m.get("first_token_seconds"),
            "tokens_per_second": m.get("tokens_per_second"),
            "output_tokens": m.get("output_tokens"),
            "thinking_chars": m.get("thinking_chars", 0),
            "tool_calls": [c.get("function", {}).get("name") for c in (msg.get("tool_calls") or [])],
            "answer_preview": (msg.get("content") or "")[:180],
        }
    except Exception as exc:
        return {"ok": False, "model": model, "error": f"{type(exc).__name__}: {exc}"[:200]}


def main() -> dict:
    cfg = config.load()
    db = memory.Memory()
    try:
        brain = Brain(cfg, db)
        installed = set(brain.installed_models())
        candidates = [m for m in MODELS_TO_TEST if m in installed]
        results = {"hardware": hardware.summary(), "models": {}, "concurrent": {}}

        for model in candidates:
            everyday = _run_prompt(brain, model, "Rewrite this sentence clearly: We needs to finish the report today.")
            math_q = _run_prompt(
                brain,
                model,
                "A 2000 GB SSD has 1820 GB usable and models take 42.5 GB. How many GB remain? Reply concisely.",
            )
            tool_q = _run_prompt(
                brain,
                model,
                "Calculate 128 * 16 using the calculator tool.",
                use_tools=True,
            )
            results["models"][model] = {
                "everyday": everyday,
                "math": math_q,
                "tool_calling": tool_q,
                "gpus_after": hardware.detect_gpu(),
            }

        if candidates:
            fast_model = candidates[0]
            t0 = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f_chat = pool.submit(_run_prompt, Brain(dict(cfg), db), fast_model, "Give a one-sentence summary of why SSDs are fast.")
                f_embed = pool.submit(brain.embed, "Portable offline AI inference on an external SSD")
                chat_res = f_chat.result()
                emb_vec = f_embed.result()
            results["concurrent"] = {
                "chat_model": fast_model,
                "embed_model": cfg.get("embed_model"),
                "wall_seconds": round(time.perf_counter() - t0, 3),
                "chat_ok": chat_res.get("ok"),
                "embed_dims": len(emb_vec) if emb_vec else 0,
                "gpus_after": hardware.detect_gpu(),
            }

        out_dir = config.APP_DIR / "benchmarks"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"Families-{time.time_ns()}.json"
        out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(out_path)
        return results
    finally:
        db.db.close()


if __name__ == "__main__":
    main()
