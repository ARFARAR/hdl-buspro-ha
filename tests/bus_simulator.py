"""Simulator of the `bus` core: replay of heard datagrams and a fake bus of fake devices.

No decision of the core is taken here: the simulator only posts events to
`step`, records the effects, and lets fake devices answer what reaches them.
The API is described in the docstring of `tests/test_bus.py`.
"""
import heapq
import itertools
import struct

from hdl_bus.bus import (
    MoveCurtain, Received, ScanRequested, Send, SetAc, SetFloorPower, SetFloorSetpoint, SetLevel,
    State, Tick, step,
)
from hdl_bus.protocol import Opcode, PanelControl, Telegram, decode

REPLAY_STEP = 0.2  # seconds between replayed datagrams: the live bus carries about five a second
TICK = 0.01  # seconds between two Tick events: a fifth of the tests' send pause
REPLY_DELAY = 0.005  # seconds a fake device takes to answer: half a tick, so it lands before the next one
BROADCAST = (255, 255)  # target address every device listens to
FAKE_SENDER_IP = bytes((192, 0, 2, 32))  # the bus gateway: a documentation address (RFC 5737)
NAME_SIZE = 20  # device and channel names fill a 20-byte field
NAME_ENCODING = "cp1250"  # names on the bus are Windows-1250
NAME_PADDING = b"\x00"  # real devices pad names with NUL bytes
FIRST_CHANNEL = 1  # channels are numbered from 1 on the bus
CONTROL_SUCCESS = 0xF8  # flag of a channel control reply: the switch worked
CONTROL_REFUSED = 0xF5  # flag of a channel control reply: the device refused
CONTROL_REPLY_PAD = bytes(7)  # real channel control replies are ten bytes long
CURTAIN_REPLY_PAD = bytes(2)  # two bytes of unknown meaning end a curtain status reply
TEMPERATURE_REPLY = struct.Struct("<BBf")  # channel, whole degrees, degrees as a little-endian float
DRY_CONTACT_LEAD = 1  # first byte of every dry-contact request and reply
# Floor heating blocks as a real panel sends them.
FLOOR_READ_LEAD = bytes((0x00, 0x1B))  # unit °C and a byte of unknown meaning, in a read reply
FLOOR_ABSENT_LEAD = bytes((0x00, 0x00))  # the same two bytes when the panel does not have the floor
FLOOR_STATUS_LEAD = bytes((0xF8, 0x00))  # success flag and unit °C, in a status broadcast
FLOOR_ABSENT = (0, 0x19)  # power and setpoint the panel reports for a floor it does not have
FLOOR_MODE = 1  # the only mode byte seen
FLOOR_REST = bytes.fromhex("191919000001")  # three more setpoints and three unknown bytes
FIRST_FLOOR_NUMBER = 1  # panel commands number floors from 1, the blocks index them from 0
AC_ROOM = 2  # place of the room temperature in an AC block


def replay(datagrams, config):
    """State after every datagram is fed as `Received`, REPLAY_STEP apart; effects are discarded."""
    state = State()
    for index, datagram in enumerate(datagrams):
        state, _effects = step(state, Received(now=index * REPLAY_STEP, telegram=decode(datagram)), config)
    return state


def _name_field(name):
    return name.encode(NAME_ENCODING).ljust(NAME_SIZE, NAME_PADDING)


