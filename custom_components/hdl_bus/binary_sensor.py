"""Contact zones of any device, and the room controller channels the profile only shows."""
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HdlBusConfigEntry, catalog
from .entity import BusEntity, add_entities_as_they_appear


async def async_setup_entry(hass: HomeAssistant, entry: HdlBusConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_entities_as_they_appear(
        entry, catalog.Platform.BINARY_SENSOR, BusBinarySensor, async_add_entities)


class BusBinarySensor(BusEntity, BinarySensorEntity):
    name_key = "state"

    @property
    def is_on(self) -> bool:
        return self.reading()
