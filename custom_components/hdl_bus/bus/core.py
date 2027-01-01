"""The one decision function of the bus core: step(state, event, config) -> (state, effects).

The bus is the truth: a device's values change only from telegrams it sent, never from our own commands. One
request is in flight at a time; it is sent once more after a silence, then given up.

Contacts (0x15CE) are never asked for: on a live bus a request to one module was answered by that module and
by every relay module at once. They are stored from the 0x15CF telegrams overheard.

The heat pump guard, on once `Config.pump_relay` is set: an AC unit never runs against the heat pump. A command
that would do so is refused; a unit of `Config.guarded_acs` found doing so is sent the pump's mode, at most once
in `Config.guard_pause` seconds. The fan and switching off are always free. While the pump's mode is unknown
only the fan is allowed and no unit is corrected.
"""
import dataclasses
import types

from ..protocol import (
    AcMode, ChannelControlReply, FloorHeating, Opcode, PanelControl, PanelControlReply, PayloadError,
    Telegram, build_ac_control, build_channel_control, build_curtain_control, build_panel_control,
    build_read_ac, build_read_channel_remark, build_read_curtain, build_read_floor_heating,
    build_read_temperature, parse_ac_status, parse_channel_control_reply, parse_channel_levels,
    parse_channel_remark, parse_curtain_status, parse_dry_contact, parse_floor_heating_reply,
    parse_floor_heating_status, parse_panel_control_reply, parse_remark, parse_temperature,
)
from .kinds import DeviceKind, kind_of
from .model import (
    CommandSettled, Config, ControlForbidden, Device, DeviceChanged, Effect,
    Event, MoveCurtain, OwnCommand, PumpReported, Received, Rejected, Request, ScanRequested, Send, SetAc,
    SetFloorPower, SetFloorSetpoint, SetLevel, State, Tick, UnknownDevice,
)

BROADCAST = (255, 255)  # target address every device on the bus listens to
SENDS_PER_REQUEST = 2  # a request with no reply is sent once more, then given up
FIRST_CHANNEL = 1  # channels are numbered from 1 on the bus
CURTAIN_NUMBERS = (1, 2)  # a curtain module drives two curtains
AC_NUMBER = 1  # an AC controller of the known type drives one unit
TEMPERATURE_CHANNEL = 1  # panels and dry-contact modules carry one sensor
NO_PAYLOAD = b""  # discovery and the channel levels read carry no data
NUMBER_SIZE = 1  # a channel, curtain or AC number takes one byte
FIRST_FLOOR_NUMBER = 1  # panel commands number floors from 1, floor heating blocks index them from 0
PUMP_HEATS_LEVEL = 0  # level of the heat pump's changeover relay while it heats; any other level: it cools
# The modes an AC unit may run in for each mode of the heat pump, None while it is unknown. Auto is never
# there: the unit would pick the side itself.
ALLOWED_AC_MODES = {
    AcMode.HEAT.value: frozenset({AcMode.HEAT.value, AcMode.FAN.value}),
    AcMode.COOL.value: frozenset({AcMode.COOL.value, AcMode.DRY.value, AcMode.FAN.value}),
    None: frozenset({AcMode.FAN.value}),
}


# How a reply tells which request it answers: (request, reply telegram, parsed reply) -> bool.
def _repeats_nothing(request, telegram, value):
    """One reply per device: nothing to compare."""
    return True


def _repeats_number(request, telegram, value):
    """The reply starts with the requested channel, curtain or AC number."""
    return telegram.payload[:NUMBER_SIZE] == request.payload[:NUMBER_SIZE]


def _repeats_level(request, telegram, value):
    """A channel reply is ours when it refuses or carries the level sent; with another level
    it tells of a switch by someone else, a wall button for one."""
    channel, level, *_ramp_time = request.payload
    return value.channel == channel and (not value.success or value.level == level)


def _repeats_ac_values(request, telegram, value):
    """The controller broadcasts its block all the time: only one with the values sent is the reply."""
    sent = parse_ac_status(request.payload)
    return (value.number, *_ac_command_values(value)) == (sent.number, *_ac_command_values(sent))


def _repeats_floor(request, telegram, value):
    """A floor heating block ends with its floor index: the read is the one built for that index."""
    return request.payload == build_read_floor_heating(value.index)


