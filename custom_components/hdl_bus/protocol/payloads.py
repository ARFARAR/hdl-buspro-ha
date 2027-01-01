"""Payloads of the Buspro operations this integration reads and sends."""
import dataclasses
import enum
import struct

REMARK_SIZE = 20  # device and channel names fill a fixed 20-byte field
REMARK_ENCODING = "cp1250"  # Windows-1250: the encoding of the names seen on a live bus
REMARK_PADDING = b"\x00 "  # names are padded with NUL bytes, some also with spaces
CHANNEL_SIZE = 1  # a channel number takes one byte
LEVEL_MIN = 0  # channel levels are percent: off
LEVEL_MAX = 100  # channel levels are percent: full
CONTROL_SUCCESS = 0xF8  # flag byte of a channel control reply when the command worked; leads a floor heating status
CONTROL_REPLY_SIZE = 3  # channel, flag, level; longer replies carry bytes we do not read
CONTROL_TIME = bytes(2)  # ramp time of a channel command, two bytes: zero, switch at once
TEMPERATURE_REPLY = struct.Struct("<BBf")  # channel, whole degrees, degrees as little-endian float
DRY_CONTACT_LEAD = 1  # first byte of every dry-contact request and reply seen on a live bus
DRY_CONTACT_SIZE = 3  # lead byte, zone, state
CURTAIN_STATUS_SIZE = 2  # number and state; two bytes of unknown meaning follow
AC_BLOCK_SIZE = 13  # status block of an AC controller
AC_POWER, AC_MODE, AC_FAN, AC_SETPOINT = 8, 9, 10, 11  # places in the AC block of what a command changes
BYTE_MIN, BYTE_MAX = 0, 0xFF  # the values one byte of a payload carries
FLAG_OFF = 0  # boolean byte (AC and floor heating power, dry-contact state) when off
FLAG_ON = 1  # the same byte when on
FLOOR_BLOCK_SIZE = 12  # floor heating block of a panel, read reply and status alike
CELSIUS = 0  # unit byte of a floor heating block: °C, the only unit seen
PANEL_CONTROL_SIZE = 3  # kind, value, number: a panel command starts with them, its reply is them
PANEL_CONTROL_TAIL = bytes((0x00, 0x04))  # ends every panel command the button modules send; meaning unknown


class PayloadError(ValueError):
    """Payload too short for its operation, inconsistent, or a value it cannot carry."""


class CurtainAction(enum.IntEnum):
    """Action byte of a curtain control request."""

    STOP = 0
    OPEN = 1
    CLOSE = 2


class PanelControl(enum.IntEnum):
    """Kind byte of a panel command and its reply: which value of the panel changes."""

    FLOOR_POWER = 0x14  # floor heating on or off
    FLOOR_SETPOINT = 0x19  # floor heating setpoint of the normal mode, °C


class AcMode(enum.Enum):
    """Mode byte of an AC status block (verified against HDL Buspro Setup Tool)."""

    COOL = 0
    HEAT = 1
    FAN = 2
    AUTO = 3
    DRY = 4


class AcFan(enum.Enum):
    """Fan byte of an AC status block (verified against HDL Buspro Setup Tool)."""

    AUTO = 0
    HIGH = 1
    MEDIUM = 2
    LOW = 3


# Place in the AC block of each mode's own setpoint; the fan mode has none.
AC_MODE_SETPOINTS = {AcMode.COOL: 3, AcMode.HEAT: 4, AcMode.AUTO: 5, AcMode.DRY: 6}


@dataclasses.dataclass(frozen=True)
class ChannelControlReply:
    channel: int
    success: bool
    level: int


@dataclasses.dataclass(frozen=True)
class ChannelRemark:
    channel: int
    name: str


@dataclasses.dataclass(frozen=True)
class Temperature:
    channel: int
    celsius: float


@dataclasses.dataclass(frozen=True)
class DryContact:
    zone: int
    on: bool


@dataclasses.dataclass(frozen=True)
class CurtainStatus:
    number: int
    state: int


@dataclasses.dataclass(frozen=True)
class AcStatus:
    number: int
    room: int
    cool_setpoint: int
    heat_setpoint: int
    auto_setpoint: int
    dry_setpoint: int
    state: int  # what the controller does now: running state and fan speed, see the catalog
    power: bool
    mode: int
    fan: int
    setpoint: int
    raw: bytes


@dataclasses.dataclass(frozen=True)
class FloorHeating:
    index: int  # floor of the panel, from 0
    power: bool
    mode: int  # 1 is the only mode seen; its meaning is not verified
    setpoint: int  # °C of the normal mode
    raw: bytes


