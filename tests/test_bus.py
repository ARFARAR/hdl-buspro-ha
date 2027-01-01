"""What the `bus` core promises. `step(state, event, config) -> (state, effects)` is pure; a device's values
change only from telegrams that device sent, never from our own commands. Requests leave one at a time, at
least `send_pause` apart, and a silent one is repeated once. Every command is settled exactly once, by the
device's own reply or by the second silence, and control is refused unless the configuration allows it.

The tests drive the core through `tests.bus_simulator`:

    replay(datagrams, config) -> State
        feeds every datagram as `Received` on a clock that advances by
        REPLAY_STEP per datagram; effects are discarded.

    FakeDevice(address, type_code, name, levels=(), channel_names=None,
               curtains=None, ac_block=None, temperature=None, contacts=None,
               ignore_requests=0, control_success=True, floors=None)
        a device on the fake bus; it ignores its first `ignore_requests`
        requests (None: ignores all), answers the rest like the real ones.
        `floors` maps a floor index to (power byte, setpoint) of a panel.

    Simulator(config, devices)
        .state, .now
        .sent      list of (time, Telegram) for every Send effect, in order
        .effects   list of every effect, in order
        .scan()                         posts ScanRequested
        .set_level(command_id, address, channel, level)
        .move_curtain(command_id, address, number, action)
        .set_floor_power(command_id, address, index, on)
        .set_floor_setpoint(command_id, address, index, degrees)
        .set_ac(command_id, address, number, power=None, mode=None, fan=None, setpoint=None)
        .report_pump(mode)              posts PumpReported (tests/test_bus_guard.py)
        .inject(telegram)               posts Received, as if overheard
        .run(seconds)                   advances the clock in TICK steps,
                                        posting Tick; every Send reaches the
                                        addressed fake devices, whose replies
                                        come back as Received REPLY_DELAY later
"""
import pathlib
import unittest

from tests import INTEGRATION_DIR, synthetic_house as house
from tests.bus_simulator import FakeDevice, Simulator, replay

from hdl_bus.bus import (
    CommandSettled, Config, ControlForbidden, DeviceKind, Rejected,
    UnknownDevice, kind_of,
)
from hdl_bus.protocol import CurtainAction, Opcode, PanelControl, Telegram

OWN = (253, 254)  # the address the integration sends from
OWN_TYPE = 0xFFFE  # the type code it sends as
BROADCAST = (255, 255)
RELAY_TYPE = 0x01EC
CURTAIN_TYPE = 0x02C9
UNKNOWN_TYPE = house.STRANGER_TYPE  # not in our table
RELAY = (1, 50)
CURTAIN = (1, 51)
PAUSE = 0.05
TIMEOUT = 0.5
RECONCILE = 60.0
SILENCE = 0.5  # a device silent this long is unavailable once a read fails
DRY_CONTACT_TYPE = 0x0173
CHATTER = 0.3  # how often the chatty fake device broadcasts, below SILENCE
SETTLE = 5.0  # long enough for a scan and every initial read of one fake device
FOREVER = 1e9  # a reply timeout that never fires during a replay
SUCCESS_FLAG = 0xF8
CONTROL_REPLY_PAD = bytes(7)  # real replies are ten bytes long
PANEL, OTHER_PANEL = (1, 40), (1, 43)
PANEL_TYPE = 0x08E9
HALL, STUDY = 0, 1  # indexes of the panel's two floors
HALL_NUMBER, STUDY_NUMBER = 1, 2  # the same floors in panel commands
FLOORS = frozenset({(PANEL, HALL), (PANEL, STUDY)})
HALL_STATUS = bytes.fromhex("f80001011a19191900000100")  # hall floor on, 26 °C
STUDY_OFF = bytes.fromhex("f80000011919191900000101")  # study floor off, 25 °C
ABSENT_READ = bytes.fromhex("000000011919191900000102")  # the reply for index 2, a floor the panel does not have
STUDY_READ = bytes.fromhex("001b01011919191900000101")  # the reply for the study floor
PANEL_TEMPERATURE = bytes.fromhex("0117d8a3b841")  # a temperature reply of channel 1, 23.08 °C
UNKNOWN_KIND = 0x0B  # a panel control kind we do not know
AC, AC_FOLLOWER = (1, 61), (1, 60)  # a controller and the one it forwards every command to
AC_TYPE = 0x0EE5
AC_NUMBER = 1  # each AC controller drives unit 1
OTHER_AC_NUMBER = 2  # a unit number no controller here has
AC_HEAT_25 = bytes.fromhex("01001714191919110101001900")  # on, heat 25 °C, fan auto
AC_FAN_LOW = bytes.fromhex("01001714191919110101031900")  # the same with fan low, as a wall panel sends it
AC_FAN_LOW_OWN = bytes.fromhex("01001614191919130101031900")  # the controller's own block after its echo
AC_HEAT_23 = bytes.fromhex("01001714171919130101001700")  # on, heat 23 °C, fan auto
AC_OTHER_NUMBER = bytes([OTHER_AC_NUMBER]) + AC_FAN_LOW[1:]  # made up: the echo for another unit
FAN_LOW, MODE_COOL = 3, 0  # fan and mode bytes of the AC block
AC_POWER_BYTE, AC_MODE_BYTE, AC_FAN_BYTE, AC_SETPOINT_BYTE = 8, 9, 10, 11  # places in the AC block
AC_RANGE = (21, 26)  # a setpoint range whose lower end is above the cooling setpoint AC_HEAT_25 stores


