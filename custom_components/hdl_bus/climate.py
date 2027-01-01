"""AC controllers and the floor heatings of panels, both commanded."""
from typing import Any

from homeassistant.components.climate import (
    FAN_AUTO, FAN_HIGH, FAN_LOW, FAN_MEDIUM, ClimateEntity, ClimateEntityFeature, HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HdlBusConfigEntry, HdlBusData, catalog
from .bus import allowed_ac_modes
from .catalog import AcActivity, AcFan, AcMode
from .const import AC_TEMP_STEP, DOMAIN, FLOOR_TEMP_STEP
from .entity import BusEntity, add_entities_as_they_appear

# Home Assistant's mode for each mode of the AC block, while the AC is on.
HVAC_MODES = {
    AcMode.COOL: HVACMode.COOL,
    AcMode.HEAT: HVACMode.HEAT,
    AcMode.FAN: HVACMode.FAN_ONLY,
    AcMode.AUTO: HVACMode.AUTO,
    AcMode.DRY: HVACMode.DRY,
}
FAN_MODES = {AcFan.AUTO: FAN_AUTO, AcFan.HIGH: FAN_HIGH, AcFan.MEDIUM: FAN_MEDIUM, AcFan.LOW: FAN_LOW}
# The modes offered for a command. Auto and dry are shown when a controller reports them but not offered:
# with one water circuit for heating and cooling the controller must not pick the side itself, and dry
# is cooling at low fan speed. A controller refuses a mode not enabled in its own settings.
OFFERED_MODES = (AcMode.HEAT, AcMode.COOL, AcMode.FAN)
AC_MODES = {hvac_mode: mode for mode, hvac_mode in HVAC_MODES.items()}  # the AC mode a command sets
AC_FANS = {fan_mode: fan for fan, fan_mode in FAN_MODES.items()}  # the AC fan a command sets
# What the controller does now. "Idle" of the fan mode with the fan running is shown as "fan".
HVAC_ACTIONS = {
    AcActivity.COOLING: HVACAction.COOLING,
    AcActivity.HEATING: HVACAction.HEATING,
    AcActivity.IDLE: HVACAction.IDLE,
    AcActivity.OFF: HVACAction.OFF,
}
RUNNING_FAN_ATTRIBUTE = "running_fan"  # state attribute: the fan speed running now, "off" while it stands
FAN_STANDS = "off"
FLOOR_POWER = {HVACMode.OFF: False, HVACMode.HEAT: True}  # a floor heating's modes: the panel's power


async def async_setup_entry(hass: HomeAssistant, entry: HdlBusConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    add_entities_as_they_appear(entry, catalog.Platform.CLIMATE, _climate_entity, async_add_entities)


def _climate_entity(data: HdlBusData, spec: catalog.Spec) -> BusEntity:
    """A floor heating of a panel or an AC controller, as the catalog tells."""
    if catalog.is_floor(spec, data.link.state):
        return BusFloorHeating(data, spec)
    if spec.address in data.profile.followers:
        return BusFollowerClimate(data, spec)
    return BusClimate(data, spec)


class BusClimate(BusEntity, ClimateEntity):
    """One AC unit of a controller: every command is the controller's last block with one change."""

    name_key = "ac"
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF)
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS  # units byte 0 of the AC block, the only one seen
    _attr_fan_modes = list(FAN_MODES.values())
    _attr_target_temperature_step = AC_TEMP_STEP

    def __init__(self, data: HdlBusData, spec: catalog.Spec) -> None:
        super().__init__(data, spec)
        self._attr_min_temp, self._attr_max_temp = data.profile.ac_range

    def _view(self) -> catalog.ClimateView:
        return catalog.climate_view(self.reading())

    @property
    def hvac_mode(self) -> HVACMode:
        view = self._view()
        return HVAC_MODES[view.mode] if view.on else HVACMode.OFF

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Off, the offered modes the heat pump's mode allows (all of them where the profile names no pump
        relay, only the fan while the pump's mode is unknown), and the mode the unit is in, whatever it is."""
        guarded = self._data.profile.pump_relay is not None
        allowed = allowed_ac_modes(self._data.link.pump_mode) if guarded else {mode.value for mode in OFFERED_MODES}
        modes = [HVACMode.OFF, *(HVAC_MODES[mode] for mode in OFFERED_MODES if mode.value in allowed)]
        return modes if self.hvac_mode in modes else [*modes, self.hvac_mode]

    @property
    def hvac_action(self) -> HVACAction | None:
        view = self._view()
        if not view.on:  # a unit switched off in the fan mode still reports the idle state
            return HVACAction.OFF
        if view.activity is AcActivity.IDLE and view.running is not None:
            return HVACAction.FAN
        return None if view.activity is None else HVAC_ACTIONS[view.activity]

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        running = self._view().running
        return {RUNNING_FAN_ATTRIBUTE: FAN_STANDS if running is None else FAN_MODES[running]}

    @property
    def fan_mode(self) -> str:
        return FAN_MODES[self._view().fan]

    @property
    def native_current_temperature(self) -> float:
        return self._view().current

    @property
    def native_target_temperature(self) -> float:
        return self._view().target

    async def async_turn_on(self) -> None:
        await self._set(power=True)

    async def async_turn_off(self) -> None:
        await self._set(power=False)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Off switches the unit off; any other mode switches it on in that mode, in one command."""
        if hvac_mode == HVACMode.OFF:
            await self._set(power=False)
        else:
            await self._set(power=True, mode=AC_MODES[hvac_mode].value)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self._set(fan=AC_FANS[fan_mode].value)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Home Assistant checks the range; the controller takes whole degrees only, anything else is refused."""
        degrees = kwargs[ATTR_TEMPERATURE]
        if not float(degrees).is_integer():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="whole_degrees",
                translation_placeholders={"temperature": str(degrees)})
        await self._set(setpoint=int(degrees))

    async def _set(self, **changes: Any) -> None:
        await self.command(self._data.link.set_ac(self._spec.address, self._spec.part, **changes))


