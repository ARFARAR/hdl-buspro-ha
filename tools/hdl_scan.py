#!/usr/bin/env python3
"""Find the devices of an HDL Buspro bus and see what they say. Read-only: it can send nothing but a search
for devices and requests to read, never a command.

  hdl_scan.py                  find the gateway and the devices, print a table
  hdl_scan.py --read           the same, then read the state of every recognized device
  hdl_scan.py --listen 60      send nothing, print every telegram for 60 seconds: press a wall button
                               and see what it sends

Needs Python 3.12 or newer and nothing else; run it on a computer in the gateway's network.
"""
import argparse
import collections
import dataclasses
import importlib
import pathlib
import socket
import sys
import time
import types

INTEGRATION = "hdl_bus"
INTEGRATION_DIR = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / INTEGRATION

if INTEGRATION not in sys.modules:  # an empty package: the integration's own __init__ needs Home Assistant
    _package = types.ModuleType(INTEGRATION)
    _package.__path__ = [str(INTEGRATION_DIR)]
    sys.modules[INTEGRATION] = _package

_protocol = importlib.import_module(f"{INTEGRATION}.protocol")
_kinds = importlib.import_module(f"{INTEGRATION}.bus.kinds")
_model = importlib.import_module(f"{INTEGRATION}.bus.model")
_core = importlib.import_module(f"{INTEGRATION}.bus.core")
Opcode, Request = _protocol.Opcode, _model.Request

BUS_PORT = 6000  # UDP port the gateway sends from and listens on
EVERY_INTERFACE = ""  # the gateway broadcasts to the network, so any interface may hear it
SOCKET_OPTION_ON = 1  # setsockopt value that switches a boolean option on
DATAGRAM_SIZE = 2048  # bytes; the longest telegram is well below
OWN_ADDRESS = (253, 254)  # our address on the bus, the one configuration tools use
OWN_TYPE = 0xFFFE  # type code of such a tool

SEND_PAUSE = 0.3  # seconds between two requests: a faster poll loses replies
REPLY_TIMEOUT = 1.5  # seconds a request waits for its reply; replies were seen to take up to 0.85 s
FIND_SECONDS = 10.0  # longest wait for the gateway; a bus is seldom silent for more than a few seconds
SCANS = 3  # searches: one alone misses devices, up to half of them
SCAN_WINDOW = 4.0  # seconds the replies to one search keep coming

# All this tool can send. Commands are not here, and neither is READ_DRY_CONTACT: one such request makes
# every relay module on the bus answer at once.
ALLOWED = frozenset({
    Opcode.DISCOVERY, Opcode.READ_CHANNELS, Opcode.READ_CHANNEL_REMARK, Opcode.READ_TEMPERATURE,
    Opcode.READ_CURTAIN, Opcode.READ_AC,
})

BUTTON_REPORT = 0xE3DB  # a module tells of a pressed button; the integration does not use it
BUTTON_REPORT_SIZE = 3  # a byte that was always 0x11, the button, its state: a working interpretation
CHANNEL_LEVEL_SIZE = 2  # a channel command starts with the channel and the level
CLOCK = "%H:%M:%S"  # time of a telegram in the listing
NO_GATEWAY = (
    "No Buspro gateway was heard. Check that the bus is powered, that this computer is in the gateway's\n"
    "network and that its firewall lets UDP port 6000 in; or name the gateway with --gateway IP.")
ISSUES = "https://github.com/ARFARAR/hdl-buspro-ha/issues"  # the integration's issue tracker, as in its manifest
SAVE_WARNING = "The recording holds the names of devices and rooms of your home: do not publish it as it is."


# --- what is sent -------------------------------------------------------------------------------------

def request_datagram(request, sender_ip: bytes) -> bytes:
    """The datagram of a request; ValueError for anything that is not a permitted read."""
    if request.opcode not in ALLOWED:
        raise ValueError(f"this tool only reads: it does not send 0x{request.opcode:04X}")
    return _protocol.encode(_protocol.Telegram(
        sender_ip=sender_ip, source=OWN_ADDRESS, device_type=OWN_TYPE,
        opcode=request.opcode, target=request.target, payload=request.payload))