def config(**changes):
    values = dict(
        own_address=OWN, own_type=OWN_TYPE, sender_ip=house.TOOL_IP,
        send_pause=PAUSE, reply_timeout=TIMEOUT, reconcile_interval=RECONCILE,
        silence_limit=SILENCE,
    )
    values.update(changes)
    return Config(**values)


def relay(**changes):
    values = dict(
        address=RELAY, type_code=RELAY_TYPE, name="Küche",
        levels=(0, 100), channel_names={1: "Łódź lamp", 2: "Ceiling"},
    )
    values.update(changes)
    return FakeDevice(**values)


def synced(devices, **config_changes):
    simulator = Simulator(config(**config_changes), devices)
    simulator.scan()
    simulator.run(SETTLE)
    return simulator


def control_reply(source, channel, level, flag=SUCCESS_FLAG):
    return Telegram(
        sender_ip=house.GATEWAY_IP, source=source, device_type=RELAY_TYPE,
        opcode=Opcode.CHANNEL_CONTROL_REPLY, target=BROADCAST,
        payload=bytes((channel, flag, level)) + CONTROL_REPLY_PAD,
    )


def settled(simulator):
    return [effect for effect in simulator.effects if isinstance(effect, CommandSettled)]


def panel(**changes):
    values = dict(
        address=PANEL, type_code=PANEL_TYPE, name="Panel", temperature=23.0,
        floors={HALL: (1, 26), STUDY: (1, 25)},
    )
    values.update(changes)
    return FakeDevice(**values)


def from_panel(opcode, payload, source=PANEL):
    return Telegram(
        sender_ip=house.GATEWAY_IP, source=source, device_type=PANEL_TYPE,
        opcode=opcode, target=BROADCAST, payload=payload)


def panel_reply(kind, value, number):
    return from_panel(Opcode.PANEL_CONTROL_REPLY, bytes((kind, value, number)))


def floors_of(state, address=PANEL):
    return {index: (floor.power, floor.setpoint) for index, floor in state.devices[address].floors.items()}


def sent_floor_commands(simulator, since=0):
    return [(telegram.target, telegram.payload) for _, telegram in simulator.sent[since:]
            if telegram.opcode == Opcode.PANEL_CONTROL]


def ac_unit(**changes):
    values = dict(address=AC, type_code=AC_TYPE, name="Study AC", ac_block=AC_HEAT_25)
    values.update(changes)
    return FakeDevice(**values)


def from_ac(opcode, payload, source=AC):
    return Telegram(
        sender_ip=house.GATEWAY_IP, source=source, device_type=AC_TYPE,
        opcode=opcode, target=BROADCAST, payload=payload)


def sent_ac_commands(simulator, since=0):
    return [(telegram.target, telegram.payload) for _, telegram in simulator.sent[since:]
            if telegram.opcode == Opcode.AC_CONTROL]


def in_flight_ac_command(fan=FAN_LOW):
    """A synced AC controller that hears our fan command and answers nothing itself: the test answers."""
    fake = ac_unit()
    simulator = synced([fake], control_allowed=True)
    fake.ignore_requests = None
    simulator.set_ac("c1", AC, AC_NUMBER, fan=fan)
    return simulator


class ReplayTest(unittest.TestCase):
    """State after the telegrams of the synthetic house are replayed: every value came from what was heard."""

    @classmethod
    def setUpClass(cls):
        listed = frozenset({(house.PANEL, HALL), (house.PANEL, STUDY)})
        cls.state = replay(house.heard_datagrams(), config(reply_timeout=FOREVER, floor_heating=listed))

    def test_every_device_of_a_known_type_is_recognized_by_kind(self):
        self.assertEqual({address: device.kind for address, device in self.state.devices.items()}, {
            house.ROOM_CONTROLLER: DeviceKind.RCU, house.DIMMER: DeviceKind.DIMMER,
            house.CURTAINS: DeviceKind.CURTAIN, house.AC_ASKED: DeviceKind.AC, house.AC_OVERHEARD: DeviceKind.AC,
            house.PANEL: DeviceKind.PANEL, house.SENSOR: DeviceKind.DRY_CONTACT,
            house.SENSOR_OTHER_REVISION: DeviceKind.DRY_CONTACT, house.RELAY: DeviceKind.RELAY,
            house.RELAY_OTHER_TYPE: DeviceKind.RELAY})
        self.assertIsNone(kind_of(UNKNOWN_TYPE))

    def test_unknown_type_and_own_address_get_no_device(self):
        self.assertEqual(dict(self.state.unrecognized), {house.STRANGER: UNKNOWN_TYPE})
        self.assertEqual(house.TOOL, OWN)
        self.assertNotIn(OWN, self.state.devices)

    def test_rcu_levels(self):
        levels = self.state.devices[house.ROOM_CONTROLLER].levels
        self.assertEqual(len(levels), 48)
        self.assertEqual({number for number, level in enumerate(levels, 1) if level}, {30, 44})

    def test_relay_and_dimmer_levels(self):
        self.assertEqual(self.state.devices[house.RELAY].levels, (0, 100))  # read as off, then switched at the wall
        self.assertEqual(self.state.devices[house.RELAY_OTHER_TYPE].levels, (0, 0))  # a refused switch changes nothing
        self.assertEqual(self.state.devices[house.DIMMER].levels, (0, 35, 0, 0))

    def test_ac_blocks(self):
        self.assertEqual(self.state.devices[house.AC_ASKED].ac.raw.hex(), "01001714181919130101001800")
        silent = self.state.devices[house.AC_OVERHEARD].ac  # never answered a read, only broadcasts
        self.assertEqual((silent.room, silent.power, silent.setpoint), (24, True, 23))

    def test_temperatures(self):
        self.assertAlmostEqual(self.state.devices[house.PANEL].temperature, 23.08, places=2)
        self.assertAlmostEqual(self.state.devices[house.SENSOR].temperature, 26.0, places=1)
        self.assertEqual(self.state.devices[house.SENSOR_OTHER_REVISION].temperature, 0.0)  # no probe: as received

    def test_names(self):
        self.assertEqual(self.state.devices[house.RELAY].name, "Küche")
        self.assertEqual(self.state.devices[house.AC_OVERHEARD].name, "Upstairs corridor AC")
        self.assertEqual(dict(self.state.devices[house.RELAY].channel_names), {1: "Łódź lamp", 2: "Worktop"})

    def test_curtains_and_contacts(self):
        self.assertEqual(dict(self.state.devices[house.CURTAINS].curtains), {1: 0, 2: 1})
        self.assertEqual(
            dict(self.state.devices[house.RELAY].contacts), {1: True, 2: False, 3: True, 4: False})

    def test_floors_are_left_as_the_panel_last_reported_them(self):
        self.assertEqual(floors_of(self.state, house.PANEL), {HALL: (True, 26), STUDY: (True, 21)})


