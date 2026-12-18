"""Offline tests for Tandem's ambient + voice onboarding calibration."""

from __future__ import annotations

import math
from array import array
from pathlib import Path

from tandem import calibrate


def _sine_pcm(freq_hz: float, *, seconds: float = 1.0, amp: float = 0.05) -> bytes:
    n = int(seconds * calibrate.SAMPLE_RATE)
    return array(
        "h",
        (round(amp * 32767 * math.sin(2.0 * math.pi * freq_hz * i / calibrate.SAMPLE_RATE)) for i in range(n)),
    ).tobytes()


def test_calibration_prompts_cover_core_capabilities_and_teach_tips() -> None:
    ids = [p.id for p in calibrate.CALIBRATION_PROMPTS]
    assert len(calibrate.CALIBRATION_PROMPTS) >= 6
    assert "wake_open" in ids and "stop" in ids
    assert all(p.text.strip() and p.teaches.strip() for p in calibrate.CALIBRATION_PROMPTS)


def test_word_accuracy_scores_exact_and_partial_matches() -> None:
    assert calibrate.word_accuracy("Hey Tandem, open my calendar.", "hey tandem open my calendar") == 1.0
    assert calibrate.word_accuracy("Wait, go to workspace three instead.", "Wait, go to Workspace 3 instead.") == 1.0
    assert calibrate.word_accuracy("Switch to T3 Code", "Switch to T3 cone") == 0.75
    assert calibrate.word_accuracy("Stop listening.", "") == 0.0


def test_recommend_profile_selects_higher_hpf_for_low_rumble_and_computes_snr() -> None:
    # Strong 60 Hz server-fan rumble (~ -32 dBFS) plus a tiny 1 kHz room hiss.
    rumble = _sine_pcm(60.0, seconds=1.0, amp=0.035)
    speech = _sine_pcm(900.0, seconds=1.0, amp=0.12)
    prompt = calibrate.CALIBRATION_PROMPTS[0]

    profile, report = calibrate.recommend_profile(rumble, [(prompt, speech, prompt.text)])
    assert profile.highpass_hz >= 120.0
    assert report["rumble_cut_120hz_db"] >= 15.0
    assert profile.snr_db is not None and profile.snr_db > 15.0
    assert profile.word_accuracy == 1.0
    assert report["clipping_detected"] is False


def test_recommend_profile_uses_80hz_in_quiet_non_rumbly_room() -> None:
    quiet_high = _sine_pcm(800.0, seconds=1.0, amp=0.002)
    speech = _sine_pcm(900.0, seconds=1.0, amp=0.06)
    prompt = calibrate.CALIBRATION_PROMPTS[1]

    profile, _ = calibrate.recommend_profile(quiet_high, [(prompt, speech, prompt.text)])
    assert profile.highpass_hz == 80.0


def test_save_and_load_audio_profile_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "audio.json"
    # Missing file falls back cleanly to defaults.
    assert calibrate.load_audio_profile(path) == calibrate.AudioProfile()

    saved = calibrate.AudioProfile(
        highpass_hz=120.0,
        onset_ratio=1.35,
        hold_ratio=1.15,
        ambient_raw_dbfs=-34.9,
        ambient_hpf_dbfs=-43.1,
        snr_db=14.2,
        word_accuracy=0.96,
        calibrated_at="2026-12-17T17:15:00+00:00",
    )
    calibrate.save_audio_profile(saved, path)
    loaded = calibrate.load_audio_profile(path)
    assert loaded == saved

    hpf, gate = calibrate.build_frontend(loaded)
    assert hpf.cutoff_hz == 120.0
    assert gate.onset_ratio == 1.35 and gate.hold_ratio == 1.15
