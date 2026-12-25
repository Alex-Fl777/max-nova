# AGENTS.md — MaxNova Installation Guide for AI Agents

**MaxNova** turns a rooted **Yandex Station Max (`YNDX-00052` / `YNDX-00053`)** into a local **Gemini Live** voice speaker, native LED matrix clock/weather/visualizer, Sendspin multiroom player, offline sleep sound player, **Zigbee B91** coordinator for Home Assistant, and HTTPS **PWA** control panel.

## Hard Safety Rules
- **NEVER** flash or modify the **Telink B91** bootloader (`gpio409` / first 32 KB of flash).
- **ALWAYS** create `.bak` backups on the station before overwriting binaries or shell scripts.
- **NEVER** commit or print full API keys, tokens, private keys, or personal domains.
- Verify each step's smoke test before proceeding to the next step.

## Required Inputs (Ask User First)
1. `STATION_IP` and `STATION_SSH_PORT` (usually `2222`).
2. `BRIDGE_IP` (Linux server / LXC / Raspberry Pi IP).
3. `HA_URL` and a long-lived `HA_TOKEN` (Home Assistant).
4. `GEMINI_API_KEYS` (and optional `GEMINI_PROXY` SOCKS5 URL).
5. List of `media_player.*` entities for Music Assistant voice control.
6. Whether to enable optional **Zigbee B91** (`zha_telink`) and/or **USB speakerphone satellite**.

## Step-by-Step Installation
1. **Check Station Max SSH & storage:**
   - Verify SSH access, `df -h /data` (>500 MB free), and running processes (`com.yandex.io.sdk`, `zb_bridge`, `pulsar-max`).
2. **Build & deploy `pulsar-max`:**
   - Run `scripts/build_pulsar.sh` (Docker image `pulsar-builder:latest` + `sendspin-cpp`).
   - Run `scripts/deploy_station.sh <STATION_IP> <STATION_SSH_PORT>`.
   - Smoke test: confirm `pulsar-max` log shows `input: /dev/input/event0 grabbed`, `input: rotary-volume grabbed`, `sendspin: server connected`, and `wake: active model`.
3. **Build & deploy `OceanPlay` (`MediaPlayer`) + PWA:**
   - Run `scripts/build_ocean_dex.sh` (Android SDK API 28 + `d8`).
   - Deploy `ocean.dex`, `ocean_loop.sh`, and `station-ui/www/*` to `/data/station-ui/`.
   - Smoke test: `curl -sf http://<STATION_IP>:8088/cgi-bin/api?cmd=status`.
4. **Deploy `gemini_live_bridge.py` + HTTPS PWA proxy:**
   - Create venv and install `gemini_live_proto/requirements.txt`.
   - Copy `.env.example` → `.env.local` and fill user credentials.
   - Generate local CA & SAN TLS cert (`tls/ca.crt`, `tls/server.crt`, `tls/server.key`) with SANs for `BRIDGE_IP` and `STATION_IP`.
   - Start `gemini-live-bridge.service` (`:9090` TCP, `:9091` HTTP API, `:8443` HTTPS PWA proxy).
   - Smoke test: `curl -sf http://<BRIDGE_IP>:9091/api/state`.
5. **Connect Home Assistant & Music Assistant:**
   - Confirm `HA_TOKEN` works against `$HA_URL/api/` and Music Assistant exposes `music_assistant.search` & `get_library`.
6. **(Optional) Deploy Zigbee `zha_telink`:**
   - Copy `custom_components/zha_telink/` into HA `/config/custom_components/`.
   - Restart HA and configure `zha_telink` pointing to `<STATION_IP>:8888`.
7. **Final check:**
   - Run `python3 scripts/doctor.py` and report pass/fail for every service.
