"""What protocol.payloads promises: every value sits where a real device puts it, names are cp1250 with their
padding dropped, and a payload that is too short, contradicts itself or cannot carry a value raises PayloadError.

The hex literals have the layout of a live bus; names are invented. "Made up" marks what no device was seen to send.
"""
import unittest

from protocol import (
    AcFan, AcMode, AcStatus, ChannelControlReply, ChannelRemark, CurtainAction,
    CurtainStatus, DryContact, FloorHeating, Opcode, PanelControl, PanelControlReply,
    PayloadError, Temperature,
    build_ac_control, build_channel_control, build_curtain_control, build_panel_control, build_read_ac,
    build_read_channel_remark, build_read_curtain, build_read_dry_contact,
    build_read_floor_heating, build_read_temperature, parse_ac_status,
    parse_channel_control_reply, parse_channel_levels, parse_channel_remark,
    parse_curtain_status, parse_dry_contact, parse_floor_heating_reply,
    parse_floor_heating_status, parse_panel_control_reply, parse_remark, parse_temperature,
)

RCU_LEVELS = bytes.fromhex("30" + "00" * 29 + "64" + "00" * 13 + "64" + "00" * 3 + "64")


class ChannelTest(unittest.TestCase):
    def test_levels_of_the_48_channel_controller(self):
        levels = parse_channel_levels(RCU_LEVELS)
        self.assertEqual(len(levels), 48)
        self.assertEqual([n + 1 for n, level in enumerate(levels) if level],
                         [30, 44, 48])
        self.assertEqual(levels[29], 100)

    def test_levels_of_a_two_channel_relay(self):
        self.assertEqual(parse_channel_levels(bytes.fromhex("020064")), (0, 100))

    def test_levels_count_smaller_than_the_data(self):
        with self.assertRaises(PayloadError):
            parse_channel_levels(bytes.fromhex("01000000"))

    def test_levels_count_must_match_the_data(self):
        with self.assertRaises(PayloadError):
            parse_channel_levels(bytes.fromhex("0300"))
        with self.assertRaises(PayloadError):
            parse_channel_levels(b"")

    def test_control_reply(self):
        reply = parse_channel_control_reply(
            bytes.fromhex("1ef80030240000000000"))
        self.assertEqual(reply, ChannelControlReply(channel=30, success=True, level=0))

    def test_control_reply_failure_flag(self):
        reply = parse_channel_control_reply(bytes.fromhex("1ef500"))
        self.assertFalse(reply.success)

    def test_control_request(self):
        self.assertEqual(build_channel_control(channel=30, level=100),
                         bytes([30, 100, 0, 0]))

    def test_control_request_rejects_a_level_above_100(self):
        with self.assertRaises(PayloadError):
            build_channel_control(channel=1, level=101)


class RemarkTest(unittest.TestCase):
    def test_device_remark(self):
        self.assertEqual(
            parse_remark(bytes.fromhex("48616c6c" + "00" * 16)), "Hall")

    def test_device_remark_is_cp1250(self):
        raw = bytes.fromhex("a3f3649f206c616d700000000000000000000000")
        self.assertEqual(parse_remark(raw), "Łódź lamp")

    def test_remark_that_fills_all_twenty_bytes(self):
        raw = bytes.fromhex("557073746169727320636f727269646f72204143")
        self.assertEqual(parse_remark(raw), "Upstairs corridor AC")

    def test_remark_padded_with_a_space(self):
        # some devices store a space before the zeros
        raw = bytes.fromhex("506f726368206c616d7020000000000000000000")
        self.assertEqual(parse_remark(raw), "Porch lamp")

    def test_remark_with_a_byte_cp1250_does_not_define(self):
        with self.assertRaises(PayloadError):
            parse_remark(bytes([0x81]) + bytes(19))

    def test_channel_remark(self):
        raw = bytes.fromhex("01506f726368206c616d7000000000000000000000")
        self.assertEqual(parse_channel_remark(raw),
                         ChannelRemark(channel=1, name="Porch lamp"))

    def test_channel_remark_request(self):
        self.assertEqual(build_read_channel_remark(channel=2), bytes([2]))

    def test_channel_remark_needs_a_channel_byte(self):
        with self.assertRaises(PayloadError):
            parse_channel_remark(b"")