class ReadingTest(unittest.TestCase):
    def test_scan_starts_with_a_broadcast_discovery_from_our_address(self):
        simulator = Simulator(config(), [relay()])
        simulator.scan()
        simulator.run(PAUSE)
        first = simulator.sent[0][1]
        self.assertEqual(
            (first.opcode, first.target, first.source, first.device_type, first.payload),
            (Opcode.DISCOVERY, BROADCAST, OWN, OWN_TYPE, b""))

    def test_a_scanned_relay_is_read_completely(self):
        device = synced([relay()]).state.devices[RELAY]
        self.assertEqual(
            (device.name, device.levels, dict(device.channel_names), device.available, device.synced),
            ("Küche", (0, 100), {1: "Łódź lamp", 2: "Ceiling"}, True, True))

    def test_a_curtain_module_is_read(self):
        curtain = FakeDevice(address=CURTAIN, type_code=CURTAIN_TYPE, name="Curtains", curtains={1: 0, 2: 1})
        device = synced([curtain]).state.devices[CURTAIN]
        self.assertEqual((dict(device.curtains), device.synced), ({1: 0, 2: 1}, True))

    def test_sends_are_never_closer_than_the_pause(self):
        times = [time for time, _ in synced([relay(), relay(address=(1, 52))]).sent]
        self.assertGreater(len(times), 6)
        self.assertTrue(all(later - earlier >= PAUSE for earlier, later in zip(times, times[1:])))

    def test_one_request_at_a_time(self):
        simulator = Simulator(config(), [relay(ignore_requests=None)])
        simulator.inject(control_reply(RELAY, 1, 0))  # the device becomes known
        simulator.run(TIMEOUT - PAUSE)
        self.assertEqual(len(simulator.sent), 1)

    def test_a_lost_reply_is_asked_for_once_more(self):
        simulator = Simulator(config(), [relay(ignore_requests=1)])
        simulator.inject(control_reply(RELAY, 1, 0))
        simulator.run(SETTLE)
        first, second = simulator.sent[0][1], simulator.sent[1][1]
        self.assertEqual((first.opcode, second.opcode), (Opcode.READ_CHANNELS, Opcode.READ_CHANNELS))
        device = simulator.state.devices[RELAY]
        self.assertEqual((device.available, device.synced, device.levels), (True, True, (0, 100)))

    def test_a_silent_device_is_asked_twice_then_left_alone(self):
        simulator = Simulator(config(), [relay(ignore_requests=None)])
        simulator.inject(control_reply(RELAY, 1, 0))
        simulator.run(RECONCILE / 2)
        self.assertEqual([telegram.opcode for _, telegram in simulator.sent],
                         [Opcode.READ_CHANNELS, Opcode.READ_CHANNELS])
        device = simulator.state.devices[RELAY]
        self.assertEqual((device.available, device.synced), (False, False))

    def test_a_silent_device_loses_its_queued_reads(self):
        module = FakeDevice(address=CURTAIN, type_code=CURTAIN_TYPE, name="Curtains", ignore_requests=None)
        simulator = Simulator(config(), [module])
        simulator.inject(Telegram(
            sender_ip=bytes(4), source=CURTAIN, device_type=CURTAIN_TYPE,
            opcode=Opcode.READ_TEMPERATURE, target=BROADCAST, payload=b"\x01"))
        simulator.run(RECONCILE / 2)
        self.assertEqual([telegram.payload for _, telegram in simulator.sent], [b"\x01", b"\x01"])

    def test_dry_contacts_are_never_asked_for(self):
        module = FakeDevice(address=RELAY, type_code=DRY_CONTACT_TYPE, name="Floor probe",
                            temperature=26.0, contacts={1: True})
        simulator = synced([module])
        simulator.run(RECONCILE + SETTLE)
        opcodes = {telegram.opcode for _, telegram in simulator.sent}
        self.assertIn(Opcode.READ_TEMPERATURE, opcodes)
        self.assertNotIn(Opcode.READ_DRY_CONTACT, opcodes)
        self.assertTrue(simulator.state.devices[RELAY].synced)

    def test_a_device_that_talks_but_never_answers_stays_available(self):
        simulator = Simulator(config(), [relay(ignore_requests=None)])
        for _ in range(int(SETTLE / CHATTER)):
            simulator.inject(control_reply(RELAY, 1, 0))
            simulator.run(CHATTER)
            self.assertTrue(simulator.state.devices[RELAY].available)
        self.assertFalse(simulator.state.devices[RELAY].synced)

    def test_a_lost_name_read_is_repeated_at_reconcile(self):
        fake = relay()
        simulator = Simulator(config(), [fake])
        simulator.inject(control_reply(RELAY, 1, 0))
        simulator.run(PAUSE / 2)  # the channels read is answered, no name read has left yet
        fake.ignore_requests = 2  # the first name read and its repeat
        simulator.run(RECONCILE / 2)
        self.assertEqual(dict(simulator.state.devices[RELAY].channel_names), {})
        simulator.run(RECONCILE)
        device = simulator.state.devices[RELAY]
        self.assertEqual((dict(device.channel_names), device.synced),
                         ({1: "Łódź lamp", 2: "Ceiling"}, True))

    def test_reconcile_reads_again_and_brings_the_device_back(self):
        silent = relay(ignore_requests=2)
        simulator = Simulator(config(), [silent])
        simulator.inject(control_reply(RELAY, 1, 0))
        simulator.run(RECONCILE / 2)
        self.assertFalse(simulator.state.devices[RELAY].available)
        simulator.run(RECONCILE)
        device = simulator.state.devices[RELAY]
        self.assertEqual((device.available, device.levels), (True, (0, 100)))

    def test_reconcile_picks_up_a_change_nobody_announced(self):
        fake = relay()
        simulator = synced([fake])
        fake.levels = (100, 100)
        simulator.run(RECONCILE + SETTLE)
        self.assertEqual(simulator.state.devices[RELAY].levels, (100, 100))

    def test_an_unknown_type_is_never_addressed(self):
        simulator = synced([relay(type_code=UNKNOWN_TYPE)])
        self.assertEqual(dict(simulator.state.unrecognized), {RELAY: UNKNOWN_TYPE})
        self.assertTrue(all(telegram.target == BROADCAST for _, telegram in simulator.sent))

    def test_an_overheard_switch_updates_the_level(self):
        simulator = synced([relay()])
        sent_before = len(simulator.sent)
        simulator.inject(control_reply(RELAY, 1, 100))
        self.assertEqual(simulator.state.devices[RELAY].levels, (100, 100))
        self.assertEqual(len(simulator.sent), sent_before)

    def test_our_own_address_is_ignored(self):
        simulator = Simulator(config(), [])
        simulator.inject(control_reply(OWN, 1, 100))
        self.assertEqual(dict(simulator.state.devices), {})
        self.assertEqual(dict(simulator.state.unrecognized), {})

    def test_a_broken_payload_is_rejected_and_changes_nothing(self):
        simulator = synced([relay()])
        before = simulator.state
        broken = Telegram(
            sender_ip=bytes(4), source=RELAY, device_type=RELAY_TYPE,
            opcode=Opcode.CHANNEL_CONTROL_REPLY, target=BROADCAST, payload=b"\x01")
        simulator.inject(broken)
        self.assertEqual(simulator.state, before)
        self.assertIsInstance(simulator.effects[-1], Rejected)


