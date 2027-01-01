"""What every entity of the bus shares: its spec, its device, availability, push updates, commands."""
import asyncio
from collections.abc import Awaitable, Callable

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HdlBusConfigEntry, HdlBusData, catalog, device_identifier
from .bus import ControlForbidden, UnknownDevice
from .const import DOMAIN, GATEWAY_SILENCE


def add_entities_as_they_appear(entry: HdlBusConfigEntry, platform: catalog.Platform,
                                entity_for: Callable[[HdlBusData, catalog.Spec], "BusEntity"],
                                async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    """Adds an entity of `platform` for every spec of the catalog, now and whenever a new one appears;
    `entity_for` is an entity class, or a function that picks one for the spec."""
    data = entry.runtime_data
    added: set[str] = set()

    @callback
    def add_new() -> None:
        new = [spec for spec in catalog.specs(data.link.state, data.profile.channels)
               if spec.platform is platform and spec.unique_id not in added]
        added.update(spec.unique_id for spec in new)
        if new:
            async_add_entities(entity_for(data, spec) for spec in new)

    add_new()
    entry.async_on_unload(data.listeners.on_state(add_new))


class BusEntity(Entity):
    """One spec of the catalog; it writes its state on every change of its device, never polled."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    name_key: str  # translation key of the default name, used when the bus has no name for the part

    def __init__(self, data: HdlBusData, spec: catalog.Spec) -> None:
        self._data, self._spec = data, spec
        self._attr_unique_id = spec.unique_id
        identifier = device_identifier(spec.address)
        device = data.link.state.devices[spec.address]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, identifier)}, name=device.name or identifier)
        if spec.name is None:
            self._attr_translation_key = self.name_key
            self._attr_translation_placeholders = {"part": str(spec.part)}
        else:
            self._attr_name = spec.name

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._data.listeners.on_device(self._spec.address, self.async_write_ha_state))

    @property
    def available(self) -> bool:
        last_heard = self._data.link.last_heard
        gateway_heard = (last_heard is not None
                         and asyncio.get_running_loop().time() - last_heard <= GATEWAY_SILENCE)
        return gateway_heard and catalog.available(self._spec, self._data.link.state)

    def reading(self):
        return catalog.reading(self._spec, self._data.link.state)

    async def command(self, sent: Awaitable[bool]) -> None:
        """Awaits a command of the link; a refusal or a failed command is shown to the user."""
        try:
            confirmed = await sent
        except ControlForbidden as error:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="control_forbidden",
                translation_placeholders={"error": str(error)}) from error
        except UnknownDevice as error:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unknown_device",
                translation_placeholders={"error": str(error)}) from error
        if not confirmed:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="command_failed")
