"""Hardware detection and honest local model recommendations.

Reports actual CPU, RAM, disk and NVIDIA GPU readings where available. Model memory
figures are planning estimates, never measured runtime claims.
"""
import os
import platform
import shutil
import subprocess
from pathlib import Path

GB = 1024 ** 3


def detect_cpu() -> dict:
    physical = None
    logical = os.cpu_count() or 1
    try:
        import psutil
        physical = psutil.cpu_count(logical=False)
        logical = psutil.cpu_count(logical=True) or logical
    except Exception:
        pass
    return {
        "processor": platform.processor() or platform.machine() or "Unknown CPU",
        "physical_cores": physical,
        "logical_cores": logical,
    }


def detect_memory() -> dict:
    try:
        import psutil
        vm = psutil.virtual_memory()
        return {
            "total_gb": round(vm.total / GB, 2),
            "available_gb": round(vm.available / GB, 2),
            "percent_used": round(vm.percent, 1),
        }
    except Exception:
        return {"total_gb": None, "available_gb": None, "percent_used": None}


def detect_gpu() -> list:
    """Detect NVIDIA GPUs via nvidia-smi without assuming CUDA drivers are installed."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        result = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.free,utilization.gpu,driver_version",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0:
            return []
        gpus = []
        for line in result.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5:
                continue
            try:
                total_mib = float(parts[1])
                free_mib = float(parts[2])
                util = float(parts[3]) if parts[3] not in ("", "[N/A]", "N/A") else None
            except ValueError:
                continue
            gpus.append({
                "name": parts[0][:120],
                "vram_total_gb": round(total_mib / 1024.0, 2),
                "vram_free_gb": round(free_mib / 1024.0, 2),
                "utilization_percent": round(util, 1) if util is not None else None,
                "driver": parts[4][:40],
            })
        return gpus
    except Exception:
        return []


def detect_disk(path=None) -> dict:
    target = Path(path) if path else Path.home()
    while not target.exists() and target.parent != target:
        target = target.parent
    try:
        usage = shutil.disk_usage(target)
        return {
            "path": str(target),
            "total_gb": round(usage.total / GB, 2),
            "free_gb": round(usage.free / GB, 2),
        }
    except OSError:
        return {"path": str(target), "total_gb": None, "free_gb": None}


def detect_inference_backend(gpus: list) -> dict:
    """Select NVIDIA CUDA acceleration when a compatible GPU is present, else CPU-only fallback."""
    max_vram = max((g.get("vram_total_gb") or 0.0 for g in gpus), default=0.0)
    if gpus and max_vram >= 4.0:
        return {
            "backend": "nvidia_cuda",
            "gpu_acceleration": True,
            "max_vram_gb": round(max_vram, 2),
            "device_name": gpus[0].get("name", "NVIDIA GPU"),
        }
    return {
        "backend": "cpu_only",
        "gpu_acceleration": False,
        "max_vram_gb": round(max_vram, 2),
        "device_name": "CPU",
    }


def recommend_profile(memory: dict, gpus: list) -> dict:
    """Suggest a Jarvis profile and local models based on actual detected RAM and VRAM."""
    ram_gb = memory.get("total_gb")
    max_vram = max((g.get("vram_total_gb") or 0.0 for g in gpus), default=0.0)
    backend = detect_inference_backend(gpus)
    if ram_gb is not None and ram_gb <= 10.0 and max_vram < 6.0:
        return {
            "profile": "low-memory",
            "tier": "8 GB / low-memory CPU",
            "inference_backend": backend["backend"],
            "everyday_model": "qwen3:4b",
            "technical_model": "qwen3:4b",
            "coder_model": "qwen2.5-coder:1.5b",
            "candidate_families": ["qwen3:4b", "nemotron-mini:4b"],
            "whisper_model": "base.en",
            "estimated_ram_gb": 5.5,
            "reason": f"Detected {ram_gb:.1f} GB system RAM with no >=6 GB dedicated GPU; smaller models keep memory pressure manageable.",
            "note": "Estimates only; real speed and memory use depend on quantization and active apps.",
        }
    if max_vram >= 12.0 and (ram_gb is None or ram_gb >= 16.0):
        return {
            "profile": "standard",
            "tier": "GPU-accelerated workstation (12+ GB VRAM)",
            "inference_backend": backend["backend"],
            "everyday_model": "qwen3:4b",
            "technical_model": "qwen3:8b",
            "coder_model": "qwen2.5-coder:7b",
            "candidate_families": ["qwen3:8b", "qwen3:14b", "nemotron-mini:4b", "nemotron:latest", "gpt-oss:20b"],
            "whisper_model": "small.en",
            "estimated_ram_gb": 9.0,
            "reason": f"Detected {max_vram:.1f} GB GPU VRAM" + (f" and {ram_gb:.1f} GB RAM" if ram_gb else "") + "; standard and 14B-class models fit comfortably with GPU acceleration.",
            "note": "Estimates only; real speed depends on Ollama GPU offload and drivers.",
        }
    if max_vram >= 6.0:
        return {
            "profile": "standard",
            "tier": "GPU-accelerated laptop/desktop (6-11 GB VRAM)",
            "inference_backend": backend["backend"],
            "everyday_model": "qwen3:4b",
            "technical_model": "qwen3:8b",
            "coder_model": "qwen2.5-coder:7b",
            "candidate_families": ["qwen3:4b", "qwen3:8b", "nemotron-mini:4b"],
            "whisper_model": "small.en",
            "estimated_ram_gb": 7.5,
            "reason": f"Detected {max_vram:.1f} GB GPU VRAM; 4B-8B Q4_K_M models fit in VRAM without spilling to system RAM.",
            "note": "Estimates only; keep only one 8B model resident at a time on 8 GB VRAM.",
        }
    return {
        "profile": "standard",
        "tier": "Standard desktop (16 GB+ RAM, CPU-only fallback)",
        "inference_backend": backend["backend"],
        "everyday_model": "qwen3:4b",
        "technical_model": "qwen3:8b",
        "coder_model": "qwen2.5-coder:7b",
        "candidate_families": ["qwen3:4b", "nemotron-mini:4b", "qwen3:8b"],
        "whisper_model": "small.en",
        "estimated_ram_gb": 9.0,
        "reason": "No >=6 GB NVIDIA GPU detected; using CPU-only fallback profile on 16 GB+ RAM.",
        "note": "Estimates only; switch to low-memory if other heavy applications are open.",
    }


def summary(disk_path=None) -> dict:
    cpu = detect_cpu()
    mem = detect_memory()
    gpus = detect_gpu()
    disk = detect_disk(disk_path)
    backend = detect_inference_backend(gpus)
    return {
        "os": f"{platform.system()} {platform.release()} ({platform.version()[:40]})",
        "cpu": cpu,
        "memory": mem,
        "gpus": gpus,
        "gpu_detected": bool(gpus),
        "inference_backend": backend,
        "disk": disk,
        "recommendation": recommend_profile(mem, gpus),
    }


def safety_preflight_model_check(model_id: str, hw_summary: dict | None = None) -> dict:
    """Deterministic preflight check so a model never OOM-crashes an unfamiliar host."""
    from . import providers

    hw = hw_summary or summary()
    mem = hw.get("memory") or {}
    ram_gb = float(mem.get("total_gb") or 8.0)
    avail_gb = float(mem.get("available_gb") or ram_gb)
    gpus = hw.get("gpus") or []
    vram_gb = max((float(g.get("vram_total_gb") or 0.0) for g in gpus), default=0.0)
    spec = providers.MODEL_CATALOG.get(model_id)
    if not spec:
        return {"safe": True, "model": model_id, "fallback": None, "reason": "Unlisted model; monitor memory."}

    if vram_gb >= 4.0 and spec["min_vram_gb"] > vram_gb:
        return {
            "safe": False,
            "model": model_id,
            "fallback": "phi4-mini",
            "reason": f"{model_id} requires ~{spec['min_vram_gb']} GB VRAM, host has {vram_gb} GB.",
        }
    if spec["min_ram_gb"] > ram_gb or spec["min_vram_gb"] > avail_gb + vram_gb:
        return {
            "safe": False,
            "model": model_id,
            "fallback": "phi4-mini",
            "reason": f"{model_id} exceeds available host memory ({avail_gb:.1f} GB RAM free, {vram_gb:.1f} GB VRAM).",
        }
    return {"safe": True, "model": model_id, "fallback": None, "reason": "Fits within host RAM/VRAM budget."}
