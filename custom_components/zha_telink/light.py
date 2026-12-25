"""Light platform for Yandex Max Zigbee (Telink B91) — dimmers, bulbs, RGB LED controllers."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SIGNAL_ATTR_UPDATED, SIGNAL_NEW_DEVICE
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CLUSTER_ON_OFF = 0x0006
CLUSTER_LEVEL = 0x0008
CLUSTER_COLOR = 0x0300


def _is_light_endpoint(ep: Any) -> bool:
    """Detect Zigbee endpoints representing dimmable/color lights or LED controllers."""
    in_cl = getattr(ep, "in_clusters", {})
    if CLUSTER_LEVEL in in_cl or CLUSTER_COLOR in in_cl:
        return True
    # Standard ZHA / ZLL lighting device IDs
    dev_type = getattr(ep, "device_type", None)
    return dev_type in (0x0100, 0x0101, 0x0102, 0x0105, 0x010C, 0x010D, 0x0200, 0x0210, 0x0220)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Telink Zigbee light entities."""
    app = hass.data[DOMAIN][entry.entry_id]["app"]
    added: set[tuple[str, int]] = set()

    def _entities_for_device(dev: Any) -> list[TelinkLight]:
        if dev.nwk == 0x0000:
            return []
        ents: list[TelinkLight] = []
        for ep_id, ep in dev.endpoints.items():
            if ep_id == 0:
                continue
            key = (str(dev.ieee), ep_id)
            if key in added:
                continue
            if _is_light_endpoint(ep) and CLUSTER_ON_OFF in getattr(ep, "in_clusters", {}):
                added.add(key)
                ents.append(TelinkLight(entry.entry_id, dev, ep_id))
        return ents

    initial: list[TelinkLight] = []
    for dev in app.devices.values():
        initial.extend(_entities_for_device(dev))
    if initial:
        async_add_entities(initial)

    @callback
    def _on_new_device(dev: Any) -> None:
        ents = _entities_for_device(dev)
        if ents:
            async_add_entities(ents)

    entry.async_on_unload(
        async_dispatcher_connect(hass, f"{SIGNAL_NEW_DEVICE}_{entry.entry_id}", _on_new_device)
    )


class TelinkLight(LightEntity):
    """Representation of a Zigbee light / RGB LED controller."""

    def __init__(self, entry_id: str, dev: Any, ep_id: int) -> None:
        self._entry_id = entry_id
        self._dev = dev
        self._ep_id = ep_id
        self._ep = dev.endpoints[ep_id]
        self._is_on = False
        self._brightness: int | None = 255
        self._hs_color: tuple[float, float] | None = None
        self._color_temp_kelvin: int | None = None

        in_cl = self._ep.in_clusters
        modes: set[ColorMode] = set()
        if CLUSTER_COLOR in in_cl:
            modes.add(ColorMode.HS)
            modes.add(ColorMode.COLOR_TEMP)
        elif CLUSTER_LEVEL in in_cl:
            modes.add(ColorMode.BRIGHTNESS)
        else:
            modes.add(ColorMode.ONOFF)
        self._attr_supported_color_modes = modes
        if ColorMode.HS in modes:
            self._attr_color_mode = ColorMode.HS
        elif ColorMode.COLOR_TEMP in modes:
            self._attr_color_mode = ColorMode.COLOR_TEMP
        elif ColorMode.BRIGHTNESS in modes:
            self._attr_color_mode = ColorMode.BRIGHTNESS
        else:
            self._attr_color_mode = ColorMode.ONOFF

        short = str(dev.ieee)[-5:]
        model = dev.model or "Zigbee Light"
        self._attr_name = f"{model} ({short}) EP{ep_id}"
        self._attr_unique_id = f"{dev.ieee}_{ep_id}_light"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(dev.ieee))},
            manufacturer=dev.manufacturer or "Zigbee",
            model=model,
            name=f"{dev.manufacturer or ''} {model} ({short})".strip(),
        )

    @property
    def is_on(self) -> bool:
        return self._is_on

    @property
    def brightness(self) -> int | None:
        return self._brightness

    @property
    def hs_color(self) -> tuple[float, float] | None:
        return self._hs_color

    @property
    def color_temp_kelvin(self) -> int | None:
        return self._color_temp_kelvin

    async def async_added_to_hass(self) -> None:
        @callback
        def _on_onoff(value: Any) -> None:
            self._is_on = bool(value)
            self.async_write_ha_state()

        @callback
        def _on_level(value: Any) -> None:
            try:
                self._brightness = max(0, min(254, int(value)))
                self.async_write_ha_state()
            except (TypeError, ValueError):
                pass

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_ATTR_UPDATED}_{self._entry_id}_{self._dev.ieee}_{self._ep_id}_{CLUSTER_ON_OFF}_0",
                _on_onoff,
            )
        )
        if CLUSTER_LEVEL in self._ep.in_clusters:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    f"{SIGNAL_ATTR_UPDATED}_{self._entry_id}_{self._dev.ieee}_{self._ep_id}_{CLUSTER_LEVEL}_0",
                    _on_level,
                )
            )

    async def async_turn_on(self, **kwargs: Any) -> None:
        in_cl = self._ep.in_clusters
        if ATTR_BRIGHTNESS in kwargs and CLUSTER_LEVEL in in_cl:
            lvl = max(1, min(254, int(kwargs[ATTR_BRIGHTNESS])))
            await in_cl[CLUSTER_LEVEL].move_to_level_with_on_off(lvl, 2)
            self._brightness = lvl
            self._is_on = True
        else:
            await in_cl[CLUSTER_ON_OFF].on()
            self._is_on = True

        if ATTR_COLOR_TEMP_KELVIN in kwargs and CLUSTER_COLOR in in_cl:
            kelvin = max(2000, min(6500, int(kwargs[ATTR_COLOR_TEMP_KELVIN])))
            mireds = max(153, min(500, int(round(1_000_000 / kelvin))))
            await in_cl[CLUSTER_COLOR].move_to_color_temp(mireds, 2)
            self._color_temp_kelvin = kelvin
            self._attr_color_mode = ColorMode.COLOR_TEMP
        elif ATTR_HS_COLOR in kwargs and CLUSTER_COLOR in in_cl:
            hue, sat = kwargs[ATTR_HS_COLOR]
            z_hue = max(0, min(254, int(round((float(hue) % 360.0) * 254.0 / 360.0))))
            z_sat = max(0, min(254, int(round(float(sat) * 254.0 / 100.0))))
            await in_cl[CLUSTER_COLOR].move_to_hue_and_saturation(z_hue, z_sat, 2)
            self._hs_color = (float(hue), float(sat))
            self._attr_color_mode = ColorMode.HS

        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._ep.in_clusters[CLUSTER_ON_OFF].off()
        self._is_on = False
        self.async_write_ha_state()