class ControlTest(unittest.TestCase):
    def test_control_is_forbidden_by_default(self):
        simulator = synced([relay()])
        sent_before = len(simulator.sent)
        with self.assertRaises(ControlForbidden):
            simulator.set_level("c1", RELAY, 1, 100)
        simulator.run(SETTLE)
        self.assertEqual(len(simulator.sent), sent_before)

    def test_a_protected_channel_is_forbidden_even_when_control_is_allowed(self):
        simulator = synced(
            [relay()], control_allowed=True, protected_channels=frozenset({(RELAY, 2)}))
        with self.assertRaises(ControlForbidden):
            simulator.set_level("c1", RELAY, 2, 0)
        simulator.set_level("c2", RELAY, 1, 100)

    def test_curtain_control_is_forbidden_by_default(self):
        curtain = FakeDevice(address=CURTAIN, type_code=CURTAIN_TYPE, name="Curtains", curtains={1: 0, 2: 0})
        simulator = synced([curtain])
        with self.assertRaises(ControlForbidden):
            simulator.move_curtain("c1", CURTAIN, 1, CurtainAction.OPEN)
        with self.assertRaises(UnknownDevice):
            synced([curtain], control_allowed=True).move_curtain("c2", (1, 99), 1, CurtainAction.OPEN)

    def test_an_unknown_device_cannot_be_commanded(self):
        simulator = synced([relay()], control_allowed=True)
        with self.assertRaises(UnknownDevice):
            simulator.set_level("c1", (1, 99), 1, 100)

    def test_a_command_is_settled_by_the_device_reply(self):
        fake = relay()
        simulator = synced([fake], control_allowed=True)
        simulator.set_level("c1", RELAY, 1, 100)
        self.assertEqual(simulator.state.devices[RELAY].levels, (0, 100))  # not ours to change
        simulator.run(SETTLE)
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])
        self.assertEqual(simulator.state.devices[RELAY].levels, (100, 100))
        self.assertEqual(tuple(fake.levels), (100, 100))

    def test_a_refused_command_is_settled_as_failed_and_keeps_the_level(self):
        simulator = synced([relay(control_success=False)], control_allowed=True)
        simulator.set_level("c1", RELAY, 1, 100)
        simulator.run(SETTLE)
        self.assertEqual(settled(simulator), [CommandSettled("c1", False)])
        device = simulator.state.devices[RELAY]
        self.assertEqual((device.levels, device.available), ((0, 100), True))

    def test_an_unanswered_command_is_sent_twice_then_fails(self):
        fake = relay()
        simulator = synced([fake], control_allowed=True)
        fake.ignore_requests = None
        sent_before = len(simulator.sent)
        simulator.set_level("c1", RELAY, 1, 100)
        simulator.run(SETTLE)
        commands = [telegram for _, telegram in simulator.sent[sent_before:]]
        self.assertEqual([telegram.opcode for telegram in commands],
                         [Opcode.CHANNEL_CONTROL, Opcode.CHANNEL_CONTROL])
        self.assertEqual(settled(simulator), [CommandSettled("c1", False)])
        self.assertFalse(simulator.state.devices[RELAY].available)

    def test_a_successful_reply_with_another_level_is_not_ours(self):
        # a wall button switches the same channel while our command is in flight
        fake = relay()
        simulator = synced([fake], control_allowed=True)
        fake.ignore_requests = None
        simulator.set_level("c1", RELAY, 1, 100)
        simulator.inject(control_reply(RELAY, 1, 0))
        self.assertEqual(settled(simulator), [])
        simulator.inject(control_reply(RELAY, 1, 100))
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_a_duplicate_reply_settles_nothing_twice(self):
        simulator = synced([relay()], control_allowed=True)
        simulator.set_level("c1", RELAY, 1, 100)
        simulator.run(SETTLE)
        simulator.inject(control_reply(RELAY, 1, 100))
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_a_command_goes_before_queued_reads(self):
        simulator = Simulator(config(control_allowed=True), [relay(), relay(address=(1, 52))])
        simulator.scan()
        simulator.run(PAUSE * 4)  # both devices known, most reads still queued
        sent_before = len(simulator.sent)
        simulator.set_level("c1", RELAY, 1, 100)
        simulator.run(SETTLE)
        opcodes = [telegram.opcode for _, telegram in simulator.sent[sent_before:]]
        self.assertLessEqual(opcodes.index(Opcode.CHANNEL_CONTROL), 1)

    def test_a_curtain_command_is_settled_by_its_reply(self):
        curtain = FakeDevice(address=CURTAIN, type_code=CURTAIN_TYPE, name="Curtains", curtains={1: 0, 2: 0})
        simulator = synced([curtain], control_allowed=True)
        simulator.move_curtain("c1", CURTAIN, 2, CurtainAction.OPEN)
        simulator.run(SETTLE)
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])
        self.assertEqual(dict(simulator.state.devices[CURTAIN].curtains), {1: 0, 2: CurtainAction.OPEN})


