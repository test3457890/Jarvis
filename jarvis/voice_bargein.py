"""100% On-Device Natural Voice Cadence & Interruptible Barge-In Controller.

Replaces rigid mute-while-speaking turn-taking with natural, offline-first conversation:
1. Natural clause/sentence chunking (`split_natural_chunks`): breaks replies at natural
   spoken pauses so local Piper/SAPI TTS begins speaking the first clause immediately
   without robotic mid-word cuts.
2. Echo-safe local VAD barge-in (`BargeInController`): monitors local microphone RMS
   energy while Jarvis is speaking, ignores brief speaker echo/taps via an echo guard
   window and consecutive-frame counter, and immediately interrupts playback when a
   human speaks — preserving what was already spoken vs what was cut off.
3. Natural cadence presets (`natural_cadence_profile`): tuned Piper synthesis parameters
   (length_scale, noise_scale, noise_w, clause pause ms) for warm, human pacing.
"""

from __future__ import annotations

import math
import re
import struct
import threading
import time
from typing import Any

_CLAUSE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=[;:])\s+")

CADENCE_PROFILES: dict[str, dict[str, Any]] = {
    "natural": {
        "length_scale": 1.02,
        "noise_scale": 0.667,
        "noise_w": 0.8,
        "clause_pause_ms": 140,
        "description": "Warm, conversational cadence with natural breathing pauses.",
    },
    "concise": {
        "length_scale": 0.94,
        "noise_scale": 0.62,
        "noise_w": 0.75,
        "clause_pause_ms": 95,
        "description": "Brisk, crisp delivery for quick operational replies.",
    },
    "calm": {
        "length_scale": 1.12,
        "noise_scale": 0.7,
        "noise_w": 0.85,
        "clause_pause_ms": 190,
        "description": "Unrushed, relaxed pacing for longer explanations.",
    },
}


def natural_cadence_profile(name: str = "natural") -> dict[str, Any]:
    key = str(name or "natural").strip().lower()
    return {"name": key if key in CADENCE_PROFILES else "natural", **CADENCE_PROFILES.get(key, CADENCE_PROFILES["natural"])}


def split_natural_chunks(text: str, *, max_chars: int = 160) -> list[str]:
    """Split a reply into natural spoken clauses/sentences for low-latency streaming TTS."""
    cleaned = re.sub(r"\s+", " ", str(text or "").strip())
    if not cleaned:
        return []
    raw_parts = [p.strip() for p in _CLAUSE_SPLIT_RE.split(cleaned) if p.strip()]
    chunks: list[str] = []
    for part in raw_parts:
        if len(part) <= max_chars:
            chunks.append(part)
            continue
        # Fall back to comma or word boundary without chopping words
        words = part.split(" ")
        buf = ""
        for w in words:
            candidate = f"{buf} {w}".strip()
            if len(candidate) > max_chars and buf:
                chunks.append(buf)
                buf = w
            else:
                buf = candidate
        if buf:
            chunks.append(buf)
    return chunks


def pcm16_rms(frame_bytes: bytes) -> float:
    """Compute normalized RMS energy (0.0 to 1.0) of a 16-bit signed little-endian PCM frame."""
    n = len(frame_bytes) // 2
    if n <= 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", frame_bytes[: n * 2])
    mean_sq = sum(s * s for s in samples) / n
    return min(1.0, math.sqrt(mean_sq) / 32768.0)


class BargeInController:
    """Thread-safe local VAD + echo-guard barge-in controller for interruptible offline TTS."""

    def __init__(
        self,
        *,
        rms_threshold: float = 0.035,
        required_speech_frames: int = 3,
        echo_guard_ms: int = 180,
        cadence: str = "natural",
        clock=time.monotonic,
    ):
        self.rms_threshold = max(0.005, min(float(rms_threshold), 0.5))
        self.required_speech_frames = max(1, min(int(required_speech_frames), 12))
        self.echo_guard_ms = max(0, min(int(echo_guard_ms), 1000))
        self.cadence = natural_cadence_profile(cadence)
        self._clock = clock
        self._lock = threading.Lock()
        self._interrupt_event = threading.Event()
        self._speaking = False
        self._speech_started_at = 0.0
        self._consecutive_frames = 0
        self._spoken_chunks: list[str] = []
        self._pending_chunks: list[str] = []

    def begin_speaking(self, text: str) -> list[str]:
        chunks = split_natural_chunks(text)
        with self._lock:
            self._interrupt_event.clear()
            self._speaking = True
            self._speech_started_at = self._clock()
            self._consecutive_frames = 0
            self._spoken_chunks = []
            self._pending_chunks = list(chunks)
        return chunks

    def feed_mic_frame(self, pcm16_frame: bytes) -> bool:
        """Feed one local mic PCM frame while speaking. Returns True if barge-in triggered."""
        energy = pcm16_rms(pcm16_frame)
        return self.feed_rms(energy)

    def feed_rms(self, rms_level: float) -> bool:
        """Evaluate one RMS energy reading against the echo guard and speech-frame counter."""
        with self._lock:
            if not self._speaking or self._interrupt_event.is_set():
                return False
            elapsed_ms = (self._clock() - self._speech_started_at) * 1000.0
            if elapsed_ms < self.echo_guard_ms:
                return False
            if rms_level >= self.rms_threshold:
                self._consecutive_frames += 1
                if self._consecutive_frames >= self.required_speech_frames:
                    self._interrupt_event.set()
                    self._speaking = False
                    return True
            else:
                self._consecutive_frames = 0
            return False

    def manual_interrupt(self) -> None:
        with self._lock:
            self._interrupt_event.set()
            self._speaking = False

    def is_interrupted(self) -> bool:
        return self._interrupt_event.is_set()

    def mark_chunk_spoken(self, chunk: str) -> None:
        with self._lock:
            self._spoken_chunks.append(chunk)
            if self._pending_chunks and self._pending_chunks[0] == chunk:
                self._pending_chunks.pop(0)

    def finish_speaking(self) -> None:
        with self._lock:
            self._speaking = False

    def speak_stream(self, text: str, speak_chunk_fn) -> dict[str, Any]:
        """Speak text clause-by-clause, stopping immediately if barge-in triggers."""
        chunks = self.begin_speaking(text)
        for chunk in chunks:
            if self.is_interrupted():
                break
            speak_chunk_fn(chunk)
            if self.is_interrupted():
                break
            self.mark_chunk_spoken(chunk)
        self.finish_speaking()
        with self._lock:
            return {
                "interrupted": self._interrupt_event.is_set(),
                "spoken_chunks": list(self._spoken_chunks),
                "cut_off_chunks": list(self._pending_chunks),
                "cadence": self.cadence["name"],
            }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "speaking": self._speaking,
                "interrupted": self._interrupt_event.is_set(),
                "rms_threshold": self.rms_threshold,
                "required_speech_frames": self.required_speech_frames,
                "echo_guard_ms": self.echo_guard_ms,
                "cadence": self.cadence,
                "spoken_count": len(self._spoken_chunks),
                "pending_count": len(self._pending_chunks),
            }
