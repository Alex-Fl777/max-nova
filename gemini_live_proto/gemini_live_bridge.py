#!/usr/bin/env python3
"""Full-duplex TCP bridge (port 9090) connecting Yandex Station Max `pulsar-max`
directly to Gemini Live (`gemini-4-live`, voice `ru-ru-podcaster-1`).

Binary frame protocol:
  Header: [msg_type: uint8][length: uint32 little-endian]
  Client -> Server:
    0x01: PCM16 16 kHz mono audio chunk
    0x02: End session
  Server -> Client:
    0x10: PCM16 24 kHz mono reply audio chunk
    0x11: Interrupted (barge-in -> flush speaker immediately)
    0x12: Session done
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import sys
from pathlib import Path
from typing import Any

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gemini_live_satellite as gs
from whisper_detect import WhisperDetector

MSG_AUDIO_IN = 0x01
MSG_END_IN = 0x02
MSG_AUDIO_OUT = 0x10
MSG_INTERRUPT_OUT = 0x11
MSG_DONE_OUT = 0x12

LISTEN_HOST = os.environ.get("BRIDGE_HOST", "0.0.0.0")
LISTEN_PORT = int(os.environ.get("BRIDGE_PORT", "9090"))
IDLE_CLOSE_S = float(os.environ.get("IDLE_CLOSE_S", "35.0"))
WHISPER_GAIN = float(os.environ.get("WHISPER_GAIN", "0.35"))


STOP_FLAG = False
# Global registry of active named timers: list of dicts {id, label, end_at, task}
BRIDGE_TIMERS: list[dict[str, Any]] = []
_TIMER_SEQ = 0
_LAST_LOCAL_ALERTS_TSV = ""

ASSISTANT_MODE_FILE = Path(__file__).resolve().parent / "assistant_mode.txt"
ASSISTANT_MODES: dict[str, dict[str, str]] = {
    "default": {
        "label": "Ассистент",
        "prompt": "",
    },
    "english_tutor": {
        "label": "Тьютор EN",
        "prompt": (
            "\n\nРЕЖИМ ТЬЮТОРА АНГЛИЙСКОГО: Общайся преимущественно на естественном английском языке "
            "(уровень B1-B2). Говори короткими фразами, задавай один встречный вопрос для практики. "
            "Если пользователь ошибается, мягко поправляй и при необходимости кратко поясняй по-русски."
        ),
    },
    "story_quest": {
        "label": "Сказка / квест",
        "prompt": (
            "\n\nРЕЖИМ ИНТЕРАКТИВНОЙ СКАЗКИ И КВЕСТА: Веди тёплую добрую сказку или приключение для ребёнка. "
            "Рассказывай короткими сценами (2-4 предложения) и в конце предлагай 2 понятных варианта выбора, "
            "чтобы ребёнок участвовал в сюжете. Без пугающих сцен."
        ),
    },
}


def _get_assistant_mode() -> str:
    try:
        m = ASSISTANT_MODE_FILE.read_text(encoding="utf-8").strip()
        return m if m in ASSISTANT_MODES else "default"
    except Exception:
        return "default"


def _set_assistant_mode(mode: str) -> str:
    m = mode if mode in ASSISTANT_MODES else "default"
    ASSISTANT_MODE_FILE.write_text(m + "\n", encoding="utf-8")
    return m


def _dim_station_matrix_for_whisper(secs: int = 25) -> None:
    """Write whisper_dim_until epoch on Station Max so idle_ui caps fb4 brightness to 8%."""
    import subprocess
    import time as _t

    until = int(_t.time()) + secs
    try:
        subprocess.run(
            [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                "-p", gs._station_ssh_port(),
                f"root@{gs._station_ssh_host()}",
                f"echo {until} > /data/station-ui/state/whisper_dim_until",
            ],
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        pass


def _sync_local_alerts_to_station(timers: list[dict[str, Any]]) -> None:
    """Push active timer deadlines (+8s grace) to Station Max for offline fallback playback."""
    global _LAST_LOCAL_ALERTS_TSV
    import subprocess
    import time as _t

    now_ts = _t.time()
    default_mel = str(gs._load_alert_conf().get("melody") or "chime")
    lines: list[str] = []
    for t in timers:
        if t.get("fired") or t.get("paused"):
            continue
        end_ts = float(t.get("end_ts", 0))
        if end_ts > now_ts:
            tid = str(t.get("id") or f"t_{int(end_ts)}").replace("\t", "_").replace("\n", "")
            mel = str(t.get("melody") or default_mel)
            if not mel.endswith(".wav"):
                mel = f"alert_{mel}.wav"
            lines.append(f"{tid}\t{int(end_ts) + 8}\t{mel}")
    tsv = "\n".join(lines) + ("\n" if lines else "")
    if tsv == _LAST_LOCAL_ALERTS_TSV:
        return
    try:
        p = subprocess.Popen(
            [
                "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
                "-p", gs._station_ssh_port(),
                f"root@{gs._station_ssh_host()}",
                "mkdir -p /data/station-ui/state && cat > /data/station-ui/state/local_alerts.tsv.tmp && mv -f /data/station-ui/state/local_alerts.tsv.tmp /data/station-ui/state/local_alerts.tsv",
            ],
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        p.communicate(tsv.encode("utf-8"), timeout=6)
        if p.returncode == 0:
            _LAST_LOCAL_ALERTS_TSV = tsv
    except Exception:
        pass


def _prune_timers() -> None:
    BRIDGE_TIMERS[:] = [t for t in BRIDGE_TIMERS if not t["task"].done()]


def _timers_summary() -> dict[str, Any]:
    import time as _t
    _prune_timers()
    now = _t.monotonic()
    items = []
    for t in BRIDGE_TIMERS:
        rem = max(0, int(round(t["end_at"] - now)))
        items.append({"id": t["id"], "label": t["label"], "remaining_seconds": rem})
    if not items:
        return {"ok": True, "timers": [], "spoken": "активных таймеров нет"}
    parts = [f"{it['label']}, осталось {gs.int_to_ru(it['remaining_seconds'])} секунд" for it in items]
    return {"ok": True, "timers": items, "spoken": "; ".join(parts)}


async def send_frame(writer: asyncio.StreamWriter, msg_type: int, payload: bytes = b"") -> None:
    header = struct.pack("<BI", msg_type, len(payload))
    writer.write(header)
    if payload:
        writer.write(payload)
    await writer.drain()


async def recv_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    try:
        hdr = await reader.readexactly(5)
    except (asyncio.IncompleteReadError, ConnectionResetError):
        return None
    msg_type, length = struct.unpack("<BI", hdr)
    if length > 2 * 1024 * 1024:
        return None
    payload = await reader.readexactly(length) if length > 0 else b""
    return msg_type, payload


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info("peername")
    print(f"[br  ] client connected: {peer}", flush=True)
    keys = gs.get_keys()
    if not keys:
        print("[br  ] ERROR: no GEMINI_API_KEYS", flush=True)
        writer.close()
        return

    model = os.environ.get("GEMINI_MODEL", gs.DEFAULT_MODEL)
    voice = os.environ.get("GEMINI_VOICE", gs.DEFAULT_VOICE)
    proxy = os.environ.get("GEMINI_PROXY", "").strip() or None
    api_key = keys[0]

    # Open Gemini Live immediately (don't block on button-press with empty preroll).
    init_pcm = b""
    is_whisper = False
    sys_prompt = gs.SYSTEM_PROMPT + ASSISTANT_MODES[_get_assistant_mode()]["prompt"]

    connector = None
    ws_proxy = proxy
    if proxy and proxy.startswith(("socks5://", "socks4://")):
        from aiohttp_socks import ProxyConnector
        connector = ProxyConnector.from_url(proxy, rdns=True)
        ws_proxy = None

    url = f"{gs.ENDPOINT}?key={api_key}"
    setup = {
        "setup": {
            "model": model if model.startswith("models/") else f"models/{model}",
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
            },
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "realtimeInputConfig": {
                "automaticActivityDetection": {
                    "startOfSpeechSensitivity": "START_SENSITIVITY_HIGH",
                    "prefixPaddingMs": 200,
                    "silenceDurationMs": 500,
                }
            },
            "tools": [{"functionDeclarations": gs.tools_schema()}],
        }
    }

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    last_activity = loop.time()

    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.ws_connect(url, heartbeat=20, proxy=ws_proxy, timeout=aiohttp.ClientWSTimeout(ws_close=5.0)) as ws:
                await ws.send_json(setup)
                m = await asyncio.wait_for(ws.receive(), timeout=12.0)
                raw = m.data.decode("utf-8") if m.type == aiohttp.WSMsgType.BINARY else str(m.data)
                if "setupComplete" not in raw:
                    raise RuntimeError(f"Unexpected setup response: {raw}")
                print(f"[br  ] session READY voice={voice} whisper={is_whisper}", flush=True)
                # Soft ascending two-note chime (C5 -> E5) directly to Station Max
                await send_frame(writer, MSG_AUDIO_OUT, gs._ready_chime_pcm())

                if init_pcm:
                    await ws.send_json({
                        "realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": base64.b64encode(init_pcm).decode("ascii")}}
                    })

                async def pump_up() -> None:
                    nonlocal is_whisper
                    import math
                    chunks = 0
                    total_bytes = 0
                    max_rms = 0.0
                    whisper_buf = bytearray()
                    whisper_checked = False
                    while not stop_event.is_set():
                        frame = await recv_frame(reader)
                        if frame is None or frame[0] == MSG_END_IN:
                            print(f"[br  ] pump_up end chunks={chunks} bytes={total_bytes} peak_rms={max_rms:.4f}", flush=True)
                            stop_event.set()
                            return
                        if frame[0] == MSG_AUDIO_IN and frame[1]:
                            pcm = frame[1]
                            chunks += 1
                            total_bytes += len(pcm)
                            if not whisper_checked and len(whisper_buf) < 32000:
                                whisper_buf.extend(pcm)
                                if len(whisper_buf) >= 32000:
                                    whisper_checked = True
                                    try:
                                        det = WhisperDetector()
                                        if det.is_whisper(bytes(whisper_buf[:32000])):
                                            is_whisper = True
                                            print(f"[br  ] WHISPER detected -> gain={WHISPER_GAIN} + dim matrix", flush=True)
                                            asyncio.create_task(asyncio.to_thread(_dim_station_matrix_for_whisper, 25))
                                    except Exception as e:
                                        print(f"[br  ] whisper check err: {e}", flush=True)
                            usable = len(pcm) - (len(pcm) % 2)
                            if usable > 0:
                                smp = struct.unpack(f"<{usable // 2}h", pcm[:usable])
                                rms = math.sqrt(sum(s * s for s in smp) / (usable // 2)) / 32768.0
                                if rms > max_rms:
                                    max_rms = rms
                            if chunks == 1 or chunks % 50 == 0:
                                print(f"[br  ] rx chunks={chunks} bytes={total_bytes} peak_rms={max_rms:.4f}", flush=True)
                                max_rms = 0.0
                            await ws.send_json({
                                "realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": base64.b64encode(pcm).decode("ascii")}}
                            })

                async def pump_down() -> None:
                    nonlocal last_activity
                    out_buf = bytearray()
                    min_chunk = 4800  # 100 ms @ 24 kHz mono PCM16
                    while not stop_event.is_set():
                        try:
                            msg = await asyncio.wait_for(ws.receive(), timeout=2.0)
                        except asyncio.TimeoutError:
                            if out_buf:
                                await send_frame(writer, MSG_AUDIO_OUT, bytes(out_buf))
                                out_buf.clear()
                            if loop.time() - last_activity > IDLE_CLOSE_S:
                                print("[br  ] idle timeout", flush=True)
                                stop_event.set()
                            continue
                        if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            stop_event.set()
                            return
                        data = json.loads(msg.data.decode("utf-8") if msg.type == aiohttp.WSMsgType.BINARY else msg.data)
                        if "toolCall" in data:
                            last_activity = loop.time()
                            resps = []
                            for fc in data["toolCall"].get("functionCalls", []):
                                name = fc["name"]
                                args = fc.get("args") or {}
                                if name == "set_timer":
                                    import time as _t
                                    global _TIMER_SEQ
                                    secs = int(args.get("seconds") or 0)
                                    label = str(args.get("label") or "таймер").strip()
                                    ring_mode = str(args.get("ring_mode") or "once").strip().lower()
                                    if ring_mode not in ("once", "repeat"):
                                        ring_mode = "once"
                                    if secs > 0:
                                        _TIMER_SEQ += 1
                                        tid = int(_t.time() * 1000) % 1_000_000 + _TIMER_SEQ
                                        end_ts = _t.time() + secs
                                        timers = gs._load_timers()
                                        timers.append({"id": tid, "label": label, "end_ts": end_ts, "fired": False, "ring_mode": ring_mode})
                                        gs._save_timers(timers)
                                        print(f"[br  ] timer SET #{tid} '{label}' ({secs}s, mode={ring_mode})", flush=True)
                                        res, close_now = {"ok": True, "id": tid, "seconds": secs, "label": label, "ring_mode": ring_mode}, False
                                    else:
                                        res, close_now = {"ok": False, "error": "seconds must be > 0"}, False
                                elif name == "list_timers":
                                    import time as _t
                                    now_ts = _t.time()
                                    timers = [t for t in gs._load_timers() if not t.get("fired") and t.get("end_ts", 0) > now_ts]
                                    if not timers:
                                        res = {"ok": True, "timers": [], "spoken": "активных таймеров нет"}
                                    else:
                                        items = [{"id": t["id"], "label": t["label"], "remaining_seconds": max(0, int(t["end_ts"] - now_ts))} for t in timers]
                                        parts = [f"{i['label']}: осталось {gs.int_to_ru(i['remaining_seconds'])} секунд" for i in items]
                                        res = {"ok": True, "timers": items, "spoken": "; ".join(parts)}
                                    close_now = False
                                elif name == "cancel_timer":
                                    import time as _t
                                    now_ts = _t.time()
                                    target_lbl = str(args.get("label") or "").strip().lower()
                                    timers = gs._load_timers()
                                    cancelled = []
                                    keep = []
                                    for t in timers:
                                        if not t.get("fired") and t.get("end_ts", 0) > now_ts and (not target_lbl or target_lbl in ("all", "все", "всё") or target_lbl in str(t.get("label", "")).lower()):
                                            cancelled.append(t["label"])
                                        else:
                                            keep.append(t)
                                    gs._save_timers(keep)
                                    if cancelled:
                                        res = {"ok": True, "cancelled": cancelled, "spoken": f"отменён таймер {', '.join(cancelled)}"}
                                    else:
                                        res = {"ok": False, "cancelled": [], "spoken": "такого активного таймера нет"}
                                    close_now = False
                                else:
                                    res, close_now = gs.execute_tool(name, args)
                                print(f"[br  ] tool {name}({args}) -> {res}", flush=True)
                                resps.append({"id": fc["id"], "name": name, "response": res})
                                if close_now:
                                    stop_event.set()
                            if resps:
                                await ws.send_json({"toolResponse": {"functionResponses": resps}})
                        sc = data.get("serverContent") or {}
                        if sc.get("interrupted"):
                            print("[br  ] interrupted -> barge-in flush", flush=True)
                            out_buf.clear()
                            await send_frame(writer, MSG_INTERRUPT_OUT)
                            last_activity = loop.time()
                        if sc.get("inputTranscription", {}).get("text"):
                            print(f"[br  ] heard: {sc['inputTranscription']['text']}", flush=True)
                            last_activity = loop.time()
                        if sc.get("outputTranscription", {}).get("text"):
                            print(f"[br  ] say  : {sc['outputTranscription']['text']}", flush=True)
                            last_activity = loop.time()
                        for part in (sc.get("modelTurn") or {}).get("parts") or []:
                            inl = part.get("inlineData") or {}
                            if inl.get("mimeType", "").startswith("audio/pcm") and inl.get("data"):
                                pcm = base64.b64decode(inl["data"])
                                if is_whisper:
                                    cnt = len(pcm) // 2
                                    smp = struct.unpack(f"<{cnt}h", pcm[: cnt * 2])
                                    pcm = struct.pack(f"<{cnt}h", *(max(-32768, min(32767, int(s * WHISPER_GAIN))) for s in smp))
                                out_buf.extend(pcm)
                                while len(out_buf) >= min_chunk:
                                    await send_frame(writer, MSG_AUDIO_OUT, bytes(out_buf[:min_chunk]))
                                    del out_buf[:min_chunk]
                                last_activity = loop.time()
                        if sc.get("turnComplete") and out_buf:
                            await send_frame(writer, MSG_AUDIO_OUT, bytes(out_buf))
                            out_buf.clear()

                t1 = asyncio.create_task(pump_up())
                t2 = asyncio.create_task(pump_down())
                await stop_event.wait()
                t1.cancel()
                t2.cancel()
    except Exception as exc:
        err_msg = str(exc)
        for k in keys:
            if k in err_msg:
                err_msg = err_msg.replace(k, gs.mask_key(k))
        print(f"[br  ] err: {err_msg}", flush=True)
    finally:
        try:
            await send_frame(writer, MSG_DONE_OUT)
        except Exception:
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        print(f"[br  ] client closed: {peer}", flush=True)


async def _alarm_scheduler() -> None:
    """Checks alarms.json every 20s; triggers sunrise 10 min early and fires alarm at HH:MM."""
    import datetime as _dt
    import urllib.request as _ur

    while True:
        try:
            now = _dt.datetime.now().astimezone()
            today = now.strftime("%Y-%m-%d")
            now_hm = now.strftime("%H:%M")
            wd = now.weekday()  # 0=Mon .. 6=Sun
            alarms = gs._load_alarms()
            changed = False
            base = os.environ.get("STATION_UI_URL", f"http://{gs._station_ssh_host()}:8088").rstrip("/")

            for a in alarms:
                if not a.get("enabled", True):
                    continue
                rep = str(a.get("repeat") or "once")
                if rep == "weekdays" and wd >= 5:
                    continue
                if rep == "weekends" and wd < 5:
                    continue
                if rep == "days":
                    allowed = [int(d) for d in (a.get("days") or []) if 0 <= int(d) <= 6]
                    if allowed and wd not in allowed:
                        continue
                if rep == "cycle":
                    try:
                        start_d = _dt.date.fromisoformat(str(a.get("cycle_start") or today))
                        c_on = max(1, int(a.get("cycle_on") or 2))
                        c_off = max(1, int(a.get("cycle_off") or 2))
                        delta = (now.date() - start_d).days
                        if delta < 0 or (delta % (c_on + c_off)) >= c_on:
                            continue
                    except Exception:
                        continue
                hh, mm = [int(x) for x in str(a.get("time", "07:00")).split(":")]
                target_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                sunrise_dt = target_dt - _dt.timedelta(minutes=10)
                sunrise_hm = sunrise_dt.strftime("%H:%M")

                if a.get("sunrise", True) and now_hm == sunrise_hm and a.get("last_sunrise") != today:
                    a["last_sunrise"] = today
                    changed = True
                    print(f"[alarm] SUNRISE start for '{a.get('label')}' ({a.get('time')})", flush=True)
                    try:
                        _ur.urlopen(f"{base}/cgi-bin/api?cmd=sunrise_start", timeout=5).read()
                    except Exception as e:
                        print(f"[alarm] sunrise err: {e}", flush=True)

                if now_hm == a.get("time") and a.get("last_fired") != today:
                    a["last_fired"] = today
                    if rep == "once":
                        a["enabled"] = False
                    changed = True
                    print(f"[alarm] FIRE '{a.get('label')}' ({a.get('time')})", flush=True)
                    try:
                        if a.get("music_query"):
                            gs.execute_tool("music_control", {"action": "search", "query": a["music_query"], "target": "station"})
                        elif a.get("sound"):
                            gs.execute_tool("sleep_sound", {"action": "on", "sound": a["sound"]})
                        else:
                            _ur.urlopen(f"{base}/cgi-bin/api?cmd=nightlight_on", timeout=5).read()
                            m = str(a.get("melody") or gs._load_alert_conf().get("melody") or "chime")
                            gs._save_ringing({"active": True, "kind": "alarm", "label": a.get("label", "будильник"), "melody": m, "started_ts": now.timestamp()})
                            gs._play_alert_on_station(m, loop=True)
                    except Exception as e:
                        print(f"[alarm] fire err: {e}", flush=True)

            if changed:
                gs._save_alarms(alarms)
        except Exception as e:
            print(f"[alarm] loop err: {e}", flush=True)
        await asyncio.sleep(20)


async def _timer_and_delayed_scheduler() -> None:
    """Polls persistent timers.json and delayed_actions.json every 1s."""
    import time as _t

    while True:
        try:
            now_ts = _t.time()
            # 1) Persistent timers
            timers = gs._load_timers()
            t_changed = False
            t_keep = []
            for t in timers:
                if t.get("paused"):
                    t_keep.append(t)
                    continue
                if not t.get("fired") and now_ts >= float(t.get("end_ts", 0)):
                    t["fired"] = True
                    t_changed = True
                    lbl = t.get("label", "таймер")
                    rmode = str(t.get("ring_mode") or "once")
                    mel = str(t.get("melody") or gs._load_alert_conf().get("melody") or "chime")
                    print(f"[timer] FIRE '{lbl}' (mode={rmode}, melody={mel})", flush=True)
                    try:
                        if rmode == "repeat":
                            gs._save_ringing({"active": True, "kind": "timer", "label": lbl, "melody": mel, "started_ts": now_ts})
                            gs._play_alert_on_station(mel, loop=True)
                        else:
                            gs._play_alert_on_station(mel, loop=False)
                        gs.execute_tool("announce", {"message": f"Сработал таймер {lbl}", "target": "station"})
                    except Exception as e:
                        print(f"[timer] announce err: {e}", flush=True)
                if now_ts - float(t.get("end_ts", 0)) < 3600:
                    t_keep.append(t)
                else:
                    t_changed = True
            if t_changed:
                gs._save_timers(t_keep)
            await asyncio.to_thread(_sync_local_alerts_to_station, t_keep)

            # 2) Delayed actions & sleep timers
            delayed = gs._load_delayed()
            d_changed = False
            d_keep = []
            for d in delayed:
                if now_ts >= float(d.get("run_ts", 0)):
                    d_changed = True
                    kind = d.get("kind")
                    print(f"[delay] FIRE {kind} '{d.get('label')}'", flush=True)
                    try:
                        if kind == "sleep_timer":
                            tgt = d.get("target", "all")
                            if tgt in ("all", "sleep_sound", "station"):
                                gs.execute_tool("sleep_sound", {"action": "off"})
                            if tgt in ("all", "music", "station", "secondary"):
                                mt = tgt if tgt in ("station", "secondary") else "all"
                                gs.execute_tool("music_control", {"action": "stop", "target": mt})
                        elif kind == "ha_service":
                            gs.execute_tool("ha_call_service", {
                                "domain": d["domain"],
                                "service": d["service"],
                                "entity_id": d["entity_id"],
                            })
                    except Exception as e:
                        print(f"[delay] err: {e}", flush=True)
                else:
                    d_keep.append(d)
            if d_changed:
                gs._save_delayed(d_keep)
        except Exception as e:
            print(f"[sched] loop err: {e}", flush=True)
        await asyncio.sleep(1)


async def _start_http_api() -> None:
    """Lightweight LAN HTTP API on :9091 for station-ui PWA (timers, alarms, delayed, music)."""
    import time as _t
    from aiohttp import web

    CORS = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
    }

    def jresp(data: Any, status: int = 200) -> web.Response:
        return web.Response(
            text=json.dumps(data, ensure_ascii=False),
            status=status,
            content_type="application/json",
            headers=CORS,
        )

    async def handle_options(_req: web.Request) -> web.Response:
        return web.Response(status=204, headers=CORS)

    async def handle_state(_req: web.Request) -> web.Response:
        now_ts = _t.time()
        timers = []
        for t in gs._load_timers():
            if t.get("fired"):
                continue
            if t.get("paused"):
                timers.append({
                    "id": t.get("id"),
                    "label": t.get("label", "таймер"),
                    "remaining_seconds": max(0, int(float(t.get("remaining_seconds", 0)))),
                    "paused": True,
                    "ring_mode": t.get("ring_mode", "once"),
                })
            elif float(t.get("end_ts", 0)) > now_ts:
                timers.append({
                    "id": t.get("id"),
                    "label": t.get("label", "таймер"),
                    "remaining_seconds": max(0, int(float(t.get("end_ts", 0)) - now_ts)),
                    "paused": False,
                    "ring_mode": t.get("ring_mode", "once"),
                })
        alarms = [a for a in gs._load_alarms() if a.get("enabled", True)]
        delayed = [
            {
                "id": d.get("id"),
                "kind": d.get("kind"),
                "label": d.get("label", ""),
                "remaining_seconds": max(0, int(float(d.get("run_ts", 0)) - now_ts)),
            }
            for d in gs._load_delayed()
            if float(d.get("run_ts", 0)) > now_ts
        ]
        alert_conf = gs._load_alert_conf()
        ringing = gs._load_ringing()
        return jresp({
            "ok": True,
            "timers": timers,
            "alarms": alarms,
            "delayed": delayed,
            "alert": alert_conf,
            "ringing": ringing,
            "assistant_mode": _get_assistant_mode(),
            "assistant_modes": [{"id": k, "label": v["label"]} for k, v in ASSISTANT_MODES.items()],
        })

    async def handle_mode(req: web.Request) -> web.Response:
        body = await req.json()
        mode = _set_assistant_mode(str(body.get("mode") or "default"))
        return jresp({"ok": True, "mode": mode})

    _SETUP_ENV_KEYS = (
        "GEMINI_API_KEYS",
        "GEMINI_MODEL",
        "GEMINI_VOICE",
        "GEMINI_PROXY",
        "HA_URL",
        "HA_TOKEN",
        "STATION_IP",
        "STATION_SSH_PORT",
        "MUSIC_PLAYER",
        "MUSIC_SECONDARY_PLAYER",
        "TODO_PROVIDER",
    )

    def _env_local_path() -> Path:
        return Path(__file__).resolve().parent / ".env.local"

    def _read_env_map(path: Path) -> dict[str, str]:
        out: dict[str, str] = {}
        if not path.exists():
            return out
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
        return out

    def _write_env_updates(path: Path, updates: dict[str, str]) -> None:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
        seen: set[str] = set()
        new_lines: list[str] = []
        for raw in lines:
            stripped = raw.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k in updates:
                    new_lines.append(f"{k}={updates[k]}")
                    seen.add(k)
                    continue
            new_lines.append(raw)
        for k, v in updates.items():
            if k not in seen:
                new_lines.append(f"{k}={v}")
        tmp = path.with_suffix(".local.tmp")
        tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        tmp.replace(path)

    async def handle_setup_get(_req: web.Request) -> web.Response:
        """Returns masked configuration state for the PWA first-run Setup Wizard."""
        keys = gs.get_keys()
        ha_url = os.environ.get("HA_URL", "").strip()
        ha_token = os.environ.get("HA_TOKEN", "").strip()
        proxy = os.environ.get("GEMINI_PROXY", "").strip()
        station_ip = os.environ.get("STATION_IP", "").strip()
        return jresp({
            "ok": True,
            "configured": bool(keys and ha_url and ha_token),
            "has_gemini_key": bool(keys),
            "gemini_key_count": len(keys),
            "gemini_model": os.environ.get("GEMINI_MODEL", "gemini-4-live").strip(),
            "gemini_voice": os.environ.get("GEMINI_VOICE", "ru-ru-podcaster-1").strip(),
            "gemini_proxy_set": bool(proxy),
            "ha_url": ha_url,
            "has_ha_token": bool(ha_token),
            "station_ip": station_ip,
            "station_ssh_port": os.environ.get("STATION_SSH_PORT", "2222").strip(),
            "music_player": os.environ.get("MUSIC_PLAYER", "").strip(),
            "music_secondary_player": os.environ.get("MUSIC_SECONDARY_PLAYER", "").strip(),
            "todo_provider": os.environ.get("TODO_PROVIDER", "ha_todo").strip(),
        })

    async def handle_setup_post(req: web.Request) -> web.Response:
        """Updates allowlisted .env.local keys from the PWA Setup Wizard (never echoes secrets)."""
        import subprocess
        body = await req.json()
        updates: dict[str, str] = {}
        for k in _SETUP_ENV_KEYS:
            if k not in body:
                continue
            val = str(body.get(k) or "").strip().replace("\n", "").replace("\r", "")
            # Leave secret fields untouched when submitted empty.
            if k in ("GEMINI_API_KEYS", "HA_TOKEN", "GEMINI_PROXY") and not val:
                continue
            updates[k] = val
        if body.get("clear_proxy"):
            updates["GEMINI_PROXY"] = ""
        if updates:
            env_path = _env_local_path()
            _write_env_updates(env_path, updates)
            for k, v in updates.items():
                os.environ[k] = v
            if updates.get("STATION_IP"):
                os.environ["STATION_UI_URL"] = f"http://{updates['STATION_IP']}:8088"
        station_cfg_ok = None
        sec_label = str(body.get("secondary_label") or "").strip()
        if body.get("push_station_cfg") and (sec_label or updates.get("HA_URL")):
            cfg_obj: dict[str, str] = {}
            if updates.get("HA_URL") or os.environ.get("HA_URL"):
                cfg_obj["ha_url"] = updates.get("HA_URL") or os.environ.get("HA_URL", "")
            if sec_label:
                cfg_obj["secondary_label"] = sec_label[:24]
            js_cfg = "window.STATION_CFG = " + json.dumps(cfg_obj, ensure_ascii=False, indent=2) + ";\n"
            try:
                p = subprocess.Popen(
                    ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                     "-p", gs._station_ssh_port(), f"root@{gs._station_ssh_host()}",
                     "cat > /data/station-ui/www/config.js.tmp && mv -f /data/station-ui/www/config.js.tmp /data/station-ui/www/config.js"],
                    stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                p.communicate(js_cfg.encode("utf-8"), timeout=10)
                station_cfg_ok = (p.returncode == 0)
            except Exception:
                station_cfg_ok = False
        return jresp({
            "ok": True,
            "updated_keys": sorted(updates.keys()),
            "configured": bool(gs.get_keys() and os.environ.get("HA_URL", "").strip() and os.environ.get("HA_TOKEN", "").strip()),
            "station_cfg_updated": station_cfg_ok,
        })

    async def handle_update_check(_req: web.Request) -> web.Response:
        """Check UPDATE_BASE_URL (with UPDATE_MIRROR_URL fallback) for channel manifest."""
        base_url = os.environ.get("UPDATE_BASE_URL", "").strip().rstrip("/")
        mirror_url = os.environ.get("UPDATE_MIRROR_URL", "").strip().rstrip("/")
        channel = os.environ.get("UPDATE_CHANNEL", "stable").strip().lower()
        if channel not in ("stable", "supporter", "subscriber"):
            channel = "stable"
        if not (base_url or mirror_url):
            return jresp({"ok": True, "configured": False, "channel": channel})
        sup_key = os.environ.get("SUPPORTER_KEY", "").strip()
        headers = {"X-Supporter-Key": sup_key} if sup_key else {}
        rel = f"channels/{channel}/manifest.json"
        last_err = ""
        for root in (base_url, mirror_url):
            if not root:
                continue
            url = f"{root}/{rel}"
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                        if resp.status == 200:
                            manifest = await resp.json(content_type=None)
                            return jresp({"ok": True, "configured": True, "channel": channel, "source": root, "manifest": manifest})
                        last_err = f"HTTP {resp.status} from {root}"
            except Exception as e:
                last_err = f"{root}: {e}"
        return jresp({"ok": False, "configured": True, "channel": channel, "error": last_err}, 502)

    async def handle_timer_add(req: web.Request) -> web.Response:
        body = await req.json()
        secs = max(1, int(body.get("seconds") or 0))
        label = str(body.get("label") or "таймер").strip()
        ring_mode = str(body.get("ring_mode") or "once").strip().lower()
        if ring_mode not in ("once", "repeat"):
            ring_mode = "once"
        now_ts = _t.time()
        tid = int(now_ts * 1000) % 1_000_000
        timers = gs._load_timers()
        timers.append({"id": tid, "label": label, "end_ts": now_ts + secs, "fired": False, "ring_mode": ring_mode})
        gs._save_timers(timers)
        return jresp({"ok": True, "id": tid, "seconds": secs, "label": label, "ring_mode": ring_mode})

    async def handle_timer_cancel(req: web.Request) -> web.Response:
        body = await req.json()
        tid = body.get("id")
        lbl = str(body.get("label") or "").strip().lower()
        timers = gs._load_timers()
        if tid is not None:
            keep = [t for t in timers if str(t.get("id")) != str(tid)]
        elif lbl in ("all", "все", "всё", ""):
            keep = []
        else:
            keep = [t for t in timers if lbl not in str(t.get("label", "")).lower()]
        gs._save_timers(keep)
        return jresp({"ok": True})

    async def handle_timer_pause(req: web.Request) -> web.Response:
        body = await req.json()
        tid = body.get("id")
        now_ts = _t.time()
        timers = gs._load_timers()
        for t in timers:
            if (tid is None or str(t.get("id")) == str(tid)) and not t.get("fired") and not t.get("paused"):
                t["paused"] = True
                t["remaining_seconds"] = max(0, float(t.get("end_ts", 0)) - now_ts)
        gs._save_timers(timers)
        return jresp({"ok": True})

    async def handle_timer_resume(req: web.Request) -> web.Response:
        body = await req.json()
        tid = body.get("id")
        now_ts = _t.time()
        timers = gs._load_timers()
        for t in timers:
            if (tid is None or str(t.get("id")) == str(tid)) and not t.get("fired") and t.get("paused"):
                t["paused"] = False
                t["end_ts"] = now_ts + max(1, float(t.get("remaining_seconds", 60)))
                t.pop("remaining_seconds", None)
        gs._save_timers(timers)
        return jresp({"ok": True})

    async def handle_alarm_add(req: web.Request) -> web.Response:
        body = await req.json()
        res, _ = gs.execute_tool("set_alarm", body)
        return jresp(res, 200 if res.get("ok") else 400)

    async def handle_alarm_cancel(req: web.Request) -> web.Response:
        body = await req.json()
        res, _ = gs.execute_tool("cancel_alarm", {"id_or_label": str(body.get("id_or_label") or "all")})
        return jresp(res)

    async def handle_delayed_cancel(req: web.Request) -> web.Response:
        body = await req.json()
        did = body.get("id")
        items = gs._load_delayed()
        if did is None:
            keep = []
        else:
            keep = [d for d in items if str(d.get("id")) != str(did)]
        gs._save_delayed(keep)
        return jresp({"ok": True})

    async def handle_sleep_timer(req: web.Request) -> web.Response:
        body = await req.json()
        res, _ = gs.execute_tool("sleep_timer", body)
        return jresp(res)

    async def handle_playlists(_req: web.Request) -> web.Response:
        res, _ = gs.execute_tool("music_control", {"action": "list_playlists"})
        return jresp(res)

    async def handle_music(req: web.Request) -> web.Response:
        body = await req.json()
        if body.get("action") == "transfer":
            res, _ = gs.execute_tool("transfer_music", {"target": body.get("target", "secondary")})
        else:
            res, _ = gs.execute_tool("music_control", body)
        return jresp(res)

    async def handle_shopping(req: web.Request) -> web.Response:
        lid = req.query.get("list", "1")
        res, _ = gs.execute_tool("todo_list", {"list": lid})
        return jresp(res)

    async def handle_shopping_add(req: web.Request) -> web.Response:
        body = await req.json()
        res, _ = gs.execute_tool("todo_add", body)
        return jresp(res, 200 if res.get("ok") else 400)

    async def handle_shopping_bought(req: web.Request) -> web.Response:
        body = await req.json()
        res, _ = gs.execute_tool("todo_bought", body)
        return jresp(res, 200 if res.get("ok") else 400)

    async def handle_care(_req: web.Request) -> web.Response:
        res, _ = gs.execute_tool("care_status", {})
        return jresp(res)

    async def handle_care_water(req: web.Request) -> web.Response:
        body = await req.json()
        res, _ = gs.execute_tool("care_water", {"delta_ml": int(body.get("delta_ml") or 200)})
        return jresp(res, 200 if res.get("ok") else 400)

    async def handle_routine(req: web.Request) -> web.Response:
        body = await req.json()
        res, _ = gs.execute_tool("routine", body)
        return jresp(res)

    async def handle_alert_melody(req: web.Request) -> web.Response:
        body = await req.json()
        m = str(body.get("melody") or "chime").strip().lower()
        if m not in gs._ALERT_PRESETS:
            return jresp({"ok": False, "error": f"bad melody: {m}"}, 400)
        conf = gs._load_alert_conf()
        conf["melody"] = m
        gs._save_alert_conf(conf)
        return jresp({"ok": True, "alert": conf})

    async def handle_alert_preview(req: web.Request) -> web.Response:
        body = await req.json()
        m = str(body.get("melody") or gs._load_alert_conf().get("melody") or "chime").strip().lower()
        ok, info = gs._play_alert_on_station(m, loop=False)
        return jresp({"ok": ok, "melody": info}, 200 if ok else 500)

    async def handle_alert_upload(req: web.Request) -> web.Response:
        import subprocess
        body = await req.json()
        b64 = str(body.get("data_b64") or "").strip()
        ext = str(body.get("ext") or "mp3").strip().lower().lstrip(".")
        if ext not in ("mp3", "wav", "ogg", "m4a", "flac", "aac", "opus"):
            return jresp({"ok": False, "error": f"unsupported ext: {ext}"}, 400)
        raw = base64.b64decode(b64)
        if not raw or len(raw) > 10 * 1024 * 1024:
            return jresp({"ok": False, "error": "file must be 1B..10MB"}, 400)
        remote = f"/data/station-ui/sounds/alert_custom.{ext}"
        p = subprocess.Popen(
            ["ssh", "-o", "BatchMode=yes", "-p", gs._station_ssh_port(), f"root@{gs._station_ssh_host()}",
             f"cat > {remote}.tmp && mv -f {remote}.tmp {remote}"],
            stdin=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        _, err = p.communicate(raw, timeout=20)
        if p.returncode != 0:
            return jresp({"ok": False, "error": err.decode("utf-8", "replace")[:200]}, 500)
        conf = gs._load_alert_conf()
        conf["melody"] = "custom"
        conf["custom_ext"] = ext
        gs._save_alert_conf(conf)
        return jresp({"ok": True, "alert": conf, "bytes": len(raw)})

    async def handle_ringing_stop(_req: web.Request) -> web.Response:
        ok = gs._stop_alert_on_station()
        return jresp({"ok": ok})

    async def handle_screen_upload(req: web.Request) -> web.Response:
        """Accepts raw 25x16 RGB888 frames (base64) and deploys /data/pulsar-max/custom_fb4.raw."""
        import subprocess
        body = await req.json()
        b64 = str(body.get("data_b64") or "").strip()
        if not b64:
            return jresp({"ok": False, "error": "empty data_b64"}, 400)
        raw = base64.b64decode(b64)
        if len(raw) < 1200 or len(raw) % 1200 != 0 or len(raw) > 1200 * 60:
            return jresp({"ok": False, "error": f"bad frame size: {len(raw)} (expected N*1200, max 60 frames)"}, 400)
        p = subprocess.Popen(
            ["ssh", "-o", "BatchMode=yes", "-p", gs._station_ssh_port(), f"root@{gs._station_ssh_host()}",
             "cat > /data/pulsar-max/custom_fb4.tmp && mv -f /data/pulsar-max/custom_fb4.tmp /data/pulsar-max/custom_fb4.raw && echo custom > /data/station-ui/state/display_mode"],
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        _, err = p.communicate(raw, timeout=10)
        if p.returncode != 0:
            return jresp({"ok": False, "error": err.decode("utf-8", "replace")[:200]}, 500)
        return jresp({"ok": True, "frames": len(raw) // 1200, "bytes": len(raw)})

    app = web.Application()
    for p, fn in [
        ("/api/state", handle_state),
        ("/api/playlists", handle_playlists),
        ("/api/shopping", handle_shopping),
        ("/api/care", handle_care),
        ("/api/update/check", handle_update_check),
        ("/api/setup", handle_setup_get),
    ]:
        app.router.add_get(p, fn)
        app.router.add_options(p, handle_options)
    for p, fn in [
        ("/api/timer", handle_timer_add),
        ("/api/timer/cancel", handle_timer_cancel),
        ("/api/timer/pause", handle_timer_pause),
        ("/api/timer/resume", handle_timer_resume),
        ("/api/alarm", handle_alarm_add),
        ("/api/alarm/cancel", handle_alarm_cancel),
        ("/api/delayed/cancel", handle_delayed_cancel),
        ("/api/sleep_timer", handle_sleep_timer),
        ("/api/music", handle_music),
        ("/api/shopping/add", handle_shopping_add),
        ("/api/shopping/bought", handle_shopping_bought),
        ("/api/care/water", handle_care_water),
        ("/api/routine", handle_routine),
        ("/api/screen/upload", handle_screen_upload),
        ("/api/alert/melody", handle_alert_melody),
        ("/api/alert/preview", handle_alert_preview),
        ("/api/alert/upload", handle_alert_upload),
        ("/api/ringing/stop", handle_ringing_stop),
        ("/api/mode", handle_mode),
        ("/api/setup", handle_setup_post),
    ]:
        app.router.add_post(p, fn)
        app.router.add_options(p, handle_options)

    http_port = int(os.environ.get("BRIDGE_HTTP_PORT", "9091"))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, LISTEN_HOST, http_port)
    await site.start()
    print(f"[br  ] HTTP API listening on {LISTEN_HOST}:{http_port}", flush=True)


async def _start_https_proxy() -> None:
    """Optional same-origin HTTPS proxy on :8443 for native Chrome/Android PWA install."""
    import ssl
    from aiohttp import web

    tls_dir = Path(os.environ.get("TLS_DIR", "/opt/stacks/gemini-live/tls"))
    https_port = int(os.environ.get("BRIDGE_HTTPS_PORT", "8443"))
    http_port = int(os.environ.get("BRIDGE_HTTP_PORT", "9091"))
    cert_file = tls_dir / "server.crt"
    key_file = tls_dir / "server.key"
    ca_file = tls_dir / "ca.crt"
    if not (cert_file.exists() and key_file.exists()):
        print(f"[tls ] no cert in {tls_dir}, skipping :{https_port}", flush=True)
        return

    async def handle_ca(_req: web.Request) -> web.Response:
        if not ca_file.exists():
            return web.Response(status=404)
        return web.Response(
            body=ca_file.read_bytes(),
            content_type="application/x-x509-ca-cert",
            headers={"Content-Disposition": 'attachment; filename="station-max-ca.crt"'},
        )

    async def proxy(req: web.Request) -> web.Response:
        station_ui = os.environ.get("STATION_UI_URL", f"http://{gs._station_ssh_host()}:8088").rstrip("/")
        target_base = f"http://127.0.0.1:{http_port}" if req.path.startswith("/api/") else station_ui
        url = f"{target_base}{req.path_qs}"
        body = await req.read() if req.can_read_body else None
        headers = {k: v for k, v in req.headers.items() if k.lower() not in ("host", "content-length")}
        async with aiohttp.ClientSession() as session:
            async with session.request(req.method, url, data=body, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as up:
                raw = await up.read()
                resp_headers = {}
                ct = up.headers.get("Content-Type")
                if ct:
                    resp_headers["Content-Type"] = ct
                elif req.path.endswith(".json"):
                    resp_headers["Content-Type"] = "application/manifest+json"
                elif req.path.endswith(".js"):
                    resp_headers["Content-Type"] = "application/javascript"
                elif req.path.endswith(".svg"):
                    resp_headers["Content-Type"] = "image/svg+xml"
                return web.Response(body=raw, status=up.status, headers=resp_headers)

    app = web.Application()
    app.router.add_get("/ca.crt", handle_ca)
    app.router.add_route("*", "/{tail:.*}", proxy)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(str(cert_file), str(key_file))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, LISTEN_HOST, https_port, ssl_context=ctx)
    await site.start()
    print(f"[tls ] HTTPS PWA proxy listening on https://{LISTEN_HOST}:{https_port}", flush=True)


async def main() -> None:
    gs.load_env_local()
    asyncio.create_task(_alarm_scheduler())
    asyncio.create_task(_timer_and_delayed_scheduler())
    await _start_http_api()
    await _start_https_proxy()
    server = await asyncio.start_server(handle_client, LISTEN_HOST, LISTEN_PORT)
    print(f"[br  ] listening on {LISTEN_HOST}:{LISTEN_PORT}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