class FloorHeatingTest(unittest.TestCase):
    """Floor heating blocks of a panel: read for the listed floors, stored only for them."""

    def test_each_listed_floor_is_read(self):
        simulator = synced([panel()], floor_heating=FLOORS)
        self.assertEqual(floors_of(simulator.state), {HALL: (True, 26), STUDY: (True, 25)})
        self.assertTrue(simulator.state.devices[PANEL].synced)
        reads = [telegram.payload for _, telegram in simulator.sent
                 if telegram.opcode == Opcode.READ_FLOOR_HEATING]
        self.assertEqual(reads, [bytes([HALL]), bytes([STUDY])])

    def test_only_the_listed_floors_of_the_listed_panel_are_read(self):
        simulator = synced([panel(), panel(address=OTHER_PANEL)], floor_heating=frozenset({(PANEL, STUDY)}))
        reads = [(telegram.target, telegram.payload) for _, telegram in simulator.sent
                 if telegram.opcode == Opcode.READ_FLOOR_HEATING]
        self.assertEqual(reads, [(PANEL, bytes([STUDY]))])
        self.assertEqual(floors_of(simulator.state), {STUDY: (True, 25)})
        self.assertEqual(floors_of(simulator.state, OTHER_PANEL), {})

    def test_no_floor_is_read_or_stored_by_default(self):
        simulator = synced([panel()])
        simulator.inject(from_panel(Opcode.FLOOR_HEATING_STATUS, STUDY_OFF))
        self.assertNotIn(Opcode.READ_FLOOR_HEATING, {telegram.opcode for _, telegram in simulator.sent})
        self.assertEqual(floors_of(simulator.state), {})

    def test_a_floor_not_listed_is_not_stored(self):
        simulator = synced([panel(), panel(address=OTHER_PANEL)], floor_heating=frozenset({(PANEL, STUDY)}))
        simulator.inject(from_panel(Opcode.FLOOR_HEATING_STATUS, HALL_STATUS))
        simulator.inject(from_panel(Opcode.READ_FLOOR_HEATING_REPLY, ABSENT_READ))
        simulator.inject(from_panel(Opcode.FLOOR_HEATING_STATUS, STUDY_OFF, source=OTHER_PANEL))
        self.assertEqual(floors_of(simulator.state), {STUDY: (True, 25)})
        self.assertEqual(floors_of(simulator.state, OTHER_PANEL), {})

    def test_a_status_broadcast_changes_the_floor_and_sends_nothing(self):
        simulator = synced([panel()], floor_heating=FLOORS)
        sent_before = len(simulator.sent)
        simulator.inject(from_panel(Opcode.FLOOR_HEATING_STATUS, STUDY_OFF))
        self.assertEqual(floors_of(simulator.state), {HALL: (True, 26), STUDY: (False, 25)})
        self.assertEqual(len(simulator.sent), sent_before)

    def test_reconcile_reads_the_floors_again(self):
        fake = panel()
        simulator = synced([fake], floor_heating=FLOORS)
        fake.floors[HALL] = (0, 22)
        simulator.run(RECONCILE + SETTLE)
        self.assertEqual(floors_of(simulator.state), {HALL: (False, 22), STUDY: (True, 25)})

    def test_a_block_of_another_floor_does_not_answer_the_read(self):
        simulator = Simulator(config(floor_heating=frozenset({(PANEL, STUDY)})), [])
        simulator.inject(from_panel(Opcode.FLOOR_HEATING_STATUS, STUDY_OFF))  # the panel becomes known
        simulator.inject(from_panel(Opcode.READ_TEMPERATURE_REPLY, PANEL_TEMPERATURE))
        simulator.run(PAUSE)  # the floor read is in flight now
        self.assertEqual(simulator.sent[-1][1].payload, bytes([STUDY]))
        simulator.inject(from_panel(Opcode.READ_FLOOR_HEATING_REPLY, ABSENT_READ))  # e.g. Setup Tool asked
        self.assertFalse(simulator.state.devices[PANEL].synced)
        simulator.inject(from_panel(Opcode.READ_FLOOR_HEATING_REPLY, STUDY_READ))
        self.assertTrue(simulator.state.devices[PANEL].synced)

    def test_a_status_without_its_success_flag_is_rejected(self):
        simulator = synced([panel()], floor_heating=FLOORS)
        before = simulator.state
        simulator.inject(from_panel(Opcode.FLOOR_HEATING_STATUS, bytes([0xF5]) + STUDY_OFF[1:]))
        self.assertEqual(simulator.state, before)
        self.assertIsInstance(simulator.effects[-1], Rejected)


