# MaxNova — Open Smart Speaker Ecosystem for Yandex Station Max

![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)
![Platform: YNDX-00053](https://img.shields.io/badge/device-YNDX--00053-orange.svg)
![Rust](https://img.shields.io/badge/core-Rust%20%7C%20aarch64-000000.svg)
![Python](https://img.shields.io/badge/bridge-Python%203.11%2B-3776ab.svg)
![Home Assistant](https://img.shields.io/badge/Home%20Assistant-ready-41bdf5.svg)

**[Русская версия](README.md)** | **English**

An open-source local ecosystem for a rooted **Yandex Station Max (`YNDX-00052` / `YNDX-00053`)** with no Yandex cloud dependency: **Gemini Live** voice assistant, native Rust `25×16` LED matrix & 24-LED RGB ring engine, **Sendspin / Music Assistant** multiroom, offline sleep sounds, **Zigbee** in Home Assistant, and a mobile HTTPS **PWA** with themes and built-in Wiki.

> **Note:** This repository does **not** include proprietary Yandex firmware, binaries, or `.led` assets. All keys, tokens, and LAN addresses stay locally in `.env.local`.

## `25×16` Matrix & `24-LED` Ring Showcase

### Clock & Weather (`idle_ui.rs`)
| Day + Sun | Night (3 variants) | Weather Cycle | Clock + Snow |
|---|---|---|---|
| ![Day + Sun](docs/demo/matrix_clock_sun.gif) | ![Night](docs/demo/matrix_clock_moon.gif) | ![Weather Cycle](docs/demo/matrix_weather_cycle.gif) | ![Clock + Snow](docs/demo/matrix_clock_snow.gif) |

### Music Visualization & Ring (`screen.rs` + `ring.rs`)
| Bars (`bars`) | Wave (`waveCenter`) | Pulse (`pulse`) | Top RGB Ring (`24 LED`) |
|---|---|---|---|
| ![Bars](docs/demo/matrix_viz_bars.gif) | ![Wave](docs/demo/matrix_viz_wave.gif) | ![Pulse](docs/demo/matrix_pulse.gif) | ![RGB Ring](docs/demo/ring_showcase.gif) |

### New Year & Cozy Presets
| Snow | Tree | Fireplace |
|---|---|---|
| ![Snow](docs/demo/matrix_snow.gif) | ![Tree](docs/demo/matrix_tree.gif) | ![Fireplace](docs/demo/matrix_fire.gif) |

## PWA Screenshots

| Home | Media | Timers |
|---|---|---|
| ![Home](docs/demo/pwa_home.png) | ![Media](docs/demo/pwa_media.png) | ![Timers](docs/demo/pwa_timers.png) |

| Light | Settings | Wiki |
|---|---|---|
| ![Light](docs/demo/pwa_light.png) | ![Settings](docs/demo/pwa_settings.png) | ![Wiki](docs/demo/pwa_wiki.png) |

---

## Architecture

```mermaid
flowchart LR
    subgraph Station["Yandex Station Max (YNDX-00053)"]
        PM["pulsar-max (Rust, ~19 MB RAM)"]
        FB4["/dev/graphics/fb4 (25×16 white LED)"]
        FB5["/dev/graphics/fb5 (24 RGB LED ring)"]
        EV["/dev/input/event0,2 (buttons + knob)"]
        UI["station-ui (httpd :8088 + OceanPlay MediaPlayer)"]
        ZB["zb_bridge (/dev/lp_uart → :8888)"]
        PM --> FB4
        PM --> FB5
        EV --> PM
    end

    subgraph Server["Linux / LXC / Raspberry Pi"]
        BR["gemini_live_bridge.py (:9090 TCP, :9091 API, :8443 HTTPS PWA)"]
        SAT["gemini_live_satellite.py (optional USB mic)"]
        SND["sound_detector.py (optional clap/cry)"]
        HA["Home Assistant + Music Assistant + zha_telink"]
    end

    PM <-->|"full-duplex PCM16 + barge-in"| BR
    UI <-->|"same-origin proxy"| BR
    ZB <-->|"Telink ZBHCI"| HA
    BR <--> HA
    PM <-->|"Sendspin multiroom"| HA
    SAT --> HA
    SND --> HA
```

---

## Key Features

- **Native Rust `25×16` Display (`idle_ui.rs`, `screen.rs`):** clock, weather animations, night auto-sleep (`fb4` → `0`, wake for 5–30 s on voice/button/knob), custom image upload, touch frame-by-frame animation editor (up to 60 frames), 1-click animated presets (`Snow`, `Tree`, `Fire`, `Clock + Snow`), configurable `2–25`/`2–24` FPS sliders, and music visualizers (`Bars`, `Wave`, `Pulse`).
- **24-LED RGB Ring (`ring.rs`):** nightlight, **synced 10-minute sunrise** (`fb4` + `fb5`), VU/pulse/rainbow/fire/custom music presets with hue slider and `flow`/`breathe` modes.
- **Full-Duplex Gemini Live (`gemini-4-live`):** barge-in interruption, multi-key rotation, **adaptive whisper mode** (scales reply volume + dims matrix to `8%`), selectable dialogue modes (`Assistant`, `English Tutor`, `Story Quest`).
- **Hardware Safety & Reliability:** exclusive knob grab (`±1` slow / `±5` fast), **Child Lock** (disables physical buttons/knob while keeping voice & HW mute), **offline timer fallback** (`local_alerts.tsv` plays `alert_*.wav` directly on the speaker if bridge/internet drops).
- **Offline Sleep Sounds (`OceanPlay.java`):** Android `MediaPlayer` looping MP3/OGG/M4A/OPUS/FLAC/WAV.
- **Built-in Zigbee B91 (`zha_telink` / `zigpy_telink`):** Home Assistant integration over `zb_bridge` without flashing the Zigbee chip.
- **Universal To-Do Plugins (`todo_providers.py`):** **Home Assistant To-Do**, **Todoist**, **Vikunja**, or optional external REST API.
- **Mobile HTTPS PWA:** 5 tabs, 4 selectable themes (**Midnight**, **TG 26**, **iOS 26**, **OLED** — all unlocked), built-in same-origin HTTPS proxy (`:8443`) with local CA (`/ca.crt`).

---

## Feature Comparison

| Feature | **🏆 MaxNova** | [`OpenStation Max`](https://github.com/Olegu621/OPENSTATION) | Stock Yandex Firmware | Vanilla `pulsar-max` | `hackalice.me` / `quasard` |
|---|---|---|---|---|---|
| **Architecture / Approach** | **🏆 Lightweight overlay (no reflashing)** | Full custom firmware + 4K TV launcher | Stock firmware | Overlay | Depends on model |
| **External Bridge Server** | Linux / Docker (`gemini_live_bridge`) | **🏆 Standalone (all on speaker)** | Yandex Cloud | Home Assistant | Local / cloud |
| **Voice Assistant** | **🏆 Gemini Live + barge-in** | **🏆 Multi-LLM: Gemini, ChatGPT, DeepSeek, Ollama** | Alice / Alice Plus (cloud, paid) | HA Assist (STT/TTS) | Alice / custom LLMs |
| **English Tutor / Story Modes** | **🏆 Built-in 1-click toggle** | Custom personas & pixel emotions | Subscription | ❌ No | Depends on LLM |
| **Offline / LAN Resilience** | **🏆 Clock, sleep sounds, Zigbee, timer fallback** | Local GigaAM v4 STT, Zigbee, BT remote | Limited | Local HA | Local `quasard` |
| **4K TV Launcher & App Market** | ❌ Out of scope (keeps stock TV) | **🏆 Yes (4K shell, SmartTube, APK store)** | Stock TV UI | ❌ No | ❌ No |
| **Native `25×16` UI & Editor** | **🏆 Rust clock/weather + presets + editor** | Animations, New Year plugin, emotions | Stock animations | Basic viz | ❌ No native Max port |
| **Synced Sunrise (`fb4` + `fb5`)** | **🏆 Yes (10-min ramp, top/bottom/both)** | ❌ Not listed | ❌ No (on Max) | ❌ No | ❌ No |
| **Music Viz & Equalizer** | **🏆 9 matrix modes + 6 RGB ring modes** | **🏆 Effects + 10-band DSP EQ (`f64`)** | Stock only | Basic viz | ❌ No |
| **Adaptive Whisper (Audio + Dim)** | **🏆 Yes (volume + 8% screen dim)** | Gemini Live whisper audio | Audio only (partial) | ❌ No | ❌ No |
| **Child Lock** | **🏆 Yes (keeps voice & HW mute)** | ❌ Not listed | Gradual rollout | ❌ No | ❌ No |
| **Built-in Zigbee B91 → HA** | **🏆 Yes (`zb_bridge` + `zha_telink v0.2`)** | **🏆 Yes (hub + local scenes + 1-click HA)** | Cloud | ❌ No | Midi (`quasard`) |
| **Music & Multiroom** | **🏆 Sendspin / MA + queue transfer** | **🏆 Yandex Music (QR), Spotify, AirPlay, BT** | Yandex only | Sendspin / MA | BT / AirPlay / Spotify |
| **Offline Sleep Sounds / Custom Alerts** | **🏆 Yes (`OceanPlay` + custom melody upload)** | Timers & alarms (not listed for sounds) | Online only | ❌ No | Scripts |
| **Mobile Remote / PWA** | **🏆 HTTPS PWA (5 tabs, themes, Wiki, `:8443`)** | **🏆 Android APK (BT remote) + HTTP `:8080`** | Yandex Home app | ❌ No (HA only) | ❌ No / YAM panel |
| **RAM Footprint (`pulsar-max`)** | **🏆 ~16–19 MB** | C++ daemon + TV launcher on device | High (`io.sdk`) | **🏆 ~15–20 MB** | Varies |

---

## Quick Start

1. Follow **[AGENTS.md](AGENTS.md)** (written for both humans and AI coding agents).
2. Configure `.env.local` from [`.env.example`](.env.example).
3. Run the bridge with either:
   - **`sudo bash scripts/setup_bridge.sh`** (systemd + auto local CA/TLS), or
   - **`docker compose up -d`** ([`docker-compose.yml`](docker-compose.yml)).
4. Build & deploy Station Max components with [`scripts/build_pulsar.sh`](scripts/build_pulsar.sh), [`scripts/build_ocean_dex.sh`](scripts/build_ocean_dex.sh), and [`scripts/deploy_station.sh`](scripts/deploy_station.sh).
5. Verify everything with `python3 scripts/doctor.py`.

## Credits

- [`nickspring/pulsar-max`](https://github.com/nickspring/pulsar-max)
- [`hackalice.me`](https://hackalice.me/) (`Marker284/yandex-station-extended`)
- [`sendspin-cpp`](https://github.com/Sendspin/sendspin-cpp)
- [`qprots/station-max`](https://github.com/qprots/station-max)
- [`YOpenSOS/maxpkg`](https://github.com/YOpenSOS/maxpkg)
- [`yniyniyni/librestation`](https://github.com/yniyniyni/librestation)

## License

This project is licensed under **[AGPL-3.0](LICENSE)** (aligned with upstream [`nickspring/pulsar-max`](https://github.com/nickspring/pulsar-max)).