def _repeats_kind_and_number(request, telegram, value):
    """The panel repeats the kind and the number of a command; the value it repeats is its verdict."""
    sent = _sent_panel_control(request)
    return (value.kind, value.number) == (sent.kind, sent.number)


def _sent_panel_control(request):
    """Kind, value and number of a panel command: it starts with the three bytes its reply carries."""
    return parse_panel_control_reply(request.payload)


# Every request we wait a reply for: the reply opcodes that answer it and how a reply tells it is the one.
# Discovery is not here: it is a broadcast that awaits nothing.
REPLIES = {
    Opcode.READ_CHANNELS: ((Opcode.READ_CHANNELS_REPLY,), _repeats_nothing),
    Opcode.CHANNEL_CONTROL: ((Opcode.CHANNEL_CONTROL_REPLY,), _repeats_level),
    Opcode.READ_CHANNEL_REMARK: ((Opcode.READ_CHANNEL_REMARK_REPLY,), _repeats_number),
    Opcode.READ_CURTAIN: ((Opcode.READ_CURTAIN_REPLY,), _repeats_number),
    Opcode.CURTAIN_CONTROL: ((Opcode.CURTAIN_CONTROL_REPLY,), _repeats_number),
    Opcode.READ_AC: ((Opcode.READ_AC_REPLY,), _repeats_number),
    # The controller broadcasts the block it took as 0x193B; a 0x1939 carries the same block.
    Opcode.AC_CONTROL: ((Opcode.AC_CONTROL_REPLY, Opcode.READ_AC_REPLY), _repeats_ac_values),
    Opcode.READ_TEMPERATURE: ((Opcode.READ_TEMPERATURE_REPLY,), _repeats_number),
    Opcode.READ_FLOOR_HEATING: ((Opcode.READ_FLOOR_HEATING_REPLY,), _repeats_floor),
    # The same 0xE3D9 the panel broadcasts when the value is changed on the panel itself.
    Opcode.PANEL_CONTROL: ((Opcode.PANEL_CONTROL_REPLY,), _repeats_kind_and_number),
}

DISCOVERY = Request(BROADCAST, Opcode.DISCOVERY, NO_PAYLOAD)
CHANNELS = (Opcode.READ_CHANNELS, NO_PAYLOAD)
TEMPERATURE = (Opcode.READ_TEMPERATURE, build_read_temperature(TEMPERATURE_CHANNEL))

# State reads of every kind: queued when a device appears and again on every reconcile.
STATE_READS = {
    DeviceKind.RCU: (CHANNELS,),
    DeviceKind.DIMMER: (CHANNELS,),
    DeviceKind.RELAY: (CHANNELS,),
    DeviceKind.CURTAIN: tuple(
        (Opcode.READ_CURTAIN, build_read_curtain(number)) for number in CURTAIN_NUMBERS),
    DeviceKind.AC: ((Opcode.READ_AC, build_read_ac(AC_NUMBER)),),
    DeviceKind.PANEL: (TEMPERATURE,),
    DeviceKind.DRY_CONTACT: (TEMPERATURE,),  # contacts are never asked for, see the module's docstring
}
# Kinds whose channel names are read once their channel count is known; the RCU does not answer 0xF00E.
NAMED_CHANNELS = frozenset({DeviceKind.RELAY, DeviceKind.DIMMER})


def step(state: State, event: Event, config: Config) -> tuple[State, tuple[Effect, ...]]:
    """New state and the effects to execute, for one event; raises on a refused command."""
    new_state, effects = _handle(state, event, config)
    changed = tuple(
        DeviceChanged(address) for address, device in new_state.devices.items()
        if state.devices.get(address) != device)
    return new_state, changed + effects