class FloorControlTest(unittest.TestCase):
    """Floor heating commands go to the panel as 0xE3D8; its 0xE3D9 settles them."""

    def test_floor_control_is_forbidden_by_default(self):
        simulator = synced([panel()], floor_heating=FLOORS)
        with self.assertRaises(ControlForbidden):
            simulator.set_floor_power("c1", PANEL, STUDY, False)
        with self.assertRaises(ControlForbidden):
            simulator.set_floor_setpoint("c2", PANEL, STUDY, 27)
        simulator.run(SETTLE)
        self.assertEqual(sent_floor_commands(simulator), [])

    def test_a_floor_not_listed_or_a_panel_not_known_cannot_be_commanded(self):
        listed = frozenset({(PANEL, STUDY), (OTHER_PANEL, STUDY)})  # the other panel is never heard
        simulator = synced([panel()], control_allowed=True, floor_heating=listed)
        with self.assertRaises(UnknownDevice):
            simulator.set_floor_power("c1", PANEL, HALL, True)
        with self.assertRaises(UnknownDevice):
            simulator.set_floor_setpoint("c2", PANEL, HALL, 27)
        with self.assertRaises(UnknownDevice):
            simulator.set_floor_power("c3", OTHER_PANEL, STUDY, True)
        simulator.run(SETTLE)
        self.assertEqual(sent_floor_commands(simulator), [])

    def test_floor_power_is_sent_to_the_panel_and_settled_by_its_reply(self):
        simulator = synced([panel()], control_allowed=True, floor_heating=FLOORS)
        sent_before = len(simulator.sent)
        simulator.set_floor_power("c1", PANEL, STUDY, False)
        self.assertEqual(floors_of(simulator.state)[STUDY], (True, 25))  # not ours to change
        simulator.run(SETTLE)
        self.assertEqual(sent_floor_commands(simulator, sent_before), [(PANEL, bytes.fromhex("1400020004"))])
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])
        self.assertEqual(floors_of(simulator.state)[STUDY], (False, 25))

    def test_a_floor_setpoint_is_sent_to_the_panel_and_settled_by_its_reply(self):
        simulator = synced([panel()], control_allowed=True, floor_heating=FLOORS)
        sent_before = len(simulator.sent)
        simulator.set_floor_setpoint("c1", PANEL, HALL, 27)
        simulator.run(SETTLE)
        self.assertEqual(sent_floor_commands(simulator, sent_before), [(PANEL, bytes.fromhex("191b010004"))])
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])
        self.assertEqual(floors_of(simulator.state)[HALL], (True, 27))

    def test_a_reply_with_another_value_settles_the_command_as_failed(self):
        fake = panel()
        simulator = synced([fake], control_allowed=True, floor_heating=FLOORS)
        fake.ignore_requests = None
        simulator.set_floor_setpoint("c1", PANEL, STUDY, 27)
        simulator.inject(panel_reply(PanelControl.FLOOR_SETPOINT, 26, STUDY_NUMBER))
        self.assertEqual(settled(simulator), [CommandSettled("c1", False)])
        self.assertTrue(simulator.state.devices[PANEL].available)

    def test_replies_of_other_kinds_or_floors_do_not_settle_the_command(self):
        fake = panel()
        simulator = synced([fake], control_allowed=True, floor_heating=FLOORS)
        fake.ignore_requests = None
        simulator.set_floor_power("c1", PANEL, STUDY, False)
        for kind, number in ((PanelControl.FLOOR_SETPOINT, STUDY_NUMBER),
                             (PanelControl.FLOOR_POWER, HALL_NUMBER), (UNKNOWN_KIND, STUDY_NUMBER)):
            simulator.inject(panel_reply(kind, 0, number))
        self.assertEqual(settled(simulator), [])
        simulator.inject(panel_reply(PanelControl.FLOOR_POWER, 0, STUDY_NUMBER))
        simulator.inject(panel_reply(PanelControl.FLOOR_POWER, 0, STUDY_NUMBER))  # a duplicate
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_a_panel_reply_with_nothing_in_flight_changes_nothing(self):
        simulator = synced([panel()], control_allowed=True, floor_heating=FLOORS)
        floors, sent_before = simulator.state.devices[PANEL].floors, len(simulator.sent)
        simulator.inject(panel_reply(PanelControl.FLOOR_POWER, 0, STUDY_NUMBER))
        self.assertEqual(settled(simulator), [])
        self.assertEqual(simulator.state.devices[PANEL].floors, floors)
        self.assertEqual(len(simulator.sent), sent_before)

    def test_an_unanswered_floor_command_is_sent_twice_then_fails(self):
        fake = panel()
        simulator = synced([fake], control_allowed=True, floor_heating=FLOORS)
        fake.ignore_requests = None
        sent_before = len(simulator.sent)
        simulator.set_floor_power("c1", PANEL, STUDY, False)
        simulator.run(SETTLE)
        self.assertEqual(sent_floor_commands(simulator, sent_before), [(PANEL, bytes.fromhex("1400020004"))] * 2)
        self.assertEqual(settled(simulator), [CommandSettled("c1", False)])
        self.assertFalse(simulator.state.devices[PANEL].available)


