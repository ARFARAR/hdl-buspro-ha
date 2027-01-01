"""Contract of the pure `catalog`: `specs` names every entity the bus state stands for, in a stable order and
with ids that never change; of a room controller (RCU) only the channels the caller lists. `reading`,
`climate_view` and `floor_view` say what each entity shows."""
import types
import unittest

import tests  # noqa: F401  (registers the integration's pure packages)

from hdl_bus.bus import Device, DeviceKind, State
from hdl_bus.catalog import (
    AcActivity, AcFan, AcMode, FloorView, FloorWiring, Platform, Spec, available, climate_view, floor_view,
    is_floor, reading, specs,
)
from hdl_bus.protocol import parse_ac_status, parse_floor_heating_reply, parse_floor_heating_status

RCU, SECOND_RCU = (3, 1), (4, 1)
DIMMER, CURTAIN, AC, PANEL, CONTACTS, RELAY = (3, 10), (3, 12), (3, 21), (3, 61), (3, 41), (3, 51)
SHOWN = types.MappingProxyType({(RCU, channel): Platform.BINARY_SENSOR for channel in (33, 34, 35, 36)})
OTHERS = (0,) * 30  # levels of the RCU channels before those the tests speak of
AC_HEATS = bytes.fromhex("01001816171519200101001700")  # on, heat 23 °C, fan auto, room 24 °C
AC_MODE_BYTE, AC_FAN_BYTE = 9, 10  # places of the mode and the fan in the AC status block
AC_STATUS_BYTE = 7  # place of the byte that says what the controller does now
THERMOSTAT, FIRST_PROBE, SECOND_PROBE = (3, 31), (3, 45), (3, 46)
FIRST, SECOND = 0, 1  # floor indexes of the thermostat panel
FIRST_RELAY, SECOND_RELAY = 37, 38  # RCU channels the panel switches for them
FIRST_ON = parse_floor_heating_reply(bytes.fromhex("001b01011a19191900000100"))  # on, 26 °C
SECOND_OFF = parse_floor_heating_status(bytes.fromhex("f80000011919191900000101"))  # off, 25 °C
FIRST_WIRING = FloorWiring(probe=FIRST_PROBE, relay=(RCU, FIRST_RELAY))
RCU_LEVELS = (0,) * 36 + (100, 0)  # channel 37 on, channel 38 off


def frozen(mapping):
    return types.MappingProxyType(mapping)


def state_of(*devices):
    return State(devices=frozen({device.address: device for device in devices}))


def house():
    return state_of(
        Device(RCU, 0x0E16, DeviceKind.RCU, name="Room controller", levels=(*OTHERS, 0, 0, 100, 0, 100, 0, 0, 0),
               channel_names=frozen({33: "Porch lamp"})),
        Device(DIMMER, 0x0290, DeviceKind.DIMMER, name="Dimmer", levels=(0, 40)),
        Device(CURTAIN, 0x02C9, DeviceKind.CURTAIN, name="Curtains", curtains=frozen({1: 0, 2: 1})),
        Device(AC, 0x0EE5, DeviceKind.AC, name="Study AC", ac=parse_ac_status(AC_HEATS)),
        Device(PANEL, 0x08E9, DeviceKind.PANEL, name="Panel", temperature=23.5),
        Device(CONTACTS, 0x0173, DeviceKind.DRY_CONTACT, name="Probe", temperature=21.0,
               contacts=frozen({1: True, 2: False})),
        Device(RELAY, 0x01EC, DeviceKind.RELAY, name="Kitchen", levels=(0, 100),
               channel_names=frozen({1: "/", 2: "Ceiling"}), contacts=frozen({1: True}), available=False),
    )


def by_id(state, channels=SHOWN):
    return {spec.unique_id: spec for spec in specs(state, channels)}


