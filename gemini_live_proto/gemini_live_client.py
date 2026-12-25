"""Gemini Live WebSocket client (gemini-4-live default) with:
- Multi-key rotation (GEMINI_API_KEYS / GEMINI_API_KEY) on quota / 429 / connection errors
- DSP whisper detection (whisper_detect.py) -> quiet prompt + reply gain scaling
- Smart home tools: get_time, ha_get_states, ha_call_service, station_led, no_request, end_conversation
- Optional audio playback directly on Yandex Station Max via Home Assistant media_player

Usage:
  1. Offline self-test:
       python gemini_live_client.py --selftest
  2. Live text test (returns spoken reply WAV + optionally plays on Station Max):
       python gemini_live_client.py --text "Который час и какая температура?" --out reply.wav --play-on-station
  3. Live WAV test (16 kHz mono PCM16, with whisper detection):
       python gemini_live_client.py --wav normal.wav --out reply.wav --play-on-station
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime
import functools
import http.server
import json
import math
import os
import random
import socket
import struct
import sys
import threading
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp

from whisper_detect import SAMPLE_RATE, WhisperDetector


ENDPOINT = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
DEFAULT_MODEL = "gemini-4-live"
DEFAULT_VOICE = "Ursa"
DEFAULT_SPEED = 1.15
DEFAULT_HA_URL = os.environ.get("HA_URL", "")
DEFAULT_STATION_UI = os.environ.get("STATION_UI_URL", "")
DEFAULT_MEDIA_PLAYER = "media_player.iandeks_stantsiia_maks_media_player"
LIVE_OUTPUT_RATE = 24000
LIVE_CHUNK_SAMPLES = SAMPLE_RATE // 10  # 100 ms @ 16 kHz
MIC_TAIL_S = 0.200
BARGE_IN_SEED_S = 0.300
LIVE_STALL_S = 20.0
WHISPER_REPLY_GAIN = 0.35

BASE_PROMPT = (
    "Ты голосовой помощник умной колонки Яндекс Станция Макс. Отвечай по-русски коротко, "
    "живо и естественно (1–2 предложения). Используй инструменты:\n"
    "- get_time для даты и времени;\n"
    "- ha_get_states для проверки температуры, влажности, давления и состояния устройств "
    "(например sensor.room_temperature, sensor.room_humidity, "
    "switch.desk_lamp);\n"
    "- ha_call_service для управления устройствами (например switch/turn_on/switch.desk_lamp);\n"
    "- station_led для смены визуализации экрана и кольца (clockBars, barsBottom, barsCenter, flame, "
    "waveCenter, pads, bricksSmall, ring_vu, ring_off).\n"
    "Если в услышанном нет обращения к тебе — вызови no_request и ничего не говори. "
    "Если пользователь просит закончить разговор — вызови end_conversation.\n"
    "КРИТИЧЕСКИ ВАЖНО: называй ТОЧНЫЕ числа из ответа инструментов (времени, температуры, влажности, давления). "
    "НЕ округляй, НЕ заменяй и НЕ выдумывай значения (например, если вернулось 23.6 — скажи "
    "«двадцать три и шесть» или «23,6 градуса», а если время 11:42 — скажи «одиннадцать сорок два»)."
)
WHISPER_PROMPT_SUFFIX = (
    "\nВАЖНО: пользователь говорит ШЁПОТОМ. Отвечай очень тихо, спокойно и кратко, "
    "как будто шепчешь в ночной комнате."
)


def load_env_local(path: Path | None = None) -> None:
    """Load simple KEY=VALUE pairs from .env.local without overwriting existing env vars."""
    env_path = path or (Path(__file__).resolve().parent / ".env.local")
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def mask_key(key: str) -> str:
    if len(key) <= 12:
        return "***"
    return f"{key[:7]}...{key[-5:]}"


def get_api_keys() -> list[str]:
    raw_multi = os.environ.get("GEMINI_API_KEYS", "")
    keys = [k.strip() for k in raw_multi.split(",") if k.strip()]
    single = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    if single.strip() and single.strip() not in keys:
        keys.insert(0, single.strip())
    return keys


class KeyPool:
    """Simple round-robin API key rotator."""

    def __init__(self, keys: list[str]) -> None:
        self._keys = list(keys)
        self._idx = 0

    def __len__(self) -> int:
        return len(self._keys)

    def current(self) -> str:
        if not self._keys:
            raise ValueError("No Gemini API keys configured")
        return self._keys[self._idx % len(self._keys)]

    def rotate(self) -> str:
        if not self._keys:
            raise ValueError("No Gemini API keys configured")
        self._idx = (self._idx + 1) % len(self._keys)
        return self._keys[self._idx]


def default_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "get_time",
            "description": "Возвращает текущие локальные дату и время.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "ha_get_states",
            "description": "Читает текущее состояние сущности Home Assistant (температура, влажность, давление, статус розетки).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "entity_id": {"type": "STRING"},
                },
                "required": ["entity_id"],
            },
        },
        {
            "name": "ha_call_service",
            "description": "Вызывает сервис Home Assistant (свет, розетки, климат).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "domain": {"type": "STRING"},
                    "service": {"type": "STRING"},
                    "entity_id": {"type": "STRING"},
                },
                "required": ["domain", "service", "entity_id"],
            },
        },
        {
            "name": "station_led",
            "description": "Меняет режим визуализации экрана/кольца Станции Макс: clockBars, barsBottom, barsCenter, flame, waveCenter, pads, bricksSmall, ring_vu, ring_off.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "action": {"type": "STRING"},
                },
                "required": ["action"],
            },
        },
        {
            "name": "no_request",
            "description": "Вызвать, если в аудио не было обращения к ассистенту.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "end_conversation",
            "description": "Завершить голосовой разговор.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
    ]


@dataclass
class LiveConfig:
    api_key: str
    model: str = DEFAULT_MODEL
    voice: str = DEFAULT_VOICE
    prompt: str = BASE_PROMPT
    whisper_mode: bool = False
    endpoint: str = ENDPOINT
    tools: list[dict[str, Any]] = field(default_factory=default_tools)

    def build_setup_message(self) -> dict[str, Any]:
        sys_text = self.prompt + (WHISPER_PROMPT_SUFFIX if self.whisper_mode else "")
        model_name = (
            self.model if self.model.startswith("models/") else f"models/{self.model}"
        )
        setup: dict[str, Any] = {
            "model": model_name,
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": self.voice}
                    }
                },
            },
            "systemInstruction": {"parts": [{"text": sys_text}]},
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
        if self.tools:
            setup["tools"] = [{"functionDeclarations": self.tools}]
        return {"setup": setup}


def _get_ha_token(ha_url: str) -> str:
    tok = os.environ.get("HA_TOKEN", "").strip()
    if tok:
        return tok
    user = os.environ.get("HA_USER", "").strip()
    passwd = os.environ.get("HA_PASS", "").strip()
    if not (user and passwd):
        return ""
    try:
        req1 = urllib.request.Request(
            f"{ha_url}/auth/login_flow",
            data=json.dumps(
                {"client_id": f"{ha_url}/", "handler": ["homeassistant", None], "redirect_uri": f"{ha_url}/"}
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req1, timeout=10) as r:
            flow_id = json.loads(r.read().decode())["flow_id"]
        req2 = urllib.request.Request(
            f"{ha_url}/auth/login_flow/{flow_id}",
            data=json.dumps({"client_id": f"{ha_url}/", "username": user, "password": passwd}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req2, timeout=10) as r:
            code = json.loads(r.read().decode())["result"]
        form = f"grant_type=authorization_code&code={code}&client_id={ha_url}/".encode()
        req3 = urllib.request.Request(
            f"{ha_url}/auth/token",
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(req3, timeout=10) as r:
            return json.loads(r.read().decode())["access_token"]
    except Exception:
        return ""


def execute_tool(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Execute a declared tool; returns (response_dict, should_close)."""
    if name == "get_time":
        now = datetime.datetime.now().astimezone()
        return {"time": now.strftime("%H:%M"), "date": now.strftime("%Y-%m-%d")}, False
    if name == "end_conversation":
        return {"ok": True}, True
    if name == "no_request":
        return {"ok": True}, True
    if name == "station_led":
        action = str(args.get("action", "")).strip()
        station_url = os.environ.get("STATION_UI_URL", DEFAULT_STATION_UI).rstrip("/")
        if action in ("ring_vu", "ring_off"):
            ring_val = "vu" if action == "ring_vu" else "off"
            query = f"cmd=viz&ring={ring_val}"
        elif action in ("auto", "clockBars", "barsBottom", "barsCenter", "flame", "waveCenter", "pads", "bricksSmall"):
            query = f"cmd=viz&style={action}"
        else:
            return {"ok": False, "error": f"unsupported station_led action: {action}"}, False
        try:
            with urllib.request.urlopen(f"{station_url}/cgi-bin/api?{query}", timeout=5) as resp:
                return {"ok": True, "status": resp.status, "action": action}, False
        except Exception as exc:
            return {"ok": False, "error": str(exc)}, False
    if name == "ha_get_states":
        ha_url = os.environ.get("HA_URL", DEFAULT_HA_URL).rstrip("/")
        ha_token = _get_ha_token(ha_url)
        entity_id = str(args.get("entity_id", "")).strip()
        if not ha_token:
            return {"ok": False, "error": "HA_TOKEN (or HA_USER/HA_PASS) not set"}, False
        if not entity_id:
            return {"ok": False, "error": "entity_id required"}, False
        req = urllib.request.Request(
            f"{ha_url}/api/states/{entity_id}",
            headers={"Authorization": f"Bearer {ha_token}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode())
            attrs = data.get("attributes") or {}
            return {
                "ok": True,
                "entity_id": entity_id,
                "state": data.get("state"),
                "unit": attrs.get("unit_of_measurement"),
                "friendly_name": attrs.get("friendly_name"),
            }, False
        except Exception as exc:
            return {"ok": False, "error": str(exc)}, False
    if name == "ha_call_service":
        ha_url = os.environ.get("HA_URL", DEFAULT_HA_URL).rstrip("/")
        ha_token = _get_ha_token(ha_url)
        if not ha_token:
            return {"ok": False, "error": "HA_TOKEN (or HA_USER/HA_PASS) not set", "requested": args}, False
        domain = str(args.get("domain", "")).strip()
        service = str(args.get("service", "")).strip()
        entity_id = str(args.get("entity_id", "")).strip()
        if not (domain and service and entity_id):
            return {"ok": False, "error": "domain, service, entity_id required"}, False
        req = urllib.request.Request(
            f"{ha_url}/api/services/{domain}/{service}",
            data=json.dumps({"entity_id": entity_id}).encode("utf-8"),
            headers={"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return {"ok": True, "status": resp.status}, False
        except Exception as exc:
            return {"ok": False, "error": str(exc)}, False
    return {"error": f"unknown tool: {name}"}, False


def scale_pcm16(pcm_bytes: bytes, gain: float) -> bytes:
    if gain >= 0.999 or not pcm_bytes:
        return pcm_bytes
    count = len(pcm_bytes) // 2
    samples = struct.unpack(f"<{count}h", pcm_bytes[: count * 2])
    scaled = [max(-32768, min(32767, int(s * gain))) for s in samples]
    return struct.pack(f"<{count}h", *scaled)


def change_speed_pcm16(pcm_bytes: bytes, speed: float, rate: int = LIVE_OUTPUT_RATE) -> bytes:
    """Pitch-preserving overlap-add time-scale (Hann window) using numpy."""
    if not pcm_bytes or abs(speed - 1.0) < 0.01:
        return pcm_bytes
    import numpy as np

    x = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32)
    win_len = int(rate * 0.032)  # 32 ms
    hop_out = win_len // 2
    hop_in = int(round(hop_out * speed))
    if len(x) < win_len * 2 or hop_in <= 0:
        return pcm_bytes
    window = np.hanning(win_len).astype(np.float32)
    n_frames = max(1, (len(x) - win_len) // hop_in + 1)
    out_len = (n_frames - 1) * hop_out + win_len
    out = np.zeros(out_len, dtype=np.float32)
    norm = np.zeros(out_len, dtype=np.float32)
    for i in range(n_frames):
        src = i * hop_in
        dst = i * hop_out
        if src + win_len > len(x):
            break
        out[dst : dst + win_len] += x[src : src + win_len] * window
        norm[dst : dst + win_len] += window
    mask = norm > 1e-4
    out[mask] /= norm[mask]
    return np.clip(out, -32768, 32767).astype(np.int16).tobytes()


def record_from_mic(max_sec: float = 10.0, silence_sec: float = 1.2, rms_threshold: float = 0.015) -> bytes:
    """Record a single utterance from the default microphone (16 kHz mono PCM16) with simple VAD."""
    import numpy as np
    import sounddevice as sd

    block = 1600  # 100 ms @ 16 kHz
    max_blocks = int(max_sec * 10)
    silence_blocks = max(3, int(silence_sec * 10))
    chunks: list[bytes] = []
    started = False
    silent_run = 0
    print(f"[mic  ] listening (up to {max_sec:.0f}s, speak now)...")
    with sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=block) as stream:
        for _ in range(max_blocks):
            data, _ = stream.read(block)
            raw = bytes(data)
            arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(arr * arr)))
            if rms >= rms_threshold:
                started = True
                silent_run = 0
                chunks.append(raw)
            elif started:
                chunks.append(raw)
                silent_run += 1
                if silent_run >= silence_blocks:
                    break
    print(f"[mic  ] captured {len(chunks) * 0.1:.1f}s of speech")
    return b"".join(chunks)


def read_wav_pcm16_16k(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != SAMPLE_RATE:
            raise ValueError(
                f"Expected mono PCM16 @ {SAMPLE_RATE} Hz, got "
                f"ch={wf.getnchannels()} width={wf.getsampwidth()} rate={wf.getframerate()}"
            )
        return wf.readframes(wf.getnframes())


def write_wav_pcm16(path: Path, pcm_bytes: bytes, rate: int = LIVE_OUTPUT_RATE) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm_bytes)


def _local_ip_for(target_host: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_host, 80))
        return s.getsockname()[0]
    finally:
        s.close()