class TemperatureTest(unittest.TestCase):
    def test_reply_uses_the_float(self):
        reading = parse_temperature(bytes.fromhex("0117d8a3b841"))
        self.assertIsInstance(reading, Temperature)
        self.assertEqual(reading.channel, 1)
        self.assertAlmostEqual(reading.celsius, 23.08, places=2)

    def test_reply_too_short(self):
        with self.assertRaises(PayloadError):
            parse_temperature(bytes.fromhex("0117"))

    def test_request(self):
        self.assertEqual(build_read_temperature(channel=1), bytes([1]))


class DryContactTest(unittest.TestCase):
    def test_reply(self):
        self.assertEqual(parse_dry_contact(bytes.fromhex("010200")),
                         DryContact(zone=2, on=False))
        self.assertEqual(parse_dry_contact(bytes.fromhex("010301")),
                         DryContact(zone=3, on=True))

    def test_reply_too_short(self):
        with self.assertRaises(PayloadError):
            parse_dry_contact(bytes.fromhex("0102"))

    def test_request(self):
        self.assertEqual(build_read_dry_contact(zone=4), bytes([1, 4]))


class CurtainTest(unittest.TestCase):
    def test_status(self):
        self.assertEqual(parse_curtain_status(bytes.fromhex("020002bc")),
                         CurtainStatus(number=2, state=0))

    def test_requests(self):
        self.assertEqual(build_read_curtain(number=1), bytes([1]))
        self.assertEqual(build_curtain_control(number=2, action=CurtainAction.OPEN),
                         bytes([2, 1]))
        self.assertEqual(build_curtain_control(number=1, action=CurtainAction.CLOSE),
                         bytes([1, 2]))
        self.assertEqual(build_curtain_control(number=1, action=CurtainAction.STOP),
                         bytes([1, 0]))


class AcTest(unittest.TestCase):
    HEATING = bytes.fromhex("01001714181919130101001800")
    OFF = bytes.fromhex("01001615161e1e300001001600")

    def test_status_of_a_running_unit(self):
        status = parse_ac_status(self.HEATING)
        self.assertEqual(status, AcStatus(
            number=1, room=23, cool_setpoint=20, heat_setpoint=24,
            auto_setpoint=25, dry_setpoint=25, state=0x13, power=True, mode=1, fan=0,
            setpoint=24, raw=self.HEATING))

    def test_status_of_a_unit_that_is_off(self):
        status = parse_ac_status(self.OFF)
        self.assertFalse(status.power)
        self.assertEqual(status.room, 22)
        self.assertEqual(status.setpoint, 22)
        self.assertEqual(status.raw, self.OFF)

    def test_status_too_short(self):
        with self.assertRaises(PayloadError):
            parse_ac_status(self.HEATING[:11])

    def test_request(self):
        self.assertEqual(build_read_ac(number=1), bytes([1]))


def ac_block(text):
    return parse_ac_status(bytes.fromhex(text))