def name_reads(kind, reply):
    """Reads of the channel names, once a device whose channels have names told how many it has."""
    if kind not in _core.NAMED_CHANNELS or reply.opcode != Opcode.READ_CHANNELS_REPLY:
        return ()
    try:
        count = len(_protocol.parse_channel_levels(reply.payload))
    except _protocol.PayloadError:
        return ()  # the listing shows the reply and why it was not understood
    return tuple(
        Request(reply.source, Opcode.READ_CHANNEL_REMARK, _protocol.build_read_channel_remark(channel))
        for channel in range(_core.FIRST_CHANNEL, _core.FIRST_CHANNEL + count))


def answers(telegram, request) -> bool:
    """Whether a telegram is the device's reply to a read."""
    replies, repeats = _core.REPLIES[request.opcode]
    return telegram.source == request.target and telegram.opcode in replies and repeats(request, telegram, None)


# --- what was heard -----------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Heard:
    at: float  # seconds since the epoch
    telegram: object


@dataclasses.dataclass(frozen=True)
class Found:
    """One device: what its telegrams told of it."""

    type_code: int
    name: str | None
    opcodes: frozenset[int]  # operations it was heard to send


def inventory(telegrams) -> dict:
    """Address -> Found for everything that sent a telegram; the name comes from the reply to a search."""
    found = {}
    for telegram in telegrams:
        before = found.get(telegram.source)
        name = before.name if before else None
        if telegram.opcode == Opcode.DISCOVERY_REPLY:
            name = describe(telegram)
        opcodes = (before.opcodes if before else frozenset()) | {telegram.opcode}
        found[telegram.source] = Found(telegram.device_type, name, opcodes)
    return dict(sorted(found.items()))


def _channel_command(payload):
    """Channel and level of a channel command: what a wall button sends to a relay or a dimmer."""
    if len(payload) < CHANNEL_LEVEL_SIZE:
        raise _protocol.PayloadError("a channel command needs a channel and a level")
    channel, level, *_ramp_time = payload
    return f"channel={channel} level={level}"


def _button_report(payload):
    if len(payload) < BUTTON_REPORT_SIZE:
        raise _protocol.PayloadError("a button report needs three bytes")
    _lead, button, state, *_rest = payload
    return f"button={button} state={state} (assumed)"


# Parsers of what the integration's core has no use for; the rest are the core's own.
MORE_PARSERS = {
    Opcode.CHANNEL_CONTROL: _channel_command,
    Opcode.AC_CONTROL: _protocol.parse_ac_status,
    Opcode.PANEL_CONTROL: _protocol.parse_panel_control_reply,
    BUTTON_REPORT: _button_report,
}
AC_WORDS = {"mode": _protocol.AcMode, "fan": _protocol.AcFan}  # bytes of an AC block that have a name


def describe(telegram) -> str:
    """The parsed value of a telegram as text; empty for an operation nobody can read yet."""
    parse, _update = _core.HANDLERS.get(telegram.opcode, _core.IGNORED)
    try:
        value = MORE_PARSERS.get(telegram.opcode, parse)(telegram.payload)
    except _protocol.PayloadError as error:
        return f"not understood: {error}"
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, tuple):
        on = " ".join(f"{channel}={level}" for channel, level in enumerate(value, _core.FIRST_CHANNEL) if level)
        return f"{len(value)} channels, on: {on or 'none'}"
    return " ".join(
        f"{field.name}={_word(value, field.name)}" for field in dataclasses.fields(value) if field.name != "raw")


def _word(value, name):
    """One field of a parsed value as text."""
    content = getattr(value, name)
    if isinstance(content, float):
        return f"{content:.2f}"
    words = AC_WORDS.get(name) if isinstance(value, _protocol.AcStatus) else None
    return words(content).name if words is not None and content in words else content


