# Yandex Station Max (`YNDX-00052` / `YNDX-00053`) — Hardware Notes

This guide summarizes the hardware interfaces used by **MaxNova** on a rooted Yandex Station Max (verified on Android 9, `com.yandex.io.sdk` `3.367.35` / `versionCode=13141`).

## Display & LED Ring
- **`/dev/graphics/fb4` (`25×16`, monochrome white LEDs)**
  - Frame size: `1200` bytes (`25 × 16 × 3`, RGB888; all channels equal for white intensity).
  - Controlled natively by `pulsar-max` (`idle_ui.rs`, `screen.rs`), supporting configurable cycle durations (`dur_clock`/`dur_room`/`dur_out`), `fps` (`2–25`), `custom_fps` (`2–24`, exact time-based), night auto-sleep, synced sunrise, whisper dimming, and `/data/pulsar-max/custom_fb4.raw`.
  - Stock `com.yandex.io.sdk` frontal clock is paused in memory via `quasar_pause.rs` without killing the process.
- **`/dev/graphics/fb5` (`24` RGB LEDs)**
  - Frame size: `72` bytes (`24 × 3`).
  - Controlled by `pulsar-max` (`ring.rs`) for Gemini wave, nightlight, 10-minute sunrise ramp, and music-reactive presets (`vu`, `pulse`, `rainbow`, `fire`, `custom`).

## Input Devices
- **`/dev/input/event0`** (`gpio_keypad`): action/mute hardware buttons — grabbed exclusively (`EVIOCGRAB`) by `pulsar-max`.
- **`/dev/input/event2`** (`rotary-volume`): volume encoder — grabbed exclusively by `pulsar-max` for smooth `±1` (slow) / `±5` (fast) stepping without racing `io.sdk`.
- **`/dev/input/event3`**: headphone jack detect.

## Ambient Light Sensor
- `/sys/bus/iio/devices/iio:device0/in_intensity_raw` — used for auto day/night display brightness.

## Zigbee (Telink B91)
- UART device: `/dev/lp_uart` (`115200 8N1`, raw mode).
- Exposed over TCP `:8888` by `zb_bridge` (keep `/dev/zigbee_uart` absent so `io.sdk` does not reclaim the port).
- **Safety:** never flash or overwrite the first 32 KB of Telink B91 flash (bootloader / `gpio409`).

## Storage
- User data partition: `/data` (keep >500 MB free for custom sleep sounds and binaries).