@dataclasses.dataclass(frozen=True)
class PanelControlReply:
    kind: int  # a PanelControl, or a kind we do not know: panels broadcast those too
    value: int
    number: int  # floor heating: floor index + 1


def parse_channel_levels(payload: bytes) -> tuple[int, ...]:
    """Level of every channel, channel 1 first (READ_CHANNELS_REPLY)."""
    if not payload:
        raise PayloadError("channel levels reply is empty")
    count, *levels = payload
    if count != len(levels):
        raise PayloadError(f"channel levels reply counts {count} channels, carries {len(levels)}")
    return tuple(levels)


def parse_channel_control_reply(payload: bytes) -> ChannelControlReply:
    """Channel, success and level of a CHANNEL_CONTROL_REPLY."""
    channel, flag, level = _take(payload, CONTROL_REPLY_SIZE, "channel control reply")
    return ChannelControlReply(channel=channel, success=flag == CONTROL_SUCCESS, level=level)


def build_channel_control(channel: int, level: int) -> bytes:
    """CHANNEL_CONTROL payload: channel, level, zero ramp time."""
    if not LEVEL_MIN <= level <= LEVEL_MAX:
        raise PayloadError(f"level {level} is outside {LEVEL_MIN}..{LEVEL_MAX}")
    return bytes([channel, level]) + CONTROL_TIME


def parse_remark(payload: bytes) -> str:
    """Name in a 20-byte remark field (DISCOVERY_REPLY), trailing padding dropped."""
    field = _take(payload, REMARK_SIZE, "remark")
    try:
        return field.rstrip(REMARK_PADDING).decode(REMARK_ENCODING)
    except UnicodeDecodeError as error:
        raise PayloadError(f"remark {field.hex()} is not {REMARK_ENCODING}") from error


def parse_channel_remark(payload: bytes) -> ChannelRemark:
    """Channel and name of a READ_CHANNEL_REMARK_REPLY."""
    (channel,) = _take(payload, CHANNEL_SIZE, "channel remark")
    return ChannelRemark(channel=channel, name=parse_remark(payload[CHANNEL_SIZE:]))


def build_read_channel_remark(channel: int) -> bytes:
    return bytes([channel])


def parse_temperature(payload: bytes) -> Temperature:
    """Channel and float degrees of a READ_TEMPERATURE_REPLY; whole degrees are not used."""
    fields = _take(payload, TEMPERATURE_REPLY.size, "temperature reply")
    channel, _whole_degrees, celsius = TEMPERATURE_REPLY.unpack(fields)
    return Temperature(channel=channel, celsius=celsius)


def build_read_temperature(channel: int) -> bytes:
    return bytes([channel])


def parse_dry_contact(payload: bytes) -> DryContact:
    """Zone and state of a READ_DRY_CONTACT_REPLY."""
    lead, zone, state = _take(payload, DRY_CONTACT_SIZE, "dry contact reply")
    if lead != DRY_CONTACT_LEAD:
        raise PayloadError(f"dry contact reply starts with {lead}, not {DRY_CONTACT_LEAD}")
    if state not in (FLAG_OFF, FLAG_ON):
        raise PayloadError(f"dry contact state {state} is neither {FLAG_OFF} nor {FLAG_ON}")
    return DryContact(zone=zone, on=state == FLAG_ON)


def build_read_dry_contact(zone: int) -> bytes:
    return bytes([DRY_CONTACT_LEAD, zone])


def parse_curtain_status(payload: bytes) -> CurtainStatus:
    """Number and state of a READ_CURTAIN_REPLY; the trailing bytes are ignored."""
    number, state = _take(payload, CURTAIN_STATUS_SIZE, "curtain status")
    return CurtainStatus(number=number, state=state)


def build_read_curtain(number: int) -> bytes:
    return bytes([number])


def build_curtain_control(number: int, action: CurtainAction) -> bytes:
    if action not in CurtainAction:
        raise PayloadError(f"curtain action {action!r} is not a CurtainAction")
    return bytes([number, action])


def parse_ac_status(payload: bytes) -> AcStatus:
    """AC status block (READ_AC_REPLY, AC_CONTROL_REPLY)."""
    (number, _units, room, cool, heat, auto, dry, state, power, mode, fan,
     setpoint, _sweep) = _take(payload, AC_BLOCK_SIZE, "AC status")
    if power not in (FLAG_OFF, FLAG_ON):
        raise PayloadError(f"AC power byte {power} is neither {FLAG_OFF} nor {FLAG_ON}")
    return AcStatus(
        number=number, room=room, cool_setpoint=cool, heat_setpoint=heat,
        auto_setpoint=auto, dry_setpoint=dry, state=state, power=power == FLAG_ON, mode=mode,
        fan=fan, setpoint=setpoint, raw=payload)