class FakeDevice:
    """A device on the fake bus; it ignores its first `ignore_requests` requests (None: all)."""

    def __init__(self, address, type_code, name, levels=(), channel_names=None, curtains=None,
                 ac_block=None, temperature=None, contacts=None, ignore_requests=0,
                 control_success=True, floors=None):
        self.address = address
        self.type_code = type_code
        self.name = name
        self.levels = tuple(levels)
        self.channel_names = dict(channel_names or {})
        self.curtains = dict(curtains or {})
        self.ac_block = ac_block
        self.temperature = temperature
        self.contacts = dict(contacts or {})
        self.ignore_requests = ignore_requests
        self.control_success = control_success
        self.floors = dict(floors or {})  # floor index -> (power byte, setpoint)

    def answer(self, request):
        """Replies to a telegram that reached this device, like the real devices answer."""
        if self.ignore_requests is None:
            return ()
        if self.ignore_requests:
            self.ignore_requests -= 1
            return ()
        handler = self._ANSWERS.get(request.opcode)
        return handler(self, request) if handler else ()

    def _reply(self, opcode, target, payload):
        return (Telegram(
            sender_ip=FAKE_SENDER_IP, source=self.address, device_type=self.type_code,
            opcode=opcode, target=target, payload=payload),)

    def _discovery(self, request):
        return self._reply(Opcode.DISCOVERY_REPLY, request.source, _name_field(self.name))

    def _read_channels(self, request):
        levels = tuple(self.levels)
        return self._reply(Opcode.READ_CHANNELS_REPLY, request.source, bytes((len(levels), *levels)))

    def _read_channel_remark(self, request):
        (channel,) = request.payload
        if channel not in self.channel_names:
            return ()
        payload = bytes((channel,)) + _name_field(self.channel_names[channel])
        return self._reply(Opcode.READ_CHANNEL_REMARK_REPLY, request.source, payload)

    def _channel_control(self, request):
        channel, level, *_ramp_time = request.payload
        index = channel - FIRST_CHANNEL
        levels = tuple(self.levels)
        if self.control_success:
            self.levels = levels = levels[:index] + (level,) + levels[index + 1:]
        flag = CONTROL_SUCCESS if self.control_success else CONTROL_REFUSED
        payload = bytes((channel, flag, levels[index])) + CONTROL_REPLY_PAD
        return self._reply(Opcode.CHANNEL_CONTROL_REPLY, BROADCAST, payload)

    def _read_curtain(self, request):
        (number,) = request.payload
        if number not in self.curtains:
            return ()
        payload = bytes((number, self.curtains[number])) + CURTAIN_REPLY_PAD
        return self._reply(Opcode.READ_CURTAIN_REPLY, request.source, payload)

    def _curtain_control(self, request):
        number, action = request.payload
        self.curtains[number] = action
        return self._reply(Opcode.CURTAIN_CONTROL_REPLY, request.source, bytes((number, action)))

    def _read_temperature(self, request):
        (channel,) = request.payload
        if self.temperature is None:
            return ()
        payload = TEMPERATURE_REPLY.pack(channel, int(self.temperature), self.temperature)
        return self._reply(Opcode.READ_TEMPERATURE_REPLY, request.source, payload)

    def _read_dry_contact(self, request):
        _lead, zone = request.payload
        if zone not in self.contacts:
            return ()
        payload = bytes((DRY_CONTACT_LEAD, zone, self.contacts[zone]))
        return self._reply(Opcode.READ_DRY_CONTACT_REPLY, request.source, payload)

    def _read_ac(self, request):
        if self.ac_block is None:
            return ()
        return self._reply(Opcode.READ_AC_REPLY, request.source, self.ac_block)

    def _ac_control(self, request):
        """Like a real controller: the commanded block broadcast back, then its own block, which
        keeps the room temperature it measures."""
        if self.ac_block is None:
            return ()
        block = request.payload
        self.ac_block = block[:AC_ROOM] + self.ac_block[AC_ROOM:AC_ROOM + 1] + block[AC_ROOM + 1:]
        return (self._reply(Opcode.AC_CONTROL_REPLY, BROADCAST, block)
                + self._reply(Opcode.AC_CONTROL_REPLY, BROADCAST, self.ac_block))

    def _floor_block(self, lead, index):
        power, setpoint = self.floors.get(index, FLOOR_ABSENT)
        return lead + bytes((power, FLOOR_MODE, setpoint)) + FLOOR_REST + bytes((index,))

    def _read_floor_heating(self, request):
        (index,) = request.payload
        lead = FLOOR_READ_LEAD if index in self.floors else FLOOR_ABSENT_LEAD
        return self._reply(Opcode.READ_FLOOR_HEATING_REPLY, request.source, self._floor_block(lead, index))

    def _panel_control(self, request):
        """Like a real panel: the change broadcast as a panel control reply, then the floor's status."""
        kind, value, number, *_tail = request.payload
        index = number - FIRST_FLOOR_NUMBER
        if index not in self.floors:
            return ()
        power, setpoint = self.floors[index]
        changed = {PanelControl.FLOOR_POWER: (value, setpoint), PanelControl.FLOOR_SETPOINT: (power, value)}
        if kind not in changed:
            return ()
        self.floors[index] = changed[kind]
        return (self._reply(Opcode.PANEL_CONTROL_REPLY, BROADCAST, bytes((kind, value, number)))
                + self._reply(Opcode.FLOOR_HEATING_STATUS, BROADCAST,
                              self._floor_block(FLOOR_STATUS_LEAD, index)))

    _ANSWERS = {
        Opcode.DISCOVERY: _discovery,
        Opcode.READ_CHANNELS: _read_channels,
        Opcode.READ_CHANNEL_REMARK: _read_channel_remark,
        Opcode.CHANNEL_CONTROL: _channel_control,
        Opcode.READ_CURTAIN: _read_curtain,
        Opcode.CURTAIN_CONTROL: _curtain_control,
        Opcode.READ_TEMPERATURE: _read_temperature,
        Opcode.READ_DRY_CONTACT: _read_dry_contact,
        Opcode.READ_AC: _read_ac,
        Opcode.AC_CONTROL: _ac_control,
        Opcode.READ_FLOOR_HEATING: _read_floor_heating,
        Opcode.PANEL_CONTROL: _panel_control,
    }


