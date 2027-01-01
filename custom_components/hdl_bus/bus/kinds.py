"""Kinds of bus devices and the one table that maps type codes to them."""
import enum


class DeviceKind(enum.Enum):
    """What a device is, as far as reading and control go."""

    RCU = enum.auto()
    DIMMER = enum.auto()
    CURTAIN = enum.auto()
    AC = enum.auto()
    PANEL = enum.auto()
    DRY_CONTACT = enum.auto()
    RELAY = enum.auto()


TYPE_CODES = {
    # The model names are read from nameplates; a device without one is described by what it was seen to do.
    0x0E16: DeviceKind.RCU,  # MHRCU-II.433 room controller
    0x0290: DeviceKind.DIMMER,  # MDT04015.532, four channels
    0x02C9: DeviceKind.CURTAIN,  # MW02.431, two curtains
    0x0EE5: DeviceKind.AC,  # MAC01.431 AC controller
    0x08E9: DeviceKind.PANEL,  # wall panel with a temperature sensor
    0x0173: DeviceKind.DRY_CONTACT,  # four dry contacts and a temperature sensor
    0x018A: DeviceKind.DRY_CONTACT,  # four dry contacts and a temperature sensor, another type code
    0x01EC: DeviceKind.RELAY,  # relay, two channels
    0x01FC: DeviceKind.RELAY,  # relay, two channels, another type code
}


def kind_of(type_code: int) -> DeviceKind | None:
    """Kind of a type code; None for a type code this integration does not know."""
    return TYPE_CODES.get(type_code)