def _handle(state, event, config):
    if isinstance(event, Received):
        return _received(state, event.telegram, event.now, config)
    if isinstance(event, Tick):
        return _pump(state, event.now, config)
    if isinstance(event, ScanRequested):
        return _pump(_queue_reads(state, (DISCOVERY,)), event.now, config)
    if isinstance(event, SetLevel):
        _check_control(config)
        if (event.address, event.channel) in config.protected_channels:
            raise ControlForbidden(f"channel {event.channel} of {event.address} is protected")
        payload = build_channel_control(event.channel, event.level)
        return _command(state, event, Opcode.CHANNEL_CONTROL, payload, config)
    if isinstance(event, MoveCurtain):
        _check_control(config)
        payload = build_curtain_control(event.number, event.action)
        return _command(state, event, Opcode.CURTAIN_CONTROL, payload, config)
    if isinstance(event, SetFloorPower):
        # the power byte: 1 on, 0 off, as the button modules send it
        return _floor_command(state, event, PanelControl.FLOOR_POWER, int(event.on), config)
    if isinstance(event, SetFloorSetpoint):
        return _floor_command(state, event, PanelControl.FLOOR_SETPOINT, event.degrees, config)
    if isinstance(event, SetAc):
        return _ac_command(state, event, config)
    if isinstance(event, PumpReported):
        if event.mode not in ALLOWED_AC_MODES:
            raise ValueError(f"the heat pump's mode is heating, cooling or None, not {event.mode!r}")
        return _pump(dataclasses.replace(state, pump=event.mode), event.now, config)
    raise TypeError(f"not an event of the bus core: {event!r}")


def pump_mode(state: State, config: Config) -> int | None:
    """The heat pump's mode in force, a mode byte of the AC block: its own word, without one the relay's."""
    if config.pump_relay is None:
        return None
    return _relay_mode(state, config) if state.pump is None else state.pump


def pump_conflict(state: State, config: Config) -> bool:
    """True while the heat pump's own word and its changeover relay are both known and differ."""
    if config.pump_relay is None or state.pump is None:
        return False
    return _relay_mode(state, config) not in (None, state.pump)


def allowed_ac_modes(pump: int | None) -> frozenset[int]:
    """Mode bytes an AC unit may run in while the heat pump is in this mode; None: it is unknown."""
    return ALLOWED_AC_MODES[pump]


def _relay_mode(state, config):
    """What the changeover relay tells of the pump's mode; None while its device is silent or not read,
    or has no such channel."""
    address, channel = config.pump_relay
    device = state.devices.get(address)
    if device is None or not device.available or channel > len(device.levels or ()):
        return None
    heats = device.levels[channel - FIRST_CHANNEL] == PUMP_HEATS_LEVEL
    return AcMode.HEAT.value if heats else AcMode.COOL.value


def _violations(state, config):
    """The guarded units that run against the heat pump, each with the pump's mode it has to take;
    an unavailable unit is not among them: its block is old."""
    pump = pump_mode(state, config)
    if pump is None or not config.control_allowed:
        return {}
    guarded = (state.devices[address] for address in sorted(config.guarded_acs) if address in state.devices)
    return {device.address: pump for device in guarded if device.available and _runs_against(device.ac, pump)}


def _runs_against(status, pump):
    """An AC block, reported or about to be sent, that is on in a mode the pump's mode does not allow."""
    return status is not None and status.power and status.mode not in allowed_ac_modes(pump)


def _correction(state, address, mode, now, config):
    """The core's own command that puts a unit into the pump's mode, built from its last block."""
    return _ac_request(state, SetAc(
        now=now, command_id=OwnCommand.CORRECTION, address=address, number=state.devices[address].ac.number,
        power=None, mode=mode, fan=None, setpoint=None), config)


def _end_waits(state, config):
    """Forgets the corrections sent for another mode of the heat pump; an unknown mode is not another one."""
    pump = pump_mode(state, config)
    return dataclasses.replace(state, corrected=types.MappingProxyType(
        {address: (mode, sent) for address, (mode, sent) in state.corrected.items() if pump in (None, mode)}))


def _waits(state, address, now, config):
    """Whether the unit was sent a correction less than `guard_pause` ago."""
    if address not in state.corrected:
        return False
    _mode, sent = state.corrected[address]
    return now - sent < config.guard_pause


def _drop_correction(state, violations, now, config):
    """Gives up an unanswered correction, instead of repeating it, once its unit no longer needs that mode."""
    request = state.in_flight
    if (request is None or request.command_id is not OwnCommand.CORRECTION
            or now - state.last_send < config.reply_timeout
            or violations.get(request.target) == parse_ac_status(request.payload).mode):
        return state
    return dataclasses.replace(state, in_flight=None, sends=0)


def _mode_name(mode):
    return AcMode(mode).name.lower() if mode in AcMode else "unknown"


def _check_control(config):
    if not config.control_allowed:
        raise ControlForbidden("control of the bus is not allowed in the configuration")


