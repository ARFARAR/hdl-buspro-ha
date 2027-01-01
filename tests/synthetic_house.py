"""A small invented house: what its bus carries in a few minutes, as the gateway repeats it to the network.

At least one device of every kind, one device of a type nobody knows, a configuration tool on the
network. `HEARD` is in the order of arrival, so a later telegram about the same thing wins. Payloads
are written out byte by byte; only the frame around them is made by `encode`.
"""
from hdl_bus.protocol import Opcode, Telegram, encode

GATEWAY_IP = bytes((192, 0, 2, 32))  # documentation address (RFC 5737)
TOOL_IP = bytes((192, 0, 2, 15))  # documentation address (RFC 5737)
TOOL, TOOL_TYPE = (253, 254), 0xFFFE  # a configuration tool; the integration sends from the same address
EVERYONE = (255, 255)  # broadcast target
NAME_SIZE = 20  # names fill a fixed field
DATE_TIME = 0xDA44  # the room controller tells the time: an operation the integration does not read
BUTTON_REPORT = 0xE3DB  # a relay module tells of a pressed button: not read either

ROOM_CONTROLLER, DIMMER, CURTAINS = (3, 1), (3, 10), (3, 12)
AC_ASKED, AC_OVERHEARD = (3, 21), (3, 22)  # the first answered a read, the second only broadcasts
PANEL, SENSOR, SENSOR_OTHER_REVISION = (3, 31), (3, 41), (3, 42)
RELAY, RELAY_OTHER_TYPE = (3, 51), (3, 52)
STRANGER, STRANGER_TYPE = (7, 5), 0x7A01  # a made-up type code that is in no table

TYPES = {
    ROOM_CONTROLLER: 0x0E16, DIMMER: 0x0290, CURTAINS: 0x02C9, AC_ASKED: 0x0EE5, AC_OVERHEARD: 0x0EE5,
    PANEL: 0x08E9, SENSOR: 0x0173, SENSOR_OTHER_REVISION: 0x018A, RELAY: 0x01EC, RELAY_OTHER_TYPE: 0x01FC,
    STRANGER: STRANGER_TYPE, TOOL: TOOL_TYPE,
}
NAMES = {
    ROOM_CONTROLLER: "Room controller", DIMMER: "Hall dimmer", CURTAINS: "Curtains", AC_ASKED: "Study AC",
    AC_OVERHEARD: "Upstairs corridor AC",  # fills all twenty bytes
    PANEL: "Hall panel", SENSOR: "Floor probe", SENSOR_OTHER_REVISION: "Garage inputs", RELAY: "Küche",
    RELAY_OTHER_TYPE: "Porch relay", STRANGER: "Stranger",
}
RELAY_CHANNEL_NAMES = {1: "Łódź lamp", 2: "Worktop"}  # Ł and ź tell cp1250 from the other one-byte encodings


def _name(text):
    return text.encode("cp1250").ljust(NAME_SIZE, b"\x00")


def _from(source, opcode, payload, target=EVERYONE):
    return Telegram(
        sender_ip=TOOL_IP if source == TOOL else GATEWAY_IP, source=source, device_type=TYPES[source],
        opcode=opcode, target=target, payload=payload)


HEARD = (
    _from(TOOL, Opcode.DISCOVERY, b""),
    *(_from(address, Opcode.DISCOVERY_REPLY, _name(name), TOOL) for address, name in NAMES.items()),
    _from(ROOM_CONTROLLER, DATE_TIME, bytes.fromhex("18010703040500")),
    _from(ROOM_CONTROLLER, Opcode.READ_CHANNELS_REPLY,
          bytes((48, *bytes(29), 100, *bytes(13), 100, *bytes(4))), TOOL),  # channels 30 and 44 are on
    _from(DIMMER, Opcode.READ_CHANNELS_REPLY, bytes((4, 0, 35, 0, 0)), TOOL),
    _from(RELAY, Opcode.READ_CHANNELS_REPLY, bytes((2, 0, 0)), TOOL),
    _from(RELAY_OTHER_TYPE, Opcode.READ_CHANNELS_REPLY, bytes((2, 0, 0)), TOOL),
    *(_from(RELAY, Opcode.READ_CHANNEL_REMARK_REPLY, bytes((channel,)) + _name(name), TOOL)
      for channel, name in RELAY_CHANNEL_NAMES.items()),
    _from(CURTAINS, Opcode.READ_CURTAIN_REPLY, bytes.fromhex("010002bc"), TOOL),
    _from(CURTAINS, Opcode.READ_CURTAIN_REPLY, bytes.fromhex("020102bc"), TOOL),
    _from(TOOL, Opcode.READ_AC, b"\x01", AC_ASKED),
    _from(AC_ASKED, Opcode.READ_AC_REPLY, bytes.fromhex("01001714181919130101001800"), TOOL),
    _from(AC_OVERHEARD, Opcode.AC_CONTROL_REPLY, bytes.fromhex("01001815161919130101001600")),
    _from(AC_OVERHEARD, Opcode.AC_CONTROL_REPLY, bytes.fromhex("01001815171919200101001700")),
    _from(PANEL, Opcode.READ_TEMPERATURE_REPLY, bytes.fromhex("0117d8a3b841"), TOOL),
    _from(PANEL, Opcode.READ_FLOOR_HEATING_REPLY, bytes.fromhex("001b01011a19191900000100"), TOOL),
    _from(PANEL, Opcode.READ_FLOOR_HEATING_REPLY, bytes.fromhex("001b01011919191900000101"), TOOL),
    _from(PANEL, Opcode.PANEL_CONTROL_REPLY, bytes.fromhex("191502")),
    _from(PANEL, Opcode.FLOOR_HEATING_STATUS, bytes.fromhex("f80001011519191900000101")),  # floor 1: 25 -> 21 °C
    _from(SENSOR, Opcode.READ_TEMPERATURE_REPLY, bytes.fromhex("011a0000d041"), TOOL),
    _from(SENSOR_OTHER_REVISION, Opcode.READ_TEMPERATURE_REPLY, bytes.fromhex("010000000000"), TOOL),  # no probe
    *(_from(RELAY, Opcode.READ_DRY_CONTACT_REPLY, bytes((1, zone, state)))
      for zone, state in ((1, 0), (2, 0), (3, 1), (4, 0), (1, 1))),  # zone 1 closes in the end
    _from(RELAY, BUTTON_REPORT, bytes.fromhex("110201")),
    _from(PANEL, Opcode.CHANNEL_CONTROL, bytes.fromhex("1e64000000"), ROOM_CONTROLLER),  # a button of the panel
    _from(RELAY, Opcode.CHANNEL_CONTROL_REPLY, bytes((2, 0xF8, 100, *bytes(7)))),  # switched on at the wall
    _from(RELAY_OTHER_TYPE, Opcode.CHANNEL_CONTROL_REPLY, bytes((1, 0xF5, 100, *bytes(7)))),  # refused
)


def heard_datagrams():
    """`HEARD` as datagrams."""
    return [encode(telegram) for telegram in HEARD]
