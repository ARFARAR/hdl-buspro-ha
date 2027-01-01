"""Curtains of the curtain modules; open or closed is unknown, the raw state byte is an attribute."""
from typing import Any

from homeassistant.components.cover import CoverEntity, CoverEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HdlBusConfigEntry, catalog
from .const import BUS_STATE_ATTRIBUTE
from .entity import BusEntity, add_entities_as_they_appear
from .protocol import CurtainAction


async def async_setup_entry(hass: HomeAssistant, entry: HdlBusConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_entities_as_they_appear(entry, catalog.Platform.COVER, BusCover, async_add_entities)


class BusCover(BusEntity, CoverEntity):
    name_key = "curtain"
    _attr_supported_features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
    _attr_is_closed = None  # the meaning of the state byte is not verified

    @property
    def extra_state_attributes(self) -> dict[str, int]:
        return {BUS_STATE_ATTRIBUTE: self.reading()}

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._move(CurtainAction.OPEN)

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._move(CurtainAction.CLOSE)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._move(CurtainAction.STOP)

    async def _move(self, action: CurtainAction) -> None:
        await self.command(self._data.link.move_curtain(self._spec.address, self._spec.part, action))
