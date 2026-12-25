#!/usr/bin/env python3
"""Lightweight ambient sound event detector for Home Assistant (numpy-only).

Detects:
  - double_clap : two sharp broadband transients 150-650 ms apart
  - clap        : single sharp transient (optional, disabled by default)
  - baby_cry    : sustained 350-1200 Hz harmonic energy (>= 1.5 s)

Publishes custom HA event `station_sound_event`:
  {"sound": "double_clap" | "baby_cry", "device": "...", "rms": 0.18}

Usage:
  MIC_DEV=plughw:2,0 python3 sound_detector.py

Environment variables (loaded from .env.local if present):
  HA_URL, HA_TOKEN, MIC_DEV (default: plughw:2,0),
  SOUND_DEVICE_NAME (default: station_mic),
  SOUND_DETECT_SINGLE_CLAP (default: 0)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 800  # 50 ms
CHUNK_BYTES = CHUNK_SAMPLES * 2


def load_env_local() -> None:
    for p in (Path(__file__).resolve().parent / ".env.local", Path(".env.local")):
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def post_ha_event(ha_url: str, ha_token: str, sound: str, device: str, rms: float) -> None:
    if not (ha_url and ha_token):
        print(f"[snd ] EVENT {sound} (rms={rms:.3f}) [HA not configured]", flush=True)
        return
    url = f"{ha_url.rstrip('/')}/api/events/station_sound_event"
    body = json.dumps({"sound": sound, "device": device, "rms": round(rms, 4)}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            print(f"[snd ] EVENT {sound} (rms={rms:.3f}) -> HA {resp.status}", flush=True)
    except Exception as e:
        print(f"[snd ] HA event error: {e}", flush=True)


def main() -> None:
    load_env_local()
    ha_url = os.environ.get("HA_URL", "")
    ha_token = os.environ.get("HA_TOKEN", "")
    mic_dev = os.environ.get("MIC_DEV", "plughw:2,0")
    device_name = os.environ.get("SOUND_DEVICE_NAME", "station_mic")
    emit_single = os.environ.get("SOUND_DETECT_SINGLE_CLAP", "0") == "1"

    print(f"[snd ] listening on {mic_dev} (device={device_name})", flush=True)
    proc = subprocess.Popen(
        ["arecord", "-D", mic_dev, "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1", "-t", "raw", "-q"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None

    bg_rms = 0.012
    last_clap_ts = 0.0
    last_emit_ts = 0.0
    cry_streak = 0
    freqs = np.fft.rfftfreq(CHUNK_SAMPLES, d=1.0 / SAMPLE_RATE)
    cry_band = (freqs >= 350) & (freqs <= 1200)
    high_band = freqs > 1800

    try:
        while True:
            raw = proc.stdout.read(CHUNK_BYTES)
            if len(raw) < CHUNK_BYTES:
                print("[snd ] arecord stream ended", flush=True)
                break
            x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(x * x) + 1e-12))
            peak = float(np.max(np.abs(x)))
            now = time.monotonic()

            # Slow adaptive noise floor
            if rms < bg_rms * 2.0:
                bg_rms = 0.98 * bg_rms + 0.02 * max(rms, 0.002)

            spec = np.abs(np.fft.rfft(x * np.hanning(CHUNK_SAMPLES)))
            total_e = float(np.sum(spec) + 1e-9)
            cry_ratio = float(np.sum(spec[cry_band]) / total_e)
            high_ratio = float(np.sum(spec[high_band]) / total_e)

            # Clap: sharp high-peak broadband transient well above background
            if peak > 0.35 and rms > max(0.07, bg_rms * 4.5) and high_ratio > 0.25 and (peak / (rms + 1e-6)) > 3.2:
                dt = now - last_clap_ts
                if 0.15 <= dt <= 0.65 and (now - last_emit_ts) > 1.2:
                    last_clap_ts = 0.0
                    last_emit_ts = now
                    post_ha_event(ha_url, ha_token, "double_clap", device_name, rms)
                elif dt > 0.65:
                    last_clap_ts = now
                    if emit_single and (now - last_emit_ts) > 0.8:
                        last_emit_ts = now
                        post_ha_event(ha_url, ha_token, "clap", device_name, rms)

            # Baby cry: sustained energy concentrated in 350-1200 Hz (~1.5 s = 30 chunks)
            if rms > max(0.035, bg_rms * 2.8) and cry_ratio > 0.58:
                cry_streak += 1
                if cry_streak >= 30 and (now - last_emit_ts) > 20.0:
                    cry_streak = 0
                    last_emit_ts = now
                    post_ha_event(ha_url, ha_token, "baby_cry", device_name, rms)
            else:
                cry_streak = max(0, cry_streak - 2)
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        proc.wait(timeout=3)


if __name__ == "__main__":
    sys.exit(main() or 0)
