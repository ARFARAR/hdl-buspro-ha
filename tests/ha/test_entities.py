"""What the entities show and what their commands put on the bus, by the profile and the control option."""
import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from hdl_bus.protocol import Opcode

from .conftest import AC, DOMAIN, RCU, RELAY, until

AC_CLIMATE = "3.21-climate-1"
NOTIFICATION = "hdl_bus_pump_conflict"


def level_command(channel, level):
    return bytes((channel, level, 0, 0))


def modes(bus):
    return set(bus.state(AC_CLIMATE).attributes["hvac_modes"])


async def test_without_options_a_room_controller_is_hidden_and_commands_are_refused(hass, bus):
    entry = await bus.set_up()
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert [entity.unique_id for entity in entities if entity.unique_id.startswith("3.1-")] == []
    assert bus.state("3.51-switch-2").state == "on"
    with pytest.raises(HomeAssistantError) as refused:
        await bus.call("turn_on", "3.51-switch-1")
    assert (refused.value.translation_domain, refused.value.translation_key) == (DOMAIN, "control_forbidden")
    assert bus.commands(Opcode.CHANNEL_CONTROL) == []


async def test_a_switch_of_the_profile_reaches_the_bus(hass, bus):
    await bus.set_up(control=True, profile={"channels": {"3.1": {"switch": [33], "show": [35]}}})
    assert bus.state("3.1-switch-33").state == "off"
    await bus.call("turn_on", "3.1-switch-33")
    assert bus.commands(Opcode.CHANNEL_CONTROL) == [(RCU, level_command(33, 100))]
    assert bus.state("3.1-switch-33").state == "on"
    assert bus.state("3.1-binary_sensor-35").state == "on"
    assert bus.entity("3.1-switch-35") is None


async def test_an_inverted_switch_is_on_while_its_relay_is_off(hass, bus):
    await bus.set_up(control=True, profile={"channels": {"3.1": {"inverted_switch": [32]}}})
    assert bus.state("3.1-switch-32").state == "off"  # the relay is on
    await bus.call("turn_on", "3.1-switch-32")
    assert bus.commands(Opcode.CHANNEL_CONTROL) == [(RCU, level_command(32, 0))]
    assert bus.state("3.1-switch-32").state == "on"


async def test_a_protected_channel_of_a_relay_module_is_refused(hass, bus):
    await bus.set_up(control=True, profile={"channels": {"3.51": {"protect": [1]}}})
    with pytest.raises(HomeAssistantError):
        await bus.call("turn_on", "3.51-switch-1")
    await bus.call("turn_off", "3.51-switch-2")
    assert bus.commands(Opcode.CHANNEL_CONTROL) == [(RELAY, level_command(2, 0))]


async def test_without_a_pump_relay_an_ac_offers_heat_and_cool(hass, bus):
    await bus.set_up(control=True)
    assert modes(bus) == {"off", "heat", "cool", "fan_only"}
    shown = bus.state(AC_CLIMATE).attributes
    assert (shown["min_temp"], shown["max_temp"]) == (16, 30)
    await bus.call("set_hvac_mode", AC_CLIMATE, hvac_mode="cool")
    assert [target for target, _block in bus.commands(Opcode.AC_CONTROL)] == [AC]
    assert bus.state(AC_CLIMATE).state == "cool"


async def test_the_pump_relay_limits_the_modes(hass, bus):
    """Channel 33 is off: the heat pump heats."""
    await bus.set_up(control=True, profile={"heat_pump": {"relay": "3.1/33"}})
    assert modes(bus) == {"off", "heat", "fan_only"}
    assert bus.state("3.1-select-33").state == "heating"


async def test_a_pump_relay_the_controller_does_not_have_leaves_the_mode_unknown(hass, bus):
    """Only the fan is offered, beside the mode the unit is in, and the bus goes on."""
    await bus.set_up(control=True, profile={"heat_pump": {"relay": "3.1/40"}})
    assert modes(bus) == {"off", "heat", "fan_only"}
    with pytest.raises(HomeAssistantError):
        await bus.call("set_temperature", AC_CLIMATE, temperature=22)
    await bus.call("turn_on", "3.51-switch-1")
    assert bus.state("3.51-switch-1").state == "on"


async def test_the_pump_s_own_word_wins_over_its_relay(hass, bus):
    hass.states.async_set("climate.heat_pump", "cool")
    await bus.set_up(control=True, profile={"heat_pump": {
        "relay": "3.1/33", "entity": "climate.heat_pump", "guard": ["3.21"]}})
    await until(lambda: bus.state(AC_CLIMATE).state == "cool")  # the guarded unit was put into the pump's mode
    assert modes(bus) == {"off", "cool", "fan_only"}
    notifications = hass.data["persistent_notification"]
    assert NOTIFICATION in notifications
    hass.states.async_set("climate.heat_pump", "heat")
    await hass.async_block_till_done()
    assert NOTIFICATION not in notifications


async def test_a_follower_is_only_shown(hass, bus):
    await bus.set_up(control=True, profile={"ac": {"followers": ["3.21"]}})
    assert modes(bus) == {"heat"}
    assert bus.state(AC_CLIMATE).attributes["supported_features"] == 0


async def test_a_floor_heating_of_the_profile(hass, bus):
    await bus.set_up(control=True, profile={"floor_heating": {"range": [18, 32], "floors": [
        {"panel": "3.31", "index": 0, "probe": "3.41", "relay": "3.1/35"}]}})
    await until(lambda: bus.entity("3.31-climate-0") is not None)
    await hass.async_block_till_done()
    floor = bus.state("3.31-climate-0")
    assert (floor.state, floor.attributes["hvac_action"]) == ("heat", "heating")
    assert (floor.attributes["min_temp"], floor.attributes["max_temp"]) == (18, 32)
    assert (floor.attributes["current_temperature"], floor.attributes["temperature"]) == (24.5, 26)
    assert bus.state("3.1-binary_sensor-35").state == "on"
