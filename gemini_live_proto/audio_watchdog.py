#!/usr/bin/env python3
"""Lightweight observe-only audio watchdog for Yandex Station Max.

Runs periodically (e.g. every 60s via systemd timer).
Only inspects the Station Max when Home Assistant reports the speaker is `playing`.
Logs anomalies to `audio_watchdog.log`:
  - AudioFlinger Track underruns growing fast
  - Track L/R dB == -inf or STREAM_MUSIC muted
  - Output device switched away from `speaker`
  - Repeated sendspin `Lost sync` events

Never restarts or interrupts playback automatically — purely diagnostic.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
LOG_FILE = BASE / "audio_watchdog.log"
STATE_FILE = BASE / "audio_watchdog_state.json"
MAX_LOG_BYTES = 256 * 1024


def load_env() -> None:
    for p in (BASE / ".env.local", Path(".env.local")):
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def rotate_log() -> None:
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
            bak = LOG_FILE.with_suffix(".log.1")
            LOG_FILE.replace(bak)
    except Exception:
        pass


def log(msg: str) -> None:
    rotate_log()
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{ts} {msg}\n")


def get_ha_player_state(ha_url: str, ha_tok: str, entity: str) -> dict:
    url = f"{ha_url.rstrip('/')}/api/states/{entity}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {ha_tok}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def main() -> None:
    load_env()
    ha_url = os.environ.get("HA_URL", "").strip()
    ha_tok = os.environ.get("HA_TOKEN", "").strip()
    entity = os.environ.get("MUSIC_PLAYER", "").strip()
    station_ip = os.environ.get("STATION_IP", "").strip()
    ssh_port = os.environ.get("STATION_SSH_PORT", "2222").strip()
    if not (ha_url and ha_tok and entity and station_ip):
        return

    try:
        st = get_ha_player_state(ha_url, ha_tok, entity)
    except Exception:
        return
    if st.get("state") != "playing":
        return

    attrs = st.get("attributes") or {}
    ha_vol = attrs.get("volume_level")
    ha_muted = attrs.get("is_volume_muted")
    title = str(attrs.get("media_title") or "")[:40]

    remote_cmd = (
        "dumpsys audio 2>/dev/null | grep -A 5 'STREAM_MUSIC:' | head -6; "
        "echo '---AF---'; "
        "dumpsys media.audio_flinger 2>/dev/null | grep -A 4 'Tracks of which' | head -5; "
        "echo '---SYNC---'; "
        "tail -60 /data/pulsar-max/pulsar-max.log 2>/dev/null | grep -c 'Lost sync' || true"
    )
    try:
        p = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-p", ssh_port, f"root@{station_ip}", remote_cmd],
            capture_output=True, text=True, timeout=10,
        )
        out = p.stdout
    except Exception as e:
        log(f"ERR ssh: {e}")
        return

    muted = "Muted: true" in out
    dev_m = re.search(r"Devices:\s*(\S+)", out)
    device = dev_m.group(1) if dev_m else "unknown"
    und_m = re.findall(r"A\s+\d+\s+0\s+[0-9A-F]+", out)
    # Grab Underruns column on the active 'yes' AudioTrack line
    underruns = 0
    track_inf = False
    for line in out.splitlines():
        if re.search(r"\byes\b", line) and "EA766" in line or (re.search(r"\byes\b", line) and "44100" in line):
            if "-inf" in line:
                track_inf = True
            cols = line.split()
            if len(cols) >= 16:
                try:
                    underruns = int(cols[-4])
                except Exception:
                    pass
    lost_sync = 0
    if "---SYNC---" in out:
        tail = out.split("---SYNC---", 1)[1].strip()
        try:
            lost_sync = int(tail.splitlines()[-1].strip())
        except Exception:
            pass

    prev = {}
    try:
        if STATE_FILE.is_file():
            prev = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    prev_und = int(prev.get("underruns", 0))
    d_und = underruns - prev_und if underruns >= prev_und else 0
    STATE_FILE.write_text(json.dumps({"underruns": underruns, "ts": dt.datetime.now().isoformat()}), encoding="utf-8")

    issues = []
    if muted or ha_muted:
        issues.append("MUTED")
    if device != "speaker":
        issues.append(f"DEV={device}")
    if track_inf:
        issues.append("TRACK_DB=-inf")
    if d_und >= 100:
        issues.append(f"UNDERRUNS+{d_und}(total={underruns})")
    if lost_sync >= 3:
        issues.append(f"LOST_SYNC={lost_sync}")

    if issues:
        log(f"WARN {' '.join(issues)} ha_vol={ha_vol} track='{title}'")


if __name__ == "__main__":
    main()
