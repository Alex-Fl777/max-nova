"""Button platform for Yandex Max Zigbee (Permit Join 60s)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    app = hass.data[DOMAIN][entry.entry_id]["app"]
    async_add_entities([TelinkPermitJoinButton(entry, app)])


class TelinkPermitJoinButton(ButtonEntity):
    """Open the Zigbee network for 60 seconds to pair new devices."""

    _attr_has_entity_name = True
    _attr_name = "Permit Join (60s)"
    _attr_icon = "mdi:zigbee"

    def __init__(self, entry: ConfigEntry, app) -> None:
        self._app = app
        self._attr_unique_id = f"{entry.entry_id}_permit_join"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"coordinator_{entry.entry_id}")},
            name="Yandex Max Zigbee Coordinator",
            manufacturer="Telink / Yandex",
            model="B91 ZBHCI",
        )

    async def async_press(self) -> None:
        await self._app.permit(60)
