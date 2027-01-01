"""A relay shown as a choice of two positions: the heat pump's heating/cooling changeover."""
from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HdlBusConfigEntry, catalog
from .const import HEAT_PUMP_MODES, LEVEL_OFF, LEVEL_ON
from .entity import BusEntity, add_entities_as_they_appear


async def async_setup_entry(hass: HomeAssistant, entry: HdlBusConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_entities_as_they_appear(entry, catalog.Platform.SELECT, BusModeSelect, async_add_entities)


class BusModeSelect(BusEntity, SelectEntity):
    name_key = "heat_pump_mode"
    _attr_options = list(HEAT_PUMP_MODES)

    def __init__(self, data, spec) -> None:
        super().__init__(data, spec)
        # The option names are translated under this key even when the bus named the channel.
        self._attr_translation_key = self.name_key

    @property
    def current_option(self) -> str:
        return HEAT_PUMP_MODES[self.reading()]

    async def async_select_option(self, option: str) -> None:
        level = LEVEL_ON if HEAT_PUMP_MODES.index(option) else LEVEL_OFF
        await self.command(self._data.link.set_level(self._spec.address, self._spec.part, level))
