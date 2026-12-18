"""Guided ambient + voice onboarding calibration for Tandem.

Walks a new user through:
1. A 5-second quiet room baseline to measure ambient floor and low-frequency rumble.
2. A short 7-line spoken script that doubles as an interactive tour of Tandem
   (wake phrase, follow-ups, screen questions, T3 Code, workspaces, redirects, stop).
3. Automatic comparison of raw vs high-pass filtered audio to compute SNR, word
   accuracy, and tailored VAD/filter parameters saved to ~/.config/tandem/audio.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import tempfile
import wave
from array import array
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tandem.audio_filter import DEFAULT_HIGHPASS_HZ, AdaptiveVoiceGate, HighPassFilter
from tandem.eval.traces import bucket_file
from tandem.speech import CHUNK_BYTES, DEFAULT_PAUSE_FRAMES, pcm16_to_float
from tandem.voice_status import voice_status

SAMPLE_RATE = 16000
AMBIENT_SECONDS = 5.0
PROMPT_MAX_SECONDS = 18.0


@dataclass(frozen=True)
class CalibrationPrompt:
    """One spoken onboarding line and the capability it introduces."""

    id: str
    text: str
    teaches: str


CALIBRATION_PROMPTS: tuple[CalibrationPrompt, ...] = (
    CalibrationPrompt(
        id="wake_open",
        text="Hey Tandem, open my calendar.",
        teaches="Wake phrase & opening apps (works from idle without waiting)",
    ),
    CalibrationPrompt(
        id="followup",
        text="Show me my week.",
        teaches="Short follow-ups — no need to repeat 'Hey Tandem' while active",
    ),
    CalibrationPrompt(
        id="elliptical",
        text="What about next week?",
        teaches="Conversational context — Tandem remembers what you just asked",
    ),
    CalibrationPrompt(
        id="screen_question",
        text="Which window is focused right now?",
        teaches="Asking questions about whatever is currently on your screen",
    ),
    CalibrationPrompt(
        id="t3_native",
        text="Check the latest thread in my Tandem project.",
        teaches="Native T3 Code control without switching windows",
    ),
    CalibrationPrompt(
        id="redirect",
        text="Wait, go to workspace three instead.",
        teaches="Redirecting mid-thought & switching workspaces by number",
    ),
    CalibrationPrompt(
        id="stop",
        text="Stop listening.",
        teaches="Hands-free stop — triggers immediately, even mid-sentence",
    ),
)


@dataclass(frozen=True)
class AudioProfile:
    """Per-machine audio front-end settings loaded automatically by tandem.voice."""

    highpass_hz: float = DEFAULT_HIGHPASS_HZ
    onset_prob: float = 0.55
    hold_prob: float = 0.45
    onset_ratio: float = 1.5
    hold_ratio: float = 1.25
    pause_frames: int = DEFAULT_PAUSE_FRAMES
    ambient_raw_dbfs: float | None = None
    ambient_hpf_dbfs: float | None = None
    speech_hpf_dbfs: float | None = None
    snr_db: float | None = None
    word_accuracy: float | None = None
    calibrated_at: str = ""


def profile_path() -> Path:
    """Return `~/.config/tandem/audio.json` (respecting XDG/HOME via bucket_file)."""
    return bucket_file().with_name("audio.json")


def load_audio_profile(path: Path | None = None) -> AudioProfile:
    """Load saved per-machine audio settings, falling back to safe defaults."""
    target = path or profile_path()
    if not target.is_file():
        return AudioProfile()
    try:
        data = json.loads(target.read_text())
    except (OSError, ValueError):
        return AudioProfile()
    if not isinstance(data, dict):
        return AudioProfile()
    defaults = asdict(AudioProfile())
    merged = {k: data[k] for k in defaults if k in data and data[k] is not None}
    return AudioProfile(**{**defaults, **merged})


def save_audio_profile(profile: AudioProfile, path: Path | None = None) -> Path:
    """Persist calibrated audio settings to `~/.config/tandem/audio.json`."""
    target = path or profile_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(asdict(profile), indent=2) + "\n")
    return target


def build_frontend(profile: AudioProfile | None = None) -> tuple[HighPassFilter, AdaptiveVoiceGate]:
    """Construct HighPassFilter and AdaptiveVoiceGate configured from an AudioProfile."""
    cfg = profile or load_audio_profile()
    hpf = HighPassFilter(cutoff_hz=cfg.highpass_hz)
    gate = AdaptiveVoiceGate(
        onset_prob=cfg.onset_prob,
        hold_prob=cfg.hold_prob,
        onset_ratio=cfg.onset_ratio,
        hold_ratio=cfg.hold_ratio,
    )
    return hpf, gate


def _pcm_rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    samples = array("h", pcm[: len(pcm) - (len(pcm) % 2)])
    mean = sum(samples) / len(samples)
    energy = sum((s - mean) ** 2 for s in samples) / len(samples)
    return math.sqrt(energy) / 32768.0


def _pcm_peak(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    samples = array("h", pcm[: len(pcm) - (len(pcm) % 2)])
    return max(abs(s) for s in samples) / 32768.0


def _to_dbfs(linear: float) -> float:
    return round(20.0 * math.log10(max(linear, 1e-6)), 2)


_NUMBER_WORDS = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}


def _normalize_words(text: str) -> list[str]:
    return [_NUMBER_WORDS.get(tok, tok) for tok in re.findall(r"[a-z0-9]+", text.lower())]


def word_accuracy(expected: str, actual: str) -> float:
    """Compute token-level accuracy (`1 - WER`, clamped to `[0, 1]`) via edit distance."""
    ref = _normalize_words(expected)
    hyp = _normalize_words(actual)
    if not ref:
        return 1.0 if not hyp else 0.0
    prev = list(range(len(hyp) + 1))
    for i, r_tok in enumerate(ref, 1):
        curr = [i] + [0] * len(hyp)
        for j, h_tok in enumerate(hyp, 1):
            cost = 0 if r_tok == h_tok else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    dist = prev[-1]
    return max(0.0, round(1.0 - dist / len(ref), 3))


def _filter_pcm(pcm: bytes, cutoff_hz: float) -> tuple[bytes, float]:
    hpf = HighPassFilter(cutoff_hz=cutoff_hz)
    out = bytearray()
    for i in range(0, len(pcm) - (len(pcm) % 2), CHUNK_BYTES):
        filtered, _ = hpf.process(pcm[i : i + CHUNK_BYTES])
        out.extend(filtered)
    # Skip the initial 150 ms filter settle transient when measuring steady RMS.
    steady = bytes(out[min(len(out), 4800) :]) or bytes(out)
    return bytes(out), _pcm_rms(steady)


def recommend_profile(
    ambient_pcm: bytes,
    prompt_clips: list[tuple[CalibrationPrompt, bytes, str]],
) -> tuple[AudioProfile, dict[str, Any]]:
    """Derive tuned filter and gate parameters from recorded ambient + voice clips."""
    raw_amb_rms = _pcm_rms(ambient_pcm)
    raw_amb_db = _to_dbfs(raw_amb_rms)

    # Compare 80, 100, 120, and 150 Hz cutoffs on ambient and (when available) actual speech SNR.
    candidate_cutoffs = (80.0, 100.0, 120.0, 150.0)
    cutoffs = {fc: _to_dbfs(_filter_pcm(ambient_pcm, fc)[1]) for fc in candidate_cutoffs}
    rumble_cut_120 = round(raw_amb_db - cutoffs[120.0], 2)

    def _active_speech_dbfs(pcm: bytes, fc: float) -> float:
        filtered_pcm, rms = _filter_pcm(pcm, fc)
        frame_rms = [
            _pcm_rms(filtered_pcm[i : i + CHUNK_BYTES])
            for i in range(0, len(filtered_pcm) - CHUNK_BYTES + 1, CHUNK_BYTES)
        ]
        if frame_rms:
            top_n = max(1, int(len(frame_rms) * 0.4))
            active_rms = sum(sorted(frame_rms, reverse=True)[:top_n]) / top_n
        else:
            active_rms = rms
        return _to_dbfs(active_rms)

    cutoff_snr: dict[float, float] = {}
    if prompt_clips:
        for fc in candidate_cutoffs:
            sp_vals = [_active_speech_dbfs(pcm, fc) for _, pcm, _ in prompt_clips]
            cutoff_snr[fc] = round((sum(sp_vals) / len(sp_vals)) - cutoffs[fc], 2)
        # Pick the lowest cutoff within 0.3 dB of the peak SNR so we don't over-filter quiet rooms.
        best_snr = max(cutoff_snr.values())
        chosen_hz = next(fc for fc in candidate_cutoffs if cutoff_snr[fc] >= best_snr - 0.3)
    else:
        chosen_hz = 120.0 if rumble_cut_120 >= 4.0 else 80.0

    _, amb_hpf_rms = _filter_pcm(ambient_pcm, chosen_hz)
    amb_hpf_db = _to_dbfs(amb_hpf_rms)

    speech_db_values: list[float] = []
    speech_peaks: list[float] = []
    prompt_scores: list[dict[str, Any]] = []
    for prompt, pcm, transcript in prompt_clips:
        active_db = _active_speech_dbfs(pcm, chosen_hz)
        speech_db_values.append(active_db)
        speech_peaks.append(_pcm_peak(pcm))
        acc = word_accuracy(prompt.text, transcript)
        prompt_scores.append(
            {
                "id": prompt.id,
                "expected": prompt.text,
                "heard": transcript,
                "word_accuracy": acc,
                "speech_dbfs": active_db,
                "snr_db": round(active_db - amb_hpf_db, 1),
            }
        )

    speech_db = round(sum(speech_db_values) / len(speech_db_values), 2) if speech_db_values else None
    snr_db = round(speech_db - amb_hpf_db, 1) if speech_db is not None else None
    avg_acc = (
        round(sum(row["word_accuracy"] for row in prompt_scores) / len(prompt_scores), 3) if prompt_scores else None
    )

    # Tune onset/hold ratios safely from measured SNR so noisy rooms reject fan noise without clipping quiet speech.
    if snr_db is not None and snr_db < 12.0:
        onset_ratio, hold_ratio = 1.35, 1.15
    elif snr_db is not None and snr_db > 22.0:
        onset_ratio, hold_ratio = 1.75, 1.35
    else:
        onset_ratio, hold_ratio = 1.5, 1.25

    clipping = any(peak >= 0.95 for peak in speech_peaks)
    profile = AudioProfile(
        highpass_hz=chosen_hz,
        onset_prob=0.55,
        hold_prob=0.45,
        onset_ratio=onset_ratio,
        hold_ratio=hold_ratio,
        pause_frames=DEFAULT_PAUSE_FRAMES,
        ambient_raw_dbfs=raw_amb_db,
        ambient_hpf_dbfs=amb_hpf_db,
        speech_hpf_dbfs=speech_db,
        snr_db=snr_db,
        word_accuracy=avg_acc,
        calibrated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    report: dict[str, Any] = {
        "ambient_raw_dbfs": raw_amb_db,
        "ambient_peak_dbfs": _to_dbfs(_pcm_peak(ambient_pcm)),
        "cutoff_comparison_dbfs": cutoffs,
        "rumble_cut_120hz_db": rumble_cut_120,
        "chosen_highpass_hz": chosen_hz,
        "speech_hpf_dbfs": speech_db,
        "snr_db": snr_db,
        "word_accuracy": avg_acc,
        "clipping_detected": clipping,
        "prompts": prompt_scores,
    }
    return profile, report


def _write_wav(path: Path, pcm: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    aligned = pcm[: len(pcm) - (len(pcm) % 2)]
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(aligned)


async def _record_seconds(seconds: float) -> bytes:
    target_bytes = int(seconds * SAMPLE_RATE * 2)
    proc = await asyncio.create_subprocess_exec(
        "parec",
        "--raw",
        "--client-name=Tandem-Calibrate",
        "--format=s16le",
        "--channels=1",
        "--rate=16000",
        "--latency-msec=40",
        stdout=asyncio.subprocess.PIPE,
    )
    assert proc.stdout
    buf = bytearray()
    try:
        while len(buf) < target_bytes:
            chunk = await proc.stdout.readexactly(min(CHUNK_BYTES, target_bytes - len(buf)))
            buf.extend(chunk)
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
        await proc.communicate()
    return bytes(buf)


async def _record_one_utterance(
    voiced: Callable[[bytes], bool],
    preprocess: Callable[[bytes], bytes],
    *,
    max_seconds: float = PROMPT_MAX_SECONDS,
    pause_frames: int = DEFAULT_PAUSE_FRAMES + 4,
) -> bytes:
    """Record until the user speaks and pauses (or hits max_seconds)."""
    proc = await asyncio.create_subprocess_exec(
        "parec",
        "--raw",
        "--client-name=Tandem-Calibrate",
        "--format=s16le",
        "--channels=1",
        "--rate=16000",
        "--latency-msec=40",
        stdout=asyncio.subprocess.PIPE,
    )
    assert proc.stdout
    raw_buf = bytearray()
    max_frames = int(max_seconds * SAMPLE_RATE * 2 / CHUNK_BYTES)
    heard_speech = False
    consecutive = 0
    quiet = 0
    try:
        for _ in range(max_frames):
            raw = await proc.stdout.readexactly(CHUNK_BYTES)
            raw_buf.extend(raw)
            filtered = preprocess(raw)
            speaking = voiced(filtered)
            if not heard_speech:
                consecutive = consecutive + 1 if speaking else 0
                if consecutive >= 2:
                    heard_speech = True
                    quiet = 0
            else:
                quiet = 0 if speaking else quiet + 1
                if quiet >= pause_frames:
                    break
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
        await proc.communicate()
    return bytes(raw_buf)


async def run_interactive(
    *, save: bool = True, out_dir: Path | None = None, notify: bool = False
) -> tuple[AudioProfile, dict[str, Any]]:
    """Run the interactive ambient + 7-line onboarding calibration on the live microphone."""
    import transcribe_cpp
    from tandem.voice import HANDY_VAD, parakeet_path

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    clip_dir = out_dir or (Path.home() / ".local/state/tandem/calibration" / stamp)
    clip_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as work, voice_status(work, enabled=notify, live=True) as overlay:

        def show(msg: str) -> None:
            if notify:
                overlay(msg)

        print("Tandem mic & voice onboarding")
        print("-----------------------------")
        print(f"Step 1/2 · Stay quiet for {int(AMBIENT_SECONDS)} seconds while I measure your room noise…", flush=True)
        show(f"Calibration · Stay quiet for {int(AMBIENT_SECONDS)}s while I measure your room…")
        await asyncio.sleep(0.8)
        ambient_pcm = await _record_seconds(AMBIENT_SECONDS)
        _write_wav(clip_dir / "ambient.wav", ambient_pcm)

        raw_amb_db = _to_dbfs(_pcm_rms(ambient_pcm))
        _, hpf_rms = _filter_pcm(ambient_pcm, DEFAULT_HIGHPASS_HZ)
        print(
            f"Room baseline: raw {raw_amb_db:.1f} dBFS -> {_to_dbfs(hpf_rms):.1f} dBFS after 120 Hz filter.\n",
            flush=True,
        )
        show("Room measured · Loading speech model…")

        print("Step 2/2 · Read each line aloud at your normal desk distance, pausing briefly after each one.")
        print("Each phrase also shows a real command Tandem understands.\n", flush=True)

        prompt_clips: list[tuple[CalibrationPrompt, bytes, str]] = []
        with (
            transcribe_cpp.Model(parakeet_path()) as model,
            model.session(n_threads=1) as speech,
            transcribe_cpp.Model(HANDY_VAD, backend="cpu") as det,
            det.vad_session(n_threads=1) as vad,
        ):
            hpf = HighPassFilter(cutoff_hz=DEFAULT_HIGHPASS_HZ)
            gate = AdaptiveVoiceGate()
            # Seed the gate on the ambient baseline we just recorded.
            for i in range(0, len(ambient_pcm) - CHUNK_BYTES + 1, CHUNK_BYTES):
                f_chunk, rms = hpf.process(ambient_pcm[i : i + CHUNK_BYTES])
                prob = float(vad.stream_feed(pcm16_to_float(f_chunk)).probs[0])
                gate.evaluate(prob, rms, active=False)

            last_rms = 0.0
            active = False

            def pre(chunk: bytes) -> bytes:
                nonlocal last_rms
                f_chunk, last_rms = hpf.process(chunk)
                return f_chunk

            def is_voiced(chunk: bytes) -> bool:
                nonlocal active
                p = float(vad.stream_feed(pcm16_to_float(chunk)).probs[0])
                active = gate.evaluate(p, last_rms, active=active)
                return active

            for idx, prompt in enumerate(CALIBRATION_PROMPTS, 1):
                print(f"[{idx}/{len(CALIBRATION_PROMPTS)}]  “{prompt.text}”")
                print(f"       ({prompt.teaches})", flush=True)
                show(f"{idx}/{len(CALIBRATION_PROMPTS)} · Say: “{prompt.text}”\n{prompt.teaches}…")
                last_rms = 0.0
                active = False

                pcm = await _record_one_utterance(is_voiced, pre)
                _write_wav(clip_dir / f"{idx:02d}-{prompt.id}.wav", pcm)
                filtered_pcm, _ = _filter_pcm(pcm, DEFAULT_HIGHPASS_HZ)
                result = await asyncio.to_thread(speech.run, pcm16_to_float(filtered_pcm))
                heard = str(result.text).strip()
                acc = word_accuracy(prompt.text, heard)
                print(f"       Heard: “{heard}”  (match: {round(acc * 100)}%)\n", flush=True)
                show(f"Heard: “{heard or '(silence)'}” ({round(acc * 100)}%)")
                await asyncio.sleep(1.1)
                prompt_clips.append((prompt, pcm, heard))

        profile, report = recommend_profile(ambient_pcm, prompt_clips)
        (clip_dir / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        if save:
            saved = save_audio_profile(profile)
            print(f"Saved calibrated audio profile to {saved}")
        summary = (
            f"Calibrated · SNR {profile.snr_db} dB · {round((profile.word_accuracy or 0) * 100)}% match · "
            f"{profile.highpass_hz:.0f} Hz filter"
        )
        show(summary)
        print(
            f"Summary · ambient={profile.ambient_raw_dbfs} dBFS -> {profile.ambient_hpf_dbfs} dBFS "
            f"({profile.highpass_hz:.0f} Hz HPF), speech={profile.speech_hpf_dbfs} dBFS, "
            f"SNR={profile.snr_db} dB, accuracy={round((profile.word_accuracy or 0) * 100)}%"
        )
        if report["clipping_detected"]:
            print("Warning: microphone input clipped. Consider lowering input gain slightly.")
        if notify:
            await asyncio.sleep(2.5)
    return profile, report


def print_script() -> None:
    """Print the onboarding calibration script without opening the microphone."""
    print("Tandem onboarding script (after a 5-second quiet room check):\n")
    for idx, prompt in enumerate(CALIBRATION_PROMPTS, 1):
        print(f"{idx}. “{prompt.text}”")
        print(f"   Teaches: {prompt.teaches}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--script", action="store_true", help="Print the onboarding script without recording")
    parser.add_argument("--no-save", action="store_true", help="Measure and print report without updating audio.json")
    parser.add_argument("--notify", action="store_true", help="Show prompts on the Quickshell desktop overlay")
    parser.add_argument("--out-dir", type=Path, help="Optional directory to save local calibration WAVs and report")
    args = parser.parse_args()
    if args.script:
        print_script()
        return
    asyncio.run(run_interactive(save=not args.no_save, out_dir=args.out_dir, notify=args.notify))


if __name__ == "__main__":
    main()
