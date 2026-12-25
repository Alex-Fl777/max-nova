"""Binary sensor platform for Yandex Max Zigbee (Occupancy / IAS Zone)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SIGNAL_ATTR_UPDATED, SIGNAL_NEW_DEVICE, _attach_device_listener
from .const import DOMAIN

BIN_SPECS: list[tuple[int, int, str, str, BinarySensorDeviceClass]] = [
    (0x0406, 0x0000, "occupancy", "Occupancy", BinarySensorDeviceClass.OCCUPANCY),
    (0x0500, 0x0002, "ias_zone", "Zone", BinarySensorDeviceClass.OPENING),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    app = hass.data[DOMAIN][entry.entry_id]["app"]
    added: set[str] = set()

    def _discover(device: Any) -> None:
        if device.nwk == 0x0000:
            return
        new_entities = []
        for ep_id, ep in device.endpoints.items():
            if ep_id == 0:
                continue
            in_clusters = getattr(ep, "in_clusters", {})
            for cl_id, attr_id, key, name, dev_class in BIN_SPECS:
                cluster = in_clusters.get(cl_id)
                if cluster is None:
                    continue
                uid = f"{device.ieee}_{ep_id}_{key}"
                if uid in added:
                    continue
                added.add(uid)
                new_entities.append(
                    TelinkBinarySensor(entry.entry_id, device, ep_id, cluster, cl_id, attr_id, key, name, dev_class)
                )
        if new_entities:
            async_add_entities(new_entities)

    for dev in app.devices.values():
        _discover(dev)

    @callback
    def _on_new_device(device: Any) -> None:
        _attach_device_listener(hass, entry.entry_id, device)
        _discover(device)

    entry.async_on_unload(
        async_dispatcher_connect(hass, f"{SIGNAL_NEW_DEVICE}_{entry.entry_id}", _on_new_device)
    )


class TelinkBinarySensor(BinarySensorEntity):
    """Generic Zigbee binary sensor."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry_id: str,
        device: Any,
        ep_id: int,
        cluster: Any,
        cl_id: int,
        attr_id: int,
        key: str,
        name: str,
        dev_class: BinarySensorDeviceClass,
    ) -> None:
        self._entry_id = entry_id
        self._device = device
        self._ep_id = ep_id
        self._cl_id = cl_id
        self._attr_id = attr_id
        self._attr_name = name
        self._attr_device_class = dev_class
        self._attr_unique_id = f"{device.ieee}_{ep_id}_{key}"
        raw = cluster.get(attr_id)
        self._attr_is_on = bool(int(raw) & 1) if isinstance(raw, (int, float)) else False
        model = device.model or "Zigbee Sensor"
        manuf = device.manufacturer or "Telink"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(device.ieee))},
            name=f"{manuf} {model} ({str(device.ieee)[-5:]})",
            manufacturer=manuf,
            model=model,
        )

    async def async_added_to_hass(self) -> None:
        sig = f"{SIGNAL_ATTR_UPDATED}_{self._entry_id}_{self._device.ieee}_{self._ep_id}_{self._cl_id}_{self._attr_id}"

        @callback
        def _updated(value: Any) -> None:
            if isinstance(value, (int, float)):
                self._attr_is_on = bool(int(value) & 1)
                self.async_write_ha_state()

        self.async_on_remove(async_dispatcher_connect(self.hass, sig, _updated))