def _floor_command(state, event, kind, value, config):
    """A panel command for one floor heating the configuration lists; the panel's reply settles it."""
    _check_control(config)
    if (event.address, event.index) not in config.floor_heating:
        raise UnknownDevice(f"floor heating {event.index} of {event.address} is not in the configuration")
    payload = build_panel_control(kind, value, event.index + FIRST_FLOOR_NUMBER)
    return _command(state, event, Opcode.PANEL_CONTROL, payload, config)


def _ac_command(state, event, config):
    """Queues the event itself: its block is built when it is sent, from the block reported by then."""
    _check_control(config)
    if all(value is None for value in (event.power, event.mode, event.fan, event.setpoint)):
        raise ValueError(f"an AC command to {event.address} changes nothing")
    _ac_request(state, event, config)  # raises now on a command that cannot be built
    return _pump(dataclasses.replace(state, commands=state.commands + (event,)), event.now, config)


def _ac_request(state, event, config):
    """The last block the controller reported for the unit, with the event's values changed; the stored
    setpoint a mode change brings with it is moved into the configured range. Refused when the unit would
    then run against the heat pump."""
    device = state.devices.get(event.address)
    status = None if device is None else device.ac
    if status is None or status.number != event.number:
        raise UnknownDevice(f"AC {event.number} of {event.address} has reported no status block")
    payload = build_ac_control(
        status, power=event.power, mode=event.mode, fan=event.fan, setpoint=event.setpoint)
    if (config.ac_setpoint_range is not None and event.setpoint is None
            and event.mode not in (None, AcMode.FAN.value)):  # the fan mode has no stored setpoint
        lowest, highest = config.ac_setpoint_range
        setpoint = min(max(parse_ac_status(payload).setpoint, lowest), highest)
        payload = build_ac_control(
            status, power=event.power, mode=event.mode, fan=event.fan, setpoint=setpoint)
    after, pump = parse_ac_status(payload), pump_mode(state, config)
    if config.pump_relay is not None and _runs_against(after, pump):
        raise ControlForbidden(
            f"AC {event.number} of {event.address} may not run in the mode {_mode_name(after.mode)} "
            f"while the heat pump's mode is {_mode_name(pump)}")
    return Request(event.address, Opcode.AC_CONTROL, payload, event.command_id)


def _command(state, event, opcode, payload, config):
    if event.address not in state.devices:
        raise UnknownDevice(f"{event.address} is not a recognized device")
    request = Request(event.address, opcode, payload, event.command_id)
    return _pump(dataclasses.replace(state, commands=state.commands + (request,)), event.now, config)


def _received(state, telegram, now, config):
    if telegram.source == config.own_address:
        return state, ()
    kind = kind_of(telegram.device_type)
    if kind is None:
        unrecognized = _with(state.unrecognized, telegram.source, telegram.device_type)
        return _pump(dataclasses.replace(state, unrecognized=unrecognized), now, config)
    parse, update = HANDLERS.get(telegram.opcode, IGNORED)
    try:
        value = parse(telegram.payload)
    except PayloadError as error:
        return state, (Rejected(telegram, str(error)),)
    if isinstance(value, FloorHeating) and (telegram.source, value.index) not in config.floor_heating:
        update = _unchanged  # a panel answers for a floor it does not have, with zeros
    known = state.devices.get(telegram.source)
    device = known or Device(address=telegram.source, type_code=telegram.device_type, kind=kind)
    device = update(dataclasses.replace(device, available=True), value)
    asked = _initial_reads(known, device, config)
    device = dataclasses.replace(device, unanswered=device.unanswered | frozenset(asked))
    state = _store(_queue_reads(state, asked), device)
    state = dataclasses.replace(state, heard=_with(state.heard, device.address, now))
    state, settled = _settle(state, telegram, value)
    state, sent = _pump(state, now, config)
    return state, settled + sent


def _initial_reads(before, after, config):
    """Initial reads due now: the state reads of a new device, the names once channels are known."""
    reads = _state_reads(after, config) if before is None else ()
    if (after.kind in NAMED_CHANNELS and after.levels is not None
            and (before is None or before.levels is None)):
        reads += tuple(
            Request(after.address, Opcode.READ_CHANNEL_REMARK, build_read_channel_remark(channel))
            for channel in range(FIRST_CHANNEL, FIRST_CHANNEL + len(after.levels)))
    return reads


