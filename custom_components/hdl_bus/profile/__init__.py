"""What one installation adds to the integration: the wiring the bus does not tell, as the user writes it.

Pure: a mapping goes in, an immutable `Profile` comes out. Without a profile nothing of a room controller is
shown and nothing is guarded. Anything not understood is refused with its place, never skipped: a setting
that silently does nothing could leave a relay of a curtain pair open to commands.
"""
import dataclasses
import re
import types
from collections.abc import Mapping

from ..catalog import FloorWiring, Platform

Address = tuple[int, int]  # subnet and device number
Channel = tuple[Address, int]  # a device and one of its channels
EMPTY = types.MappingProxyType({})  # shared read-only empty mapping; no one holds the dict behind it

BYTE_MAX = 255  # subnets, devices, channels and setpoints take one byte on the bus
FIRST_CHANNEL = 1  # channels are numbered from 1 on the bus
FLOOR_INDEX_MAX = BYTE_MAX - 1  # a panel command carries the floor's index + 1 in one byte
AC_RANGE = (16, 30)  # °C, the setpoints offered for an AC unit unless the profile sets others
FLOOR_RANGE = (20, 30)  # °C, the same for a floor heating; a floor covering may not stand more

ADDRESS = re.compile(r"([0-9]{1,3})\.([0-9]{1,3})")  # "<subnet>.<device>"
RELAY = re.compile(r"(.+)/([0-9]{1,3})")  # "<subnet>.<device>/<channel>"
ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")  # "<domain>.<name>", a Home Assistant entity id

WHOLE = "profile"  # names the profile itself in a message
SWITCH, INVERTED, LIGHT, SHOW, PROTECT = "switch", "inverted_switch", "light", "show", "protect"
FLOOR_RELAY, PUMP_RELAY = "floor_heating.floors", "heat_pump.relay"  # roles given outside the section `channels`
CHANNEL_KEYS = (SWITCH, INVERTED, LIGHT, SHOW, PROTECT)  # the roles a user lists under a controller
# The entity a channel of each role is shown as; None: it is not shown.
PLATFORMS = {
    SWITCH: Platform.SWITCH, INVERTED: Platform.SWITCH, LIGHT: Platform.LIGHT, SHOW: Platform.BINARY_SENSOR,
    PROTECT: None, FLOOR_RELAY: Platform.BINARY_SENSOR, PUMP_RELAY: Platform.SELECT,
}
NEVER_COMMANDED = (SHOW, PROTECT, FLOOR_RELAY)  # a floor's relay is switched by its panel


class ProfileError(ValueError):
    """A profile that cannot be used; the message names the place in it."""


@dataclasses.dataclass(frozen=True)
class Profile:
    """The wiring of one installation; the default is a house nobody described."""

    channels: Mapping[Channel, Platform] = EMPTY  # room controller channels that are shown, and as what
    inverted: frozenset[Channel] = frozenset()  # switches that are on while their relay is off
    protected: frozenset[Channel] = frozenset()  # never commanded
    floors: Mapping[tuple[Address, int], FloorWiring] = EMPTY  # (panel, floor index) -> its probe and relay
    floor_range: tuple[int, int] = FLOOR_RANGE  # °C, lowest and highest setpoint
    ac_range: tuple[int, int] = AC_RANGE  # °C, lowest and highest setpoint
    followers: frozenset[Address] = frozenset()  # AC controllers another one commands: shown only
    pump_relay: Channel | None = None  # the heat pump's heating/cooling changeover; None: no guard
    pump_entity: str | None = None  # Home Assistant entity that tells the heat pump's own mode
    guarded: frozenset[Address] = frozenset()  # AC controllers put back into the heat pump's mode


def parse_profile(data) -> Profile:
    """The profile of the mapping the user wrote, None for none; ProfileError on anything not understood."""
    sections = _fields(WHOLE, {} if data is None else data, optional=("channels", "floor_heating", "ac", "heat_pump"))
    roles: dict[Channel, str] = {}
    _read_channels(sections.get("channels", {}), roles)
    floor_heating = _fields("floor_heating", sections.get("floor_heating", {}), optional=("range", "floors"))
    floors = _read_floors(floor_heating.get("floors", []), roles)
    ac = _fields("ac", sections.get("ac", {}), optional=("range", "followers"))
    pump_relay, pump_entity, guarded = None, None, frozenset()
    if "heat_pump" in sections:
        pump = _fields("heat_pump", sections["heat_pump"], required=("relay",), optional=("entity", "guard"))
        pump_relay = _relay("heat_pump.relay", pump["relay"])
        _claim(roles, "heat_pump.relay", pump_relay, PUMP_RELAY)
        pump_entity = _entity("heat_pump.entity", pump["entity"]) if "entity" in pump else None
        guarded = _addresses("heat_pump.guard", pump.get("guard", []))
    return Profile(
        channels=types.MappingProxyType(
            {channel: PLATFORMS[role] for channel, role in roles.items() if PLATFORMS[role] is not None}),
        inverted=frozenset(channel for channel, role in roles.items() if role == INVERTED),
        protected=frozenset(channel for channel, role in roles.items() if role in NEVER_COMMANDED),
        floors=types.MappingProxyType(floors),
        floor_range=_range("floor_heating.range", floor_heating.get("range", list(FLOOR_RANGE))),
        ac_range=_range("ac.range", ac.get("range", list(AC_RANGE))),
        followers=_addresses("ac.followers", ac.get("followers", [])),
        pump_relay=pump_relay, pump_entity=pump_entity, guarded=guarded)