def two_floors(rcu_levels=RCU_LEVELS):
    """A panel with two floors, their probes, and the RCU that carries their relays."""
    return state_of(
        Device(RCU, 0x0E16, DeviceKind.RCU, levels=rcu_levels),
        Device(THERMOSTAT, 0x08E9, DeviceKind.PANEL, temperature=23.0,
               floors=frozen({FIRST: FIRST_ON, SECOND: SECOND_OFF})),
        Device(FIRST_PROBE, 0x0173, DeviceKind.DRY_CONTACT, temperature=24.5),
        Device(SECOND_PROBE, 0x0173, DeviceKind.DRY_CONTACT, temperature=26.0),
        Device(AC, 0x0EE5, DeviceKind.AC, ac=parse_ac_status(AC_HEATS)),
    )


class SpecsTest(unittest.TestCase):
    def test_every_entity_of_the_house(self):
        self.assertEqual(
            [(spec.unique_id, spec.name) for spec in specs(house(), SHOWN)],
            [("3.1-binary_sensor-33", "Porch lamp"), ("3.1-binary_sensor-34", None),
             ("3.1-binary_sensor-35", None), ("3.1-binary_sensor-36", None),
             ("3.10-light-1", None), ("3.10-light-2", None),
             ("3.12-cover-1", None), ("3.12-cover-2", None),
             ("3.21-climate-1", None),
             ("3.41-binary_sensor-1", None), ("3.41-binary_sensor-2", None), ("3.41-sensor-0", None),
             ("3.51-binary_sensor-1", None), ("3.51-switch-1", None), ("3.51-switch-2", "Ceiling"),
             ("3.61-sensor-0", None)])

    def test_a_spec_carries_platform_address_and_part(self):
        spec = by_id(house())["3.51-switch-2"]
        self.assertEqual(spec, Spec(Platform.SWITCH, "3.51-switch-2", RELAY, 2, "Ceiling"))
        self.assertEqual(len({spec, spec}), 1)

    def test_nothing_before_the_device_reported_it(self):
        bare = state_of(Device(RELAY, 0x01EC, DeviceKind.RELAY), Device(AC, 0x0EE5, DeviceKind.AC),
                        Device(RCU, 0x0E16, DeviceKind.RCU))
        self.assertEqual(specs(bare, SHOWN), ())

    def test_the_rcu_gets_no_contact_sensors(self):
        state = state_of(
            Device(RCU, 0x0E16, DeviceKind.RCU, levels=(*OTHERS, 0, 0, 100), contacts=frozen({33: False, 9: True})))
        self.assertEqual(list(by_id(state)), ["3.1-binary_sensor-33"])
        self.assertIs(reading(specs(state, SHOWN)[0], state), True)

    def test_rcu_channels_nobody_listed_get_nothing(self):
        self.assertEqual([spec for spec in specs(house(), {}) if spec.address == RCU], [])
        listed = {(RCU, 36): Platform.BINARY_SENSOR}
        self.assertEqual([spec.part for spec in specs(house(), listed) if spec.address == RCU], [36])

    def test_two_rcus_are_told_apart(self):
        """The same channel number is another relay on another controller."""
        state = state_of(Device(RCU, 0x0E16, DeviceKind.RCU, levels=(0, 100)),
                         Device(SECOND_RCU, 0x0E16, DeviceKind.RCU, levels=(100, 0)))
        found = by_id(state, {(RCU, 2): Platform.SWITCH, (SECOND_RCU, 1): Platform.SWITCH,
                              (SECOND_RCU, 2): Platform.LIGHT})
        self.assertEqual(list(found), ["3.1-switch-2", "4.1-light-2", "4.1-switch-1"])
        self.assertIs(reading(found["3.1-switch-2"], state), True)
        self.assertIs(reading(found["4.1-switch-1"], state), True)
        self.assertEqual(reading(found["4.1-light-2"], state), 0)

    def test_the_listed_channels_are_of_rcus_only(self):
        found = by_id(house(), {(RELAY, 1): Platform.LIGHT, (DIMMER, 1): Platform.SWITCH})
        self.assertIn("3.51-switch-1", found)
        self.assertIn("3.10-light-1", found)
        self.assertNotIn("3.51-light-1", found)
        self.assertNotIn("3.10-switch-1", found)

    def test_controlled_rcu_channels_are_switches_and_lights(self):
        channels = {**SHOWN, (RCU, 37): Platform.SWITCH, (RCU, 38): Platform.LIGHT, (RCU, 99): Platform.SWITCH}
        state = house()
        found = {unique_id: spec for unique_id, spec in by_id(state, channels).items() if spec.address == RCU}
        self.assertEqual(sorted(found), [
            "3.1-binary_sensor-33", "3.1-binary_sensor-34", "3.1-binary_sensor-35", "3.1-binary_sensor-36",
            "3.1-light-38", "3.1-switch-37"])
        self.assertIs(reading(found["3.1-switch-37"], state), False)
        self.assertEqual(reading(found["3.1-light-38"], state), 0)
        lit = state_of(Device(RCU, 0x0E16, DeviceKind.RCU, levels=(*OTHERS, 0, 0, 0, 0, 0, 0, 100, 35)))
        self.assertIs(reading(found["3.1-switch-37"], lit), True)
        self.assertEqual(reading(found["3.1-light-38"], lit), 35)

    def test_a_two_position_rcu_channel_is_a_select(self):
        spec = by_id(house(), {(RCU, 37): Platform.SELECT})["3.1-select-37"]
        self.assertIs(reading(spec, house()), False)
        on = state_of(Device(RCU, 0x0E16, DeviceKind.RCU, levels=(*OTHERS, 0, 0, 0, 0, 0, 0, 100)))
        self.assertIs(reading(spec, on), True)

    def test_a_listed_rcu_channel_the_controller_does_not_have_gets_nothing(self):
        listed = {(RCU, 36): Platform.BINARY_SENSOR, (RCU, 99): Platform.BINARY_SENSOR}
        self.assertEqual([spec.part for spec in specs(house(), listed) if spec.address == RCU], [36])


