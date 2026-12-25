#!/usr/bin/env python3
"""Bidirectional Gemini Live (gemini-4-live) satellite for LXC 101 (eMeet M220).

Features:
- Listens for wake word via local wyoming-openwakeword (127.0.0.1:10400, default: ok_nabu).
- Opens a full-duplex WebSocket session to gemini-4-live.
- Streams live 16 kHz PCM16 mic audio from `arecord -D plughw:2,0` while playing
  24 kHz PCM16 replies to `aplay -D plughw:2,0`.
- Real barge-in: on `serverContent.interrupted`, immediately drops/restarts `aplay`.
- Multi-key rotation (GEMINI_API_KEYS), DSP whisper detection (whisper_detect.py),
  and HA / Station LED tools with exact Russian spoken values.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import os
import signal
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import aiohttp

from whisper_detect import SAMPLE_RATE, WhisperDetector


ENDPOINT = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
DEFAULT_MODEL = "gemini-4-live"
DEFAULT_VOICE = "ru-ru-podcaster-1"
DEFAULT_MIC_DEV = "plughw:2,0"
DEFAULT_SPK_DEV = "plughw:2,0"
DEFAULT_WAKE_HOST = "127.0.0.1"
DEFAULT_WAKE_PORT = 10400
DEFAULT_WAKE_NAME = "ok_nabu,hey_jarvis"
OUT_RATE = 24000
CHUNK_BYTES = 3200  # 100 ms @ 16 kHz mono PCM16
IDLE_CLOSE_S = 45.0
WHISPER_GAIN = 0.35

_UNITS = ["ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_UNITS_F = ["ноль", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать",
          "пятнадцать", "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто"]


def int_to_ru(n: int, feminine: bool = False) -> str:
    if n < 0:
        return "минус " + int_to_ru(-n, feminine=feminine)
    if n < 10:
        return (_UNITS_F if feminine else _UNITS)[n]
    if n < 20:
        return _TEENS[n - 10]
    if n < 100:
        t, u = divmod(n, 10)
        return _TENS[t] + ("" if u == 0 else " " + (_UNITS_F if feminine else _UNITS)[u])
    return str(n)


def format_time_ru(dt: datetime.datetime) -> str:
    hh, mm = dt.hour, dt.minute
    mm_str = f"ноль {int_to_ru(mm, feminine=True)}" if 0 < mm < 10 else ("ровно" if mm == 0 else int_to_ru(mm, feminine=True))
    return f"{int_to_ru(hh)} {mm_str}"


def format_num_ru(val: str) -> str:
    try:
        f = float(val)
    except ValueError:
        return val
    sign = "минус " if f < 0 else ""
    af = abs(f)
    whole = int(af)
    frac = int(round((af - whole) * 10))
    if frac == 0:
        return f"{sign}{int_to_ru(whole)}"
    return f"{sign}{int_to_ru(whole)} и {int_to_ru(frac)}"


def load_env_local() -> None:
    env_path = Path(__file__).resolve().parent / ".env.local"
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def mask_key(k: str) -> str:
    return "***" if len(k) <= 12 else f"{k[:7]}...{k[-5:]}"


def get_keys() -> list[str]:
    keys = [k.strip() for k in os.environ.get("GEMINI_API_KEYS", "").split(",") if k.strip()]
    single = os.environ.get("GEMINI_API_KEY", "").strip()
    if single and single not in keys:
        keys.insert(0, single)
    return keys


def tools_schema() -> list[dict[str, Any]]:
    return [
        {"name": "get_time", "description": "Возвращает точное время (поле spoken читай дословно).",
         "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "ha_get_states", "description": "Читает состояние сущности Home Assistant (поле spoken читай дословно).",
         "parameters": {"type": "OBJECT", "properties": {"entity_id": {"type": "STRING"}}, "required": ["entity_id"]}},
        {"name": "ha_call_service", "description": "Вызывает сервис Home Assistant.",
         "parameters": {"type": "OBJECT", "properties": {
             "domain": {"type": "STRING"}, "service": {"type": "STRING"}, "entity_id": {"type": "STRING"}
         }, "required": ["domain", "service", "entity_id"]}},
        {"name": "station_led", "description": "Меняет визуализацию экрана/кольца Станции Макс.",
         "parameters": {"type": "OBJECT", "properties": {"action": {"type": "STRING"}}, "required": ["action"]}},
        {"name": "nightlight_control", "description": "Управляет ночником/подсветкой Станции Макс БЕЗ изменения звука сна. action: on, off, pulse (временная подсветка на seconds секунд, по умолчанию 15, затем автовыключение). После вызова диалог закрывается молча.",
         "parameters": {"type": "OBJECT", "properties": {
             "action": {"type": "STRING"},
             "seconds": {"type": "INTEGER"},
             "bright": {"type": "INTEGER"},
             "rgb": {"type": "STRING"}
         }, "required": ["action"]}},
        {"name": "sleep_sound", "description": "Включает или выключает шум для сна на Станции Макс БЕЗ диалогов. action: on, off. sound: ocean (море), rain (дождь), forest (лес), fire (костёр), pink (розовый шум), stream (ручей), train (поезд), waterfall (водопад), blizzard (метель).",
         "parameters": {"type": "OBJECT", "properties": {
             "action": {"type": "STRING"},
             "sound": {"type": "STRING"}
         }, "required": ["action"]}},
        {"name": "get_weather", "description": "Возвращает текущую погоду на улице через Open-Meteo (по умолчанию Москва).",
         "parameters": {"type": "OBJECT", "properties": {"city": {"type": "STRING"}}}},
        {"name": "set_timer", "description": "Ставит фоновый таймер на указанное количество секунд с названием label. ring_mode: 'once' (разовое уведомление, по умолчанию) или 'repeat' (мягкая мелодия играет до остановки голосом или в приложении).",
         "parameters": {"type": "OBJECT", "properties": {
             "seconds": {"type": "INTEGER"},
             "label": {"type": "STRING"},
             "ring_mode": {"type": "STRING"}
         }, "required": ["seconds"]}},
        {"name": "stop_alarm", "description": "Останавливает звучащий сейчас сигнал таймера или будильника (команды «стоп», «выключи сигнал», «выключи будильник», «выключи таймер», «хватит звенеть»).",
         "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "list_timers", "description": "Возвращает список всех активных таймеров и сколько секунд осталось до срабатывания каждого.",
         "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "cancel_timer", "description": "Отменяет запущенный таймер по названию label (или все таймеры, если label='all' или пустой).",
         "parameters": {"type": "OBJECT", "properties": {"label": {"type": "STRING"}}}},
        {"name": "music_control", "description": "Управляет музыкой (Яндекс Музыка через Music Assistant) на колонках. action: play, pause, stop, next, previous, volume_up, volume_down, volume_set, search, list_playlists. target: auto (по умолчанию), secondary (дополнительная колонка из HA), station (Яндекс Станция Макс), all (все колонки). media_type: artist, album, playlist, track, radio (обязательно указывай для search/play с query!). radio_mode: true чтобы включить похожее/радио. shuffle: true для перемешивания. volume_level: 0..100 для volume_set.",
         "parameters": {"type": "OBJECT", "properties": {
             "action": {"type": "STRING"},
             "query": {"type": "STRING"},
             "media_type": {"type": "STRING"},
             "target": {"type": "STRING"},
             "radio_mode": {"type": "BOOLEAN"},
             "shuffle": {"type": "BOOLEAN"},
             "volume_level": {"type": "INTEGER"}
         }, "required": ["action"]}},
        {"name": "set_alarm", "description": "Ставит будильник (сохраняется на диск и переживает перезапуск). time: 'HH:MM' (например '07:30'). repeat: 'once', 'daily', 'weekdays', 'weekends'. label: название. sunrise: true (по умолчанию — включает рассвет на кольце Станции Макс за 10 минут до звонка). music_query: опционально, что включить (трек/плейлист/исполнитель в Яндекс Музыке). sound: опционально, локальный шум сна (ocean, forest, rain и др.).",
         "parameters": {"type": "OBJECT", "properties": {
             "time": {"type": "STRING"},
             "repeat": {"type": "STRING"},
             "label": {"type": "STRING"},
             "sunrise": {"type": "BOOLEAN"},
             "music_query": {"type": "STRING"},
             "sound": {"type": "STRING"}
         }, "required": ["time"]}},
        {"name": "list_alarms", "description": "Показывает список сохранённых будильников.",
         "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "cancel_alarm", "description": "Удаляет будильник по времени ('HH:MM'), названию label или 'all'.",
         "parameters": {"type": "OBJECT", "properties": {"id_or_label": {"type": "STRING"}}}},
        {"name": "todo_add", "description": "Добавляет товар в список покупок (внешний REST API или HA To-Do). list: название или id списка. item: 'Название' или 'Название: кол-во'. color: sage, amber, slate, plum, rose, cocoa, teal.",
         "parameters": {"type": "OBJECT", "properties": {
             "item": {"type": "STRING"},
             "list": {"type": "STRING"},
             "color": {"type": "STRING"}
         }, "required": ["item"]}},
        {"name": "todo_list", "description": "Читает список покупок (внешний REST API). list: название, id или 'all'.",
         "parameters": {"type": "OBJECT", "properties": {"list": {"type": "STRING"}}}},
        {"name": "todo_bought", "description": "Отмечает товар купленным/возвращает в список покупок.",
         "parameters": {"type": "OBJECT", "properties": {
             "item_id": {"type": "INTEGER"},
             "list": {"type": "STRING"},
             "bought": {"type": "BOOLEAN"}
         }, "required": ["item_id"]}},
        {"name": "task_list", "description": "Читает задачи из внешнего REST API (/do/tasks.php). stage: today (по умолчанию), tomorrow, week, month, plan, backlog.",
         "parameters": {"type": "OBJECT", "properties": {"stage": {"type": "STRING"}}}},
        {"name": "task_add", "description": "Добавляет задачу во внешний REST API (/do/tasks.php). category: дом, работа, здоровье, досуг, развитие. stage: today, tomorrow, week, month, plan, backlog.",
         "parameters": {"type": "OBJECT", "properties": {
             "name": {"type": "STRING"},
             "category": {"type": "STRING"},
             "stage": {"type": "STRING"},
             "date": {"type": "STRING"},
             "time": {"type": "STRING"},
             "doctor_question": {"type": "BOOLEAN"}
         }, "required": ["name"]}},
        {"name": "task_done", "description": "Отмечает задачу выполненной во внешнем REST API.",
         "parameters": {"type": "OBJECT", "properties": {"id": {"type": "STRING"}, "done": {"type": "BOOLEAN"}}, "required": ["id"]}},
        {"name": "care_status", "description": "Возвращает сводку на сегодня из опционального модуля ухода (/do/care.php): вода, белок, график дня.",
         "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "care_water", "description": "Добавляет воду в план дня. Порции: стакан = 200 мл (по умолчанию), полстакана или ГВ = 150 мл, бутылка = 700 мл.",
         "parameters": {"type": "OBJECT", "properties": {"delta_ml": {"type": "INTEGER"}}}},
        {"name": "care_protein", "description": "Записывает белок в план дня. meal: breakfast, lunch, dinner, snack. grams: число граммов.",
         "parameters": {"type": "OBJECT", "properties": {"meal": {"type": "STRING"}, "grams": {"type": "INTEGER"}}, "required": ["meal", "grams"]}},
        {"name": "care_action", "description": "Другие действия care.php: action='toggle_bath_day' (переключает день тёплой ванны — в Пн/Ср/Пт включена автоматически; is_bath_day bool), 'toggle_care_check' (key: horizontal_rest|walk_done|legs_cool_shower|oil_body), 'shift_schedule' (wake_time 'HH:MM'), 'send_digest_now'.",
         "parameters": {"type": "OBJECT", "properties": {
             "action": {"type": "STRING"},
             "is_bath_day": {"type": "BOOLEAN"},
             "key": {"type": "STRING"},
             "wake_time": {"type": "STRING"}
         }, "required": ["action"]}},
        {"name": "send_telegram", "description": "Отправляет готовое меню или рецепт текстом в Telegram через внешний REST API (POST /do/pantry.php, action=send_menu_to_telegram). Опционально можно передать missing_items.",
         "parameters": {"type": "OBJECT", "properties": {
             "text": {"type": "STRING"},
             "title": {"type": "STRING"},
             "missing_items": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                 "name": {"type": "STRING"},
                 "quantity": {"type": "STRING"},
                 "color": {"type": "STRING"}
             }}}
         }, "required": ["text"]}},
        {"name": "pantry_list", "description": "Читает продукты дома/в морозилке с фасовками (/do/pantry.php).",
         "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "pantry_consume", "description": "Списывает использованную упаковку из дома/морозилки (/do/pantry.php).",
         "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}, "packs_used": {"type": "INTEGER"}}, "required": ["query"]}},
        {"name": "pantry_menu", "description": "Генерирует меню на days дней с учётом фасовок дома (/do/pantry.php). Если send_to_telegram=true — сразу отправляет готовое меню в Telegram.",
         "parameters": {"type": "OBJECT", "properties": {
             "days": {"type": "INTEGER"},
             "send_to_telegram": {"type": "BOOLEAN"}
         }}},
        {"name": "snooze_timer", "description": "Откладывает последний сработавший или активный таймер на указанное число минут (по умолчанию 5).",
         "parameters": {"type": "OBJECT", "properties": {"minutes": {"type": "INTEGER"}, "label": {"type": "STRING"}}}},
        {"name": "pause_timer", "description": "Ставит активный таймер на паузу по названию label (или все активные, если label='all').",
         "parameters": {"type": "OBJECT", "properties": {"label": {"type": "STRING"}}}},
        {"name": "resume_timer", "description": "Возобновляет таймер с паузы по названию label (или все на паузе, если label='all').",
         "parameters": {"type": "OBJECT", "properties": {"label": {"type": "STRING"}}}},
        {"name": "sleep_timer", "description": "Таймер сна: через minutes минут автоматически выключает музыку и/или шум сна. target: all (по умолчанию), music, sleep_sound, station, secondary.",
         "parameters": {"type": "OBJECT", "properties": {
             "minutes": {"type": "INTEGER"},
             "target": {"type": "STRING"}
         }, "required": ["minutes"]}},
        {"name": "transfer_music", "description": "Переносит текущую музыку/очередь на другую колонку через Music Assistant. target: secondary или station.",
         "parameters": {"type": "OBJECT", "properties": {"target": {"type": "STRING"}}, "required": ["target"]}},
        {"name": "announce", "description": "Произносит объявление (интерком) на колонках через Music Assistant. target: all (по умолчанию), station, secondary.",
         "parameters": {"type": "OBJECT", "properties": {
             "message": {"type": "STRING"},
             "target": {"type": "STRING"}
         }, "required": ["message"]}},
        {"name": "schedule_action", "description": "Отложенная команда Home Assistant через minutes минут (например «выключи розетку через 2 часа»). domain, service, entity_id, label.",
         "parameters": {"type": "OBJECT", "properties": {
             "minutes": {"type": "INTEGER"},
             "domain": {"type": "STRING"},
             "service": {"type": "STRING"},
             "entity_id": {"type": "STRING"},
             "label": {"type": "STRING"}
         }, "required": ["minutes", "domain", "service", "entity_id"]}},
        {"name": "routine", "description": "Запускает ежедневный сценарий: good_morning (выключает ночник/шум сна, собирает сводку время+погода+комната+покупки, по желанию play_music=true включает Плейлист дня) или good_night (останавливает музыку, включает тихий тёплый ночник и шум моря).",
         "parameters": {"type": "OBJECT", "properties": {
             "name": {"type": "STRING"},
             "play_music": {"type": "BOOLEAN"}
         }, "required": ["name"]}},
        {"name": "set_speaker_volume", "description": "Устанавливает громкость динамика eMeet M220 (0..100%). Используй для команд «говори тише», «говори громче», «громкость 40%».",
         "parameters": {"type": "OBJECT", "properties": {
             "percent": {"type": "INTEGER"}
         }, "required": ["percent"]}},
        {"name": "end_conversation", "description": "Завершает текущий диалог.",
         "parameters": {"type": "OBJECT", "properties": {}}},
    ]


_ACTIVE_TIMERS: list[asyncio.Task[Any]] = []
_MA_CONFIG_ENTRY_ID: str | None = None
_ALARMS_PATH = Path(os.environ.get("ALARMS_FILE", str(Path(__file__).resolve().parent / "alarms.json")))
_TIMERS_PATH = Path(os.environ.get("TIMERS_FILE", str(Path(__file__).resolve().parent / "timers.json")))
_DELAYED_PATH = Path(os.environ.get("DELAYED_FILE", str(Path(__file__).resolve().parent / "delayed_actions.json")))
_ALERT_CONF_PATH = Path(os.environ.get("ALERT_CONF_FILE", str(Path(__file__).resolve().parent / "alert_conf.json")))
_RINGING_PATH = Path(os.environ.get("RINGING_FILE", str(Path(__file__).resolve().parent / "ringing.json")))
_ALERT_PRESETS = ("chime", "harp", "musicbox", "bells", "custom")


def _load_json_dict(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return dict(default)


def _save_json_dict(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        print(f"[store] save error {path.name}: {e}", flush=True)


def _load_alert_conf() -> dict[str, Any]:
    return _load_json_dict(_ALERT_CONF_PATH, {"melody": "chime", "custom_ext": ""})


def _save_alert_conf(conf: dict[str, Any]) -> None:
    _save_json_dict(_ALERT_CONF_PATH, conf)


def _load_ringing() -> dict[str, Any]:
    return _load_json_dict(_RINGING_PATH, {"active": False, "kind": "", "label": "", "melody": "", "started_ts": 0})


def _save_ringing(state: dict[str, Any]) -> None:
    _save_json_dict(_RINGING_PATH, state)


def _station_ssh_host() -> str:
    return os.environ.get("STATION_IP", "").strip()


def _ha_url() -> str:
    return os.environ.get("HA_URL", "").strip().rstrip("/")


def _station_ui_url() -> str:
    explicit = os.environ.get("STATION_UI_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    ip = _station_ssh_host()
    return f"http://{ip}:8088" if ip else ""


def _music_players_map() -> dict[str, str]:
    raw = os.environ.get("MUSIC_PLAYERS_JSON", "").strip()
    if raw:
        try:
            d = json.loads(raw)
            if isinstance(d, dict):
                return {str(k).strip().lower(): str(v).strip() for k, v in d.items() if v}
        except Exception:
            pass
    m: dict[str, str] = {}
    primary = os.environ.get("MUSIC_PLAYER", "").strip()
    secondary = os.environ.get("MUSIC_SECONDARY_PLAYER", "").strip()
    if primary:
        m["station"] = primary
        m["яндекс"] = primary
        m["макс"] = primary
    if secondary:
        m["secondary"] = secondary
        m["вторая"] = secondary
        m["другая"] = secondary
    return m


def _station_ssh_port() -> str:
    return os.environ.get("STATION_SSH_PORT", "2222")


def _play_alert_on_station(melody: str = "", loop: bool = False) -> tuple[bool, str]:
    """Starts soft melody playback on Station Max via OceanPlay using isolated flag alert_active."""
    conf = _load_alert_conf()
    m = (melody or conf.get("melody") or "chime").strip().lower()
    if m not in _ALERT_PRESETS:
        m = "chime"
    if m == "custom":
        ext = str(conf.get("custom_ext") or "mp3").lstrip(".")
        media = f"/data/station-ui/sounds/alert_custom.{ext}"
    else:
        media = f"/data/station-ui/sounds/alert_{m}.wav"
    flag = "/data/station-ui/state/alert_active"
    loop_cmd = (
        f'while [ "$(cat {flag} 2>/dev/null)" = "1" ]; do '
        f'runcon u:r:shell:s0 /system/bin/app_process /system/bin OceanPlay "{media}" /data/station-ui/state/volume {flag} >/data/local/tmp/alert.log 2>&1 || sleep 1; '
        f'done'
        if loop
        else f'runcon u:r:shell:s0 /system/bin/app_process /system/bin OceanPlay "{media}" /data/station-ui/state/volume {flag} >/data/local/tmp/alert.log 2>&1 & '
             f'APID=$!; sleep 6; echo 0 > {flag}; kill $APID 2>/dev/null || true'
    )
    remote = (
        'export ANDROID_ASSETS=/system/app ANDROID_DATA=/data ANDROID_ROOT=/system '
        'BOOTCLASSPATH=$(/odm/bin/busybox grep "BOOTCLASSPATH" /init.environ.rc | /odm/bin/busybox awk "{print \\$3}") '
        'SYSTEMSERVERCLASSPATH=/system/framework/services.jar:/system/framework/ethernet-service.jar:/system/framework/wifi-service.jar:/system/framework/com.android.location.provider.jar '
        'CLASSPATH=/data/station-ui/ocean.dex; '
        f'[ -f "{media}" ] || {{ echo "MISSING:{media}"; exit 1; }}; '
        f'echo 1 > {flag}; '
        f'/odm/bin/busybox nohup /system/bin/sh -c \'{loop_cmd}\' </dev/null >/dev/null 2>&1 &'
    )
    try:
        res = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-p", _station_ssh_port(), f"root@{_station_ssh_host()}", remote],
            capture_output=True, text=True, timeout=10,
        )
        if res.returncode != 0:
            return False, (res.stdout + res.stderr).strip()[:200]
        return True, m
    except Exception as e:
        return False, str(e)


def _stop_alert_on_station() -> bool:
    _save_ringing({"active": False, "kind": "", "label": "", "melody": "", "started_ts": 0})
    remote = (
        'echo 0 > /data/station-ui/state/alert_active; '
        'pkill -f "alert_active" 2>/dev/null || true'
    )
    try:
        subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-p", _station_ssh_port(), f"root@{_station_ssh_host()}", remote],
            capture_output=True, timeout=8,
        )
        return True
    except Exception:
        return False


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def _save_json_list(path: Path, data: list[dict[str, Any]]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        print(f"[store] save error {path.name}: {e}", flush=True)


def _load_timers() -> list[dict[str, Any]]:
    return _load_json_list(_TIMERS_PATH)


def _save_timers(items: list[dict[str, Any]]) -> None:
    _save_json_list(_TIMERS_PATH, items)


def _load_delayed() -> list[dict[str, Any]]:
    return _load_json_list(_DELAYED_PATH)


def _save_delayed(items: list[dict[str, Any]]) -> None:
    _save_json_list(_DELAYED_PATH, items)


def _load_alarms() -> list[dict[str, Any]]:
    try:
        if _ALARMS_PATH.exists():
            data = json.loads(_ALARMS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def _save_alarms(alarms: list[dict[str, Any]]) -> None:
    try:
        _ALARMS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _ALARMS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(alarms, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(_ALARMS_PATH)
    except Exception as e:
        print(f"[alarm] save error: {e}", flush=True)


def _get_ma_entry_id(ha_url: str, ha_tok: str) -> str | None:
    global _MA_CONFIG_ENTRY_ID
    if _MA_CONFIG_ENTRY_ID:
        return _MA_CONFIG_ENTRY_ID
    try:
        req = urllib.request.Request(
            f"{ha_url}/api/config/config_entries/entry",
            headers={"Authorization": f"Bearer {ha_tok}"},
        )
        with urllib.request.urlopen(req, timeout=8) as r:
            entries = json.loads(r.read().decode())
        for e in entries:
            if e.get("domain") == "music_assistant" and e.get("state") == "loaded":
                _MA_CONFIG_ENTRY_ID = e.get("entry_id")
                return _MA_CONFIG_ENTRY_ID
    except Exception:
        pass
    return None


def _ha_post_json(ha_url: str, ha_tok: str, path: str, payload: dict[str, Any], timeout: int = 12) -> Any:
    req = urllib.request.Request(
        f"{ha_url}{path}",
        data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {ha_tok}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode()
        return json.loads(raw) if raw.strip() else {"status": r.status}


def _do_resolve_list_id(raw: Any) -> int:
    s = str(raw or "1").strip().lower()
    if s in ("2", "маркетплейс", "маркет", "озон", "ozon", "wb", "вб"):
        return 2
    if s in ("3", "витамины", "аптека", "бады"):
        return 3
    if s.isdigit():
        return int(s)
    return 1


def _do_req(method: str, path: str, body: dict[str, Any] | None = None, use_sia: bool = False, timeout: int = 12) -> dict[str, Any]:
    base = os.environ.get("DO_API_BASE", "").strip().rstrip("/")
    if not base:
        return {"ok": False, "error": "DO_API_BASE не задан в .env.local"}
    tok_sec = os.environ.get("HUB_API_TOKEN_SECONDARY", "").strip()
    tok_gen = os.environ.get("HUB_API_TOKEN", "").strip()
    tok = (tok_sec or tok_gen) if use_sia else (tok_gen or tok_sec)
    if not tok:
        key_name = "HUB_API_TOKEN_SECONDARY" if use_sia else "HUB_API_TOKEN"
        return {"ok": False, "error": f"{key_name} не задан в .env.local"}
    headers = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw) if raw.strip() else {"ok": True}
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _beep_pcm(freq: float = 880.0, dur_s: float = 0.25) -> bytes:
    import math, struct
    n = int(OUT_RATE * dur_s)
    fade = min(n // 4, int(OUT_RATE * 0.02))
    samples = []
    for i in range(n):
        env = 1.0
        if i < fade:
            env = i / max(1, fade)
        elif i >= n - fade:
            env = (n - 1 - i) / max(1, fade)
        samples.append(int(7500 * env * math.sin(2 * math.pi * freq * i / OUT_RATE)))
    silence = [0] * int(OUT_RATE * 0.08)
    return struct.pack(f"<{len(samples) + len(silence)}h", *(samples + silence))


def _ready_chime_pcm() -> bytes:
    """Soft two-note ascending chime (C5 -> E5) with smooth fade envelope."""
    return _beep_pcm(523.25, 0.09) + _beep_pcm(659.25, 0.12)


async def _timer_worker(seconds: int, label: str, spk: "Speaker") -> None:
    try:
        await asyncio.sleep(max(1, seconds))
        print(f"[timer] DONE '{label}' ({seconds}s)!", flush=True)
        beep = _beep_pcm() * 3
        spk.write(beep)
    except asyncio.CancelledError:
        pass


def execute_tool(name: str, args: dict[str, Any], spk: "Speaker | None" = None) -> tuple[dict[str, Any], bool]:
    if name == "get_time":
        now = datetime.datetime.now().astimezone()
        return {"time": now.strftime("%H:%M"), "spoken": format_time_ru(now), "date": now.strftime("%Y-%m-%d")}, False
    if name == "end_conversation":
        return {"ok": True}, True
    if name == "set_speaker_volume":
        pct = max(0, min(100, int(args.get("percent") if args.get("percent") is not None else 60)))
        try:
            subprocess.run(["amixer", "-q", "-c", "2", "sset", "PCM", f"{pct}%"], check=True, timeout=5)
            print(f"[vol  ] eMeet M220 PCM -> {pct}%", flush=True)
            return {"ok": True, "percent": pct, "spoken": f"громкость {int_to_ru(pct)} процентов"}, False
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    if name == "set_timer":
        secs = int(args.get("seconds") or 0)
        label = str(args.get("label") or "таймер").strip()
        if secs <= 0 or spk is None:
            return {"ok": False, "error": "seconds must be > 0"}, False
        _ACTIVE_TIMERS.append(asyncio.create_task(_timer_worker(secs, label, spk)))
        print(f"[timer] set '{label}' for {secs}s", flush=True)
        return {"ok": True, "seconds": secs, "label": label}, False
    if name == "set_alarm":
        t_str = str(args.get("time") or "").strip()
        try:
            hh, mm = [int(x) for x in t_str.split(":")]
            assert 0 <= hh <= 23 and 0 <= mm <= 59
            t_norm = f"{hh:02d}:{mm:02d}"
        except Exception:
            return {"ok": False, "error": f"bad time format: {t_str} (expected HH:MM)"}, False
        rep = str(args.get("repeat") or "once").strip().lower()
        if rep not in ("once", "daily", "weekdays", "weekends", "days", "cycle"):
            rep = "once"
        raw_days = args.get("days")
        days_list: list[int] = []
        if isinstance(raw_days, list):
            days_list = sorted({int(d) for d in raw_days if str(d).isdigit() and 0 <= int(d) <= 6})
        cycle_on = max(1, min(30, int(args.get("cycle_on") or 2)))
        cycle_off = max(1, min(30, int(args.get("cycle_off") or 2)))
        cycle_start = str(args.get("cycle_start") or datetime.date.today().isoformat()).strip()
        alarm = {
            "id": int(datetime.datetime.now().timestamp() * 1000) % 1_000_000,
            "time": t_norm,
            "repeat": rep,
            "days": days_list,
            "cycle_on": cycle_on,
            "cycle_off": cycle_off,
            "cycle_start": cycle_start,
            "label": str(args.get("label") or "будильник").strip(),
            "sunrise": True if args.get("sunrise") is None else bool(args.get("sunrise")),
            "music_query": str(args.get("music_query") or "").strip(),
            "sound": str(args.get("sound") or "").strip().lower(),
            "enabled": True,
            "last_fired": "",
            "last_sunrise": "",
        }
        alarms = _load_alarms()
        alarms.append(alarm)
        _save_alarms(alarms)
        return {"ok": True, "alarm": alarm, "spoken": f"будильник {alarm['label']} поставлен на {t_norm}"}, False
    if name == "list_alarms":
        alarms = [a for a in _load_alarms() if a.get("enabled", True)]
        if not alarms:
            return {"ok": True, "alarms": [], "spoken": "будильников нет"}, False
        parts = [f"{a['label']} на {a['time']} ({a.get('repeat', 'once')})" for a in alarms]
        return {"ok": True, "alarms": alarms, "spoken": "; ".join(parts)}, False
    if name == "cancel_alarm":
        q = str(args.get("id_or_label") or "all").strip().lower()
        alarms = _load_alarms()
        if q in ("all", "все", "всё", ""):
            removed = len(alarms)
            _save_alarms([])
            return {"ok": True, "removed": removed, "spoken": "все будильники удалены"}, False
        keep = [a for a in alarms if q not in str(a.get("time", "")).lower() and q not in str(a.get("label", "")).lower()]
        removed = len(alarms) - len(keep)
        _save_alarms(keep)
        return {"ok": True, "removed": removed, "spoken": f"удалено будильников: {int_to_ru(removed)}"}, False
    if name == "pause_timer":
        lbl = str(args.get("label") or "").strip().lower()
        now_ts = datetime.datetime.now().timestamp()
        timers = _load_timers()
        paused = []
        for t in timers:
            if t.get("fired") or t.get("paused"):
                continue
            rem = max(0, float(t.get("end_ts", 0)) - now_ts)
            if rem <= 0:
                continue
            if not lbl or lbl in ("all", "все", "всё") or lbl in str(t.get("label", "")).lower():
                t["paused"] = True
                t["remaining_seconds"] = rem
                paused.append(t.get("label", "таймер"))
        if paused:
            _save_timers(timers)
            return {"ok": True, "paused": paused, "spoken": f"поставила на паузу: {', '.join(paused)}"}, False
        return {"ok": False, "spoken": "нет активного таймера для паузы"}, False
    if name == "resume_timer":
        lbl = str(args.get("label") or "").strip().lower()
        now_ts = datetime.datetime.now().timestamp()
        timers = _load_timers()
        resumed = []
        for t in timers:
            if t.get("fired") or not t.get("paused"):
                continue
            if not lbl or lbl in ("all", "все", "всё") or lbl in str(t.get("label", "")).lower():
                rem = max(1, float(t.get("remaining_seconds", 60)))
                t["paused"] = False
                t["end_ts"] = now_ts + rem
                t.pop("remaining_seconds", None)
                resumed.append(t.get("label", "таймер"))
        if resumed:
            _save_timers(timers)
            return {"ok": True, "resumed": resumed, "spoken": f"продолжаю таймер: {', '.join(resumed)}"}, False
        return {"ok": False, "spoken": "нет таймеров на паузе"}, False
    if name == "stop_alarm":
        _stop_alert_on_station()
        return {"ok": True, "spoken": "сигнал остановлен"}, True
    if name == "snooze_timer":
        mins = max(1, min(180, int(args.get("minutes") or 5)))
        label = str(args.get("label") or "").strip()
        now_ts = datetime.datetime.now().timestamp()
        timers = _load_timers()
        if label:
            for t in timers:
                if label.lower() in str(t.get("label", "")).lower():
                    t["end_ts"] = now_ts + mins * 60
                    t["fired"] = False
                    _save_timers(timers)
                    return {"ok": True, "label": t["label"], "minutes": mins, "spoken": f"отложила таймер {t['label']} на {int_to_ru(mins)} минут"}, False
        timers.append({"id": int(now_ts * 1000) % 1_000_000, "label": label or "таймер", "end_ts": now_ts + mins * 60, "fired": False})
        _save_timers(timers)
        return {"ok": True, "label": label or "таймер", "minutes": mins, "spoken": f"отложила таймер на {int_to_ru(mins)} минут"}, False
    if name == "sleep_timer":
        mins = max(1, min(600, int(args.get("minutes") or 30)))
        target = str(args.get("target") or "all").strip().lower()
        now_ts = datetime.datetime.now().timestamp()
        items = _load_delayed()
        item = {
            "id": int(now_ts * 1000) % 1_000_000,
            "kind": "sleep_timer",
            "target": target,
            "label": f"таймер сна ({target})",
            "run_ts": now_ts + mins * 60,
        }
        items.append(item)
        _save_delayed(items)
        return {"ok": True, "minutes": mins, "target": target, "spoken": f"выключу через {int_to_ru(mins)} минут"}, False
    if name == "schedule_action":
        mins = max(1, min(1440, int(args.get("minutes") or 0)))
        dom = str(args.get("domain") or "").strip()
        srv = str(args.get("service") or "").strip()
        eid = str(args.get("entity_id") or "").strip()
        label = str(args.get("label") or f"{dom}.{srv} {eid}").strip()
        if not dom or not srv or not eid:
            return {"ok": False, "error": "domain, service, entity_id required"}, False
        now_ts = datetime.datetime.now().timestamp()
        items = _load_delayed()
        items.append({
            "id": int(now_ts * 1000) % 1_000_000,
            "kind": "ha_service",
            "domain": dom,
            "service": srv,
            "entity_id": eid,
            "label": label,
            "run_ts": now_ts + mins * 60,
        })
        _save_delayed(items)
        return {"ok": True, "minutes": mins, "label": label, "spoken": f"запланировала {label} через {int_to_ru(mins)} минут"}, False
    if name == "transfer_music":
        ha_url = _ha_url()
        ha_tok = os.environ.get("HA_TOKEN", "").strip()
        target = str(args.get("target") or "secondary").strip().lower()
        pm = _music_players_map()
        primary_mp = pm.get("station") or os.environ.get("MUSIC_PLAYER", "").strip()
        secondary_mp = pm.get("secondary") or os.environ.get("MUSIC_SECONDARY_PLAYER", "").strip()
        want_secondary = any(x in target for x in ("secondary", "втор", "друг")) or (target in pm and pm[target] == secondary_mp)
        target_mp = secondary_mp if (want_secondary and secondary_mp) else primary_mp
        source_mp = primary_mp if target_mp == secondary_mp else secondary_mp
        if not ha_tok or not ha_url or not target_mp or not source_mp:
            return {"ok": False, "error": "HA_URL, HA_TOKEN, MUSIC_PLAYER, MUSIC_SECONDARY_PLAYER required"}, False
        try:
            _ha_post_json(ha_url, ha_tok, "/api/services/music_assistant/transfer_queue", {
                "entity_id": target_mp,
                "source_player": source_mp,
                "auto_play": True,
            }, timeout=12)
            dest_name = "вторую колонку" if target_mp == secondary_mp else "Станцию Макс"
            return {"ok": True, "source": source_mp, "target": target_mp, "spoken": f"перенесла музыку на {dest_name}"}, False
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    if name == "announce":
        ha_url = _ha_url()
        ha_tok = os.environ.get("HA_TOKEN", "").strip()
        msg = str(args.get("message") or "").strip()
        target = str(args.get("target") or "all").strip().lower()
        if not ha_tok or not ha_url or not msg:
            return {"ok": False, "error": "missing HA_URL, HA_TOKEN or message"}, False
        pm = _music_players_map()
        unique_mps = list(dict.fromkeys(pm.values()))
        if target in pm:
            mps = [pm[target]]
        elif target == "all":
            mps = unique_mps
        else:
            mps = unique_mps
        results = []
        for mp in mps:
            try:
                _ha_post_json(ha_url, ha_tok, "/api/services/music_assistant/play_announcement", {
                    "entity_id": mp,
                    "message": msg,
                }, timeout=12)
                results.append({"entity_id": mp, "status": 200})
            except Exception as e:
                results.append({"entity_id": mp, "error": str(e)})
        return {"ok": True, "targets": results, "spoken": "объявление отправлено"}, False
    if name == "routine":
        rname = str(args.get("name") or "").strip().lower()
        if rname in ("good_night", "night", "спокойной ночи", "сон"):
            execute_tool("music_control", {"action": "stop", "target": "all"})
            execute_tool("nightlight_control", {"action": "on", "bright": 20, "rgb": "255,110,20"})
            execute_tool("sleep_sound", {"action": "on", "sound": "ocean"})
            return {"ok": True, "routine": "good_night"}, True
        # good_morning
        execute_tool("sleep_sound", {"action": "off"})
        execute_tool("nightlight_control", {"action": "off"})
        now = datetime.datetime.now().astimezone()
        parts = [f"Доброе утро! Сейчас {format_time_ru(now)}"]
        wx, _ = execute_tool("get_weather", {"city": "Москва"})
        if wx.get("ok"):
            parts.append(wx.get("spoken", ""))
        room_eid = os.environ.get("ROOM_TEMP_ENTITY", "").strip()
        room, _ = execute_tool("ha_get_states", {"entity_id": room_eid}) if room_eid else ({}, False)
        if room.get("ok"):
            parts.append("в комнате " + room.get("spoken", ""))
        td, _ = execute_tool("todo_list", {})
        if td.get("ok") and td.get("items"):
            parts.append(td.get("spoken", ""))
        if args.get("play_music"):
            execute_tool("music_control", {"action": "search", "query": "Плейлист дня", "media_type": "playlist", "target": "station"})
            parts.append("включаю Плейлист дня")
        return {"ok": True, "routine": "good_morning", "spoken": ". ".join(p for p in parts if p)}, False
    if name == "todo_add":
        item = str(args.get("item") or "").strip()
        if not item:
            return {"ok": False, "error": "empty item"}, False
        lid = _do_resolve_list_id(args.get("list"))
        payload: dict[str, Any] = {"name": item}
        color = str(args.get("color") or "").strip().lower()
        if color in ("sage", "amber", "slate", "plum", "rose", "cocoa", "teal"):
            payload["color"] = color
        res = _do_req("POST", f"/do/shopping.php?id={lid}&action=item_add", payload)
        if not res.get("ok"):
            return res, False
        list_names = {1: "Рынок", 2: "маркетплейс", 3: "Витамины"}
        return {"ok": True, "id": res.get("id"), "list_id": lid, "item": res.get("item"), "spoken": f"добавила в {list_names.get(lid, 'список')}: {item}"}, False
    if name == "todo_list":
        lid = _do_resolve_list_id(args.get("list"))
        res = _do_req("GET", f"/do/shopping.php?id={lid}")
        if not res.get("ok"):
            return res, False
        items = [x for x in (res.get("items") or []) if not x.get("bought")]
        if not items:
            return {"ok": True, "list_id": lid, "items": [], "spoken": "список покупок пуст"}, False
        names = [f"{x.get('name')} ({x.get('quantity')})" if x.get("quantity") else str(x.get("name")) for x in items]
        return {"ok": True, "list_id": lid, "items": items, "spoken": "нужно купить: " + ", ".join(names[:12])}, False
    if name == "todo_bought":
        lid = _do_resolve_list_id(args.get("list"))
        iid = int(args.get("item_id") or 0)
        bought = True if args.get("bought") is None else bool(args.get("bought"))
        res = _do_req("PUT", f"/do/shopping.php?id={lid}&action=item_update", {"item_id": iid, "bought": bought})
        return res, False
    if name == "task_list":
        stage = str(args.get("stage") or "today").strip().lower()
        res = _do_req("GET", f"/do/tasks.php?stage={urllib.parse.quote(stage)}")
        if not res.get("ok"):
            return res, False
        tasks = [t for t in (res.get("tasks") or res.get("items") or []) if not t.get("done")]
        if not tasks:
            return {"ok": True, "tasks": [], "spoken": "активных задач нет"}, False
        names = [str(t.get("name") or t.get("title") or "") for t in tasks if t.get("name") or t.get("title")]
        return {"ok": True, "tasks": tasks, "spoken": "задачи: " + ", ".join(names[:10])}, False
    if name == "task_add":
        tname = str(args.get("name") or "").strip()
        if not tname:
            return {"ok": False, "error": "empty name"}, False
        payload: dict[str, Any] = {"name": tname}
        if args.get("doctor_question"):
            payload["stage"] = "plan"
            payload["category"] = "здоровье"
            payload["tags"] = ["doctor_question"]
        else:
            payload["stage"] = str(args.get("stage") or "today").strip().lower()
            payload["category"] = str(args.get("category") or "дом").strip().lower()
        if args.get("date"):
            payload["date"] = str(args["date"]).strip()
        if args.get("time"):
            payload["time"] = str(args["time"]).strip()
        res = _do_req("POST", "/do/tasks.php", payload)
        if not res.get("ok"):
            return res, False
        return {"ok": True, "task": res, "spoken": f"добавила задачу: {tname}"}, False
    if name == "task_done":
        tid = str(args.get("id") or "").strip()
        done = True if args.get("done") is None else bool(args.get("done"))
        res = _do_req("PUT", "/do/tasks.php", {"id": tid, "done": done})
        return res, False
    if name == "care_status":
        res = _do_req("GET", "/do/care.php", use_sia=True)
        if not res.get("ok"):
            return res, False
        log = res.get("log") or {}
        w = log.get("water_ml", 0)
        p = log.get("protein_total_g", 0)
        wt_min, wt_max = res.get("water_target_min", 0), res.get("water_target_max", 0)
        pt_min, pt_max = res.get("protein_target_min", 0), res.get("protein_target_max", 0)
        return {
            "ok": True,
            "data": res,
            "spoken": f"вода {int_to_ru(int(w))} из {int_to_ru(int(wt_max))} миллилитров, белок {int_to_ru(int(p))} из {int_to_ru(int(pt_max))} граммов",
        }, False
    if name == "care_water":
        delta = int(args.get("delta_ml") or 200)
        res = _do_req("POST", "/do/care.php", {"action": "log_water", "delta_ml": delta}, use_sia=True)
        if res.get("ok"):
            res["spoken"] = f"записала {int_to_ru(delta)} миллилитров воды"
        return res, False
    if name == "send_telegram":
        text = str(args.get("text") or "").strip()
        title = str(args.get("title") or "").strip()
        if not text:
            return {"ok": False, "error": "empty text"}, False
        msg = f"{title}\n\n{text}" if title else text
        payload: dict[str, Any] = {"action": "send_menu_to_telegram", "text": msg}
        missing = args.get("missing_items")
        if isinstance(missing, list) and missing:
            payload["missing_items"] = missing
        res = _do_req("POST", "/do/pantry.php", payload, use_sia=True, timeout=20)
        if res.get("ok"):
            res["spoken"] = "отправила меню в телеграм"
        return res, False
    if name == "care_protein":
        meal = str(args.get("meal") or "snack").strip().lower()
        grams = int(args.get("grams") or 0)
        res = _do_req("POST", "/do/care.php", {"action": "log_protein", "meal": meal, "grams": grams}, use_sia=True)
        if res.get("ok"):
            res["spoken"] = f"записала {int_to_ru(grams)} граммов белка"
        return res, False
    if name == "care_action":
        act = str(args.get("action") or "").strip()
        payload = {"action": act}
        if act == "toggle_bath_day":
            payload["is_bath_day"] = bool(args.get("is_bath_day", True))
        elif act == "toggle_care_check":
            payload["key"] = str(args.get("key") or "").strip()
        elif act == "shift_schedule":
            payload["wake_time"] = str(args.get("wake_time") or "09:00").strip()
        res = _do_req("POST", "/do/care.php", payload, use_sia=True)
        return res, False
    if name == "pantry_list":
        res = _do_req("GET", "/do/pantry.php")
        return res, False
    if name == "pantry_consume":
        q = str(args.get("query") or "").strip()
        packs = int(args.get("packs_used") or 1)
        res = _do_req("POST", "/do/pantry.php", {"action": "consume", "query": q, "packs_used": packs})
        if res.get("ok"):
            res["spoken"] = f"списала {q}"
        return res, False
    if name == "pantry_menu":
        days = int(args.get("days") or 5)
        payload: dict[str, Any] = {"action": "menu", "days": days}
        if args.get("send_to_telegram"):
            payload["send_to_telegram"] = True
        res = _do_req("POST", "/do/pantry.php", payload, use_sia=bool(args.get("send_to_telegram")), timeout=25)
        return res, False
    if name == "music_control":
        ha_url = _ha_url()
        ha_tok = os.environ.get("HA_TOKEN", "").strip()
        default_mp = os.environ.get("MUSIC_PLAYER", "").strip()
        action = str(args.get("action") or "").strip().lower()
        query = str(args.get("query") or "").strip()
        media_type = str(args.get("media_type") or "").strip().lower()
        radio_mode = bool(args.get("radio_mode", False))
        shuffle = bool(args.get("shuffle", False))
        target = str(args.get("target") or "auto").strip().lower()
        if not ha_tok:
            return {"ok": False, "error": "HA_TOKEN not set"}, False
        if action == "list_playlists":
            ce = _get_ma_entry_id(ha_url, ha_tok)
            if not ce:
                return {"ok": False, "error": "Music Assistant config_entry_id not found"}, False
            try:
                res = _ha_post_json(
                    ha_url, ha_tok, "/api/services/music_assistant/get_library?return_response=true",
                    {"config_entry_id": ce, "media_type": "playlist"},
                )
                items = res.get("service_response", {}).get("items", [])
                names = [i.get("name", "") for i in items if i.get("name")][:15]
                return {"ok": True, "playlists": names, "spoken": "нашла плейлисты: " + ", ".join(names[:8])}, False
            except Exception as e:
                return {"ok": False, "error": str(e)}, False
        known_players = _music_players_map()
        targets: list[str] = []
        if target in known_players:
            targets = [known_players[target]]
        elif target == "all":
            targets = list(set(known_players.values()))
        else:
            try:
                req_st = urllib.request.Request(f"{ha_url}/api/states", headers={"Authorization": f"Bearer {ha_tok}"})
                with urllib.request.urlopen(req_st, timeout=5) as r:
                    states = json.loads(r.read().decode())
                playing = [s["entity_id"] for s in states if s.get("entity_id") in known_players.values() and s.get("state") == "playing"]
                targets = playing if playing else [default_mp]
            except Exception:
                targets = [default_mp]

        # Smart two-step Yandex Music search via Music Assistant for search/play-with-query
        if action == "search" or (action == "play" and query):
            if not query:
                return {"ok": False, "error": "empty query"}, False
            ce = _get_ma_entry_id(ha_url, ha_tok)
            chosen_uri = query
            chosen_type = media_type if media_type in ("artist", "album", "playlist", "track", "radio") else ""
            chosen_name = query
            if ce:
                try:
                    search_types = [chosen_type] if chosen_type else ["playlist", "artist", "album", "track", "radio"]
                    sres = _ha_post_json(
                        ha_url, ha_tok, "/api/services/music_assistant/search?return_response=true",
                        {"config_entry_id": ce, "name": query, "media_type": search_types},
                    )
                    sr = sres.get("service_response", {})
                    key_order = (
                        [f"{chosen_type}s" if chosen_type != "radio" else "radio"]
                        if chosen_type
                        else ["playlists", "artists", "tracks", "albums", "radio"]
                    )
                    for k in key_order:
                        lst = sr.get(k) or []
                        if lst and isinstance(lst, list):
                            hit = lst[0]
                            chosen_uri = hit.get("uri") or chosen_uri
                            chosen_name = hit.get("name") or chosen_name
                            chosen_type = hit.get("media_type") or chosen_type
                            break
                except Exception as e:
                    print(f"[music] search fallback for '{query}': {e}", flush=True)
            results = []
            for mp in targets:
                payload: dict[str, Any] = {
                    "entity_id": mp,
                    "media_id": chosen_uri,
                    "enqueue": "replace",
                }
                if chosen_type:
                    payload["media_type"] = chosen_type
                if radio_mode:
                    payload["radio_mode"] = True
                if shuffle:
                    payload["shuffle"] = True
                try:
                    _ha_post_json(ha_url, ha_tok, "/api/services/music_assistant/play_media", payload, timeout=15)
                    results.append({"entity_id": mp, "status": 200})
                except Exception as e:
                    results.append({"entity_id": mp, "error": str(e)})
            return {"ok": True, "action": "play_media", "played_name": chosen_name, "media_type": chosen_type, "uri": chosen_uri, "targets": results}, False

        results = []
        for mp in targets:
            vol_lvl = args.get("volume_level")
            service_map = {
                "play": ("media_player", "media_play", {"entity_id": mp}),
                "pause": ("media_player", "media_pause", {"entity_id": mp}),
                "stop": ("media_player", "media_stop", {"entity_id": mp}),
                "next": ("media_player", "media_next_track", {"entity_id": mp}),
                "previous": ("media_player", "media_previous_track", {"entity_id": mp}),
                "volume_up": ("media_player", "volume_up", {"entity_id": mp}),
                "volume_down": ("media_player", "volume_down", {"entity_id": mp}),
                "volume_set": ("media_player", "volume_set", {"entity_id": mp, "volume_level": max(0.0, min(1.0, float(vol_lvl if vol_lvl is not None else 50) / 100.0))}),
            }
            if action not in service_map:
                return {"ok": False, "error": f"unsupported action: {action}"}, False
            dom, srv, payload = service_map[action]
            try:
                _ha_post_json(ha_url, ha_tok, f"/api/services/{dom}/{srv}", payload, timeout=10)
                results.append({"entity_id": mp, "status": 200})
            except Exception as e:
                results.append({"entity_id": mp, "error": str(e)})
        return {"ok": True, "action": action, "targets": results}, False
    if name == "get_weather":
        city = str(args.get("city") or "Москва").strip()
        try:
            geo_url = "https://geocoding-api.open-meteo.com/v1/search?" + urllib.parse.urlencode({"name": city, "count": 1, "language": "ru"})
            with urllib.request.urlopen(geo_url, timeout=6) as r:
                geo = json.loads(r.read().decode()).get("results") or []
            if not geo:
                return {"ok": False, "error": f"city not found: {city}"}, False
            lat, lon, cname = geo[0]["latitude"], geo[0]["longitude"], geo[0].get("name", city)
            wx_url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,relative_humidity_2m,wind_speed_10m"
            with urllib.request.urlopen(wx_url, timeout=6) as r:
                cur = json.loads(r.read().decode()).get("current") or {}
            temp = cur.get("temperature_2m", "")
            hum = cur.get("relative_humidity_2m", "")
            return {
                "ok": True,
                "city": cname,
                "temperature_c": temp,
                "humidity_pct": hum,
                "spoken": f"в {cname} сейчас {format_num_ru(str(temp))} градусов, влажность {format_num_ru(str(hum))} процентов",
            }, False
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    if name == "station_led":
        action = str(args.get("action", "")).strip()
        base = _station_ui_url()
        if action in ("ring_vu", "ring_off"):
            q = f"cmd=viz&ring={'vu' if action == 'ring_vu' else 'off'}"
        elif action in ("auto", "clockBars", "barsBottom", "barsCenter", "flame", "waveCenter", "pads", "bricksSmall"):
            q = f"cmd=viz&style={action}"
        else:
            return {"ok": False, "error": f"bad action {action}"}, False
        try:
            with urllib.request.urlopen(f"{base}/cgi-bin/api?{q}", timeout=5) as r:
                return {"ok": True, "status": r.status}, False
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    if name == "nightlight_control":
        base = _station_ui_url()
        action = str(args.get("action") or "pulse").strip().lower()
        secs = max(1, min(300, int(args.get("seconds") or 15)))
        bright = args.get("bright")
        rgb = str(args.get("rgb") or "").strip()
        try:
            if rgb or bright is not None:
                params = ["cmd=ring"]
                if rgb:
                    params.append(f"rgb={urllib.parse.quote(rgb)}")
                if bright is not None:
                    params.append(f"bright={max(1, min(100, int(bright)))}")
                if action != "pulse":
                    urllib.request.urlopen(f"{base}/cgi-bin/api?{'&'.join(params)}", timeout=5).read()
            if action == "on":
                q = "cmd=nightlight_on"
            elif action == "off":
                q = "cmd=nightlight_off"
            else:
                q = f"cmd=nightlight_pulse&sec={secs}"
            with urllib.request.urlopen(f"{base}/cgi-bin/api?{q}", timeout=5) as r:
                return {"ok": True, "action": action, "seconds": secs if action == "pulse" else None, "status": r.status}, True
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    if name == "sleep_sound":
        base = _station_ui_url()
        action = str(args.get("action") or "on").strip().lower()
        sound = str(args.get("sound") or "ocean").strip().lower()
        aliases = {
            "море": "ocean", "океан": "ocean", "волны": "ocean",
            "дождь": "rain", "лес": "forest",
            "костер": "fire", "костёр": "fire", "огонь": "fire", "камин": "fire",
            "розовый": "pink", "белый": "pink", "шум": "ocean",
            "ручей": "stream", "река": "stream",
            "поезд": "train", "водопад": "waterfall", "метель": "blizzard", "вьюга": "blizzard",
        }
        sound = aliases.get(sound, sound)
        valid = {"ocean", "rain", "forest", "fire", "pink", "stream", "train", "waterfall", "blizzard"}
        if action == "off":
            q = "cmd=ocean_off"
        else:
            if sound not in valid:
                sound = "ocean"
            # Keep maximum player gain so Android STREAM_MUSIC controls loudness smoothly
            try:
                urllib.request.urlopen(f"{base}/cgi-bin/api?cmd=volume&val=100", timeout=5).read()
            except Exception:
                pass
            q = f"cmd=sound&val={sound}"
        try:
            with urllib.request.urlopen(f"{base}/cgi-bin/api?{q}", timeout=5) as r:
                return {"ok": True, "action": action, "sound": sound, "status": r.status}, True
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    ha_url = _ha_url()
    ha_tok = os.environ.get("HA_TOKEN", "").strip()
    if name == "ha_get_states":
        eid = str(args.get("entity_id", "")).strip()
        if not ha_tok:
            return {"ok": False, "error": "HA_TOKEN not set"}, False
        req = urllib.request.Request(f"{ha_url}/api/states/{eid}", headers={"Authorization": f"Bearer {ha_tok}"})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode())
            state = str(d.get("state", ""))
            unit = (d.get("attributes") or {}).get("unit_of_measurement") or ""
            return {"ok": True, "state": state, "unit": unit, "spoken": f"{format_num_ru(state)} {unit}".strip()}, False
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    if name == "ha_call_service":
        if not ha_tok:
            return {"ok": False, "error": "HA_TOKEN not set"}, False
        dom, srv, eid = str(args.get("domain", "")), str(args.get("service", "")), str(args.get("entity_id", ""))
        req = urllib.request.Request(
            f"{ha_url}/api/services/{dom}/{srv}",
            data=json.dumps({"entity_id": eid}).encode(),
            headers={"Authorization": f"Bearer {ha_tok}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                return {"ok": True, "status": r.status}, False
        except Exception as e:
            return {"ok": False, "error": str(e)}, False
    return {"error": f"unknown tool {name}"}, False


def _load_local_system_prompt() -> str:
    """Optional gitignored prompt extension with user-specific HA entities & rules."""
    env_path = os.environ.get("SYSTEM_PROMPT_LOCAL_FILE", "").strip()
    candidates = [
        Path(env_path) if env_path else None,
        Path(__file__).resolve().parent / "system_prompt_local.txt",
        Path("system_prompt_local.txt"),
    ]
    for p in candidates:
        if p and p.is_file():
            try:
                txt = p.read_text(encoding="utf-8").strip()
                if txt:
                    return "\n" + txt
            except Exception:
                pass
    return ""


BASE_SYSTEM_PROMPT = (
    "Ты голосовой помощник умного дома. Отвечай по-русски коротко и естественно (1–2 предложения). "
    "Если инструмент вернул поле 'spoken' — произноси его дословно, не округляй числа и время.\n"
    "Правила:\n"
    "- Погода: get_weather. Умный дом: ha_get_states / ha_call_service.\n"
    "- Таймеры: set_timer (ring_mode='repeat' если просят «до остановки», иначе 'once'), list_timers, cancel_timer, pause_timer, resume_timer, snooze_timer.\n"
    "- Будильники: set_alarm (time, repeat, label, sunrise, music_query, sound), list_alarms, cancel_alarm, stop_alarm («стоп/выключи сигнал»).\n"
    "- Музыка: music_control (всегда указывай media_type для поиска; target='station'|'secondary'|'auto'|'all'), transfer_music, announce.\n"
    "- Отложенные действия и таймер сна: sleep_timer, schedule_action.\n"
    "- Громкость голоса: set_speaker_volume(percent).\n"
    "- Тихие команды (выполни и МОЛЧА заверши без ответа): nightlight_control (pulse 15s для «подсвети»), sleep_sound, routine(name='good_night').\n"
    "- «Доброе утро»: routine(name='good_morning')."
)

SYSTEM_PROMPT = BASE_SYSTEM_PROMPT + _load_local_system_prompt()


class Speaker:
    """Streaming ALSA player with low buffer for instant barge-in flush."""

    def __init__(self, device: str) -> None:
        self._device = device
        self._proc: subprocess.Popen[bytes] | None = None

    def _ensure(self) -> subprocess.Popen[bytes]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [
                    "aplay", "-q", "-D", self._device,
                    "--buffer-time=100000", "--period-time=25000",
                    "-r", str(OUT_RATE), "-c", "1", "-f", "S16_LE", "-t", "raw",
                ],
                stdin=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        return self._proc

    def write(self, pcm: bytes) -> None:
        if not pcm:
            return
        try:
            p = self._ensure()
            assert p.stdin is not None
            p.stdin.write(pcm)
            p.stdin.flush()
        except BrokenPipeError:
            self.flush()

    def flush(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.kill()
            try:
                self._proc.wait(timeout=1.0)
            except Exception:
                pass
        self._proc = None


async def wait_for_wake(mic_proc: subprocess.Popen[bytes], host: str, port: int, wake_name: str) -> bytes:
    """Stream mic audio into wyoming-openwakeword until a wake word triggers."""
    reader, writer = await asyncio.open_connection(host, port)
    loop = asyncio.get_running_loop()
    names = [n.strip() for n in wake_name.split(",") if n.strip()]

    def send_event(ev_type: str, data: dict[str, Any] | None = None, payload: bytes = b"") -> None:
        data_bytes = json.dumps(data, ensure_ascii=False).encode("utf-8") if data else b""
        header: dict[str, Any] = {"type": ev_type, "version": "1.5.0"}
        if data_bytes:
            header["data_length"] = len(data_bytes)
        if payload:
            header["payload_length"] = len(payload)
        writer.write((json.dumps(header, ensure_ascii=False) + "\n").encode("utf-8"))
        if data_bytes:
            writer.write(data_bytes)
        if payload:
            writer.write(payload)

    detected = asyncio.Event()
    detected_name = ""

    async def recv_loop() -> None:
        nonlocal detected_name
        while not detected.is_set():
            line = await reader.readline()
            if not line:
                print("[wake ] openwakeword closed connection", flush=True)
                return
            h = json.loads(line.decode("utf-8"))
            dl = int(h.get("data_length") or 0)
            ev_data: dict[str, Any] = {}
            if dl:
                ev_data = json.loads((await reader.readexactly(dl)).decode("utf-8"))
            pl = int(h.get("payload_length") or 0)
            if pl:
                await reader.readexactly(pl)
            ev_type = str(h.get("type", ""))
            if ev_type == "detection":
                detected_name = str(ev_data.get("name", names[0] if names else ""))
                print(f"[wake ] DETECTED '{detected_name}'!", flush=True)
                detected.set()
                return

    send_event("detect", {"names": names})
    send_event("audio-start", {"rate": SAMPLE_RATE, "width": 2, "channels": 1})
    await writer.drain()
    print(f"[wake ] listening for {names} on {host}:{port}...", flush=True)

    recv_task = asyncio.create_task(recv_loop())
    pre_roll = bytearray()
    assert mic_proc.stdout is not None
    import struct, math
    chunk_count = 0
    max_rms = 0.0
    try:
        while not detected.is_set():
            if recv_task.done():
                raise RuntimeError("wyoming-openwakeword receiver exited")
            chunk = await loop.run_in_executor(None, mic_proc.stdout.read, CHUNK_BYTES)
            if not chunk:
                await asyncio.sleep(0.05)
                continue
            chunk_count += 1
            usable = len(chunk) - (len(chunk) % 2)
            if usable > 0:
                samples = struct.unpack(f"<{usable // 2}h", chunk[:usable])
                rms = math.sqrt(sum(s * s for s in samples) / (usable // 2)) / 32768.0
                if rms > max_rms:
                    max_rms = rms
            if chunk_count % 100 == 0:
                print(f"[mic  ] alive chunks={chunk_count} peak_rms={max_rms:.4f}", flush=True)
                max_rms = 0.0
            pre_roll.extend(chunk)
            if len(pre_roll) > CHUNK_BYTES * 8:
                del pre_roll[: len(pre_roll) - CHUNK_BYTES * 8]
            send_event("audio-chunk", {"rate": SAMPLE_RATE, "width": 2, "channels": 1}, chunk)
            await writer.drain()
        return bytes(pre_roll)
    finally:
        recv_task.cancel()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def run_duplex_session(
    mic_proc: subprocess.Popen[bytes],
    spk: Speaker,
    pre_roll: bytes,
    api_key: str,
    model: str,
    voice: str,
) -> None:
    loop = asyncio.get_running_loop()
    det = WhisperDetector()
    det.feed_pcm16(pre_roll)
    is_whisper = det.stats().is_whisper
    sys_prompt = SYSTEM_PROMPT + ("\nПользователь говорит ШЁПОТОМ — отвечай очень тихо и кратко." if is_whisper else "")
    url = f"{ENDPOINT}?key={api_key}"
    proxy = os.environ.get("GEMINI_PROXY", "").strip() or None
    print(f"[live ] dialing {model} voice={voice} key={mask_key(api_key)} whisper={is_whisper} proxy={'configured' if proxy else 'direct'}", flush=True)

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
            "tools": [{"functionDeclarations": tools_schema()}],
        }
    }

    stop_event = asyncio.Event()
    last_activity = loop.time()

    connector = None
    ws_proxy = proxy
    if proxy and proxy.startswith(("socks5://", "socks4://")):
        from aiohttp_socks import ProxyConnector
        connector = ProxyConnector.from_url(proxy, rdns=True)
        ws_proxy = None

    async with aiohttp.ClientSession(connector=connector) as session:
        async with session.ws_connect(url, heartbeat=20, proxy=ws_proxy, timeout=aiohttp.ClientWSTimeout(ws_close=5.0)) as ws:
            await ws.send_json(setup)
            msg = await asyncio.wait_for(ws.receive(), timeout=12.0)
            raw = msg.data.decode("utf-8") if msg.type == aiohttp.WSMsgType.BINARY else msg.data
            if "setupComplete" not in json.loads(raw):
                raise RuntimeError(f"Unexpected setup response: {raw}")
            print("[live ] setupComplete (full-duplex + barge-in active)", flush=True)
            # Short soft chime so user knows the mic is open
            spk.write(_ready_chime_pcm())

            async def send_mic() -> None:
                assert mic_proc.stdout is not None
                if pre_roll:
                    await ws.send_json({
                        "realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": base64.b64encode(pre_roll).decode("ascii")}}
                    })
                while not stop_event.is_set():
                    chunk = await loop.run_in_executor(None, mic_proc.stdout.read, CHUNK_BYTES)
                    if not chunk:
                        await asyncio.sleep(0.02)
                        continue
                    await ws.send_json({
                        "realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": base64.b64encode(chunk).decode("ascii")}}
                    })

            async def recv_model() -> None:
                nonlocal last_activity
                while not stop_event.is_set():
                    try:
                        m = await asyncio.wait_for(ws.receive(), timeout=2.0)
                    except asyncio.TimeoutError:
                        if loop.time() - last_activity > IDLE_CLOSE_S:
                            print("[live ] idle timeout, closing session", flush=True)
                            stop_event.set()
                        continue
                    if m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        stop_event.set()
                        break
                    data = json.loads(m.data.decode("utf-8") if m.type == aiohttp.WSMsgType.BINARY else m.data)
                    if "toolCall" in data:
                        last_activity = loop.time()
                        resps = []
                        for fc in data["toolCall"].get("functionCalls", []):
                            res, close_now = execute_tool(fc["name"], fc.get("args") or {}, spk=spk)
                            print(f"[tool ] {fc['name']}({fc.get('args')}) -> {res}", flush=True)
                            resps.append({"id": fc["id"], "name": fc["name"], "response": res})
                            if close_now:
                                stop_event.set()
                        if resps:
                            await ws.send_json({"toolResponse": {"functionResponses": resps}})
                    sc = data.get("serverContent")
                    if not sc:
                        continue
                    if sc.get("interrupted"):
                        print("[barge] interrupted -> flushing speaker", flush=True)
                        spk.flush()
                        last_activity = loop.time()
                    if sc.get("inputTranscription", {}).get("text"):
                        print(f"[heard] {sc['inputTranscription']['text']}", flush=True)
                        last_activity = loop.time()
                    if sc.get("outputTranscription", {}).get("text"):
                        print(f"[say  ] {sc['outputTranscription']['text']}", end="", flush=True)
                        last_activity = loop.time()
                    for part in (sc.get("modelTurn") or {}).get("parts") or []:
                        inline = part.get("inlineData") or {}
                        if inline.get("mimeType", "").startswith("audio/pcm") and inline.get("data"):
                            pcm = base64.b64decode(inline["data"])
                            if is_whisper:
                                import struct
                                cnt = len(pcm) // 2
                                smp = struct.unpack(f"<{cnt}h", pcm[: cnt * 2])
                                pcm = struct.pack(f"<{cnt}h", *(max(-32768, min(32767, int(s * WHISPER_GAIN))) for s in smp))
                            spk.write(pcm)
                            last_activity = loop.time()
                    if sc.get("turnComplete"):
                        print("", flush=True)

            t_send = asyncio.create_task(send_mic())
            t_recv = asyncio.create_task(recv_model())
            await stop_event.wait()
            t_send.cancel()
            t_recv.cancel()
            spk.flush()


async def main() -> int:
    load_env_local()
    keys = get_keys()
    if not keys:
        print("Error: GEMINI_API_KEYS not set", file=sys.stderr)
        return 2
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
    voice = os.environ.get("GEMINI_VOICE", DEFAULT_VOICE)
    mic_dev = os.environ.get("MIC_DEVICE", DEFAULT_MIC_DEV)
    spk_dev = os.environ.get("SPK_DEVICE", DEFAULT_SPK_DEV)
    wake_host = os.environ.get("WAKE_HOST", DEFAULT_WAKE_HOST)
    wake_port = int(os.environ.get("WAKE_PORT", DEFAULT_WAKE_PORT))
    wake_name = os.environ.get("WAKE_NAME", DEFAULT_WAKE_NAME)

    mic_proc = subprocess.Popen(
        ["arecord", "-q", "-D", mic_dev, "-r", str(SAMPLE_RATE), "-c", "1", "-f", "S16_LE", "-t", "raw"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    spk = Speaker(spk_dev)
    key_idx = 0

    def _stop(*_: Any) -> None:
        spk.flush()
        mic_proc.kill()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    while True:
        try:
            pre_roll = await wait_for_wake(mic_proc, wake_host, wake_port, wake_name)
            await run_duplex_session(mic_proc, spk, pre_roll, keys[key_idx % len(keys)], model, voice)
        except Exception as exc:
            err_msg = str(exc)
            for k in keys:
                if k in err_msg:
                    err_msg = err_msg.replace(k, mask_key(k))
            print(f"[warn ] {err_msg}", flush=True)
            key_idx = (key_idx + 1) % len(keys)
            await asyncio.sleep(1.0)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
