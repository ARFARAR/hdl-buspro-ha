"""What the heat pump guard of the `bus` core promises: an AC unit never runs against the pump, the fan is always
free. A command that would do so is refused; a guarded unit found doing so is sent the pump's mode, at most once
in `guard_pause` seconds. Driven through `tests.bus_simulator`."""
import dataclasses
import unittest

from tests.bus_simulator import Simulator
from tests.test_bus import (
    AC, AC_FAN_LOW, AC_HEAT_25, AC_MODE_BYTE, AC_NUMBER, AC_POWER_BYTE, AC_RANGE, AC_SETPOINT_BYTE, AC_FOLLOWER,
    FAN_LOW, RECONCILE, RELAY, SETTLE, TIMEOUT, ac_unit, control_reply, from_ac, relay, sent_ac_commands,
    settled, synced,
)

from hdl_bus.bus import CommandSettled, ControlForbidden, allowed_ac_modes, pump_conflict, pump_mode
from hdl_bus.protocol import Opcode

COOL, HEAT, FAN, AUTO, DRY = 0, 1, 2, 3, 4  # mode bytes of the AC block
HEATING, COOLING = (RELAY, 1), (RELAY, 2)  # the fake relay's channels: level 0 and level 100
AC_HEAT_STORED_BYTE = 4  # place of the stored heating setpoint in the AC block
COOL_STORED = 20  # the cooling setpoint AC_HEAT_25 stores
HEAT_STORED = 25  # the heating setpoint AC_HEAT_25 stores
LEVEL_ON = 100
GUARD_PAUSE = 20.0  # seconds between two corrections of a unit: many reply timeouts, well below RECONCILE


def block(base=AC_HEAT_25, **places):
    """An AC block with the named bytes changed: power, mode, setpoint, heat_stored."""
    index = {"power": AC_POWER_BYTE, "mode": AC_MODE_BYTE, "setpoint": AC_SETPOINT_BYTE,
             "heat_stored": AC_HEAT_STORED_BYTE}
    raw = bytearray(base)
    for name, value in places.items():
        raw[index[name]] = value
    return bytes(raw)


COOL_ON = block(mode=COOL, setpoint=COOL_STORED)  # on, cooling at its stored 20 °C
COOL_OFF = block(COOL_ON, power=0)


def guarded(pump=HEATING, devices=None, **changes):
    """A synced bus with the guard on: the fake relay, one guarded AC and what else is named."""
    values = dict(control_allowed=True, pump_relay=pump, guarded_acs=frozenset({AC}), guard_pause=GUARD_PAUSE)
    values.update(changes)
    return synced([relay(), ac_unit()] if devices is None else devices, **values)


def modes_sent(simulator, since=0):
    return [(target, payload[AC_POWER_BYTE], payload[AC_MODE_BYTE])
            for target, payload in sent_ac_commands(simulator, since)]


class PumpModeTest(unittest.TestCase):
    def test_the_relay_tells_the_mode(self):
        for pump, mode in ((HEATING, HEAT), (COOLING, COOL)):
            with self.subTest(pump=pump):
                simulator = guarded(pump)
                self.assertEqual(pump_mode(simulator.state, simulator.config), mode)
                self.assertFalse(pump_conflict(simulator.state, simulator.config))

    def test_without_a_relay_in_the_configuration_there_is_no_mode_and_no_guard(self):
        simulator = synced([relay(), ac_unit()], control_allowed=True)
        self.assertIsNone(pump_mode(simulator.state, simulator.config))
        simulator.report_pump(HEAT)
        simulator.set_ac("c1", AC, AC_NUMBER, mode=COOL)
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, block(AC_HEAT_25, mode=AUTO)))
        simulator.run(SETTLE)
        self.assertEqual(modes_sent(simulator), [(AC, 1, COOL)])

    def test_a_relay_that_never_reported_or_fell_silent_tells_nothing(self):
        simulator = guarded(devices=[ac_unit()])
        self.assertIsNone(pump_mode(simulator.state, simulator.config))
        fake = relay()
        simulator = guarded(devices=[fake, ac_unit()])
        fake.ignore_requests = None
        simulator.run(RECONCILE + SETTLE)
        self.assertFalse(simulator.state.devices[RELAY].available)
        self.assertIsNone(pump_mode(simulator.state, simulator.config))

    def test_a_channel_the_relay_does_not_have_tells_nothing(self):
        """A wrong channel in the configuration must not stop the core."""
        simulator = guarded(pump=(RELAY, 9))
        self.assertIsNone(pump_mode(simulator.state, simulator.config))
        self.assertFalse(pump_conflict(simulator.state, simulator.config))

    def test_the_pump_s_own_word_wins_over_the_relay(self):
        simulator = guarded(guarded_acs=frozenset())
        simulator.report_pump(COOL)
        self.assertEqual(pump_mode(simulator.state, simulator.config), COOL)
        self.assertTrue(pump_conflict(simulator.state, simulator.config))
        simulator.report_pump(HEAT)
        self.assertEqual(pump_mode(simulator.state, simulator.config), HEAT)
        self.assertFalse(pump_conflict(simulator.state, simulator.config))
        simulator.report_pump(COOL)
        simulator.report_pump(None)
        self.assertEqual(pump_mode(simulator.state, simulator.config), HEAT)
        self.assertFalse(pump_conflict(simulator.state, simulator.config))

    def test_the_pump_s_word_serves_when_the_relay_tells_nothing(self):
        simulator = guarded(devices=[ac_unit()])
        simulator.report_pump(COOL)
        self.assertEqual(pump_mode(simulator.state, simulator.config), COOL)
        self.assertFalse(pump_conflict(simulator.state, simulator.config))

    def test_the_modes_each_pump_mode_allows(self):
        self.assertEqual(set(allowed_ac_modes(HEAT)), {HEAT, FAN})
        self.assertEqual(set(allowed_ac_modes(COOL)), {COOL, DRY, FAN})
        self.assertEqual(set(allowed_ac_modes(None)), {FAN})