class BusFollowerClimate(BusClimate):
    """An AC unit that another controller commands: shown like any AC, offers nothing to change."""

    _attr_supported_features = ClimateEntityFeature(0)

    @property
    def hvac_modes(self) -> list[HVACMode]:
        return [self.hvac_mode]

    async def _set(self, **changes: Any) -> None:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="follower")


class BusFloorHeating(BusEntity, ClimateEntity):
    """One floor heating of a panel: the panel is the thermostat and switches the relay itself."""

    name_key = "floor_heating"
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF)
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS  # the parser accepts only unit byte 0, °C
    _attr_hvac_modes = list(FLOOR_POWER)
    _attr_target_temperature_step = FLOOR_TEMP_STEP

    def __init__(self, data: HdlBusData, spec: catalog.Spec) -> None:
        super().__init__(data, spec)
        self._attr_min_temp, self._attr_max_temp = data.profile.floor_range
        self._wiring = data.profile.floors[(spec.address, spec.part)]

    async def async_added_to_hass(self) -> None:
        """Also writes its state when the probe or the relay changes: they are other bus devices."""
        await super().async_added_to_hass()
        relay_address, _channel = self._wiring.relay
        for address in (self._wiring.probe, relay_address):
            self.async_on_remove(self._data.listeners.on_device(address, self.async_write_ha_state))

    def _view(self) -> catalog.FloorView:
        return catalog.floor_view(self.reading(), self._data.link.state, self._wiring)

    @property
    def hvac_mode(self) -> HVACMode:
        return HVACMode.HEAT if self._view().on else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction | None:
        """Off with the panel's power; else heating while the relay is on; None while it is unknown."""
        view = self._view()
        if not view.on:
            return HVACAction.OFF
        if view.heating is None:
            return None
        return HVACAction.HEATING if view.heating else HVACAction.IDLE

    @property
    def native_current_temperature(self) -> float | None:
        return self._view().current

    @property
    def native_target_temperature(self) -> float:
        return self._view().target

    async def async_turn_on(self) -> None:
        await self._power(True)

    async def async_turn_off(self) -> None:
        await self._power(False)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._power(FLOOR_POWER[hvac_mode])

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Home Assistant checks the range; the panel takes whole degrees only, anything else is refused."""
        degrees = kwargs[ATTR_TEMPERATURE]
        if not float(degrees).is_integer():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="whole_degrees",
                translation_placeholders={"temperature": str(degrees)})
        await self.command(
            self._data.link.set_floor_setpoint(self._spec.address, self._spec.part, int(degrees)))

    async def _power(self, on: bool) -> None:
        await self.command(self._data.link.set_floor_power(self._spec.address, self._spec.part, on))
