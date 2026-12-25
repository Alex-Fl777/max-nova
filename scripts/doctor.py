#!/usr/bin/env python3
"""Healthcheck for Yandex Station Max Open Smart Speaker Stack."""

from __future__ import annotations

import os
import socket
import ssl
import urllib.request
from pathlib import Path


def check_tcp(host: str, port: int, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, "open"
    except Exception as e:
        return False, str(e)


def check_http(url: str, insecure: bool = False) -> tuple[bool, str]:
    ctx = ssl._create_unverified_context() if (insecure and url.startswith("https")) else None
    try:
        with urllib.request.urlopen(url, timeout=5, context=ctx) as r:
            return r.status == 200, f"HTTP {r.status}"
    except Exception as e:
        return False, str(e)


def _load_env_local() -> None:
    env_path = Path(__file__).resolve().parent.parent / "gemini_live_proto" / ".env.local"
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> None:
    _load_env_local()
    station_ip = os.environ.get("STATION_IP", "")
    bridge_ip = os.environ.get("BRIDGE_IP", "")
    ha_url = os.environ.get("HA_URL", "").rstrip("/")
    if not (station_ip and bridge_ip and ha_url):
        print("Set STATION_IP, BRIDGE_IP, HA_URL in environment or gemini_live_proto/.env.local")
        raise SystemExit(2)

    checks = [
        ("Station SSH", lambda: check_tcp(station_ip, int(os.environ.get("STATION_SSH_PORT", "2222")))),
        ("Station Zigbee zb_bridge :8888", lambda: check_tcp(station_ip, 8888)),
        ("Station UI :8088", lambda: check_http(f"http://{station_ip}:8088/cgi-bin/api?cmd=status")),
        ("Bridge TCP :9090", lambda: check_tcp(bridge_ip, 9090)),
        ("Bridge HTTP API :9091", lambda: check_http(f"http://{bridge_ip}:9091/api/state")),
        ("Bridge HTTPS PWA :8443", lambda: check_http(f"https://{bridge_ip}:8443/", insecure=True)),
        ("Home Assistant", lambda: check_http(f"{ha_url}/")),
    ]

    ok_all = True
    for name, fn in checks:
        ok, detail = fn()
        mark = "OK  " if ok else "FAIL"
        print(f"[{mark}] {name:32s} {detail}")
        if not ok:
            ok_all = False

    if not ok_all:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
