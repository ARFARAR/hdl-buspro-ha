"""Which Home Assistant entities the bus state stands for, and what each of them shows.

Pure: no Home Assistant, no I/O, no clock. A spec appears once its device reported the data and stays while
the device is in the state; its `unique_id` never changes, Home Assistant keys history by it. The channels of
a room controller (RCU) get entities only as the caller lists them: some of its relays drive curtains in
pairs that must never be on together, and the bus does not tell which.
"""
import dataclasses
import enum
from collections.abc import Mapping

from ..bus import Device, DeviceKind, State
from ..protocol import AcFan, AcMode, AcStatus, FloorHeating

Address = tuple[int, int]  # subnet and device number

FIRST_CHANNEL = 1  # channels are numbered from 1 on the bus; levels hold channel 1 first
LEVEL_OFF = 0  # a channel is on when its level is above this
SENSOR_PART = 0  # a device carries one temperature: its sensor is part 0


class Platform(enum.Enum):
    """Home Assistant platform of an entity; the value is the platform's name."""

    SENSOR = "sensor"
    BINARY_SENSOR = "binary_sensor"
    SWITCH = "switch"
    SELECT = "select"
    LIGHT = "light"
    COVER = "cover"
    CLIMATE = "climate"


# Kinds whose channel levels stand for entities, and the platform of each channel.
CHANNEL_PLATFORMS = {
    DeviceKind.RELAY: Platform.SWITCH,
    DeviceKind.DIMMER: Platform.LIGHT,
    DeviceKind.RCU: Platform.BINARY_SENSOR,  # only a channel the caller lists, which may name another platform
}


LEVEL_PLATFORMS = (Platform.SWITCH, Platform.LIGHT, Platform.SELECT)  # platforms that always show a channel level


@dataclasses.dataclass(frozen=True)
class Spec:
    """One entity: its platform, its stable id, and the part of its device it shows."""

    platform: Platform
    unique_id: str
    address: Address
    part: int  # channel, curtain, AC or zone number; SENSOR_PART for a temperature
    name: str | None  # the channel's name from the bus, if it has one


UNNAMED = "/"  # what HDL devices report as the name of a channel nobody named


class AcActivity(enum.Enum):
    """High half of an AC block's state byte: what the controller does now. Matched on a live
    bus with what the units were seen doing."""

    COOLING = 0
    HEATING = 1
    IDLE = 2  # at the setpoint, or the fan mode
    OFF = 3


ACTIVITY_SHIFT = 4  # the activity is the high half of the state byte
SPEED_MASK = 0x0F  # the fan speed running now is the low half: an AcFan value, 0 while the fan stands
FAN_STOPPED = 0


@dataclasses.dataclass(frozen=True)
class ClimateView:
    on: bool
    mode: AcMode
    fan: AcFan
    activity: AcActivity | None  # None for a state byte outside the table
    running: AcFan | None  # the fan speed running now, None while the fan stands or is unknown
    current: int  # room temperature, °C
    target: int  # the current setpoint, °C


@dataclasses.dataclass(frozen=True)
class FloorWiring:
    """What a panel's floor heating block does not say: where its probe and its relay are."""

    probe: Address  # the device whose temperature is the floor's
    relay: tuple[Address, int]  # device and channel the panel switches for the floor


@dataclasses.dataclass(frozen=True)
class FloorView:
    on: bool
    target: int  # setpoint of the normal mode, °C
    current: float | None  # the probe's temperature, °C; None until the probe reported one
    heating: bool | None  # the relay is on; None until its level is known


def specs(state: State, channels: Mapping[tuple[Address, int], Platform]) -> tuple[Spec, ...]:
    """Every entity the state stands for, by address, then platform name, then part; `channels` says
    which (address, channel) of the room controllers are shown, and as what."""
    found = (
        Spec(platform, _unique_id(device.address, platform, part), device.address, part, name)
        for device in state.devices.values()
        for platform, part, name in _entities(device, channels))
    return tuple(sorted(found, key=lambda spec: (spec.address, spec.platform.value, spec.part)))


