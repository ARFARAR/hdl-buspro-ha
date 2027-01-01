"""What tools/hdl_scan.py promises: it can send nothing but a search and permitted reads, one at a time and no
sooner than its pause; `--listen` sends nothing at all; a lost reply is asked for again; it tells the unknown
types from the known ones and its text for an issue holds no names.

The network part talks to a fake gateway on 127.0.0.1. Port 6000 is never used here.
"""
import argparse
import contextlib
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests import INTEGRATION_DIR, synthetic_house as house
from tests.bus_simulator import FakeDevice

from hdl_bus.bus.core import STATE_READS
from hdl_bus.bus.model import Request
from hdl_bus.protocol import FrameError, Opcode, Telegram, decode, encode
from tools import hdl_scan

LOCALHOST = "127.0.0.1"
OTHER_HOST = "192.0.2.42"  # documentation address: a gateway that is not there
SCRIPT = pathlib.Path(hdl_scan.__file__)
READS = {0x000E, 0x0033, 0xF00E, 0xE3E7, 0xE3E2, 0x1938}  # all the tool may ever send
CHATTER = 0.01  # seconds between two telegrams the fake bus carries on its own
REAL_PAUSE = hdl_scan.SEND_PAUSE  # read before any test replaces it
# The tool's own times are for a real bus: these are for the fake one.
FAST = {"SEND_PAUSE": 0.02, "REPLY_TIMEOUT": 0.2, "FIND_SECONDS": 0.5, "SCAN_WINDOW": 0.1}
SILENCE = 0.2  # seconds of listening when nobody talks


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind((LOCALHOST, 0))
        return probe.getsockname()[1]


def house_devices():
    """The devices a fake gateway answers for; the first search and the first read of the curtains are lost."""
    return [
        FakeDevice(address=house.RELAY, type_code=0x01EC, name="Küche", levels=(0, 100),
                   channel_names={1: "Łódź lamp", 2: "Worktop"}),
        FakeDevice(address=house.CURTAINS, type_code=0x02C9, name="Curtains", curtains={1: 0, 2: 1},
                   ignore_requests=1),
        FakeDevice(address=house.STRANGER, type_code=house.STRANGER_TYPE, name="Stranger"),
        FakeDevice(address=house.PANEL, type_code=0x08E9, name="Hall panel"),  # never tells its temperature
    ]


class FakeGateway(threading.Thread):
    """Repeats a bus to the tool: its own chatter all the time, the devices' replies to what it is sent."""

    def __init__(self, devices, tool_port, chatter):
        super().__init__(daemon=True)
        self._devices, self._tool, self._chatter = devices, (LOCALHOST, tool_port), chatter
        self._stopped = threading.Event()
        self.received = []  # (time, telegram)
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind((LOCALHOST, 0))
        self._socket.settimeout(CHATTER)
        self.port = self._socket.getsockname()[1]

    def run(self):
        while not self._stopped.is_set():
            for datagram in self._chatter:
                self._socket.sendto(datagram, self._tool)
            try:
                request = decode(self._socket.recv(hdl_scan.DATAGRAM_SIZE))
            except TimeoutError:
                continue
            self.received.append((time.monotonic(), request))
            for device in self._devices:
                if request.target in (device.address, house.EVERYONE):
                    for reply in device.answer(request):
                        self._socket.sendto(encode(reply), self._tool)

    def stop(self):
        self._stopped.set()
        self.join()
        self._socket.close()