def _state_reads(device, config):
    """The reads of the device's kind, then one per floor heating the configuration lists for it."""
    floors = tuple(
        (Opcode.READ_FLOOR_HEATING, build_read_floor_heating(index))
        for address, index in sorted(config.floor_heating) if address == device.address)
    return tuple(
        Request(device.address, opcode, payload) for opcode, payload in STATE_READS[device.kind] + floors)


def _settle(state, telegram, value):
    """Clears the in-flight request if this telegram is its reply; a command is settled by it."""
    request = state.in_flight
    if request is None or not _answers(telegram, value, request):
        return state, ()
    state = dataclasses.replace(state, in_flight=None, sends=0)
    if request.command_id is not None:
        return state, _verdict(request, _succeeded(request, value))
    device = state.devices[request.target]
    return _store(state, dataclasses.replace(device, unanswered=device.unanswered - {request})), ()


def _verdict(request, ok):
    """The effect that settles a command; none for the core's own, no caller waits for it."""
    return () if isinstance(request.command_id, OwnCommand) else (CommandSettled(request.command_id, ok),)


def _answers(telegram, value, request):
    replies, repeats = REPLIES[request.opcode]
    return (telegram.source == request.target and telegram.opcode in replies
            and repeats(request, telegram, value))


def _succeeded(request, value):
    """Success of a command reply: the channel reply carries a flag, the panel repeats the value
    it took, an AC block is a reply only with the values sent, the curtain reply has neither."""
    if isinstance(value, ChannelControlReply):
        return value.success
    if isinstance(value, PanelControlReply):
        return value.value == _sent_panel_control(request).value
    return True


def _ac_command_values(status):
    """What an AC command sets; the controller puts its own room temperature and status byte in its reply."""
    return status.power, status.mode, status.fan, status.setpoint


def _pump(state, now, config):
    """Gives up a request silent twice, queues the reconcile reads when due, sends at most one telegram:
    a request once more, else a correction of a unit that runs against the heat pump, a command, a read."""
    state, effects = _expire(state, now, config)
    state = _reconcile(state, now, config)
    state = _end_waits(state, config)
    violations = _violations(state, config)
    state = _drop_correction(state, violations, now, config)
    uncorrected = tuple(address for address in violations if not _waits(state, address, now, config))
    if state.last_send is not None and now - state.last_send < config.send_pause:
        return state, effects
    if state.in_flight is not None:
        if now - state.last_send < config.reply_timeout:
            return state, effects
        request, sends = state.in_flight, state.sends + 1
    elif uncorrected:
        address, mode = uncorrected[0], violations[uncorrected[0]]
        request, sends = _correction(state, address, mode, now, config), 1
        state = dataclasses.replace(state, corrected=_with(state.corrected, address, (mode, now)))
    elif state.commands:
        request, sends = state.commands[0], 1
        state = dataclasses.replace(state, commands=state.commands[1:])
        if isinstance(request, SetAc):
            try:
                request = _ac_request(state, request, config)
            # the block or the heat pump's mode reported since it was queued does not fit it
            except (UnknownDevice, PayloadError, ControlForbidden):
                return state, effects + (CommandSettled(request.command_id, False),)
    elif state.reads:
        request, sends = state.reads[0], 1
        state = dataclasses.replace(state, reads=state.reads[1:])
    else:
        return state, effects
    awaited = request if request.opcode in REPLIES else None
    state = dataclasses.replace(state, in_flight=awaited, sends=sends, last_send=now)
    return state, effects + (Send(_telegram(request, config)),)


def _expire(state, now, config):
    """After the second silence: a command fails, a read drops the device's queued reads;
    the device is marked unavailable unless it was heard on the bus recently."""
    request = state.in_flight
    if (request is None or state.sends < SENDS_PER_REQUEST
            or now - state.last_send < config.reply_timeout):
        return state, ()
    state = dataclasses.replace(state, in_flight=None, sends=0)
    if now - state.heard[request.target] >= config.silence_limit:
        state = _store(state, dataclasses.replace(state.devices[request.target], available=False))
    if request.command_id is not None:
        return state, _verdict(request, False)
    reads = tuple(read for read in state.reads if read.target != request.target)
    return dataclasses.replace(state, reads=reads), ()


