"""The bus core on asyncio UDP: datagrams and time go in as events, effects are executed."""
import asyncio
import dataclasses
import itertools
import logging
import socket
from collections.abc import Callable

from ..bus import (
    CommandSettled, Config, DeviceChanged, MoveCurtain, PumpReported, Received, Rejected,
    ScanRequested, Send, SetAc, SetFloorPower, SetFloorSetpoint, SetLevel, State, Tick,
    UnknownDevice, pump_conflict, pump_mode, step,
)
from ..protocol import CurtainAction, FrameError, decode, encode

_LOGGER = logging.getLogger(__name__)

SOCKET_OPTION_ON = 1  # setsockopt value that switches a boolean option on

Address = tuple[int, int]  # subnet and device number


@dataclasses.dataclass(frozen=True, kw_only=True)
class LinkSettings:
    """What the link needs; every value comes from the configuration."""

    listen_host: str  # IP we listen on; the gateway broadcasts every bus telegram
    listen_port: int  # UDP port we listen and send from; 6000 on the real bus
    gateway_port: int  # UDP port the gateway listens on; 6000 on the real bus
    own_address: Address  # our address on the bus
    own_type: int  # type code we send as
    send_pause: float  # seconds between two of our sends, at least
    reply_timeout: float  # seconds of silence after which a request counts as unanswered
    reconcile_interval: float  # seconds between two rounds of state reads
    silence_limit: float  # a device heard this recently stays available when a read gets no reply
    tick: float  # seconds between two Tick events
    gateway_silence: float  # seconds of silence after which the gateway is forgotten
    scans: int  # discovery requests once a gateway is known
    scan_gap: float  # seconds between two discovery requests
    pinned_gateway: str | None = None  # the gateway the user confirmed; None only while searching for one
    control_allowed: bool = False  # commands are refused unless the user allowed them
    protected_channels: frozenset[tuple[Address, int]] = frozenset()  # (address, channel), never commanded
    floor_heating: frozenset[tuple[Address, int]] = frozenset()  # (panel address, floor index) that exist
    ac_setpoint_range: tuple[int, int] | None = None  # °C, lowest and highest a mode change may bring with it
    pump_relay: tuple[Address, int] | None = None  # (address, channel) of the heat pump's changeover; None: no guard
    guarded_acs: frozenset[Address] = frozenset()  # AC controllers put back into the pump's mode by the core
    guard_pause: float = Config.guard_pause  # seconds between two corrections of one unit


def choose_gateway(current: str | None, last_heard: float | None, source: str,
                   now: float, silence: float, pinned: str | None = None) -> str:
    """The gateway once a valid datagram came from `source` at `now`: the pinned one if any,
    else the current one while it was heard within `silence` seconds, else the source."""
    if pinned is not None:
        return pinned
    if current is not None and now - last_heard < silence:
        return current
    return source


