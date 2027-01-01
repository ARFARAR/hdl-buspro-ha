"""Operation codes of the Buspro telegrams this integration reads and sends."""
import enum


class Opcode(enum.IntEnum):
    """Two-byte operation code of a telegram, each request before its reply."""

    DISCOVERY = 0x000E  # find devices on the bus
    DISCOVERY_REPLY = 0x000F  # a device answers with its 20-byte name
    READ_CHANNELS = 0x0033  # read the levels of every channel of a device
    READ_CHANNELS_REPLY = 0x0034  # channel count, then one level 0..100 per channel
    CHANNEL_CONTROL = 0x0031  # set the level of one channel
    CHANNEL_CONTROL_REPLY = 0x0032  # channel, success flag, level
    READ_CHANNEL_REMARK = 0xF00E  # read the name of one channel
    READ_CHANNEL_REMARK_REPLY = 0xF00F  # channel, then its 20-byte name
    READ_CURTAIN = 0xE3E2  # read the state of one curtain
    READ_CURTAIN_REPLY = 0xE3E3  # curtain number, state, two bytes of unknown meaning
    CURTAIN_CONTROL = 0xE3E0  # stop, open or close one curtain
    CURTAIN_CONTROL_REPLY = 0xE3E1  # answer to a curtain command
    READ_AC = 0x1938  # read the status block of one AC unit
    READ_AC_REPLY = 0x1939  # the 13-byte AC status block
    AC_CONTROL = 0x193A  # send a 13-byte AC control block
    AC_CONTROL_REPLY = 0x193B  # the 13-byte AC block; heard broadcast by AC controllers
    READ_TEMPERATURE = 0xE3E7  # read one temperature sensor
    READ_TEMPERATURE_REPLY = 0xE3E8  # sensor, whole degrees, degrees as a float
    READ_DRY_CONTACT = 0x15CE  # read the state of one dry-contact input
    READ_DRY_CONTACT_REPLY = 0x15CF  # lead byte, input, state
    READ_FLOOR_HEATING = 0x1944  # read the 12-byte block of one floor heating of a panel
    READ_FLOOR_HEATING_REPLY = 0x1945  # the floor heating block, unit first
    FLOOR_HEATING_STATUS = 0x1947  # the floor heating block after a success flag; broadcast on every change
    PANEL_CONTROL = 0xE3D8  # a button module tells a panel to change one of its values
    PANEL_CONTROL_REPLY = 0xE3D9  # kind, value, number; broadcast by a panel when one of its values changed
