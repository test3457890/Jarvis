"""Tests for 100% on-device natural voice chunking and echo-safe barge-in controller."""

import struct

from jarvis import voice_bargein


def test_split_natural_chunks_and_cadence_profiles():
    text = "First sentence is short. Second sentence explains what happened! Third sentence asks a question?"
    chunks = voice_bargein.split_natural_chunks(text)
    assert chunks == [
        "First sentence is short.",
        "Second sentence explains what happened!",
        "Third sentence asks a question?",
    ]
    prof = voice_bargein.natural_cadence_profile("natural")
    assert prof["name"] == "natural"
    assert prof["clause_pause_ms"] > 0


def test_barge_in_ignores_echo_guard_and_interrupts_on_sustained_human_speech():
    now = [10.0]
    ctrl = voice_bargein.BargeInController(
        rms_threshold=0.04,
        required_speech_frames=3,
        echo_guard_ms=200,
        clock=lambda: now[0],
    )
    ctrl.begin_speaking("Sentence one. Sentence two. Sentence three.")

    # Loud frame during 200ms echo guard is ignored
    now[0] = 10.05
    assert ctrl.feed_rms(0.5) is False
    assert ctrl.is_interrupted() is False

    # Past echo guard: 2 frames not enough, 3rd consecutive frame triggers barge-in
    now[0] = 10.30
    assert ctrl.feed_rms(0.10) is False
    assert ctrl.feed_rms(0.12) is False
    assert ctrl.feed_rms(0.11) is True
    assert ctrl.is_interrupted() is True


def test_speak_stream_tracks_spoken_vs_cut_off_chunks():
    now = [0.0]
    ctrl = voice_bargein.BargeInController(rms_threshold=0.05, required_speech_frames=1, echo_guard_ms=0, clock=lambda: now[0])
    spoken = []

    def fake_speak(chunk: str):
        spoken.append(chunk)
        if len(spoken) == 1:
            # Simulate human cutting in right after first sentence
            loud_pcm = struct.pack("<10h", *([12000] * 10))
            ctrl.feed_mic_frame(loud_pcm)

    res = ctrl.speak_stream("Hello there. Here is a long follow-up. And a third sentence.", fake_speak)
    assert res["interrupted"] is True
    assert len(spoken) == 1
    assert len(res["cut_off_chunks"]) >= 2
