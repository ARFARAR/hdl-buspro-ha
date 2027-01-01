"""HDL Buspro in Home Assistant: one link to the gateway the user confirmed, entities from the catalog.

What is special about the house (which channels of a room controller are what, floor heatings, the heat pump)
is the profile in the entry's options; without it nothing of a room controller is shown. Commands are refused
until the user allows them there.
"""
import dataclasses
import datetime
import logging
import socket
from collections.abc import Callable

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval

from . import catalog
from .bus import Device
from .const import (
    BUS_PORT, CONF_CONTROL, CONF_GATEWAY, CONF_PROFILE, CONTROL_DEFAULT, DOMAIN, GATEWAY_SILENCE, GUARD_PAUSE,
    HEAT_PUMP_MODES, LISTEN_HOST, OWN_ADDRESS, OWN_TYPE, PUMP_CONFLICT_NOTIFICATION, PUMP_STATES,
    RECONCILE_INTERVAL, REPLY_TIMEOUT, SCAN_GAP, SCANS, SEND_PAUSE, SILENCE_LIMIT, TICK, WATCH_SECONDS,
)
from .link import BusLink, LinkSettings
from .profile import Profile, ProfileError, parse_profile

_LOGGER = logging.getLogger(__name__)

Address = tuple[int, int]  # subnet and device number

PLATFORMS = [Platform(platform.value) for platform in catalog.Platform]