def _read_channels(section, roles):
    """Gives every channel listed under a room controller its role."""
    for key, lists in _mapping("channels", section).items():
        address = _address("channels", key)
        for role, numbers in _fields(f"channels.{key}", lists, optional=CHANNEL_KEYS).items():
            place = f"channels.{key}.{role}"
            for number in _list(place, numbers):
                _claim(roles, place, (address, _whole(place, number, FIRST_CHANNEL, BYTE_MAX)), role)


def _read_floors(section, roles):
    """(panel, floor index) -> wiring of every floor heating; its relay gets its role."""
    place = "floor_heating.floors"
    floors = {}
    for item in _list(place, section):
        fields = _fields(place, item, required=("panel", "index", "probe", "relay"))
        floor = _address(place, fields["panel"]), _whole(place, fields["index"], 0, FLOOR_INDEX_MAX)
        if floor in floors:
            raise ProfileError(f"{place}: floor {fields['index']} of panel {fields['panel']} is listed twice")
        relay = _relay(place, fields["relay"])
        _claim(roles, place, relay, FLOOR_RELAY)
        floors[floor] = FloorWiring(probe=_address(place, fields["probe"]), relay=relay)
    return floors


def _claim(roles, place, channel, role):
    """One role a channel: above all, a relay of a curtain pair must never be a switch as well."""
    if channel in roles:
        (subnet, number), part = channel
        raise ProfileError(f"{place}: channel {subnet}.{number}/{part} is already listed as {roles[channel]}")
    roles[channel] = role


def _mapping(place, value):
    if not isinstance(value, Mapping):
        raise ProfileError(f"{place}: {value!r} is not a mapping of keys to values")
    return value


def _fields(place, value, required=(), optional=()):
    """A mapping with all of the required keys and none but the listed ones."""
    unknown = [str(key) for key in _mapping(place, value) if key not in (*required, *optional)]
    if unknown:
        raise ProfileError(f"{place}: unknown key {', '.join(unknown)}; known: {', '.join((*required, *optional))}")
    missing = [key for key in required if key not in value]
    if missing:
        raise ProfileError(f"{place}: missing {', '.join(missing)}")
    return value


def _list(place, value):
    if not isinstance(value, list):
        raise ProfileError(f"{place}: {value!r} is not a list")
    return value


def _whole(place, value, lowest, highest):
    if type(value) is not int or not lowest <= value <= highest:  # `type`: a bool is an int too
        raise ProfileError(f"{place}: {value!r} is not a whole number from {lowest} to {highest}")
    return value


def _range(place, value):
    if len(_list(place, value)) != 2:
        raise ProfileError(f"{place}: {value!r} is not a pair [lowest, highest]")
    lowest, highest = (_whole(place, degrees, 0, BYTE_MAX) for degrees in value)
    if lowest >= highest:
        raise ProfileError(f"{place}: the lowest value {lowest} is not below the highest {highest}")
    return lowest, highest


def _address(place, value):
    """YAML reads 3.10 without quotes as the number 3.1, another device: only a text is an address."""
    match = ADDRESS.fullmatch(value) if isinstance(value, str) else None
    numbers = tuple(int(part) for part in match.groups()) if match else ()
    if not numbers or max(numbers) > BYTE_MAX:
        raise ProfileError(f'{place}: {value!r} is not an address; write subnet.device in quotes, as "3.10"')
    return numbers


def _addresses(place, value):
    return frozenset(_address(place, item) for item in _list(place, value))


def _relay(place, value):
    match = RELAY.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ProfileError(f'{place}: {value!r} is not a channel; write subnet.device/channel in quotes, as "3.10/2"')
    address, channel = match.groups()
    return _address(place, address), _whole(place, int(channel), FIRST_CHANNEL, BYTE_MAX)


def _entity(place, value):
    if not isinstance(value, str) or not ENTITY.fullmatch(value):
        raise ProfileError(f"{place}: {value!r} is not an entity id, as climate.heat_pump")
    return value