class ReadingTest(unittest.TestCase):
    def setUp(self):
        self.state = house()
        self.specs = by_id(self.state)

    def read(self, unique_id):
        return reading(self.specs[unique_id], self.state)

    def test_readings_by_platform(self):
        self.assertEqual(self.read("3.61-sensor-0"), 23.5)
        self.assertIs(self.read("3.51-switch-1"), False)
        self.assertIs(self.read("3.51-switch-2"), True)
        self.assertIs(self.read("3.1-binary_sensor-33"), True)
        self.assertIs(self.read("3.41-binary_sensor-2"), False)
        self.assertIs(self.read("3.51-binary_sensor-1"), True)
        self.assertEqual(self.read("3.10-light-2"), 40)
        self.assertEqual(self.read("3.12-cover-2"), 1)
        self.assertEqual(self.read("3.21-climate-1"), parse_ac_status(AC_HEATS))

    def test_availability_is_the_device_s(self):
        self.assertFalse(available(self.specs["3.51-switch-1"], self.state))
        self.assertTrue(available(self.specs["3.61-sensor-0"], self.state))

    def test_a_vanished_device_fails_loud(self):
        with self.assertRaises(KeyError):
            reading(self.specs["3.61-sensor-0"], State())


class FloorHeatingTest(unittest.TestCase):
    def setUp(self):
        self.state = two_floors()
        self.specs = by_id(self.state)

    def test_a_panel_gets_one_climate_per_floor(self):
        self.assertEqual(
            [(spec.unique_id, spec.part, spec.name) for spec in specs(self.state, SHOWN)
             if spec.address == THERMOSTAT],
            [("3.31-climate-0", FIRST, None), ("3.31-climate-1", SECOND, None), ("3.31-sensor-0", 0, None)])

    def test_a_floor_reads_as_its_block_and_an_ac_as_its_status(self):
        self.assertEqual(reading(self.specs["3.31-climate-0"], self.state), FIRST_ON)
        self.assertEqual(reading(self.specs["3.31-climate-1"], self.state), SECOND_OFF)
        self.assertEqual(reading(self.specs["3.21-climate-1"], self.state), parse_ac_status(AC_HEATS))

    def test_only_a_panel_s_climate_is_a_floor(self):
        self.assertTrue(is_floor(self.specs["3.31-climate-1"], self.state))
        self.assertFalse(is_floor(self.specs["3.21-climate-1"], self.state))
        self.assertFalse(is_floor(self.specs["3.31-sensor-0"], self.state))

    def test_the_view_joins_the_block_the_probe_and_the_relay(self):
        self.assertEqual(floor_view(FIRST_ON, self.state, FIRST_WIRING),
                         FloorView(on=True, target=26, current=24.5, heating=True))
        second = FloorWiring(probe=SECOND_PROBE, relay=(RCU, SECOND_RELAY))
        self.assertEqual(floor_view(SECOND_OFF, self.state, second),
                         FloorView(on=False, target=25, current=26.0, heating=False))

    def test_a_probe_missing_or_without_a_temperature_gives_no_current(self):
        gone = FloorWiring(probe=(3, 99), relay=(RCU, FIRST_RELAY))
        self.assertIsNone(floor_view(FIRST_ON, self.state, gone).current)
        silent = FloorWiring(probe=RCU, relay=(RCU, FIRST_RELAY))  # the RCU reports no temperature
        self.assertIsNone(floor_view(FIRST_ON, self.state, silent).current)

    def test_a_relay_missing_or_not_reported_gives_no_heating(self):
        self.assertIsNone(floor_view(FIRST_ON, self.state, FloorWiring(FIRST_PROBE, ((3, 99), FIRST_RELAY))).heating)
        self.assertIsNone(floor_view(FIRST_ON, two_floors(rcu_levels=None), FIRST_WIRING).heating)
        self.assertIsNone(floor_view(FIRST_ON, two_floors(rcu_levels=(0,) * 36), FIRST_WIRING).heating)
        self.assertIsNone(floor_view(FIRST_ON, self.state, FloorWiring(FIRST_PROBE, (RCU, 0))).heating)