class BusLink:
    """Runs the `bus` core on the network: one socket, one clock, no bus decisions."""

    def __init__(self, settings: LinkSettings, on_device_changed: Callable[[Address], None]):
        self.state = State()
        self.gateway: str | None = None
        self.dropped = 0  # datagrams that were not valid Buspro frames
        self._settings = settings
        self._on_device_changed = on_device_changed
        self._config: Config | None = None  # built for the gateway once one is known
        self._pump: int | None = None  # the pump's latest word: the core hears it once a gateway is known
        self.last_heard: float | None = None
        self._gateway_known = asyncio.Event()
        self._command_ids = itertools.count()
        self._waiting: dict[str, asyncio.Future] = {}  # command id -> future of its verdict
        self._loop = None
        self._transport = None
        self._closed = None  # resolved once the socket is closed
        self._stopping = False  # tells a socket closed by `stop` from a lost one
        self._tasks = ()

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = False
        await self._open()
        self._tasks = (self._loop.create_task(self._ticks()), self._loop.create_task(self._scans()))
        for task in self._tasks:
            task.add_done_callback(_report_failure)

    async def _open(self):
        sock = _shared_socket(self._settings.listen_host, self._settings.listen_port)
        closed = self._closed = self._loop.create_future()
        closed.add_done_callback(self._on_closed)
        self._transport, _endpoint = await self._loop.create_datagram_endpoint(
            lambda: _Endpoint(self._on_datagram, closed), sock=sock)

    def _on_closed(self, closed):
        """A socket closed while the link runs is lost: it is opened again."""
        if self._stopping:
            return
        _LOGGER.warning("the bus socket was lost, opening it again: %s", closed.result())
        task = self._loop.create_task(self._reopen())
        task.add_done_callback(_report_failure)
        self._tasks += (task,)

    async def _reopen(self):
        while True:
            try:
                return await self._open()
            except OSError:
                _LOGGER.exception("the bus socket cannot be opened, next try in %s s",
                                  self._settings.gateway_silence)
            await asyncio.sleep(self._settings.gateway_silence)

    async def stop(self) -> None:
        """Ends the link's tasks, cancels the commands still waiting, closes the socket."""
        self._stopping = True
        for task in self._tasks:
            task.cancel()
        for future in self._waiting.values():
            future.cancel()
        self._transport.close()
        await self._closed

    async def set_level(self, address: Address, channel: int, level: int) -> bool:
        """The device's verdict on a channel level; the core's refusals propagate unchanged."""
        return await self._command(SetLevel, address, channel=channel, level=level)

    async def move_curtain(self, address: Address, number: int, action: CurtainAction) -> bool:
        """The device's verdict on a curtain move; the core's refusals propagate unchanged."""
        return await self._command(MoveCurtain, address, number=number, action=action)

    async def set_floor_power(self, address: Address, index: int, on: bool) -> bool:
        """The panel's verdict on switching one of its floor heatings; the core's refusals propagate unchanged."""
        return await self._command(SetFloorPower, address, index=index, on=on)

    async def set_floor_setpoint(self, address: Address, index: int, degrees: int) -> bool:
        """The panel's verdict on a floor heating setpoint; the core's refusals propagate unchanged."""
        return await self._command(SetFloorSetpoint, address, index=index, degrees=degrees)

    async def set_ac(self, address: Address, number: int, *, power: bool | None = None,
                     mode: int | None = None, fan: int | None = None, setpoint: int | None = None) -> bool:
        """The controller's verdict on changing an AC unit; the core's refusals propagate unchanged."""
        return await self._command(
            SetAc, address, number=number, power=power, mode=mode, fan=fan, setpoint=setpoint)

    def report_pump(self, mode: int | None) -> None:
        """The heat pump's own word, a mode byte of the AC block or None; kept for the core until it runs."""
        self._pump = mode
        if self._config is not None:
            self._post(PumpReported(self._loop.time(), mode))

    @property
    def pump_mode(self) -> int | None:
        """The heat pump's mode in force, a mode byte of the AC block; None while it is unknown."""
        return None if self._config is None else pump_mode(self.state, self._config)

    @property
    def pump_conflict(self) -> bool:
        """Whether the heat pump's own word and its changeover relay disagree."""
        return self._config is not None and pump_conflict(self.state, self._config)

    async def _command(self, command, address, **fields):
        if self.gateway is None:
            raise UnknownDevice(f"{address} is not a recognized device: no gateway heard yet")
        command_id = str(next(self._command_ids))
        self._post(command(now=self._loop.time(), command_id=command_id, address=address, **fields))
        # Registered once the core took the command: it is settled in a later step at the earliest.
        future = self._waiting[command_id] = self._loop.create_future()
        return await future

    async def _ticks(self):
        await self._gateway_known.wait()
        while True:
            await asyncio.sleep(self._settings.tick)
            self._post(Tick(self._loop.time()))

    async def _scans(self):
        await self._gateway_known.wait()
        for _scan in range(self._settings.scans):
            self._post(ScanRequested(self._loop.time()))
            await asyncio.sleep(self._settings.scan_gap)

    def _on_datagram(self, data, source):
        try:
            telegram = decode(data)
        except FrameError as error:
            self.dropped += 1
            _LOGGER.debug("dropped a datagram from %s: %s", source, error)
            return
        if telegram.source == self._settings.own_address:
            return  # a configuration tool on the LAN, not the bus: it must not become the gateway
        now = self._loop.time()
        gateway = choose_gateway(
            self.gateway, self.last_heard, source, now, self._settings.gateway_silence,
            self._settings.pinned_gateway)
        if source != gateway:
            return
        if gateway != self.gateway:
            _LOGGER.info("bus gateway is %s", gateway)
            self.gateway, self._config = gateway, self._config_for(gateway)
            self._gateway_known.set()
            self._post(PumpReported(now, self._pump))  # reported while there was no core to hear it
        self.last_heard = now
        self._post(Received(now, telegram))

    def _config_for(self, gateway):
        settings = self._settings
        return Config(
            own_address=settings.own_address, own_type=settings.own_type,
            sender_ip=_route_ip(gateway, settings.gateway_port),
            send_pause=settings.send_pause, reply_timeout=settings.reply_timeout,
            reconcile_interval=settings.reconcile_interval, silence_limit=settings.silence_limit,
            control_allowed=settings.control_allowed, protected_channels=settings.protected_channels,
            floor_heating=settings.floor_heating, ac_setpoint_range=settings.ac_setpoint_range,
            pump_relay=settings.pump_relay, guarded_acs=settings.guarded_acs, guard_pause=settings.guard_pause)

    def _post(self, event):
        """One event through the core; the new state is in place before any effect runs."""
        self.state, effects = step(self.state, event, self._config)
        for effect in effects:
            if isinstance(effect, Send):
                if self._transport.is_closing():  # lost and not open again yet: the core repeats what gets no reply
                    _LOGGER.debug("no socket, not sent: %s", effect.telegram)
                    continue
                self._transport.sendto(
                    encode(effect.telegram), (self.gateway, self._settings.gateway_port))
            elif isinstance(effect, DeviceChanged):
                try:
                    self._on_device_changed(effect.address)
                except Exception:  # the listener's fault, whatever it is: the bus goes on
                    _LOGGER.exception("a listener failed on a change of %s", effect.address)
            elif isinstance(effect, CommandSettled):
                future = self._waiting.pop(effect.command_id)
                if not future.cancelled():  # the caller may have stopped waiting
                    future.set_result(effect.ok)
            elif isinstance(effect, Rejected):
                _LOGGER.warning("rejected a telegram: %s (%s)", effect.reason, effect.telegram)
            else:
                raise TypeError(f"not an effect of the bus core: {effect!r}")


class _Endpoint(asyncio.DatagramProtocol):
    """Hands every datagram to the link; `closed` resolves once the socket is closed."""

    def __init__(self, on_datagram, closed):
        self._on_datagram, self._closed = on_datagram, closed

    def datagram_received(self, data, addr):
        host, _port = addr
        self._on_datagram(data, host)

    def error_received(self, error):
        _LOGGER.warning("the bus socket reported an error: %s", error)

    def connection_lost(self, error):
        self._closed.set_result(error)


def _shared_socket(host, port):
    """A UDP socket bound to (host, port) that other listeners of the port can share."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, SOCKET_OPTION_ON)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, SOCKET_OPTION_ON)
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    return sock


def _route_ip(gateway, port):
    """Our IPv4 address on the route to the gateway, packed; connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((gateway, port))
        host, _port = probe.getsockname()
    return socket.inet_aton(host)


def _report_failure(task):
    """Re-raises what ended a task of the link, so the event loop reports it now, not at exit."""
    if not task.cancelled():
        task.result()