class Listeners:
    """Who is told that the bus state changed: platforms (new specs may be there) and entities (by device)."""

    def __init__(self) -> None:
        self._platforms: list[Callable[[], None]] = []
        self._devices: dict[Address, list[Callable[[], None]]] = {}

    def on_state(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` on every change of any device; returns the unsubscribe."""
        self._platforms.append(listener)
        return lambda: self._platforms.remove(listener)

    def on_device(self, address: Address, listener: Callable[[], None]) -> Callable[[], None]:
        """Calls `listener` on every change of one device; returns the unsubscribe."""
        listeners = self._devices.setdefault(address, [])
        listeners.append(listener)
        return lambda: listeners.remove(listener)

    def device_changed(self, address: Address) -> None:
        for listener in (*self._platforms, *self._devices.get(address, ())):
            listener()

    def every_device(self) -> None:
        for listeners in tuple(self._devices.values()):
            for listener in tuple(listeners):
                listener()


@dataclasses.dataclass(frozen=True)
class HdlBusData:
    """What the platforms of a loaded entry share."""

    link: BusLink
    listeners: Listeners
    profile: Profile


type HdlBusConfigEntry = ConfigEntry[HdlBusData]


def link_settings(pinned_gateway: str | None, profile: Profile, control_allowed: bool) -> LinkSettings:
    """The link's settings: the confirmed gateway, or None for the search during setup, and the user's options."""
    return LinkSettings(
        listen_host=LISTEN_HOST, listen_port=BUS_PORT, gateway_port=BUS_PORT,
        own_address=OWN_ADDRESS, own_type=OWN_TYPE, send_pause=SEND_PAUSE,
        reply_timeout=REPLY_TIMEOUT, reconcile_interval=RECONCILE_INTERVAL,
        silence_limit=SILENCE_LIMIT, tick=TICK, gateway_silence=GATEWAY_SILENCE,
        scans=SCANS, scan_gap=SCAN_GAP, pinned_gateway=pinned_gateway,
        control_allowed=control_allowed, protected_channels=profile.protected,
        floor_heating=frozenset(profile.floors), ac_setpoint_range=profile.ac_range,
        pump_relay=profile.pump_relay, guarded_acs=profile.guarded, guard_pause=GUARD_PAUSE)


def device_identifier(address: Address) -> str:
    """Identifier of the Home Assistant device of a bus device: "<subnet>.<device>"."""
    subnet, number = address
    return f"{subnet}.{number}"


async def async_setup_entry(hass: HomeAssistant, entry: HdlBusConfigEntry) -> bool:
    gateway = entry.data[CONF_GATEWAY]
    try:
        profile = parse_profile(entry.options.get(CONF_PROFILE))
    except ProfileError as error:  # never the default instead: it would drop the channels the user protected
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="bad_profile",
            translation_placeholders={"error": str(error)}) from error
    listeners = Listeners()
    conflict_shown = False
    unrecognized_told: set[Address] = set()

    @callback
    def show_conflict() -> None:
        """Keeps one notification while the heat pump's own word and its relay disagree."""
        nonlocal conflict_shown
        if link.pump_conflict == conflict_shown:
            return
        conflict_shown = link.pump_conflict
        if conflict_shown:
            _notify_conflict(hass, link.pump_mode)
        else:
            persistent_notification.async_dismiss(hass, PUMP_CONFLICT_NOTIFICATION)

    @callback
    def device_changed(address: Address) -> None:
        _rename_device(hass, entry, link.state.devices[address])
        show_conflict()
        listeners.device_changed(address)

    @callback
    def pump_reported(state: State | None) -> None:
        """The pump's entity told its mode, or tells none; the modes the AC units offer follow it."""
        link.report_pump(None if state is None else PUMP_STATES.get(state.state))
        show_conflict()
        listeners.every_device()

    @callback
    def pump_changed(event: Event[EventStateChangedData]) -> None:
        pump_reported(event.data["new_state"])

    link = BusLink(
        link_settings(gateway, profile, entry.options.get(CONF_CONTROL, CONTROL_DEFAULT)), device_changed)
    try:
        _check_route(gateway)
        await link.start()
    except OSError as error:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_listen",
            translation_placeholders={"gateway": gateway, "port": str(BUS_PORT), "error": str(error)},
        ) from error
    entry.runtime_data = HdlBusData(link, listeners, profile)

    @callback
    def watch(_now: datetime.datetime) -> None:
        """Every entity writes its state again: availability follows the gateway's silence. A device of a
        type we do not know is logged once."""
        listeners.every_device()
        for address, type_code in link.state.unrecognized.items():
            if address not in unrecognized_told:
                unrecognized_told.add(address)
                _LOGGER.warning(
                    "bus device %s has the unknown type code 0x%04X and is not shown; please report the code "
                    "and the model on its label to the integration's issue tracker",
                    device_identifier(address), type_code)

    entry.async_on_unload(
        async_track_time_interval(hass, watch, datetime.timedelta(seconds=WATCH_SECONDS)))
    if profile.pump_entity is not None:
        entry.async_on_unload(async_track_state_change_event(hass, profile.pump_entity, pump_changed))
        entry.async_on_unload(lambda: persistent_notification.async_dismiss(hass, PUMP_CONFLICT_NOTIFICATION))
        pump_reported(hass.states.get(profile.pump_entity))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HdlBusConfigEntry) -> bool:
    # The link stops first: no bus change reaches a platform while it unloads.
    await entry.runtime_data.link.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _check_route(gateway: str) -> None:
    """Raises OSError when this host has no route to the gateway; connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((gateway, BUS_PORT))


def _notify_conflict(hass: HomeAssistant, pump_mode: int) -> None:
    """Tells the user that the relay and the pump disagree; there are two modes, so the relay's is the other."""
    heats = pump_mode == catalog.AcMode.HEAT.value
    pump, relay = HEAT_PUMP_MODES if heats else reversed(HEAT_PUMP_MODES)
    persistent_notification.async_create(
        hass,
        f"The changeover relay says {relay}, the heat pump itself reports {pump}. The heat pump's word is in "
        f"force: the AC units are kept to {pump}. Check the relay and the pump.",
        title="Heat pump mode mismatch", notification_id=PUMP_CONFLICT_NOTIFICATION)


def _rename_device(hass: HomeAssistant, entry: HdlBusConfigEntry, device: Device) -> None:
    """Gives the Home Assistant device the bus name once the bus told it: a device may be heard
    before discovery names it."""
    registry = dr.async_get(hass)
    known = registry.async_get_device_by_identifier(
        (DOMAIN, device_identifier(device.address)), entry.entry_id)
    if known is not None and device.name is not None and known.name != device.name:
        registry.async_update_device(known.id, name=device.name)