class ClimateViewTest(unittest.TestCase):
    def test_a_block(self):
        view = climate_view(parse_ac_status(AC_HEATS))
        self.assertEqual((view.on, view.mode, view.fan, view.current, view.target),
                         (True, AcMode.HEAT, AcFan.AUTO, 24, 23))

    def test_modes_and_fans_of_the_table(self):
        self.assertEqual([mode.value for mode in (AcMode.COOL, AcMode.HEAT, AcMode.FAN, AcMode.AUTO, AcMode.DRY)],
                         [0, 1, 2, 3, 4])
        self.assertEqual([fan.value for fan in (AcFan.AUTO, AcFan.HIGH, AcFan.MEDIUM, AcFan.LOW)],
                         [0, 1, 2, 3])

    def test_an_unknown_mode_or_fan_fails_loud(self):
        for byte in (AC_MODE_BYTE, AC_FAN_BYTE):
            block = bytearray(AC_HEATS)
            block[byte] = 9
            with self.assertRaises(ValueError):
                climate_view(parse_ac_status(bytes(block)))

    def test_what_the_controller_does_now(self):
        """Blocks of a live bus, matched with what the units were seen doing."""
        seen = {
            "01001714181919130101001800": (AcActivity.HEATING, AcFan.LOW),
            "01001714181919110101011800": (AcActivity.HEATING, AcFan.HIGH),
            "01001614171919020100001400": (AcActivity.COOLING, AcFan.MEDIUM),
            "01001614161919200101001600": (AcActivity.IDLE, None),  # heat mode, at the setpoint
            "01001714181919230102031800": (AcActivity.IDLE, AcFan.LOW),  # fan mode, blowing
            "01001714181919200102031800": (AcActivity.IDLE, None),  # fan mode, a unit whose fan stands
            "01001615161e1e300001001600": (AcActivity.OFF, None),
        }
        for block, expected in seen.items():
            view = climate_view(parse_ac_status(bytes.fromhex(block)))
            self.assertEqual((view.activity, view.running), expected, block)

    def test_a_status_byte_outside_the_table_is_shown_as_unknown(self):
        block = bytearray(AC_HEATS)
        block[AC_STATUS_BYTE] = 0x47
        view = climate_view(parse_ac_status(bytes(block)))
        self.assertEqual((view.activity, view.running), (None, None))


if __name__ == "__main__":
    unittest.main()