def reading(spec: Spec, state: State):
    """What the entity shows now; KeyError if its device left the state."""
    device = state.devices[spec.address]
    if spec.platform in LEVEL_PLATFORMS or CHANNEL_PLATFORMS.get(device.kind) is spec.platform:
        level = device.levels[spec.part - FIRST_CHANNEL]
        return level if spec.platform is Platform.LIGHT else level > LEVEL_OFF
    if spec.platform is Platform.BINARY_SENSOR:
        return device.contacts[spec.part]
    if spec.platform is Platform.SENSOR:
        return device.temperature
    if spec.platform is Platform.COVER:
        return device.curtains[spec.part]  # raw state byte: its meaning is not verified
    if spec.platform is Platform.CLIMATE:
        return device.floors[spec.part] if is_floor(spec, state) else device.ac
    raise ValueError(f"{spec.unique_id}: {spec.platform} is not a platform of a {device.kind}")


def available(spec: Spec, state: State) -> bool:
    return state.devices[spec.address].available


def is_floor(spec: Spec, state: State) -> bool:
    """A CLIMATE spec of a panel stands for one of its floor heatings, any other for an AC."""
    return spec.platform is Platform.CLIMATE and state.devices[spec.address].kind is DeviceKind.PANEL


def climate_view(status: AcStatus) -> ClimateView:
    """The AC status block as Home Assistant shows it; ValueError on a mode or fan outside the table."""
    activity, speed = status.state >> ACTIVITY_SHIFT, status.state & SPEED_MASK
    known = activity in AcActivity and speed in AcFan
    return ClimateView(on=status.power, mode=AcMode(status.mode), fan=AcFan(status.fan),
                       activity=AcActivity(activity) if known else None,
                       running=AcFan(speed) if known and speed != FAN_STOPPED else None,
                       current=status.room, target=status.setpoint)


def floor_view(floor: FloorHeating, state: State, wiring: FloorWiring) -> FloorView:
    """A floor heating as Home Assistant shows it: the panel's block, the probe's temperature,
    and whether the panel has the relay on."""
    probe = state.devices.get(wiring.probe)
    relay_address, channel = wiring.relay
    relay = state.devices.get(relay_address)
    levels = None if relay is None else relay.levels
    heating = (levels[channel - FIRST_CHANNEL] > LEVEL_OFF
               if levels is not None and FIRST_CHANNEL <= channel < FIRST_CHANNEL + len(levels) else None)
    return FloorView(on=floor.power, target=floor.setpoint,
                     current=None if probe is None else probe.temperature, heating=heating)


def _name(bus_name):
    """The channel's name, or None when the bus has none or only the unnamed placeholder."""
    return None if bus_name in (None, "", UNNAMED) else bus_name


def _unique_id(address, platform, part):
    subnet, number = address
    return f"{subnet}.{number}-{platform.value}-{part}"


def _entities(device: Device, channels):
    """(platform, part, name) of every entity one device stands for, once it reported the data."""
    found = []
    if device.kind is not DeviceKind.RCU:  # the RCU's binary sensors are its shown channels
        found += [(Platform.BINARY_SENSOR, zone, None) for zone in device.contacts]
    if device.temperature is not None:
        found.append((Platform.SENSOR, SENSOR_PART, None))
    if device.kind is DeviceKind.CURTAIN:
        found += [(Platform.COVER, number, None) for number in device.curtains]
    if device.kind is DeviceKind.AC and device.ac is not None:
        found.append((Platform.CLIMATE, device.ac.number, None))
    if device.kind is DeviceKind.PANEL:
        found += [(Platform.CLIMATE, index, None) for index in device.floors]
    if device.kind in CHANNEL_PLATFORMS and device.levels is not None:
        platforms = dict.fromkeys(
            range(FIRST_CHANNEL, FIRST_CHANNEL + len(device.levels)), CHANNEL_PLATFORMS[device.kind])
        if device.kind is DeviceKind.RCU:
            platforms = {channel: channels[device.address, channel]
                         for channel in platforms if (device.address, channel) in channels}
        found += [(platform, channel, _name(device.channel_names.get(channel)))
                  for channel, platform in platforms.items()]
    return found