class AcControlTest(unittest.TestCase):
    """AC commands go to the controller as 0x193A with its last block changed; its block settles them."""

    def test_ac_control_is_forbidden_by_default(self):
        simulator = synced([ac_unit()])
        with self.assertRaises(ControlForbidden):
            simulator.set_ac("c1", AC, AC_NUMBER, fan=FAN_LOW)
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator), [])

    def test_an_ac_that_reported_no_block_for_the_number_cannot_be_commanded(self):
        simulator = synced([ac_unit(), ac_unit(address=AC_FOLLOWER, ac_block=None), relay()], control_allowed=True)
        for address, number in ((AC, OTHER_AC_NUMBER), (AC_FOLLOWER, AC_NUMBER), (RELAY, AC_NUMBER), ((1, 99), AC_NUMBER)):
            with self.subTest(address=address, number=number), self.assertRaises(UnknownDevice):
                simulator.set_ac("c1", address, number, fan=FAN_LOW)
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator), [])

    def test_a_command_that_changes_nothing_is_refused(self):
        simulator = synced([ac_unit()], control_allowed=True)
        with self.assertRaises(ValueError):
            simulator.set_ac("c1", AC, AC_NUMBER)
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator), [])

    def test_the_block_goes_to_the_ac_and_its_echo_settles_the_command(self):
        simulator = synced([ac_unit()], control_allowed=True)
        sent_before = len(simulator.sent)
        simulator.set_ac("c1", AC, AC_NUMBER, fan=FAN_LOW)
        self.assertEqual(simulator.state.devices[AC].ac.raw, AC_HEAT_25)  # not ours to change
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator, sent_before), [(AC, AC_FAN_LOW)])
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])
        self.assertEqual(simulator.state.devices[AC].ac.raw, AC_FAN_LOW)

    def test_the_block_after_the_echo_changes_the_status_and_settles_nothing(self):
        simulator = in_flight_ac_command()
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_FAN_LOW))
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_FAN_LOW_OWN))
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])
        self.assertEqual(simulator.state.devices[AC].ac.raw, AC_FAN_LOW_OWN)

    def test_a_block_with_another_value_settles_nothing_and_the_command_fails_by_timeout(self):
        # the block sent, with one of the values a command sets as the controller did not take it
        for place, value in ((AC_POWER_BYTE, 0), (AC_MODE_BYTE, MODE_COOL), (AC_FAN_BYTE, 0),
                             (AC_SETPOINT_BYTE, 24)):
            with self.subTest(place=place):
                simulator = in_flight_ac_command()
                reply = bytearray(AC_FAN_LOW)
                reply[place] = value
                simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, bytes(reply)))
                self.assertEqual(settled(simulator), [])
                self.assertEqual(simulator.state.devices[AC].ac.raw, bytes(reply))  # still the bus truth
                simulator.run(SETTLE)
                self.assertEqual(settled(simulator), [CommandSettled("c1", False)])

    def test_a_refused_command_leaves_a_talking_controller_available(self):
        # the controller answers a refused command with its unchanged block and goes on broadcasting it
        simulator = in_flight_ac_command()
        simulator.run(TIMEOUT * 1.5)  # past the resend, before the second timeout
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_HEAT_25))
        simulator.run(SETTLE)
        self.assertEqual(settled(simulator), [CommandSettled("c1", False)])
        self.assertTrue(simulator.state.devices[AC].available)

    def test_the_periodic_block_before_the_echo_does_not_fail_the_command(self):
        # the controller broadcasts its block all the time: one with the old values lands before the echo
        simulator = in_flight_ac_command()
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_HEAT_25))
        self.assertEqual(settled(simulator), [])
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_FAN_LOW))
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_a_mode_change_keeps_the_stored_setpoint_inside_the_configured_range(self):
        # AC_HEAT_25 stores 20 for cooling; the configured range starts at 21
        simulator = synced([ac_unit()], control_allowed=True, ac_setpoint_range=AC_RANGE)
        sent_before = len(simulator.sent)
        simulator.set_ac("c1", AC, AC_NUMBER, mode=MODE_COOL)
        simulator.run(SETTLE)
        (_, block), = sent_ac_commands(simulator, sent_before)
        self.assertEqual((block[AC_MODE_BYTE], block[AC_SETPOINT_BYTE]), (MODE_COOL, AC_RANGE[0]))
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_a_setpoint_named_in_the_command_is_not_moved_by_the_range(self):
        simulator = synced([ac_unit()], control_allowed=True, ac_setpoint_range=AC_RANGE)
        sent_before = len(simulator.sent)
        simulator.set_ac("c1", AC, AC_NUMBER, mode=MODE_COOL, setpoint=AC_RANGE[0] - 1)
        (_, block), = sent_ac_commands(simulator, sent_before)
        self.assertEqual(block[AC_SETPOINT_BYTE], AC_RANGE[0] - 1)  # the caller's own value: its business

    def test_a_read_reply_with_the_values_sent_settles_the_command(self):
        simulator = in_flight_ac_command()
        simulator.inject(from_ac(Opcode.READ_AC_REPLY, AC_FAN_LOW_OWN))  # its own room and status byte
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_blocks_of_another_device_or_number_do_not_settle_the_command(self):
        simulator = in_flight_ac_command()
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_FAN_LOW, source=AC_FOLLOWER))
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_OTHER_NUMBER))
        simulator.inject(from_ac(Opcode.AC_CONTROL, AC_FAN_LOW))  # it forwards the command to its follower
        self.assertEqual(settled(simulator), [])
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_FAN_LOW))
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])

    def test_an_unanswered_ac_command_is_sent_twice_then_fails(self):
        simulator = in_flight_ac_command()
        simulator.run(SETTLE)
        self.assertEqual([payload for _, payload in sent_ac_commands(simulator)], [AC_FAN_LOW] * 2)
        self.assertEqual(settled(simulator), [CommandSettled("c1", False)])
        self.assertFalse(simulator.state.devices[AC].available)

    def test_the_command_is_built_from_the_last_block_the_ac_reported(self):
        simulator = synced([ac_unit()], control_allowed=True)
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_HEAT_23))  # e.g. the panel changed it
        simulator.set_ac("c1", AC, AC_NUMBER, setpoint=24)
        self.assertEqual(sent_ac_commands(simulator), [(AC, bytes.fromhex("01001714181919130101001800"))])

    def test_a_second_command_before_the_first_echo_keeps_the_first_change(self):
        # two quick clicks on one thermostat card: mode, then fan, the second before the first echo
        simulator = synced([ac_unit()], control_allowed=True)
        sent_before = len(simulator.sent)
        simulator.set_ac("c1", AC, AC_NUMBER, mode=MODE_COOL)
        simulator.set_ac("c2", AC, AC_NUMBER, fan=FAN_LOW)
        simulator.run(SETTLE)
        blocks = [payload for _, payload in sent_ac_commands(simulator, sent_before)]
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[1][AC_MODE_BYTE], MODE_COOL)  # the second block carries the first change
        self.assertEqual(blocks[1][AC_FAN_BYTE], FAN_LOW)
        self.assertEqual(settled(simulator), [CommandSettled("c1", True), CommandSettled("c2", True)])
        status = simulator.state.devices[AC].ac
        self.assertEqual((status.mode, status.fan), (MODE_COOL, FAN_LOW))

    def test_a_queued_command_is_built_from_a_block_the_panel_changed_meanwhile(self):
        # c1 is in flight and unanswered; before c2 leaves, the wall panel moves the setpoint to 23
        fake = ac_unit()
        simulator = synced([fake], control_allowed=True)
        fake.ignore_requests = None
        sent_before = len(simulator.sent)
        simulator.set_ac("c1", AC, AC_NUMBER, fan=FAN_LOW)
        simulator.set_ac("c2", AC, AC_NUMBER, power=False)
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_HEAT_23))  # settles c1 as failed
        simulator.run(SETTLE)
        blocks = [payload for _, payload in sent_ac_commands(simulator, sent_before)]
        self.assertEqual(blocks[-1][AC_SETPOINT_BYTE], AC_HEAT_23[AC_SETPOINT_BYTE])
        self.assertEqual(blocks[-1][AC_POWER_BYTE], 0)

    def test_a_queued_command_that_no_longer_fits_the_reported_block_fails_unsent(self):
        # c1 is in flight and unanswered; meanwhile the controller reports a block of another unit number
        fake = ac_unit()
        simulator = synced([fake], control_allowed=True)
        fake.ignore_requests = None
        sent_before = len(simulator.sent)
        simulator.set_ac("c1", AC, AC_NUMBER, fan=FAN_LOW)
        simulator.set_ac("c2", AC, AC_NUMBER, power=False)
        simulator.inject(from_ac(Opcode.AC_CONTROL_REPLY, AC_OTHER_NUMBER))
        simulator.run(SETTLE)
        blocks = [payload for _, payload in sent_ac_commands(simulator, sent_before)]
        self.assertEqual(blocks, [AC_FAN_LOW] * 2)  # c1 twice, c2 never
        self.assertEqual(settled(simulator), [CommandSettled("c1", False), CommandSettled("c2", False)])

    def test_power_and_mode_go_in_one_block(self):
        simulator = synced([ac_unit()], control_allowed=True)
        simulator.set_ac("c1", AC, AC_NUMBER, power=False, mode=MODE_COOL)
        simulator.run(SETTLE)
        self.assertEqual(sent_ac_commands(simulator), [(AC, bytes.fromhex("01001714191919110000001400"))])
        self.assertEqual(settled(simulator), [CommandSettled("c1", True)])


class PurityTest(unittest.TestCase):
    def test_the_core_imports_no_network_clock_or_home_assistant(self):
        forbidden = ("import socket", "import asyncio", "import time", "homeassistant", "import datetime")
        sources = list((pathlib.Path(INTEGRATION_DIR) / "bus").glob("*.py"))
        self.assertTrue(sources)
        for source in sources:
            text = source.read_text()
            for word in forbidden:
                self.assertNotIn(word, text, f"{source.name} mentions {word!r}")


if __name__ == "__main__":
    unittest.main()