def build_read_ac(number: int) -> bytes:
    return bytes([number])


def build_ac_control(status: AcStatus, *, power: bool | None = None, mode: int | None = None,
                     fan: int | None = None, setpoint: int | None = None) -> bytes:
    """AC_CONTROL payload: the device's last block with only the given values changed. A setpoint is
    also written to the own setpoint of the resulting mode; a mode without one takes that setpoint."""
    block = bytearray(_take(status.raw, AC_BLOCK_SIZE, "AC status"))
    if power is not None:
        block[AC_POWER] = FLAG_ON if power else FLAG_OFF
    if mode is not None:
        new_mode = _ac_mode(mode)
        block[AC_MODE] = new_mode.value
        if setpoint is None and new_mode in AC_MODE_SETPOINTS:
            block[AC_SETPOINT] = block[AC_MODE_SETPOINTS[new_mode]]
    if fan is not None:
        if fan not in AcFan:
            raise PayloadError(f"AC fan {fan!r} is not an AcFan")
        block[AC_FAN] = AcFan(fan).value
    if setpoint is not None:
        if not BYTE_MIN <= setpoint <= BYTE_MAX:
            raise PayloadError(f"AC setpoint {setpoint} does not fit a byte")
        block[AC_SETPOINT] = setpoint
        own = AC_MODE_SETPOINTS.get(_ac_mode(block[AC_MODE]))
        if own is not None:
            block[own] = setpoint
    return bytes(block)


def _ac_mode(mode):
    """The AcMode of a mode byte; PayloadError for a byte outside the table."""
    if mode not in AcMode:
        raise PayloadError(f"AC mode {mode!r} is not an AcMode")
    return AcMode(mode)


def parse_floor_heating_reply(payload: bytes) -> FloorHeating:
    """Floor heating block of a READ_FLOOR_HEATING_REPLY: unit, a byte of unknown meaning, the values."""
    unit, _unknown, *values = _take(payload, FLOOR_BLOCK_SIZE, "floor heating reply")
    return _floor_heating(unit, values, payload)


def parse_floor_heating_status(payload: bytes) -> FloorHeating:
    """Floor heating block of a FLOOR_HEATING_STATUS: success flag, unit, the values."""
    flag, unit, *values = _take(payload, FLOOR_BLOCK_SIZE, "floor heating status")
    if flag != CONTROL_SUCCESS:
        raise PayloadError(f"floor heating status starts with {flag:#04x}, not {CONTROL_SUCCESS:#04x}")
    return _floor_heating(unit, values, payload)


def _floor_heating(unit, values, payload):
    """Power, mode, setpoint, six bytes not decoded (three more setpoints and three unknown), floor index."""
    power, mode, setpoint, *_not_decoded, index = values
    if unit != CELSIUS:
        raise PayloadError(f"floor heating unit byte {unit} is not {CELSIUS} (°C)")
    if power not in (FLAG_OFF, FLAG_ON):
        raise PayloadError(f"floor heating power byte {power} is neither {FLAG_OFF} nor {FLAG_ON}")
    return FloorHeating(index=index, power=power == FLAG_ON, mode=mode, setpoint=setpoint, raw=payload)


def build_read_floor_heating(index: int) -> bytes:
    return bytes([index])


def build_panel_control(kind: PanelControl, value: int, number: int) -> bytes:
    """PANEL_CONTROL payload as the button modules send it: kind, value, number, the tail."""
    if kind not in PanelControl:
        raise PayloadError(f"panel control kind {kind!r} is not a PanelControl")
    return bytes([kind, value, number]) + PANEL_CONTROL_TAIL


def parse_panel_control_reply(payload: bytes) -> PanelControlReply:
    """Kind, value and number of a PANEL_CONTROL_REPLY; the kind stays a number, known or not."""
    kind, value, number = _take(payload, PANEL_CONTROL_SIZE, "panel control reply")
    return PanelControlReply(kind=kind, value=value, number=number)


def _take(payload: bytes, size: int, operation: str) -> bytes:
    """First `size` bytes of a payload; PayloadError if it is shorter."""
    if len(payload) < size:
        raise PayloadError(f"{operation} needs {size} bytes, got {len(payload)}: {payload.hex()}")
    return payload[:size]
