"""Lightweight real-time audio front-end for Tandem on noisy desks.

Removes low-frequency fan/HVAC/chassis rumble with a 4th-order Butterworth
high-pass filter (~0.2 ms per 32 ms chunk in pure Python) and tracks a live
adaptive voice-band noise floor so steady or ramping server fans do not mask
speech boundaries.
"""

from __future__ import annotations

import math
from array import array
from dataclasses import dataclass

DEFAULT_SAMPLE_RATE = 16000
DEFAULT_HIGHPASS_HZ = 120.0
MIN_FLOOR_RMS = 1e-4  # -80 dBFS floor so clean digital-zero test clips work unchanged.


def _biquad_highpass(cutoff_hz: float, sample_rate: float, q: float) -> tuple[float, float, float, float, float]:
    w0 = 2.0 * math.pi * cutoff_hz / sample_rate
    alpha = math.sin(w0) / (2.0 * q)
    c = math.cos(w0)
    a0 = 1.0 + alpha
    return (
        (1.0 + c) / (2.0 * a0),
        -(1.0 + c) / a0,
        (1.0 + c) / (2.0 * a0),
        -2.0 * c / a0,
        (1.0 - alpha) / a0,
    )


class HighPassFilter:
    """Streaming 4th-order Butterworth high-pass filter (two cascaded biquads) for 16-bit mono PCM."""

    def __init__(self, cutoff_hz: float = DEFAULT_HIGHPASS_HZ, sample_rate: int = DEFAULT_SAMPLE_RATE) -> None:
        self.cutoff_hz = cutoff_hz
        self.sample_rate = sample_rate
        # Exact 4th-order Butterworth pole Q factors.
        self._stages = (
            _biquad_highpass(cutoff_hz, float(sample_rate), 0.5411961),
            _biquad_highpass(cutoff_hz, float(sample_rate), 1.3065630),
        )
        self._state: list[list[float]] = [[0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]

    def reset(self) -> None:
        """Clear filter delay lines."""
        self._state = [[0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]

    def process(self, pcm: bytes) -> tuple[bytes, float]:
        """Filter one PCM16 chunk and return `(filtered_pcm16, rms)`."""
        if not pcm:
            return b"", 0.0
        xs = [sample / 32768.0 for sample in array("h", pcm)]
        for idx, (b0, b1, b2, a1, a2) in enumerate(self._stages):
            x1, x2, y1, y2 = self._state[idx]
            for i in range(len(xs)):
                x = xs[i]
                y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
                x2, x1 = x1, x
                y2, y1 = y1, y
                xs[i] = y
            self._state[idx] = [x1, x2, y1, y2]

        energy = sum(x * x for x in xs)
        rms = math.sqrt(energy / len(xs))
        out = array("h", (max(-32768, min(32767, round(x * 32768.0))) for x in xs))
        return out.tobytes(), rms


@dataclass
class AdaptiveVoiceGate:
    """Combines Silero VAD probability with a continuously tracked room noise floor.

    The floor adapts downward quickly when the room quiets and upward slowly
    when server fans ramp up, pausing updates whenever speech is detected.
    """

    onset_prob: float = 0.55
    hold_prob: float = 0.45
    high_confidence_prob: float = 0.85
    onset_ratio: float = 1.5  # ~+3.5 dB above live room floor
    hold_ratio: float = 1.25  # ~+2.0 dB above live room floor
    alpha_down: float = 0.15
    alpha_up: float = 0.02
    noise_floor: float | None = None
    _warmup_frames: int = 0

    def floor_dbfs(self) -> float:
        """Current tracked voice-band noise floor in dBFS."""
        floor = max(self.noise_floor or MIN_FLOOR_RMS, MIN_FLOOR_RMS)
        return 20.0 * math.log10(floor)

    def _update_floor(self, rms: float) -> None:
        clamped = max(rms, MIN_FLOOR_RMS)
        if self.noise_floor is None:
            self.noise_floor = clamped
            self._warmup_frames = 1
            return
        if self._warmup_frames < 8:
            # Fast initial convergence during the first ~250 ms after mic opens.
            self._warmup_frames += 1
            self.noise_floor = 0.7 * self.noise_floor + 0.3 * clamped
            return
        alpha = self.alpha_down if clamped < self.noise_floor else self.alpha_up
        self.noise_floor = (1.0 - alpha) * self.noise_floor + alpha * clamped

    def evaluate(self, vad_prob: float, rms: float, *, active: bool, rms_boost: float = 1.0) -> bool:
        """Return True if this frame should count as speech given current VAD and live noise floor."""
        if vad_prob < 0.30:
            if rms_boost <= 1.0:
                self._update_floor(rms)
            return False

        floor = max(self.noise_floor or MIN_FLOOR_RMS, MIN_FLOOR_RMS)
        boost = max(1.0, rms_boost)
        if active:
            if vad_prob >= self.high_confidence_prob and (boost <= 1.0 or rms >= floor * boost):
                return True
            if vad_prob >= self.hold_prob and rms >= floor * self.hold_ratio * boost:
                return True
            if vad_prob < self.hold_prob and boost <= 1.0:
                self._update_floor(rms)
            return False

        if vad_prob >= self.high_confidence_prob and rms >= floor * 1.15 * boost:
            return True
        return vad_prob >= self.onset_prob and rms >= floor * self.onset_ratio * boost