class RefusalTest(unittest.TestCase):
    def refused(self, simulator, **changes):
        before = len(simulator.sent)
        with self.assertRaises(ControlForbidden):
            simulator.set_ac("no", AC, AC_NUMBER, **changes)
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator, before), [])

    def test_while_the_pump_heats_a_unit_takes_no_cooling_drying_or_auto(self):
        simulator = guarded()
        for mode in (COOL, DRY, AUTO):
            with self.subTest(mode=mode):
                self.refused(simulator, mode=mode)
                self.refused(simulator, power=True, mode=mode)

    def test_while_the_pump_cools_a_unit_takes_no_heating_or_auto(self):
        simulator = guarded(COOLING, devices=[relay(), ac_unit(ac_block=COOL_ON)])
        for mode in (HEAT, AUTO):
            with self.subTest(mode=mode):
                self.refused(simulator, mode=mode)

    def test_the_pump_s_mode_its_kin_the_fan_and_off_are_taken(self):
        for pump, start, changes, sent in (
                (HEATING, AC_HEAT_25, dict(mode=FAN), (1, FAN)), (HEATING, AC_HEAT_25, dict(power=False), (0, HEAT)),
                (HEATING, COOL_OFF, dict(power=True, mode=HEAT), (1, HEAT)),
                (COOLING, COOL_ON, dict(mode=DRY), (1, DRY)), (COOLING, COOL_ON, dict(mode=FAN), (1, FAN)),
                (COOLING, block(power=0), dict(power=True, mode=COOL), (1, COOL))):
            with self.subTest(pump=pump, changes=changes):
                simulator = guarded(pump, devices=[relay(), ac_unit(ac_block=start)])
                simulator.set_ac("c1", AC, AC_NUMBER, **changes)
                simulator.run(SETTLE)
                self.assertEqual(modes_sent(simulator), [(AC, *sent)])
                self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_a_unit_that_stores_a_mode_not_allowed_is_not_just_switched_on(self):
        simulator = guarded(devices=[relay(), ac_unit(ac_block=COOL_OFF)])
        self.refused(simulator, power=True)
        self.refused(simulator, power=True, fan=FAN_LOW)

    def test_a_unit_that_stays_off_may_be_changed(self):
        simulator = guarded(devices=[relay(), ac_unit(ac_block=COOL_OFF)])
        simulator.set_ac("c1", AC, AC_NUMBER, fan=FAN_LOW)
        simulator.run(SETTLE)
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_with_the_pump_s_mode_unknown_only_the_fan_and_off_are_taken(self):
        simulator = guarded(devices=[ac_unit()])
        for mode in (HEAT, COOL, DRY, AUTO):
            with self.subTest(mode=mode):
                self.refused(simulator, mode=mode)
        self.refused(simulator, fan=FAN_LOW)  # the unit is on in heating: the block would say so again
        simulator.set_ac("c1", AC, AC_NUMBER, mode=FAN)
        simulator.set_ac("c2", AC, AC_NUMBER, power=False)
        simulator.run(SETTLE)
        self.assertEqual(settled(simulator), [CommandSettled("c1", True), CommandSettled("c2", True)])

    def test_a_follower_is_refused_like_any_unit(self):
        simulator = guarded(devices=[relay(), ac_unit(), ac_unit(address=AC_FOLLOWER)])
        with self.assertRaises(ControlForbidden):
            simulator.set_ac("no", AC_FOLLOWER, AC_NUMBER, mode=COOL)

    def test_a_queued_command_the_pump_s_mode_forbids_by_the_time_it_is_sent_fails_unsent(self):
        fake = ac_unit()
        simulator = guarded(devices=[relay(), fake], guarded_acs=frozenset())
        fake.ignore_requests = None
        simulator.set_ac("c1", AC, AC_NUMBER, fan=FAN_LOW)  # in flight, never answered
        simulator.set_ac("c2", AC, AC_NUMBER, setpoint=24)  # queued: allowed while the pump heats
        simulator.report_pump(COOL)
        simulator.run(SETTLE)
        self.assertEqual(settled(simulator), [CommandSettled("c1", False), CommandSettled("c2", False)])
        self.assertEqual({payload for _, payload in sent_ac_commands(simulator)}, {AC_FAN_LOW})