class AcControlTest(unittest.TestCase):
    """Commands as a wall panel sends them to an AC controller; the panel writes its own room temperature
    into byte 2, so a command is compared with a block that already carried the panel's."""

    BEFORE = "01001614161919200101001600"  # on, heat 22 °C, fan auto
    OFF = "01001614161919200001001600"  # power off, as the controller forwards it to its follower
    ON_ECHO = "01001714161919200101001600"  # the controller echoes the panel's power on
    HEAT_23 = "01001714171919200101001700"  # from the panel: heat setpoint 22 -> 23
    FAN_AUTO = "01001714191919110101001900"  # the controller echoes a block: heat 25 °C, fan auto
    FAN_LOW = "01001714191919110101031900"  # from the panel: fan low
    HEATING = "01001714171919130101001700"  # the controller echoes a block: heat 23 °C
    COOL = "01001714171919130100001400"  # the controller echoes the panel's mode cool (cool setpoint 20)
    COOL_AGAIN = "01001614171919020100001400"  # the controller's own block after it
    BYTE_TOO_BIG = 0x100  # one more than a byte holds

    def build(self, text, **changes):
        return build_ac_control(ac_block(text), **changes).hex()

    def test_power_off_and_on(self):
        self.assertEqual(self.build(self.BEFORE, power=False), self.OFF)
        self.assertEqual(self.build(self.OFF, power=True), self.BEFORE)

    def test_a_setpoint_in_heat_writes_the_heat_setpoint_too(self):
        self.assertEqual(self.build(self.ON_ECHO, setpoint=23), self.HEAT_23)

    def test_fan(self):
        self.assertEqual(self.build(self.FAN_AUTO, fan=AcFan.LOW.value), self.FAN_LOW)

    def test_a_mode_alone_takes_its_stored_setpoint(self):
        self.assertEqual(self.build(self.HEATING, mode=AcMode.COOL.value), self.COOL)
        # the panel switches back to heat
        self.assertEqual(self.build(self.COOL_AGAIN, mode=AcMode.HEAT.value), "01001614171919020101001700")
        self.assertEqual(self.build(self.HEATING, mode=AcMode.DRY.value), "01001714171919130104001900")

    def test_the_fan_mode_has_no_setpoint_of_its_own(self):
        fan_only = self.build(self.HEATING, mode=AcMode.FAN.value)
        self.assertEqual(fan_only, "01001714171919130102001700")
        self.assertEqual(self.build(fan_only, setpoint=26), "01001714171919130102001a00")

    def test_a_setpoint_goes_to_the_setpoint_of_the_resulting_mode(self):
        self.assertEqual(self.build(self.COOL, setpoint=21), "01001715171919130100001500")
        self.assertEqual(self.build(self.HEATING, mode=AcMode.AUTO.value, setpoint=24),
                         "01001714171819130103001800")
        self.assertEqual(self.build(self.HEATING, mode=AcMode.DRY.value, setpoint=20),
                         "01001714171914130104001400")
        self.assertEqual(self.build(self.HEATING, mode=AcMode.COOL.value, setpoint=21),
                         "01001715171919130100001500")

    def test_power_mode_fan_and_setpoint_in_one_block(self):
        self.assertEqual(self.build(self.OFF, power=True, mode=AcMode.COOL.value),
                         "01001614161919200100001400")
        self.assertEqual(
            self.build(self.HEATING, power=False, mode=AcMode.HEAT.value, fan=AcFan.HIGH.value, setpoint=19),
            "01001714131919130001011300")

    def test_unit_room_status_and_sweep_are_copied(self):
        # made up: a unit byte and a sweep byte that are not zero
        self.assertEqual(self.build("01011714171919130101001701", fan=AcFan.MEDIUM.value),
                         "01011714171919130101021701")

    def test_values_the_block_cannot_carry(self):
        for changes in (dict(mode=5), dict(fan=4), dict(setpoint=self.BYTE_TOO_BIG), dict(setpoint=-1)):
            with self.subTest(**changes), self.assertRaises(PayloadError):
                build_ac_control(ac_block(self.HEATING), **changes)

    def test_a_stored_mode_outside_the_table_fails_loud(self):
        with self.assertRaises(PayloadError):
            build_ac_control(ac_block("01001714171919130109001700"), setpoint=22)


