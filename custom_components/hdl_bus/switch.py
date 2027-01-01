"""Relay channels."""
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HdlBusConfigEntry, catalog
from .const import LEVEL_OFF, LEVEL_ON
from .entity import BusEntity, add_entities_as_they_appear


async def async_setup_entry(hass: HomeAssistant, entry: HdlBusConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_entities_as_they_appear(entry, catalog.Platform.SWITCH, BusSwitch, async_add_entities)


class BusSwitch(BusEntity, SwitchEntity):
    name_key = "channel"

    @property
    def _inverted(self) -> bool:
        return (self._spec.address, self._spec.part) in self._data.profile.inverted

    @property
    def is_on(self) -> bool:
        return self.reading() != self._inverted

    async def _switch(self, on: bool) -> None:
        level = LEVEL_ON if on != self._inverted else LEVEL_OFF
        await self.command(self._data.link.set_level(self._spec.address, self._spec.part, level))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._switch(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._switch(False)
