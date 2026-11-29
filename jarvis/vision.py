"""Explicit, local-only OCR for one user-selected camera frame."""
import base64
import binascii
import io
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import documents

MAX_FRAME_BYTES = 1_000_000
MAX_FRAME_JSON = 1_400_000
MAX_PIXELS = 2_000_000
OCR_SECONDS = 8
_OCR_LOCK = threading.Lock()


def ocr_frame(cfg, encoded, cancel=None):
    """Return untrusted text from an in-memory frame without a network call or saved image."""
    if not isinstance(encoded, str) or len(encoded) > MAX_FRAME_JSON:
        raise ValueError("Choose a captured frame below 1 MB.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Invalid camera frame.") from exc
    if not raw or len(raw) > MAX_FRAME_BYTES:
        raise ValueError("Choose a captured frame below 1 MB.")
    tesseract = documents.tesseract_path(cfg)
    if not tesseract:
        raise ValueError("Enable OCR and install local Tesseract before analyzing a frame.")
    try:
        from PIL import Image, UnidentifiedImageError
        with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG")) as image:
            if image.width < 1 or image.height < 1 or image.width * image.height > MAX_PIXELS:
                raise ValueError("Camera frame resolution is too large.")
            image.load()
            clean = image.convert("RGB")
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("Choose a valid PNG or JPEG frame.") from exc
    if not _OCR_LOCK.acquire(blocking=False):
        raise ValueError("One local frame analysis is already running.")
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-frame-") as folder:
            source = Path(folder) / "frame.png"
            target = Path(folder) / "ocr"
            clean.save(source, format="PNG")  # Drops untrusted image metadata.
            proc = subprocess.Popen([tesseract, str(source), str(target), "-l", "eng"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            deadline = time.monotonic() + OCR_SECONDS
            try:
                while proc.poll() is None:
                    if cancel is not None and cancel.is_set():
                        raise ValueError("Frame analysis cancelled.")
                    if time.monotonic() >= deadline:
                        raise ValueError("Frame analysis timed out.")
                    time.sleep(0.05)
            except BaseException:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1)
                raise
            if proc.returncode:
                raise ValueError("Local OCR failed.")
            output = target.with_suffix(".txt")
            text = output.read_text(encoding="utf-8", errors="replace")[:4000] if output.is_file() else ""
            return {"text": text, "engine": "local-tesseract", "provenance": "machine-observation",
                    "confidence": None}
    finally:
        _OCR_LOCK.release()
