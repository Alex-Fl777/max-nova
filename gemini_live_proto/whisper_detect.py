"""Direct Python port of qprots/station-max whisper_detect.go DSP classifier.

Analyzes 16 kHz mono PCM16 (or float32 in [-1, 1]) audio frames (20 ms = 320 samples)
using four acoustic features:
1. RMS energy (silence / ambient floor rejection)
2. Zero-Crossing Rate (ZCR)
3. Normalized autocorrelation peak (pitch periodicity, 70-350 Hz)
4. High-to-low spectral energy balance (8-sample boxcar moving-average lowpass ~1 kHz)
"""

from __future__ import annotations

import array
import math
from dataclasses import dataclass


SAMPLE_RATE = 16000
FRAME_SIZE = 320  # 20 ms @ 16 kHz


@dataclass
class WhisperStats:
    is_whisper: bool
    active_frames: int
    whisper_frames: int
    voiced_frames: int
    silent_frames: int
    whisper_ratio: float
    voiced_ratio: float
    max_rms: float


class WhisperDetector:
    """Real-time DSP whisper vs. voiced speech detector."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.silent_frames = 0
        self.active_frames = 0
        self.whisper_count = 0
        self.voiced_count = 0
        self.max_rms = 0.0
        self._tail: list[float] = []

    def feed_pcm16(self, pcm_bytes: bytes) -> None:
        """Feed little-endian 16-bit signed mono PCM @ 16 kHz."""
        if not pcm_bytes:
            return
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable <= 0:
            return
        samples = array.array("h")
        samples.frombytes(pcm_bytes[:usable])
        self.feed_samples([s / 32768.0 for s in samples])

    def feed_samples(self, samples: list[float]) -> None:
        """Feed normalized float samples in [-1.0, 1.0]."""
        if not samples:
            return
        buf = self._tail + samples
        pos = 0
        while pos + FRAME_SIZE <= len(buf):
            self._analyze_frame(buf[pos : pos + FRAME_SIZE])
            pos += FRAME_SIZE
        self._tail = buf[pos:]

    def flush(self) -> None:
        """Analyze trailing partial frame if at least 10 ms (160 samples)."""
        if len(self._tail) >= 160:
            self._analyze_frame(self._tail)
        self._tail = []

    def _analyze_frame(self, frame: list[float]) -> None:
        n = len(frame)
        if n < 80:
            return

        # 1. RMS Energy
        rms = math.sqrt(sum(v * v for v in frame) / n)
        if rms > self.max_rms:
            self.max_rms = rms
        if rms < 0.0003:
            self.silent_frames += 1
            return
        self.active_frames += 1

        # 2. Zero-Crossing Rate (ZCR)
        zcr_count = 0
        for i in range(1, n):
            a = frame[i]
            b = frame[i - 1]
            if (a >= 0.0 and b < 0.0) or (a < 0.0 and b >= 0.0):
                zcr_count += 1
        zcr = zcr_count / (n - 1)

        # 3. Normalized Autocorrelation Peak (70 Hz to 350 Hz)
        min_lag = 45  # ~355 Hz @ 16 kHz
        max_lag = min(228, n - 20)  # ~70 Hz @ 16 kHz
        max_r = 0.0
        for lag in range(min_lag, max_lag + 1):
            num = 0.0
            den1 = 0.0
            den2 = 0.0
            limit = n - lag
            for i in range(limit):
                x0 = frame[i]
                x1 = frame[i + lag]
                num += x0 * x1
                den1 += x0 * x0
                den2 += x1 * x1
            den = math.sqrt(den1 * den2)
            if den > 1e-9:
                r = num / den
                if r > max_r:
                    max_r = r

        # 4. High-to-Low Spectral Energy Balance (8-sample boxcar lowpass ~1 kHz)
        low_sum_sq = 0.0
        high_sum_sq = 0.0
        ma = 0.0
        for i in range(n):
            v = frame[i]
            ma += v
            if i >= 8:
                ma -= frame[i - 8]
                low_val = ma / 8.0
                high_val = v - low_val
                low_sum_sq += low_val * low_val
                high_sum_sq += high_val * high_val
        spec_ratio = (high_sum_sq + 1e-6) / (low_sum_sq + 1e-6)

        if max_r >= 0.38 and zcr < 0.22 and spec_ratio < 1.10:
            self.voiced_count += 1
        elif max_r < 0.38 or (zcr >= 0.15 and spec_ratio >= 1.05):
            self.whisper_count += 1

    def stats(self) -> WhisperStats:
        self.flush()
        whisper_ratio = (
            self.whisper_count / self.active_frames if self.active_frames > 0 else 0.0
        )
        voiced_ratio = (
            self.voiced_count / self.active_frames if self.active_frames > 0 else 0.0
        )
        is_whisper = (
            self.active_frames >= 5
            and self.whisper_count > self.voiced_count
            and (voiced_ratio <= 0.28 or self.voiced_count <= 4)
            and whisper_ratio >= 0.30
        )
        return WhisperStats(
            is_whisper=is_whisper,
            active_frames=self.active_frames,
            whisper_frames=self.whisper_count,
            voiced_frames=self.voiced_count,
            silent_frames=self.silent_frames,
            whisper_ratio=round(whisper_ratio, 2),
            voiced_ratio=round(voiced_ratio, 2),
            max_rms=round(self.max_rms, 4),
        )

    def is_whisper(self) -> bool:
        return self.stats().is_whisper