def opcode_name(opcode: int) -> str:
    if opcode == BUTTON_REPORT:
        return "BUTTON_REPORT"
    return opcode.name if isinstance(opcode, Opcode) else f"0x{opcode:04X}"


def bus_address(address) -> str:
    subnet, device = address
    return f"{subnet}.{device}"


def telegram_line(heard) -> str:
    """One line of the listing: time, source, operation, target, payload, value."""
    telegram = heard.telegram
    return (f"{time.strftime(CLOCK, time.localtime(heard.at))}  {bus_address(telegram.source):>7}  "
            f"{opcode_name(telegram.opcode):<26} -> {bus_address(telegram.target):<7}  "
            f"{telegram.payload.hex()}  {describe(telegram)}").rstrip()


def kind_name(type_code: int) -> str:
    kind = _kinds.kind_of(type_code)
    return "unknown" if kind is None else kind.name


def table(found) -> str:
    """One row for each device: address, type code, kind, name."""
    rows = [("address", "type", "kind", "name")]
    rows += [(bus_address(address), f"0x{device.type_code:04X}", kind_name(device.type_code),
              "(did not tell its name)" if device.name is None else device.name)
             for address, device in found.items()]
    return "\n".join(f"{address:<8} {code:<7} {kind:<12} {name}".rstrip() for address, code, kind, name in rows)


def issue_text(found) -> str:
    """What to paste into a GitHub issue about the unknown type codes; no names and no addresses in it."""
    unknown = collections.defaultdict(list)
    for device in found.values():
        if _kinds.kind_of(device.type_code) is None:
            unknown[device.type_code].append(device)
    if not unknown:
        return ""
    lines = [f"Some devices are of a type this integration does not know. Please open an issue at {ISSUES}",
             "with this text:", ""]
    for code, devices in sorted(unknown.items()):
        opcodes = sorted(frozenset().union(*(device.opcodes for device in devices)))
        lines += [f"Unknown device type 0x{code:04X}", f"- devices of this type: {len(devices)}",
                  f"- operations heard from it: {', '.join(f'0x{opcode:04X}' for opcode in opcodes)}",
                  "- model printed on the device: ", "- what it does: ", ""]
    return "\n".join(lines)


# --- the network --------------------------------------------------------------------------------------

class Bus:
    """One UDP socket shared with other listeners of the port, Home Assistant for one, and one gateway."""

    def __init__(self, gateway=None, recording=None, listen_host=EVERY_INTERFACE, listen_port=BUS_PORT,
                 gateway_port=BUS_PORT):
        self.gateway = gateway  # IP address; None until the first telegram names it
        self.others = set()  # IP addresses that also sent telegrams of a bus
        self._recording = recording
        self._gateway_port = gateway_port
        self._last_send = None
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, SOCKET_OPTION_ON)
        if hasattr(socket, "SO_REUSEPORT"):  # Windows has none: there SO_REUSEADDR is enough
            self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, SOCKET_OPTION_ON)
        self._socket.bind((listen_host, listen_port))

    def close(self):
        self._socket.close()

    def listen(self, seconds):
        """Yields every telegram of the gateway heard within `seconds`, as it comes."""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            self._socket.settimeout(left)
            try:
                datagram, (ip, _port) = self._socket.recvfrom(DATAGRAM_SIZE)
            except TimeoutError:
                return
            telegram = self._accept(datagram, ip)
            if telegram is not None:
                yield Heard(time.time(), telegram)

    def _accept(self, datagram, ip):
        """The telegram of a datagram; None unless it is a valid one from the gateway."""
        if self._recording is not None:
            self._recording.write(f"{time.time():.3f} {ip} {datagram.hex()}\n")
        try:
            telegram = _protocol.decode(datagram)
        except _protocol.FrameError:
            return None  # something else on this port
        if telegram.source == OWN_ADDRESS:
            return None  # a configuration tool on the network: not the bus
        if self.gateway is None:
            self.gateway = ip
        if ip != self.gateway:
            self.others.add(ip)
            return None
        return telegram

    def send(self, request):
        """Sends one read, no sooner than SEND_PAUSE after the one before."""
        datagram = request_datagram(request, self._own_ip())
        if self._last_send is not None:
            time.sleep(max(0.0, self._last_send + SEND_PAUSE - time.monotonic()))
        self._socket.sendto(datagram, (self.gateway, self._gateway_port))
        self._last_send = time.monotonic()

    def _own_ip(self):
        """Our address on the way to the gateway; connecting a UDP socket sends nothing."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((self.gateway, self._gateway_port))
            host, _port = probe.getsockname()
        return socket.inet_aton(host)


def ask(bus, request):
    """The device's reply to a read, or None after the second silence."""
    for _ in range(_core.SENDS_PER_REQUEST):
        bus.send(request)
        for heard in bus.listen(REPLY_TIMEOUT):
            if answers(heard.telegram, request):
                return heard.telegram
    return None


