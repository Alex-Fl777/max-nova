"""Switch platform for Yandex Max Zigbee (OnOff cluster 0x0006)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SIGNAL_ATTR_UPDATED, SIGNAL_NEW_DEVICE, _attach_device_listener
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
ON_OFF_CLUSTER = 0x0006
ATTR_ON_OFF = 0x0000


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
            cluster = getattr(ep, "in_clusters", {}).get(ON_OFF_CLUSTER)
            if cluster is None:
                continue
            uid = f"{device.ieee}_{ep_id}_onoff"
            if uid in added:
                continue
            added.add(uid)
            new_entities.append(TelinkSwitch(entry.entry_id, device, ep_id, cluster))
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


class TelinkSwitch(SwitchEntity):
    """Zigbee On/Off switch entity."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry_id: str, device: Any, ep_id: int, cluster: Any) -> None:
        self._entry_id = entry_id
        self._device = device
        self._ep_id = ep_id
        self._cluster = cluster
        self._attr_unique_id = f"{device.ieee}_{ep_id}_onoff"
        cached = cluster.get(ATTR_ON_OFF)
        self._attr_is_on = bool(cached) if cached is not None else False
        model = device.model or "Zigbee Switch"
        manuf = device.manufacturer or "Telink"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(device.ieee))},
            name=f"{manuf} {model} ({str(device.ieee)[-5:]})",
            manufacturer=manuf,
            model=model,
        )

    async def async_added_to_hass(self) -> None:
        sig = f"{SIGNAL_ATTR_UPDATED}_{self._entry_id}_{self._device.ieee}_{self._ep_id}_{ON_OFF_CLUSTER}_{ATTR_ON_OFF}"

        @callback
        def _updated(value: Any) -> None:
            self._attr_is_on = bool(value)
            self.async_write_ha_state()

        self.async_on_remove(async_dispatcher_connect(self.hass, sig, _updated))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._cluster.on()
        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._cluster.off()
        self._attr_is_on = False
        self.async_write_ha_state()

    async def async_toggle(self, **kwargs: Any) -> None:
        await self._cluster.toggle()
        self._attr_is_on = not self._attr_is_on
        self.async_write_ha_state()