class ReadOnlyTest(unittest.TestCase):
    def test_only_the_search_and_five_reads_can_be_sent(self):
        self.assertEqual(set(hdl_scan.ALLOWED), READS)
        for opcode in [*Opcode, hdl_scan.BUTTON_REPORT]:
            request = Request(house.RELAY, opcode, b"\x01")
            with self.subTest(hex(opcode)):
                if opcode in READS:
                    self.assertEqual(decode(hdl_scan.request_datagram(request, house.TOOL_IP)).opcode, opcode)
                else:
                    with self.assertRaises(ValueError):
                        hdl_scan.request_datagram(request, house.TOOL_IP)

    def test_the_socket_sends_in_one_place_behind_that_check(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual((source.count("sendto("), source.count(".sendall("), source.count(".sendmsg(")), (1, 0, 0))
        bus = hdl_scan.Bus(LOCALHOST, listen_host=LOCALHOST, listen_port=free_port(), gateway_port=free_port())
        self.addCleanup(bus.close)
        bus._socket.close()
        bus._socket = mock.Mock()
        for opcode in (Opcode.CHANNEL_CONTROL, Opcode.READ_DRY_CONTACT):
            with self.assertRaises(ValueError):
                bus.send(Request(house.RELAY, opcode, b"\x01\x64\x00\x00"))
        bus._socket.sendto.assert_not_called()

    def test_every_state_read_of_the_integration_is_permitted(self):
        self.assertLessEqual({opcode for reads in STATE_READS.values() for opcode, _ in reads}, READS)

    def test_it_runs_alone_without_home_assistant(self):
        done = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), "--help"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("--listen", done.stdout)