class Simulator:
    """The core on a fake bus: events go through `step`, every Send reaches the fake devices."""

    def __init__(self, config, devices):
        self.config = config
        self.devices = list(devices)
        self.state = State()
        self.now = 0.0
        self.sent = []
        self.effects = []
        self._replies = []  # heap of (due time, arrival order, telegram)
        self._order = itertools.count()

    def scan(self):
        self._post(ScanRequested(now=self.now))

    def set_level(self, command_id, address, channel, level):
        self._post(SetLevel(
            now=self.now, command_id=command_id, address=address, channel=channel, level=level))

    def move_curtain(self, command_id, address, number, action):
        self._post(MoveCurtain(
            now=self.now, command_id=command_id, address=address, number=number, action=action))

    def set_floor_power(self, command_id, address, index, on):
        self._post(SetFloorPower(
            now=self.now, command_id=command_id, address=address, index=index, on=on))

    def set_floor_setpoint(self, command_id, address, index, degrees):
        self._post(SetFloorSetpoint(
            now=self.now, command_id=command_id, address=address, index=index, degrees=degrees))

    def set_ac(self, command_id, address, number, power=None, mode=None, fan=None, setpoint=None):
        self._post(SetAc(
            now=self.now, command_id=command_id, address=address, number=number,
            power=power, mode=mode, fan=fan, setpoint=setpoint))

    def report_pump(self, mode):
        """Posts PumpReported: the heat pump's own word, a mode byte of the AC block or None."""
        from hdl_bus.bus import PumpReported  # imported here: the replay tests need no guard
        self._post(PumpReported(now=self.now, mode=mode))

    def inject(self, telegram):
        self._post(Received(now=self.now, telegram=telegram))

    def run(self, seconds):
        """Advances the clock in TICK steps; replies due before a tick arrive before it."""
        start = self.now
        for count in range(1, round(seconds / TICK) + 1):
            tick = start + count * TICK
            while self._replies and self._replies[0][0] <= tick:
                due, _order, telegram = heapq.heappop(self._replies)
                self.now = due
                self._post(Received(now=due, telegram=telegram))
            self.now = tick
            self._post(Tick(now=tick))

    def _post(self, event):
        self.state, effects = step(self.state, event, self.config)
        self.effects.extend(effects)
        for effect in effects:
            if isinstance(effect, Send):
                self.sent.append((event.now, effect.telegram))
                self._deliver(effect.telegram, event.now)

    def _deliver(self, telegram, now):
        for device in self.devices:
            if telegram.target in (device.address, BROADCAST):
                for reply in device.answer(telegram):
                    heapq.heappush(self._replies, (now + REPLY_DELAY, next(self._order), reply))
