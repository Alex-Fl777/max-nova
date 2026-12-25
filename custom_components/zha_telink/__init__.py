"""Yandex Max Zigbee (Telink B91) integration using zigpy_telink."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import CONF_HOST, CONF_PORT, DEFAULT_DB_NAME, DOMAIN, PLATFORMS

_LOGGER = logging.getLogger(__name__)

# Ensure bundled zigpy_telink package is importable without external install.
_PKG_DIR = str(Path(__file__).resolve().parent)
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

SIGNAL_NEW_DEVICE = f"{DOMAIN}_new_device"
SIGNAL_ATTR_UPDATED = f"{DOMAIN}_attr_updated"


class TelinkListener:
    """Forwards zigpy device/attribute callbacks to HA dispatcher."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id

    def device_joined(self, device: Any) -> None:
        _LOGGER.info("Telink Zigbee device joined: %s (%s)", device.ieee, hex(device.nwk))

    def device_initialized(self, device: Any) -> None:
        _LOGGER.info(
            "Telink Zigbee device initialized: %s (%s %s)",
            device.ieee,
            device.manufacturer,
            device.model,
        )
        async_dispatcher_send(self._hass, f"{SIGNAL_NEW_DEVICE}_{self._entry_id}", device)

    def raw_device_initialized(self, device: Any) -> None:
        pass

    def device_left(self, device: Any) -> None:
        _LOGGER.info("Telink Zigbee device left: %s", device.ieee)

    def device_removed(self, device: Any) -> None:
        _LOGGER.info("Telink Zigbee device removed: %s", device.ieee)

    def attribute_updated(
        self,
        device: Any,
        cluster: Any,
        attribute_id: int,
        value: Any,
        timestamp: Any,
    ) -> None:
        ep_id = cluster.endpoint.endpoint_id
        cl_id = cluster.cluster_id
        async_dispatcher_send(
            self._hass,
            f"{SIGNAL_ATTR_UPDATED}_{self._entry_id}_{device.ieee}_{ep_id}_{cl_id}_{attribute_id}",
            value,
        )
        # Emit HA event for Xiaomi/Aqara button presses (MultistateInput 0x0012 attr 0x0055).
        if cl_id == 0x0012 and attribute_id == 0x0055:
            action_map = {0: "hold", 1: "single", 2: "double", 3: "triple"}
            try:
                val_int = int(value)
            except (TypeError, ValueError):
                val_int = -1
            self._hass.bus.async_fire(
                f"{DOMAIN}_event",
                {
                    "ieee": str(device.ieee),
                    "nwk": hex(device.nwk),
                    "endpoint": ep_id,
                    "cluster_id": cl_id,
                    "value": val_int,
                    "action": action_map.get(val_int, str(val_int)),
                },
            )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Yandex Max Zigbee from a config entry."""
    from zigpy_telink import TelinkControllerApplication

    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    db_path = hass.config.path(DEFAULT_DB_NAME)

    app = await TelinkControllerApplication.new(
        config={
            "device": {"path": f"socket://{host}:{port}"},
            "database_path": db_path,
        },
        auto_form=False,
    )

    listener = TelinkListener(hass, entry.entry_id)
    app.add_listener(listener)

    # Also attach per-cluster listeners to existing devices loaded from DB.
    for dev in app.devices.values():
        if dev.nwk == 0x0000:
            continue
        _attach_device_listener(hass, entry.entry_id, dev)

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "app": app,
        "listener": listener,
    }

    async def handle_permit(call: ServiceCall) -> None:
        duration = int(call.data.get("duration", 60))
        _LOGGER.info("Opening Zigbee network for %s seconds", duration)
        await app.permit(duration)

    async def handle_remove(call: ServiceCall) -> None:
        from zigpy.types import EUI64

        ieee = EUI64.convert(str(call.data["ieee"]))
        await app.remove(ieee)

    async def handle_group_add(call: ServiceCall) -> None:
        await app.group_add(
            int(call.data["nwk"]),
            int(call.data.get("endpoint", 1)),
            int(call.data["group_id"]),
            str(call.data.get("name", "")),
        )

    async def handle_group_remove(call: ServiceCall) -> None:
        await app.group_remove(
            int(call.data["nwk"]),
            int(call.data.get("endpoint", 1)),
            int(call.data["group_id"]),
        )

    async def handle_scene_store(call: ServiceCall) -> None:
        await app.scene_store(
            int(call.data["nwk"]),
            int(call.data.get("endpoint", 1)),
            int(call.data["group_id"]),
            int(call.data["scene_id"]),
        )

    async def handle_scene_recall(call: ServiceCall) -> None:
        await app.scene_recall(
            int(call.data["dst"]),
            int(call.data.get("endpoint", 1)),
            int(call.data["group_id"]),
            int(call.data["scene_id"]),
            bool(call.data.get("is_group", False)),
        )

    if not hass.services.has_service(DOMAIN, "permit"):
        hass.services.async_register(
            DOMAIN,
            "permit",
            handle_permit,
            schema=vol.Schema({vol.Optional("duration", default=60): vol.All(int, vol.Range(min=0, max=254))}),
        )
    if not hass.services.has_service(DOMAIN, "remove_device"):
        hass.services.async_register(
            DOMAIN,
            "remove_device",
            handle_remove,
            schema=vol.Schema({vol.Required("ieee"): str}),
        )
    if not hass.services.has_service(DOMAIN, "group_add"):
        hass.services.async_register(DOMAIN, "group_add", handle_group_add)
    if not hass.services.has_service(DOMAIN, "group_remove"):
        hass.services.async_register(DOMAIN, "group_remove", handle_group_remove)
    if not hass.services.has_service(DOMAIN, "scene_store"):
        hass.services.async_register(DOMAIN, "scene_store", handle_scene_store)
    if not hass.services.has_service(DOMAIN, "scene_recall"):
        hass.services.async_register(DOMAIN, "scene_recall", handle_scene_recall)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


def _attach_device_listener(hass: HomeAssistant, entry_id: str, dev: Any) -> None:
    """Attach attribute_updated forwarding for all known clusters on a device."""
    for ep_id, ep in dev.endpoints.items():
        if ep_id == 0:
            continue
        for cl_id, cl in getattr(ep, "in_clusters", {}).items():

            class _ClusterListener:
                def __init__(self, _ep: int = ep_id, _cl: int = cl_id) -> None:
                    self._ep = _ep
                    self._cl = _cl

                def attribute_updated(self, attrid: int, value: Any, timestamp: Any = None) -> None:
                    async_dispatcher_send(
                        hass,
                        f"{SIGNAL_ATTR_UPDATED}_{entry_id}_{dev.ieee}_{self._ep}_{self._cl}_{attrid}",
                        value,
                    )
                    if self._cl == 0x0012 and attrid == 0x0055:
                        action_map = {0: "hold", 1: "single", 2: "double", 3: "triple"}
                        try:
                            val_int = int(value)
                        except (TypeError, ValueError):
                            val_int = -1
                        hass.bus.async_fire(
                            f"{DOMAIN}_event",
                            {
                                "ieee": str(dev.ieee),
                                "nwk": hex(dev.nwk),
                                "endpoint": self._ep,
                                "cluster_id": self._cl,
                                "value": val_int,
                                "action": action_map.get(val_int, str(val_int)),
                            },
                        )

                def cluster_command(self, *args: Any, **kwargs: Any) -> None:
                    pass

                def general_command(self, *args: Any, **kwargs: Any) -> None:
                    pass

            cl.add_listener(_ClusterListener())


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    data = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if data and "app" in data:
        await data["app"].shutdown()
    return unload_ok
