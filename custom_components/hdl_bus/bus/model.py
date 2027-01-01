"""Values the bus core works on: configuration, state, events, effects and refusals.

Everything here is immutable. Mappings are read-only `MappingProxyType` copies:
they compare with `==` and `dict(mapping)` gives a plain dict.
"""
import dataclasses
import enum
import types
from collections.abc import Mapping

from ..protocol import AcStatus, CurtainAction, FloorHeating, Opcode, Telegram
from .kinds import DeviceKind

Address = tuple[int, int]  # subnet and device number
EMPTY = types.MappingProxyType({})  # shared read-only empty mapping; no one holds the dict behind it


class ControlForbidden(PermissionError):
    """A command the configuration does not allow; nothing was sent."""


class UnknownDevice(LookupError):
    """A command to an address that is not a recognized device; nothing was sent."""


@dataclasses.dataclass(frozen=True)
class Config:
    own_address: Address  # our address on the bus; telegrams from it are ignored
    own_type: int  # type code we send as
    sender_ip: bytes  # IPv4 address written into every telegram we send
    send_pause: float  # seconds between two of our sends, at least
    reply_timeout: float  # seconds of silence after which a request counts as unanswered
    reconcile_interval: float  # seconds between two rounds of state reads
    silence_limit: float  # a device heard this recently stays available when a read gets no reply
    control_allowed: bool = False  # commands are refused unless the user allowed them
    protected_channels: frozenset[tuple[Address, int]] = frozenset()  # (address, channel), never commanded
    floor_heating: frozenset[tuple[Address, int]] = frozenset()  # (panel address, floor index) that exist
    ac_setpoint_range: tuple[int, int] | None = None  # °C, lowest and highest a mode change may bring with it
    # (address, channel) of the heat pump's changeover: level 0 heating, any other cooling; None: no guard
    pump_relay: tuple[Address, int] | None = None
    guarded_acs: frozenset[Address] = frozenset()  # AC controllers put back into the pump's mode by the core
    # seconds between two corrections of one unit; by default two telegrams in five minutes, which floods no bus
    guard_pause: float = 300.0


class OwnCommand(enum.Enum):
    """Stands in place of a command id on a command of the core itself: no caller waits for its verdict."""

    CORRECTION = enum.auto()  # a guarded AC unit is put into the heat pump's mode


@dataclasses.dataclass(frozen=True)
class Request:
    """A telegram we mean to send; a command carries the id it is settled under, a read none."""

    target: Address
    opcode: Opcode
    payload: bytes
    command_id: str | OwnCommand | None = None


@dataclasses.dataclass(frozen=True)
class Device:
    """What the bus told us about one device."""

    address: Address
    type_code: int
    kind: DeviceKind
    name: str | None = None
    levels: tuple[int, ...] | None = None  # channel 1 first; None until the device reported them
    channel_names: Mapping[int, str] = EMPTY
    curtains: Mapping[int, int] = EMPTY  # curtain number -> state byte
    ac: AcStatus | None = None
    temperature: float | None = None
    contacts: Mapping[int, bool] = EMPTY  # zone -> closed
    floors: Mapping[int, FloorHeating] = EMPTY  # floor index -> block; only floors in `Config.floor_heating`
    available: bool = True
    unanswered: frozenset[Request] = frozenset()  # initial reads with no reply yet

    @property
    def synced(self) -> bool:
        """Settled marker: every initial read of the device was answered."""
        return not self.unanswered


@dataclasses.dataclass(frozen=True)
class State:
    devices: Mapping[Address, Device] = EMPTY
    unrecognized: Mapping[Address, int] = EMPTY  # address -> type code that is not in our table
    heard: Mapping[Address, float] = EMPTY  # address -> when the device last sent anything
    # queued commands; they go before any queued read; an AC command becomes a request when it is sent
    commands: tuple["Request | SetAc", ...] = ()
    reads: tuple[Request, ...] = ()  # queued reads, oldest first
    in_flight: Request | None = None  # the request whose reply we wait for
    sends: int = 0  # times the in-flight request was sent
    last_send: float | None = None  # when we last sent anything
    next_reconcile: float | None = None  # when the state reads are queued again; set by the first event
    pump: int | None = None  # the heat pump's own word: a mode byte of the AC block
    # unit -> its last correction: the pump's mode it was sent and when; forgotten once the pump's mode is another
    corrected: Mapping[Address, tuple[int, float]] = EMPTY


@dataclasses.dataclass(frozen=True)
class Received:
    """A telegram heard on the bus, whoever it was addressed to."""

    now: float
    telegram: Telegram


@dataclasses.dataclass(frozen=True)
class Tick:
    """Time passed; timeouts, the reconcile round and the queue are looked at."""

    now: float


@dataclasses.dataclass(frozen=True)
class ScanRequested:
    """Look for devices with a broadcast discovery."""

    now: float


@dataclasses.dataclass(frozen=True)
class SetLevel:
    now: float
    command_id: str
    address: Address
    channel: int
    level: int


@dataclasses.dataclass(frozen=True)
class MoveCurtain:
    now: float
    command_id: str
    address: Address
    number: int
    action: CurtainAction


@dataclasses.dataclass(frozen=True)
class SetFloorPower:
    now: float
    command_id: str
    address: Address
    index: int  # floor of the panel, from 0
    on: bool


@dataclasses.dataclass(frozen=True)
class SetFloorSetpoint:
    now: float
    command_id: str
    address: Address
    index: int  # floor of the panel, from 0
    degrees: int


@dataclasses.dataclass(frozen=True)
class SetAc:
    """Values of an AC unit to change; None keeps what the controller last reported."""

    now: float
    command_id: str | OwnCommand
    address: Address
    number: int  # AC number inside the controller
    power: bool | None
    mode: int | None  # mode byte of the AC block
    fan: int | None  # fan byte of the AC block
    setpoint: int | None  # °C of the mode the unit is in after the command


@dataclasses.dataclass(frozen=True)
class PumpReported:
    """The heat pump's own word about its mode, from outside the bus; None takes it away."""

    now: float
    mode: int | None  # mode byte of the AC block: heating or cooling


@dataclasses.dataclass(frozen=True)
class Send:
    """Put this telegram on the bus."""

    telegram: Telegram


@dataclasses.dataclass(frozen=True)
class DeviceChanged:
    """Something about this device changed in the state."""

    address: Address


@dataclasses.dataclass(frozen=True)
class CommandSettled:
    """A command got its answer: the device's reply, or a second silence."""

    command_id: str
    ok: bool


@dataclasses.dataclass(frozen=True)
class Rejected:
    """A telegram of a known operation whose payload does not parse; the state is untouched."""

    telegram: Telegram
    reason: str


Event = (Received | Tick | ScanRequested | SetLevel | MoveCurtain | SetFloorPower | SetFloorSetpoint | SetAc
         | PumpReported)
Effect = Send | DeviceChanged | CommandSettled | Rejected
