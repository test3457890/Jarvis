"""Synthetic, hardware-free tests for local camera-frame OCR."""
import base64
import io
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from jarvis import vision
from jarvis.__main__ import App


def frame():
    img = Image.new("RGB", (120, 60), color="white")
    out = io.BytesIO()
    img.save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def test_local_ocr_uses_temporary_sanitized_image_and_no_cloud():
    seen = []

    class Finished:
        returncode = 0

        def poll(self):
            return 0

    def fake_popen(args, **kwargs):
        image, target = Path(args[1]), Path(args[2])
        assert image.is_file() and image.read_bytes().startswith(bytes([137, 80, 78, 71]))
        target.with_suffix(".txt").write_text("Synthetic resistor label", encoding="utf-8")
        seen.append(image)
        return Finished()

    with patch("jarvis.documents.tesseract_path", return_value="/local/tesseract"), \
         patch("jarvis.vision.subprocess.Popen", side_effect=fake_popen):
        result = vision.ocr_frame({"ocr_enabled": True}, frame())
    assert result == {"text": "Synthetic resistor label", "engine": "local-tesseract",
                      "provenance": "machine-observation", "confidence": None}
    assert all(not item.exists() for item in seen)


def test_invalid_and_oversized_frames_fail_closed():
    with pytest.raises(ValueError, match="Invalid"):
        vision.ocr_frame({}, "not a base64 frame")
    with pytest.raises(ValueError, match="below 1 MB"):
        vision.ocr_frame({}, "A" * (vision.MAX_FRAME_JSON + 1))
    with patch("jarvis.documents.tesseract_path", return_value="/local/tesseract"):
        with pytest.raises(ValueError, match="valid PNG"):
            vision.ocr_frame({"ocr_enabled": True}, base64.b64encode(b"not an image").decode())


def test_stop_cancels_running_ocr():
    cancel = threading.Event()
    cancel.set()

    class Running:
        def __init__(self):
            self.terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout):
            return 0

    proc = Running()
    with patch("jarvis.documents.tesseract_path", return_value="/local/tesseract"), \
         patch("jarvis.vision.subprocess.Popen", return_value=proc):
        with pytest.raises(ValueError, match="cancelled"):
            vision.ocr_frame({"ocr_enabled": True}, frame(), cancel=cancel)
    assert proc.terminated


def test_lockdown_refuses_frame_before_decoding():
    class Locked:
        cfg = {"lockdown": True}

    with pytest.raises(ValueError, match="Lockdown"):
        App.vision_ocr_operation(Locked(), {"action": "ocr", "image_base64": frame()})
