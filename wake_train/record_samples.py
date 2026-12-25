#!/usr/bin/env python3
"""
Interactive recorder for custom wake-word samples ('aurora' / 'olivia').
Records 16 kHz mono 16-bit PCM WAV clips optimized for microWakeWord (.tflite)
and openWakeWord (.onnx) training.

Usage (Windows with d:\\travel\\yamax\\.venv):
  python3 wake_train/record_samples.py --word aurora --speaker user1 --count 25
  python3 wake_train/record_samples.py --word aurora --speaker user2 --count 25
  python3 wake_train/record_samples.py --word olivia --speaker user1 --count 25
  python3 wake_train/record_samples.py --word olivia --speaker user2 --count 25
"""

from __future__ import annotations

import argparse
import time
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd

SR = 16000
DUR_S = 2.0


def save_wav(path: Path, data: np.ndarray, sr: int = SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(data * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--word", required=True, choices=["aurora", "olivia"])
    ap.add_argument("--speaker", required=True, help="Speaker label, e.g. user1 or user2")
    ap.add_argument("--count", type=int, default=25)
    ap.add_argument("--dur", type=float, default=DUR_S)
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "samples"))
    args = ap.parse_args()

    out_dir = Path(args.out) / args.word / args.speaker
    out_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(out_dir.glob("*.wav"))
    start_idx = len(existing) + 1

    label_ru = "Аврора" if args.word == "aurora" else "Оливия"
    tips = [
        "обычно, с 1 м",
        "чуть тише (вечерний режим)",
        "шёпотом",
        "с расстояния 2–3 м",
        "чуть быстрее",
        "немного громче",
    ]
    print(f"Запись {args.count} сэмплов '{label_ru}' ({args.word}) для '{args.speaker}' -> {out_dir}")
    print("Нажми Enter перед каждой записью (или Ctrl+C чтобы остановиться).\n")

    for i in range(args.count):
        tip = tips[i % len(tips)]
        idx = start_idx + i
        input(f"[{i+1}/{args.count}] ({tip}) Enter -> говори «{label_ru}»...")
        print("  ● запись...", end="", flush=True)
        audio = sd.rec(int(args.dur * SR), samplerate=SR, channels=1, dtype="float32")
        sd.wait()
        peak = float(np.max(np.abs(audio)))
        fname = out_dir / f"{args.word}_{args.speaker}_{idx:03d}.wav"
        save_wav(fname, audio.reshape(-1))
        status = "OK" if peak >= 0.03 else "ТИХО! (повтори ближе к микрофону)"
        print(f" сохранено {fname.name} (peak={peak:.2f}) [{status}]")
        time.sleep(0.15)

    print(f"\nГотово! Всего файлов в {out_dir}: {len(list(out_dir.glob('*.wav')))}")


if __name__ == "__main__":
    main()