def read_states(bus, address, kind):
    """Yields a line of text for every read of a device, one request at a time."""
    reads = collections.deque(Request(address, *read) for read in _core.STATE_READS[kind])
    while reads:
        request = reads.popleft()
        reply = ask(bus, request)
        if reply is None:
            yield f"no answer to {opcode_name(request.opcode)} {request.payload.hex()}".rstrip()
            continue
        yield describe(reply)
        reads.extend(name_reads(kind, reply))


def scan(bus, read_too):
    """Finds the gateway, searches for devices several times, prints what was found."""
    heard = []
    if bus.gateway is None:
        first = next(bus.listen(FIND_SECONDS), None)
        if first is None:
            sys.exit(NO_GATEWAY)
        heard.append(first.telegram)
    print(f"gateway {bus.gateway}, searching for {SCANS * SCAN_WINDOW:.0f} seconds\n", flush=True)
    for _ in range(SCANS):
        bus.send(_core.DISCOVERY)
        heard += [each.telegram for each in bus.listen(SCAN_WINDOW)]
    if not heard:
        sys.exit(NO_GATEWAY)
    found = inventory(heard)
    print(table(found))
    for address, device in found.items() if read_too else ():
        kind = _kinds.kind_of(device.type_code)
        if kind is not None:
            print(f"\n{bus_address(address)}  {kind.name}  {device.name or ''}".rstrip())
            for line in read_states(bus, address, kind):
                print(f"    {line}", flush=True)
    if unknown := issue_text(found):
        print(f"\n{unknown}")


def listen(bus, seconds):
    """Prints every telegram heard; sends nothing."""
    silent = True
    for heard in bus.listen(seconds):
        silent = False
        print(telegram_line(heard), flush=True)
    if silent:
        sys.exit(NO_GATEWAY)


def arguments_of(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--read", action="store_true", help="also read the state of every recognized device")
    mode.add_argument("--listen", type=float, metavar="SECONDS", help="send nothing, print every telegram heard")
    parser.add_argument("--gateway", metavar="IP", help="the gateway's address; by default the first one heard")
    parser.add_argument("--save", metavar="FILE",
                        help="write every datagram heard to a new file; it holds the names of a home")
    return parser.parse_args(argv)


def run(arguments, **ports):
    """The whole tool on one socket; `ports` replaces the bus port and host in the tests."""
    recording = None
    if arguments.save is not None:
        print(SAVE_WARNING, file=sys.stderr)
        recording = open(arguments.save, "x", buffering=1)  # by lines: readable while the tool runs
    bus = Bus(arguments.gateway, recording, **ports)
    try:
        if arguments.listen is not None:
            listen(bus, arguments.listen)
        else:
            scan(bus, arguments.read)
    finally:
        bus.close()
        if recording is not None:
            recording.close()
    if bus.others:
        print(f"\nTelegrams also came from {', '.join(sorted(bus.others))} and were left out. Two gateways on one "
              "bus and in one network repeat each other's telegrams: keep one.", file=sys.stderr)


if __name__ == "__main__":
    run(arguments_of(sys.argv[1:]))