def _reconcile(state, now, config):
    """Starts the reconcile clock on the first event; when due, queues every device's state reads
    and its initial reads that are still unanswered."""
    if state.next_reconcile is not None:
        if now < state.next_reconcile:
            return state
        reads = tuple(
            read for device in state.devices.values()
            for read in _state_reads(device, config) + tuple(sorted(device.unanswered, key=_read_order)))
        state = _queue_reads(state, reads)
    return dataclasses.replace(state, next_reconcile=now + config.reconcile_interval)


def _read_order(request):
    """A fixed order for reads taken out of a set."""
    return request.opcode, request.payload


def _queue_reads(state, reads):
    """Appends the reads that are neither queued nor in flight already."""
    waiting = set(state.reads) | {state.in_flight}
    fresh = tuple(read for read in reads if read not in waiting)
    return dataclasses.replace(state, reads=state.reads + fresh) if fresh else state


def _telegram(request, config):
    return Telegram(
        sender_ip=config.sender_ip, source=config.own_address, device_type=config.own_type,
        opcode=request.opcode, target=request.target, payload=request.payload)


def _store(state, device):
    return dataclasses.replace(state, devices=_with(state.devices, device.address, device))


def _with(mapping, key, value):
    """Read-only copy of a mapping with one key set."""
    return types.MappingProxyType({**mapping, key: value})


def _set_name(device, name):
    return dataclasses.replace(device, name=name)


def _set_levels(device, levels):
    return dataclasses.replace(device, levels=levels)


def _set_level(device, reply):
    """One level from a channel control reply; a refusal, or channels not known yet, change nothing."""
    if (not reply.success or device.levels is None
            or not FIRST_CHANNEL <= reply.channel < FIRST_CHANNEL + len(device.levels)):
        return device
    index = reply.channel - FIRST_CHANNEL
    levels = device.levels[:index] + (reply.level,) + device.levels[index + 1:]
    return dataclasses.replace(device, levels=levels)


def _set_channel_name(device, remark):
    return dataclasses.replace(
        device, channel_names=_with(device.channel_names, remark.channel, remark.name))


def _set_curtain(device, status):
    return dataclasses.replace(device, curtains=_with(device.curtains, status.number, status.state))


def _set_ac(device, ac):
    return dataclasses.replace(device, ac=ac)


def _set_temperature(device, temperature):
    return dataclasses.replace(device, temperature=temperature.celsius)


def _set_contact(device, contact):
    return dataclasses.replace(device, contacts=_with(device.contacts, contact.zone, contact.on))


def _set_floor(device, floor):
    return dataclasses.replace(device, floors=_with(device.floors, floor.index, floor))


def _no_value(payload):
    return None


def _unchanged(device, value):
    return device


# Operations that carry a device's values: how to parse the payload, how it changes the device.
HANDLERS = {
    Opcode.DISCOVERY_REPLY: (parse_remark, _set_name),
    Opcode.READ_CHANNELS_REPLY: (parse_channel_levels, _set_levels),
    Opcode.CHANNEL_CONTROL_REPLY: (parse_channel_control_reply, _set_level),
    Opcode.READ_CHANNEL_REMARK_REPLY: (parse_channel_remark, _set_channel_name),
    Opcode.READ_CURTAIN_REPLY: (parse_curtain_status, _set_curtain),
    Opcode.CURTAIN_CONTROL_REPLY: (parse_curtain_status, _set_curtain),
    Opcode.READ_AC_REPLY: (parse_ac_status, _set_ac),
    Opcode.AC_CONTROL_REPLY: (parse_ac_status, _set_ac),
    Opcode.READ_TEMPERATURE_REPLY: (parse_temperature, _set_temperature),
    Opcode.READ_DRY_CONTACT_REPLY: (parse_dry_contact, _set_contact),
    Opcode.READ_FLOOR_HEATING_REPLY: (parse_floor_heating_reply, _set_floor),
    Opcode.FLOOR_HEATING_STATUS: (parse_floor_heating_status, _set_floor),
    Opcode.PANEL_CONTROL_REPLY: (parse_panel_control_reply, _unchanged),  # the status that follows carries the change
}
# Requests overheard from other devices and operations we do not read: no value, no change.
IGNORED = (_no_value, _unchanged)