def play_wav_on_station(wav_path: Path, entity_id: str = DEFAULT_MEDIA_PLAYER, hold_s: float = 12.0) -> None:
    ha_url = os.environ.get("HA_URL", DEFAULT_HA_URL).rstrip("/")
    ha_token = _get_ha_token(ha_url)
    if not ha_token:
        print("[play ] skipped: HA_TOKEN (or HA_USER/HA_PASS) not set")
        return
    ha_host = ha_url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    local_ip = _local_ip_for(ha_host)
    handler = functools.partial(
        http.server.SimpleHTTPRequestHandler,
        directory=str(wav_path.resolve().parent),
    )
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0", 0), handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    url = f"http://{local_ip}:{port}/{wav_path.name}"
    print(f"[play ] serving {url} -> {entity_id}")
    try:
        req = urllib.request.Request(
            f"{ha_url}/api/services/media_player/play_media",
            data=json.dumps(
                {
                    "entity_id": entity_id,
                    "media_content_id": url,
                    "media_content_type": "music",
                }
            ).encode("utf-8"),
            headers={"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(f"[play ] HA status={resp.status}")
        threading.Event().wait(hold_s)
    finally:
        httpd.shutdown()
        httpd.server_close()


def _is_retryable_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in ("429", "quota", "resource_exhausted", "rate", "timeout", "503"))


async def _recv_ws_json(ws: aiohttp.ClientWebSocketResponse, timeout: float) -> dict[str, Any]:
    msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
    if msg.type == aiohttp.WSMsgType.TEXT:
        return json.loads(msg.data)
    if msg.type == aiohttp.WSMsgType.BINARY:
        return json.loads(msg.data.decode("utf-8"))
    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
        raise RuntimeError(f"WebSocket closed: type={msg.type} data={msg.data}")
    raise RuntimeError(f"Unexpected WebSocket frame: type={msg.type}")


async def run_live_session(
    *,
    key_pool: KeyPool,
    model: str,
    voice: str,
    speed: float,
    out_path: Path,
    wav_path: Path | None = None,
    text_prompt: str | None = None,
    use_mic: bool = False,
    max_sec: float = 10.0,
    play_on_station: bool = False,
    media_player: str = DEFAULT_MEDIA_PLAYER,
) -> None:
    pcm = b""
    is_whisper = False
    if use_mic:
        pcm = record_from_mic(max_sec=max_sec)
        if not pcm:
            print("[mic  ] no speech detected, exiting")
            return
    elif wav_path is not None:
        pcm = read_wav_pcm16_16k(wav_path)
    if pcm:
        detector = WhisperDetector()
        detector.feed_pcm16(pcm)
        w_stats = detector.stats()
        is_whisper = w_stats.is_whisper
        print(f"[whisper] {w_stats}")

    last_err: Exception | None = None
    for attempt in range(max(1, len(key_pool))):
        api_key = key_pool.current()
        print(f"[key  ] attempt {attempt + 1}/{len(key_pool)} using {mask_key(api_key)} model={model}")
        cfg = LiveConfig(
            api_key=api_key,
            model=model,
            voice=voice,
            whisper_mode=is_whisper,
        )
        url = f"{cfg.endpoint}?key={cfg.api_key}"
        reply_audio = bytearray()
        out_text: list[str] = []
        in_text: list[str] = []
        try:
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(url, heartbeat=20) as ws:
                    await ws.send_json(cfg.build_setup_message())
                    first = await _recv_ws_json(ws, timeout=12.0)
                    if "error" in first:
                        raise RuntimeError(f"Setup error: {first['error']}")
                    if "setupComplete" not in first:
                        raise RuntimeError(f"Expected setupComplete, got: {first}")
                    print("[live ] setupComplete")

                    if pcm:
                        chunk_bytes = LIVE_CHUNK_SAMPLES * 2
                        for off in range(0, len(pcm), chunk_bytes):
                            chunk = pcm[off : off + chunk_bytes]
                            await ws.send_json(
                                {
                                    "realtimeInput": {
                                        "audio": {
                                            "mimeType": f"audio/pcm;rate={SAMPLE_RATE}",
                                            "data": base64.b64encode(chunk).decode("ascii"),
                                        }
                                    }
                                }
                            )
                        await ws.send_json({"realtimeInput": {"audioStreamEnd": True}})
                    elif text_prompt:
                        await ws.send_json(
                            {
                                "clientContent": {
                                    "turns": [{"role": "user", "parts": [{"text": text_prompt}]}],
                                    "turnComplete": True,
                                }
                            }
                        )

                    should_close = False
                    waiting_tool_reply = False
                    while not should_close:
                        msg = await _recv_ws_json(ws, timeout=LIVE_STALL_S)
                        if "error" in msg:
                            raise RuntimeError(f"Gemini Live error: {msg['error']}")
                        if "toolCall" in msg:
                            responses = []
                            for fc in msg["toolCall"].get("functionCalls", []):
                                res, close_now = execute_tool(fc["name"], fc.get("args") or {})
                                responses.append({"id": fc["id"], "name": fc["name"], "response": res})
                                print(f"[tool ] {fc['name']}({fc.get('args')}) -> {res}")
                                if close_now:
                                    should_close = True
                            if responses:
                                waiting_tool_reply = True
                                await ws.send_json({"toolResponse": {"functionResponses": responses}})
                        sc = msg.get("serverContent")
                        if not sc:
                            continue
                        if sc.get("inputTranscription", {}).get("text"):
                            in_text.append(sc["inputTranscription"]["text"])
                        if sc.get("outputTranscription", {}).get("text"):
                            out_text.append(sc["outputTranscription"]["text"])
                        mt = sc.get("modelTurn") or {}
                        for part in mt.get("parts") or []:
                            inline = part.get("inlineData") or {}
                            mime = inline.get("mimeType", "")
                            if mime.startswith("audio/pcm") and inline.get("data"):
                                reply_audio.extend(base64.b64decode(inline["data"]))
                                waiting_tool_reply = False
                        if sc.get("turnComplete") and not waiting_tool_reply and (reply_audio or out_text or sc.get("interactionStatus") == "IDLE"):
                            break

            final_audio = bytes(reply_audio)
            if abs(speed - 1.0) >= 0.01:
                final_audio = change_speed_pcm16(final_audio, speed, rate=LIVE_OUTPUT_RATE)
            if is_whisper:
                final_audio = scale_pcm16(final_audio, WHISPER_REPLY_GAIN)
            write_wav_pcm16(out_path, final_audio, rate=LIVE_OUTPUT_RATE)
            if in_text:
                print(f"[input] {''.join(in_text).strip()}")
            print(f"[reply] {''.join(out_text).strip()}")
            dur_s = len(final_audio) / (LIVE_OUTPUT_RATE * 2)
            print(
                f"[audio] saved {len(final_audio)} bytes ({dur_s:.2f}s) to {out_path} "
                f"(voice={voice}, speed={speed}, whisper_gain={WHISPER_REPLY_GAIN if is_whisper else 1.0})"
            )
            if play_on_station and final_audio:
                play_wav_on_station(out_path, entity_id=media_player, hold_s=max(6.0, dur_s + 3.0))
            return
        except Exception as exc:
            last_err = exc
            print(f"[warn ] key {mask_key(api_key)} failed: {exc}")
            if _is_retryable_error(exc) and attempt + 1 < len(key_pool):
                nxt = key_pool.rotate()
                print(f"[key  ] rotating to {mask_key(nxt)}")
                continue
            break
    if last_err:
        raise last_err


def run_selftest() -> int:
    # 1. Whisper DSP checks
    det = WhisperDetector()
    n = 320 * 20
    det.feed_samples([0.0] * n)
    s_silence = det.stats()
    assert not s_silence.is_whisper and s_silence.active_frames == 0, s_silence

    det.reset()
    voiced = [
        0.15 * math.sin(2 * math.pi * 150 * i / SAMPLE_RATE)
        + 0.05 * math.sin(2 * math.pi * 300 * i / SAMPLE_RATE)
        for i in range(n)
    ]
    det.feed_samples(voiced)
    s_voiced = det.stats()
    assert not s_voiced.is_whisper and s_voiced.voiced_frames > 0, s_voiced

    det.reset()
    rng = random.Random(42)
    raw = [rng.uniform(-0.004, 0.004) for _ in range(n)]
    whisper = [raw[i] - raw[i - 1] if i > 0 else 0.0 for i in range(n)]
    det.feed_samples(whisper)
    s_whisper = det.stats()
    assert s_whisper.is_whisper, s_whisper

    # 2. KeyPool rotation
    pool = KeyPool(["keyA_12345678", "keyB_12345678"])
    assert pool.current() == "keyA_12345678"
    assert pool.rotate() == "keyB_12345678"
    assert pool.rotate() == "keyA_12345678"

    # 3. Setup JSON validation
    cfg_whsp = LiveConfig(api_key="dummy", whisper_mode=True).build_setup_message()
    assert "ШЁПОТОМ" in cfg_whsp["setup"]["systemInstruction"]["parts"][0]["text"]
    assert cfg_whsp["setup"]["model"] == f"models/{DEFAULT_MODEL}"
    assert len(cfg_whsp["setup"]["tools"][0]["functionDeclarations"]) == 6

    t_res, close_flag = execute_tool("get_time", {})
    assert "time" in t_res and not close_flag

    print("SELFTEST OK")
    print("  model  :", DEFAULT_MODEL)
    print("  keys   :", len(get_api_keys()), "(from env/.env.local)")
    print("  silence:", s_silence)
    print("  voiced :", s_voiced)
    print("  whisper:", s_whisper)
    return 0


def main() -> int:
    load_env_local()
    ap = argparse.ArgumentParser(description="Gemini Live + Whisper + HA prototype")
    ap.add_argument("--selftest", action="store_true", help="Run offline DSP & protocol tests")
    ap.add_argument("--wav", type=Path, help="Input mono PCM16 16 kHz WAV file")
    ap.add_argument("--mic", action="store_true", help="Record live utterance from default microphone")
    ap.add_argument("--max-sec", type=float, default=10.0, help="Max mic recording seconds")
    ap.add_argument("--text", type=str, help="Send a text prompt instead of WAV")
    ap.add_argument("--out", type=Path, default=Path("gemini_reply.wav"), help="Output WAV path")
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL", DEFAULT_MODEL))
    ap.add_argument("--voice", default=os.environ.get("GEMINI_VOICE", DEFAULT_VOICE))
    ap.add_argument("--speed", type=float, default=float(os.environ.get("GEMINI_SPEED", DEFAULT_SPEED)))
    ap.add_argument("--play-on-station", action="store_true", help="Play reply WAV on Station Max via HA")
    ap.add_argument("--media-player", default=DEFAULT_MEDIA_PLAYER)
    args = ap.parse_args()

    if args.selftest:
        return run_selftest()

    if not args.wav and not args.text and not args.mic:
        ap.error("Provide --selftest, --mic, --wav <file.wav>, or --text <prompt>")
    keys = get_api_keys()
    if not keys:
        print("Error: GEMINI_API_KEYS or GEMINI_API_KEY is not set.", file=sys.stderr)
        return 2
    asyncio.run(
        run_live_session(
            key_pool=KeyPool(keys),
            model=args.model,
            voice=args.voice,
            speed=args.speed,
            out_path=args.out,
            wav_path=args.wav,
            text_prompt=args.text,
            use_mic=args.mic,
            max_sec=args.max_sec,
            play_on_station=args.play_on_station,
            media_player=args.media_player,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
