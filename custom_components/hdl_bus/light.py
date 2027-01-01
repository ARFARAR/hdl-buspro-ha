"""Dimmer channels: bus level 0-100 shown as Home Assistant brightness 0-255."""
import math
from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HdlBusConfigEntry, catalog
from .const import BRIGHTNESS_MAX, LEVEL_OFF, LEVEL_ON
from .entity import BusEntity, add_entities_as_they_appear


async def async_setup_entry(hass: HomeAssistant, entry: HdlBusConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_entities_as_they_appear(entry, catalog.Platform.LIGHT, BusLight, async_add_entities)


class BusLight(BusEntity, LightEntity):
    name_key = "channel"
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    @property
    def is_on(self) -> bool:
        return self.reading() > LEVEL_OFF

    @property
    def brightness(self) -> int | None:
        """1-255 while on (Home Assistant's range), None while off."""
        level = self.reading()
        return round(level * BRIGHTNESS_MAX / LEVEL_ON) if level > LEVEL_OFF else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        # Rounded up, so the lowest brightness is the lowest level that is still on.
        level = math.ceil(kwargs.get(ATTR_BRIGHTNESS, BRIGHTNESS_MAX) * LEVEL_ON / BRIGHTNESS_MAX)
        await self.command(self._data.link.set_level(self._spec.address, self._spec.part, level))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.command(self._data.link.set_level(self._spec.address, self._spec.part, LEVEL_OFF))
