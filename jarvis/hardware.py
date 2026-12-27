"""Hardware detection and honest local model recommendations.

Reports actual CPU, RAM, disk and NVIDIA GPU readings where available. Model memory
figures are planning estimates, never measured runtime claims.
"""
import os
import json
from . import platform_compat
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


def _detect_nvidia() -> list:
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
                "backend": "nvidia_cuda",
                "vram_total_gb": round(total_mib / 1024.0, 2),
                "vram_free_gb": round(free_mib / 1024.0, 2),
                "utilization_percent": round(util, 1) if util is not None else None,
                "driver": parts[4][:40],
            })
        return gpus
    except Exception:
        return []


def _detect_rocm():
    if platform.system() != "Linux" or not shutil.which("rocm-smi"):
        return []
    try:
        out = subprocess.run([shutil.which("rocm-smi"), "--showmeminfo", "vram", "--json"], capture_output=True, text=True, timeout=4)
        if out.returncode != 0:
            return []
        rows = json.loads(out.stdout)
        result = []
        for name, data in rows.items():
            if not name.startswith("card"):
                continue
            total = int(data["VRAM Total Memory (B)"])
            used = int(data["VRAM Total Used Memory (B)"])
            if 0 <= used <= total and total:
                result.append({"name": name, "backend": "amd_rocm", "vram_total_gb": round(total / GB, 2), "vram_free_gb": round((total-used)/GB, 2), "utilization_percent": None, "driver": None})
        return result
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return []


def detect_gpu():
    return _detect_nvidia() + _detect_rocm()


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
    if platform_compat.host_info()["apple_silicon"]:
        return {"backend":"apple_metal", "gpu_acceleration":True, "max_vram_gb":None, "device_name":"Apple Silicon (unified memory)"}
    gpu = max(gpus, key=lambda g:g.get("vram_total_gb") or 0, default={})
    vram = gpu.get("vram_total_gb") or 0
    return {"backend":gpu.get("backend", "nvidia_cuda") if vram >= 4 else "cpu_only",
            "gpu_acceleration":vram >= 4, "max_vram_gb":vram, "device_name":gpu.get("name") or "CPU"}


def recommend_profile(memory, gpus):
    from . import config, providers
    ram = memory.get("total_gb")
    backend = detect_inference_backend(gpus)
    vram = backend.get("max_vram_gb") or 0
    low = ram is None or ram < 16
    name = "low-memory" if low else "standard"
    profile = config.PERFORMANCE_PROFILES[name]
    families = list(dict.fromkeys(profile[k] for k in ("everyday_model","model","coder_model")))
    if not low and (vram >= 20 or (backend["backend"] == "apple_metal" and ram >= 32)):
        families += ["gpt-oss:20b", "nemotron-3.5-lightning"]
    return {"profile":name, "tier":"8 GB / low-memory CPU" if low else "Standard host",
            "inference_backend":backend["backend"],"everyday_model":profile["everyday_model"],
            "technical_model":profile["model"],"coder_model":profile["coder_model"],
            "candidate_families":families, "whisper_model":profile["whisper_model"],
            "estimated_ram_gb":5.5 if low else 12,
            "reason":f"Detected RAM {ram} GiB, backend {backend['backend']}; runtime fit must still be checked.",
            "note":"Planning estimates only; installed size, current available memory and context affect actual fit."}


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


def safety_preflight_model_check(model_id, hw_summary=None):
    from . import providers
    hw = hw_summary or summary()
    key = providers.canonical_model(model_id)
    if not key:
        return {"safe":False,"model":model_id,"fallback":None,"reason":"Not an approved US model"}
    spec = providers.MODEL_CATALOG[key]
    mem = hw.get("memory") or {}
    total, free = mem.get("total_gb"), mem.get("available_gb")
    gpus=hw.get("gpus") or []
    backend=(hw.get("inference_backend") or {}).get("backend")
    possible = total is not None and free is not None and total >= spec["min_ram_gb"]
    if possible:
        if backend == "apple_metal":
            possible = min(total*.70,free-1) >= spec["min_vram_gb"]
        elif gpus:
            possible = free >= 2 and any((g.get("vram_free_gb") or 0) >= spec["min_vram_gb"] for g in gpus)
        else:
            possible = free >= spec["min_vram_gb"] + 1
    return {"safe":bool(possible), "model":model_id, "fallback":None,
            "reason":"Fits estimated host budget" if possible else "Insufficient measured memory for model"}