class FloorHeatingTest(unittest.TestCase):
    """A panel that is the thermostat of two floors."""

    FIRST_READ = bytes.fromhex("001b01011a19191900000100")
    SECOND_READ = bytes.fromhex("001b01011919191900000101")
    ABSENT_READ = bytes.fromhex("000000011919191900000102")  # index 2, which the panel does not have
    FIRST_STATUS = bytes.fromhex("f80001011a19191900000100")
    SECOND_OFF = bytes.fromhex("f80000011919191900000101")

    def test_opcodes(self):
        self.assertEqual(
            [Opcode.READ_FLOOR_HEATING, Opcode.READ_FLOOR_HEATING_REPLY, Opcode.FLOOR_HEATING_STATUS,
             Opcode.PANEL_CONTROL, Opcode.PANEL_CONTROL_REPLY],
            [0x1944, 0x1945, 0x1947, 0xE3D8, 0xE3D9])

    def test_read_replies(self):
        self.assertEqual(parse_floor_heating_reply(self.FIRST_READ), FloorHeating(
            index=0, power=True, mode=1, setpoint=26, raw=self.FIRST_READ))
        self.assertEqual(parse_floor_heating_reply(self.SECOND_READ), FloorHeating(
            index=1, power=True, mode=1, setpoint=25, raw=self.SECOND_READ))

    def test_read_reply_for_an_index_the_panel_does_not_have(self):
        floor = parse_floor_heating_reply(self.ABSENT_READ)
        self.assertEqual((floor.index, floor.power, floor.setpoint), (2, False, 25))

    def test_status_broadcasts(self):
        self.assertEqual(parse_floor_heating_status(self.FIRST_STATUS), FloorHeating(
            index=0, power=True, mode=1, setpoint=26, raw=self.FIRST_STATUS))
        self.assertEqual(parse_floor_heating_status(self.SECOND_OFF), FloorHeating(
            index=1, power=False, mode=1, setpoint=25, raw=self.SECOND_OFF))

    def test_status_without_the_success_flag(self):
        with self.assertRaises(PayloadError):
            parse_floor_heating_status(bytes([0xF5]) + self.FIRST_STATUS[1:])

    def test_too_short(self):
        with self.assertRaises(PayloadError):
            parse_floor_heating_reply(self.FIRST_READ[:-1])
        with self.assertRaises(PayloadError):
            parse_floor_heating_status(self.FIRST_STATUS[:-1])

    def test_a_unit_other_than_celsius(self):
        with self.assertRaises(PayloadError):
            parse_floor_heating_reply(bytes([1]) + self.FIRST_READ[1:])
        with self.assertRaises(PayloadError):
            parse_floor_heating_status(self.FIRST_STATUS[:1] + bytes([1]) + self.FIRST_STATUS[2:])

    def test_a_power_byte_that_is_neither_off_nor_on(self):
        with self.assertRaises(PayloadError):
            parse_floor_heating_reply(self.FIRST_READ[:2] + bytes([2]) + self.FIRST_READ[3:])
        with self.assertRaises(PayloadError):
            parse_floor_heating_status(self.FIRST_STATUS[:2] + bytes([2]) + self.FIRST_STATUS[3:])

    def test_read_request(self):
        self.assertEqual(build_read_floor_heating(index=1), bytes([1]))


class PanelControlTest(unittest.TestCase):
    def test_floor_power_command_as_the_button_modules_send_it(self):
        # floor number 2 off, then on
        self.assertEqual(build_panel_control(PanelControl.FLOOR_POWER, 0, 2), bytes.fromhex("1400020004"))
        self.assertEqual(build_panel_control(PanelControl.FLOOR_POWER, 1, 2), bytes.fromhex("1401020004"))

    def test_floor_setpoint_command(self):
        # built by analogy with the power command: no device was seen to send it
        self.assertEqual(build_panel_control(PanelControl.FLOOR_SETPOINT, 26, 1), bytes.fromhex("191a010004"))

    def test_a_kind_that_is_not_a_panel_control(self):
        with self.assertRaises(PayloadError):
            build_panel_control(0x15, 1, 2)

    def test_replies(self):
        self.assertEqual(parse_panel_control_reply(bytes.fromhex("140102")),
                         PanelControlReply(kind=PanelControl.FLOOR_POWER, value=1, number=2))
        self.assertEqual(parse_panel_control_reply(bytes.fromhex("191b02")),
                         PanelControlReply(kind=PanelControl.FLOOR_SETPOINT, value=27, number=2))

    def test_a_reply_of_another_kind_parses(self):
        # made up: panels broadcast kinds we do not know, for their AC pages among others
        reply = parse_panel_control_reply(bytes.fromhex("0b0103"))
        self.assertEqual((reply.kind, reply.value, reply.number), (0x0B, 1, 3))
        self.assertIs(type(reply.kind), int)

    def test_reply_too_short(self):
        with self.assertRaises(PayloadError):
            parse_panel_control_reply(bytes.fromhex("1401"))


if __name__ == "__main__":
    unittest.main()