class TextTest(unittest.TestCase):
    """The pure part, on what the synthetic house says."""

    @classmethod
    def setUpClass(cls):
        cls.found = hdl_scan.inventory(telegram for telegram in house.HEARD if telegram.source != house.TOOL)

    def described(self, opcode, payload):
        return hdl_scan.describe(Telegram(
            sender_ip=house.GATEWAY_IP, source=house.RELAY, device_type=0x01EC, opcode=opcode,
            target=house.EVERYONE, payload=bytes.fromhex(payload)))

    def test_the_inventory_has_every_device_once(self):
        self.assertEqual({address: (device.type_code, device.name) for address, device in self.found.items()},
                         {address: (house.TYPES[address], name) for address, name in house.NAMES.items()})
        self.assertEqual(list(self.found), sorted(self.found))

    def test_a_device_only_overheard_has_no_name(self):
        overheard = [telegram for telegram in house.HEARD if telegram.opcode == Opcode.AC_CONTROL_REPLY]
        found = hdl_scan.inventory(overheard)
        self.assertEqual(found[house.AC_OVERHEARD],
                         hdl_scan.Found(0x0EE5, None, frozenset({Opcode.AC_CONTROL_REPLY})))
        self.assertIn("did not tell its name", hdl_scan.table(found))

    def test_the_table(self):
        rows = hdl_scan.table(self.found).splitlines()
        self.assertEqual(len(rows), 1 + len(self.found))
        self.assertIn("3.51     0x01EC  RELAY        Küche", rows)
        self.assertIn("7.5      0x7A01  unknown      Stranger", rows)

    def test_the_issue_text_names_the_type_and_nothing_of_the_home(self):
        text = hdl_scan.issue_text(self.found)
        self.assertIn("Unknown device type 0x7A01", text)
        self.assertIn("devices of this type: 1", text)
        self.assertIn("0x000F", text)
        for name in house.NAMES.values():
            self.assertNotIn(name, text)
        self.assertNotIn("7.5", text)
        manifest = json.loads((INTEGRATION_DIR / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn(manifest["issue_tracker"], text)

    def test_no_issue_text_when_every_type_is_known(self):
        known = {address: device for address, device in self.found.items() if address != house.STRANGER}
        self.assertEqual(hdl_scan.issue_text(known), "")

    def test_parsed_values(self):
        for opcode, payload, text in (
                (Opcode.CHANNEL_CONTROL, "1e64000000", "channel=30 level=100"),
                (Opcode.CHANNEL_CONTROL_REPLY, "02f864", "channel=2 success=True level=100"),
                (Opcode.READ_CHANNELS_REPLY, "0400230064", "4 channels, on: 2=35 4=100"),
                (Opcode.READ_CHANNELS_REPLY, "020000", "2 channels, on: none"),
                (Opcode.READ_TEMPERATURE_REPLY, "0117d8a3b841", "channel=1 celsius=23.08"),
                (Opcode.PANEL_CONTROL, "1401020004", "kind=20 value=1 number=2"),
                (Opcode.READ_CHANNELS, "", ""), (0xDA44, "18010703040500", ""),
                (hdl_scan.BUTTON_REPORT, "110401", "button=4 state=1 (assumed)")):
            with self.subTest(hdl_scan.opcode_name(opcode)):
                self.assertEqual(self.described(opcode, payload), text)

    def test_an_ac_block_is_told_in_words(self):
        for opcode in (Opcode.AC_CONTROL, Opcode.AC_CONTROL_REPLY):
            text = self.described(opcode, "01001714181919130101031800")
            for part in ("power=True", "mode=HEAT", "fan=LOW", "setpoint=24"):
                self.assertIn(part, text)

    def test_a_payload_that_does_not_parse_is_shown_not_raised(self):
        for opcode in (Opcode.CHANNEL_CONTROL, Opcode.CHANNEL_CONTROL_REPLY, hdl_scan.BUTTON_REPORT):
            self.assertIn("not understood", self.described(opcode, "01"))

    def test_a_line_of_the_listing(self):
        telegram = Telegram(sender_ip=house.GATEWAY_IP, source=house.RELAY, device_type=0x01EC,
                            opcode=Opcode.CHANNEL_CONTROL, target=house.ROOM_CONTROLLER, payload=bytes.fromhex("1e64000000"))
        line = hdl_scan.telegram_line(hdl_scan.Heard(0.0, telegram))
        self.assertRegex(line, r"^\d\d:\d\d:\d\d +3\.51 +CHANNEL_CONTROL +-> 3\.1 +1e64000000 +channel=30 level=100$")
        unknown = Telegram(sender_ip=house.GATEWAY_IP, source=house.ROOM_CONTROLLER, device_type=0x0E16,
                           opcode=0xDA44, target=house.EVERYONE, payload=b"\x18")
        self.assertRegex(hdl_scan.telegram_line(hdl_scan.Heard(0.0, unknown)), r"0xDA44 +-> 255\.255 +18$")

    def test_a_reply_answers_only_the_read_it_belongs_to(self):
        request = Request(house.CURTAINS, Opcode.READ_CURTAIN, b"\x02")
        first, second = (telegram for telegram in house.HEARD if telegram.opcode == Opcode.READ_CURTAIN_REPLY)
        self.assertFalse(hdl_scan.answers(first, request))
        self.assertTrue(hdl_scan.answers(second, request))
        self.assertFalse(hdl_scan.answers(second, Request((1, 99), Opcode.READ_CURTAIN, b"\x02")))


class NetworkTest(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.multiple(hdl_scan, **FAST)
        patched.start()
        self.addCleanup(patched.stop)

    def run_tool(self, devices=(), chatter=(), **arguments):
        """Runs the tool against a fake gateway; returns what it printed and the gateway."""
        tool_port = free_port()
        gateway = FakeGateway(list(devices), tool_port, chatter)
        gateway.start()
        self.addCleanup(gateway.stop)
        values = argparse.Namespace(**{"read": False, "listen": None, "gateway": None, "save": None, **arguments})
        output, self.errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(self.errors):
            hdl_scan.run(values, listen_host=LOCALHOST, listen_port=tool_port, gateway_port=gateway.port)
        return output.getvalue(), gateway

    def test_a_scan_finds_every_device_though_a_reply_is_lost(self):
        chatter = house.heard_datagrams()[-1:]
        printed, gateway = self.run_tool(house_devices(), chatter)
        self.assertIn(f"gateway {LOCALHOST}", printed)
        for row in ("RELAY        Küche", "CURTAIN      Curtains", "unknown      Stranger", "PANEL        Hall panel"):
            self.assertIn(row, printed)
        self.assertIn("Unknown device type 0x7A01", printed)
        self.assertEqual([telegram.opcode for _, telegram in gateway.received], [Opcode.DISCOVERY] * hdl_scan.SCANS)

    def test_reading_asks_one_thing_at_a_time_and_repeats_a_silent_read(self):
        printed, gateway = self.run_tool(house_devices(), gateway=LOCALHOST, read=True)
        for line in ("2 channels, on: 2=100", "channel=1 name=Łódź lamp", "number=2 state=1",
                     "no answer to READ_TEMPERATURE 01"):
            self.assertIn(line, printed)
        reads = [telegram for _, telegram in gateway.received if telegram.opcode != Opcode.DISCOVERY]
        self.assertEqual([telegram.target for telegram in reads if telegram.opcode == Opcode.READ_TEMPERATURE],
                         [house.PANEL] * 2)
        self.assertNotIn(house.STRANGER, {telegram.target for telegram in reads})
        self.assertLessEqual({telegram.opcode for telegram in reads}, READS)
        silent = [at for at, telegram in gateway.received if telegram.opcode == Opcode.READ_TEMPERATURE]
        self.assertGreaterEqual(silent[1] - silent[0], FAST["REPLY_TIMEOUT"] * 0.9)  # waited for the reply first

    def test_requests_keep_the_pause(self):
        with mock.patch.object(hdl_scan, "SEND_PAUSE", 0.1):
            _, gateway = self.run_tool(house_devices()[:1], gateway=LOCALHOST, read=True)
        times = [at for at, telegram in gateway.received if telegram.opcode != Opcode.DISCOVERY]
        self.assertEqual(len(times), 3)  # the levels and two names
        self.assertTrue(all(later - earlier > 0.08 for earlier, later in zip(times, times[1:])))

    def test_the_pause_on_a_real_bus(self):
        self.assertEqual(REAL_PAUSE, 0.3)  # measured: a faster poll loses replies

    def test_listening_sends_nothing_and_prints_what_is_heard(self):
        printed, gateway = self.run_tool(chatter=house.heard_datagrams(), listen=0.2)
        self.assertEqual(gateway.received, [])
        self.assertIn("channel=30 level=100", printed)
        self.assertIn("BUTTON_REPORT", printed)
        self.assertNotIn("253.254  DISCOVERY ", printed)  # a tool on the network is not the bus

    def test_silence_ends_with_advice(self):
        for arguments in ({"listen": SILENCE}, {}, {"gateway": LOCALHOST}):
            with self.subTest(**arguments), self.assertRaises(SystemExit) as caught:
                self.run_tool(**arguments)
            self.assertIn("No Buspro gateway was heard", str(caught.exception))

    def test_a_telegram_from_another_address_is_left_out_and_told(self):
        tool_port = free_port()
        bus = hdl_scan.Bus(OTHER_HOST, listen_host=LOCALHOST, listen_port=tool_port)
        self.addCleanup(bus.close)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stranger:
            stranger.sendto(house.heard_datagrams()[-1], (LOCALHOST, tool_port))
        self.assertEqual(list(bus.listen(SILENCE)), [])
        self.assertEqual(bus.others, {LOCALHOST})

    def test_a_recording_holds_every_datagram_and_warns(self):
        heard = [*house.heard_datagrams()[-2:], b"not a telegram"]
        with self.assertRaises(FrameError):
            decode(heard[-1])
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "bus.txt")
            self.run_tool(chatter=heard, listen=0.1, save=path)
            lines = pathlib.Path(path).read_text().splitlines()
            self.assertIn("names of devices and rooms", self.errors.getvalue())
            self.assertEqual({bytes.fromhex(line.split()[2]) for line in lines}, set(heard))
            with self.assertRaises(FileExistsError):  # an earlier recording is never overwritten
                self.run_tool(chatter=heard, listen=0.1, save=path)


if __name__ == "__main__":
    unittest.main()