class CorrectionTest(unittest.TestCase):
    def chosen_at_the_panel(self, simulator, fake, chosen):
        """The unit reports the block someone chose at its wall panel."""
        fake.ac_block = chosen
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, chosen, source=fake.address))

    def test_a_unit_put_against_the_pump_at_the_panel_is_sent_the_pump_s_mode(self):
        for pump, start, chosen, mode, setpoint in (
                (HEATING, AC_HEAT_25, COOL_ON, HEAT, HEAT_STORED), (COOLING, COOL_ON, AC_HEAT_25, COOL, COOL_STORED),
                (HEATING, AC_HEAT_25, block(mode=DRY), HEAT, HEAT_STORED),
                (HEATING, AC_HEAT_25, block(mode=AUTO), HEAT, HEAT_STORED),
                (COOLING, COOL_ON, block(mode=AUTO), COOL, COOL_STORED)):
            with self.subTest(pump=pump, chosen=chosen.hex()):
                fake = ac_unit(ac_block=start)
                simulator = guarded(pump, devices=[relay(), fake])
                self.chosen_at_the_panel(simulator, fake, chosen)
                simulator.run(SETTLE)
                self.assertEqual(modes_sent(simulator), [(AC, 1, mode)])
                status = simulator.state.devices[AC].ac
                self.assertEqual((status.power, status.mode, status.setpoint), (True, mode, setpoint))
                self.assertEqual(settled(simulator), [])

    def test_the_setpoint_the_correction_brings_is_moved_into_the_range(self):
        fake = ac_unit(ac_block=block(COOL_ON, heat_stored=30))
        simulator = guarded(devices=[relay(), fake], ac_setpoint_range=AC_RANGE)
        self.chosen_at_the_panel(simulator, fake, fake.ac_block)
        simulator.run(SETTLE)
        self.assertEqual(simulator.state.devices[AC].ac.setpoint, AC_RANGE[1])

    def test_the_fan_and_a_unit_that_is_off_are_left_alone(self):
        for chosen in (block(mode=FAN), COOL_OFF, block(setpoint=22)):
            with self.subTest(chosen=chosen.hex()):
                fake = ac_unit()
                simulator = guarded(devices=[relay(), fake])
                self.chosen_at_the_panel(simulator, fake, chosen)
                simulator.run(SETTLE)
                self.assertEqual(sent_ac_commands(simulator), [])

    def test_only_the_guarded_controllers_are_corrected(self):
        fake = ac_unit(address=AC_FOLLOWER)
        simulator = guarded(devices=[relay(), ac_unit(), fake])
        self.chosen_at_the_panel(simulator, fake, COOL_ON)
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator), [])

    def test_nothing_is_corrected_while_the_pump_s_mode_is_unknown_or_control_is_not_allowed(self):
        for devices, changes in (([ac_unit(ac_block=COOL_ON)], {}),
                                 ([relay(), ac_unit(ac_block=COOL_ON)], {"control_allowed": False})):
            with self.subTest(changes=changes):
                simulator = guarded(devices=devices, **changes)
                simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, COOL_ON))
                simulator.run(SETTLE)
                self.assertEqual(sent_ac_commands(simulator), [])

    def test_a_unit_found_against_the_pump_at_the_start_is_corrected(self):
        simulator = guarded(devices=[relay(), ac_unit(ac_block=COOL_ON)])
        self.assertEqual(modes_sent(simulator), [(AC, 1, HEAT)])
        self.assertEqual(simulator.state.devices[AC].ac.mode, HEAT)

    def test_a_change_of_the_pump_s_mode_corrects_the_units_that_are_on(self):
        def by_the_pump(simulator):
            simulator.report_pump(COOL)

        def by_the_relay(simulator):
            simulator.inject(control_reply(RELAY, HEATING[1], LEVEL_ON))

        for change in (by_the_pump, by_the_relay):
            with self.subTest(change=change.__name__):
                simulator = guarded()
                change(simulator)
                simulator.run(SETTLE)
                self.assertEqual(modes_sent(simulator), [(AC, 1, COOL)])
                self.assertEqual(simulator.state.devices[AC].ac.mode, COOL)
                self.assertEqual(settled(simulator), [])

    def deaf(self, pump=HEATING):
        """A guarded bus whose AC stops answering: the test speaks for it."""
        fake = ac_unit()
        simulator = guarded(pump, devices=[relay(), fake])
        fake.ignore_requests = None
        return simulator

    def says(self, simulator, chosen):
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, chosen))

    def test_a_unit_that_does_not_obey_is_asked_once_in_a_wait_and_again_after_it(self):
        simulator = self.deaf()
        for _ in range(4):
            self.says(simulator, COOL_ON)
            simulator.run(4 * TIMEOUT)
        self.assertEqual(modes_sent(simulator), [(AC, 1, HEAT)] * 2)  # one command: sent, and once more unanswered
        simulator.run(GUARD_PAUSE)
        self.says(simulator, COOL_ON)
        simulator.run(4 * TIMEOUT)
        self.assertEqual(modes_sent(simulator), [(AC, 1, HEAT)] * 4)
        self.assertEqual(settled(simulator), [])

    def test_a_unit_that_echoes_the_command_and_stays_as_it_was_starts_no_loop(self):
        # as a controller answers a mode it refuses: the commanded block, then its own unchanged one
        simulator = self.deaf()
        self.says(simulator, COOL_ON)
        for _ in range(10):
            simulator.run(TIMEOUT / 5)
            self.says(simulator, AC_HEAT_25)
            self.says(simulator, COOL_ON)
        simulator.run(4 * TIMEOUT)
        self.assertEqual(modes_sent(simulator), [(AC, 1, HEAT)])  # the echo answered it; no second one in the wait
        simulator.run(GUARD_PAUSE)  # the wait ends in it: asked again, and once more for the deaf unit's silence
        self.says(simulator, COOL_ON)
        simulator.run(TIMEOUT / 5)
        self.assertEqual(len(modes_sent(simulator)), 3)

    def test_a_reconcile_round_does_not_end_the_wait(self):
        simulator = self.deaf()
        simulator.config = dataclasses.replace(simulator.config, guard_pause=2 * RECONCILE)
        self.says(simulator, COOL_ON)
        simulator.run(RECONCILE + SETTLE)
        self.says(simulator, COOL_ON)
        simulator.run(4 * TIMEOUT)
        self.assertEqual(modes_sent(simulator), [(AC, 1, HEAT)] * 2)

    def test_a_change_of_the_pump_s_mode_ends_the_wait(self):
        simulator = self.deaf()
        self.says(simulator, COOL_ON)
        simulator.run(4 * TIMEOUT)
        simulator.report_pump(COOL)  # the unit, cooling, is in order now
        self.says(simulator, AC_HEAT_25)  # and against the pump again, the other way
        simulator.run(4 * TIMEOUT)
        self.assertEqual(modes_sent(simulator), [(AC, 1, HEAT)] * 2 + [(AC, 1, COOL)] * 2)

    def test_a_unit_that_is_unavailable_is_not_corrected(self):
        simulator = self.deaf()
        simulator.run(RECONCILE + SETTLE)  # its reconcile read went unanswered
        self.assertFalse(simulator.state.devices[AC].available)
        simulator.report_pump(COOL)
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator), [])
        self.says(simulator, AC_HEAT_25)  # heard again
        simulator.run(TIMEOUT / 5)
        self.assertEqual(modes_sent(simulator), [(AC, 1, COOL)])

    def test_a_unit_that_left_the_violation_is_not_pushed_back_by_the_repeat(self):
        simulator = self.deaf()
        self.says(simulator, COOL_ON)
        simulator.run(TIMEOUT / 5)
        self.says(simulator, block(mode=FAN))  # someone chose the fan before the correction was answered
        simulator.run(4 * TIMEOUT)
        self.assertEqual(modes_sent(simulator), [(AC, 1, HEAT)])
        self.assertEqual(settled(simulator), [])


if __name__ == "__main__":
    unittest.main()
