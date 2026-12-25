# Zigbee Coordinator (Telink B91) — `zha_telink`

Yandex Station Max includes an onboard **Telink B91** Zigbee radio wired to `/dev/lp_uart`.

> [!CAUTION]
> **NEVER** flash or modify the Telink B91 bootloader (`gpio409` / first 32 KB of flash). This integration works strictly with the stock B91 firmware over the ZBHCI protocol.

## Architecture
```text
[Telink B91] <-> /dev/lp_uart (115200 8N1) <-> zb_bridge (:8888) <-> zigpy_telink (Home Assistant)
```

## Setup
1. **Run `zb_bridge` on Station Max** exposing `/dev/lp_uart` on TCP port `8888` (remove `/dev/zigbee_uart` symlink so `com.yandex.io.sdk` does not claim the port).
2. **Copy integration into Home Assistant:**
   Copy `custom_components/zha_telink/` to `/config/custom_components/zha_telink/`.
3. **Restart Home Assistant** and add **Yandex Max Zigbee (Telink B91)** via UI (`Settings → Devices & Services → Add Integration`), pointing to `<STATION_IP>:8888`.
4. **Pair devices:**
   Call `zha_telink.permit` (or press the `Permit Join (60s)` button entity).

## Services
- `zha_telink.permit` (`duration: 0–254`) — open network for pairing.
- `zha_telink.remove_device` (`ieee`) — remove a device by IEEE address.
- `zha_telink.group_add` / `group_remove` — manage ZCL Groups (`0x0004`).
- `zha_telink.scene_store` / `scene_recall` — store and recall ZCL Scenes (`0x0005`).

## Button Events
Xiaomi/Aqara `MultistateInput` (`0x0012`, attr `0x0055`) presses emit `zha_telink_event` on the HA event bus with `ieee`, `nwk`, `endpoint`, and `action` (`single`, `double`, `triple`, `hold`).

## Supported Platforms
- `switch` (plugs/relays, `0x0006`)
- `light` (dimmers/color bulbs/LED controllers, `0x0006`/`0x0008`/`0x0300`)
- `sensor` (temperature/humidity/pressure/battery)
- `binary_sensor` (contact/occupancy/IAS Zone)
- `button` (`Permit Join (60s)`)
