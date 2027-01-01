"""What the `link` shell promises: it feeds the `bus` core with what one gateway says and sends what the core
returns, and nothing before a gateway is known. A pinned gateway is never replaced; a lost socket is opened
again; a command returns the device's verdict and the core's refusals unchanged.

The link talks UDP on 127.0.0.1 to a fake gateway that carries the fake
devices of `tests.bus_simulator`. Port 6000 is never used here.
"""
import asyncio
import socket
import unittest

from tests.bus_simulator import FakeDevice

from hdl_bus.bus import ControlForbidden
from hdl_bus.link import BusLink, LinkSettings, choose_gateway
from hdl_bus.protocol import Opcode, Telegram, decode, encode

LOCALHOST = "127.0.0.1"
OWN = (253, 254)
OWN_TYPE = 0xFFFE
BROADCAST = (255, 255)
RELAY = (1, 50)
RELAY_TYPE = 0x01EC
PAUSE = 0.02
TIMEOUT = 0.2
TICK = 0.005
GATEWAY_SILENCE = 30.0
PATIENCE = 5.0  # seconds a test waits for the link to get somewhere
POLL = 0.01
QUIET = 0.3  # seconds in which a link without a gateway must stay silent
STRANGER = (1, 99)  # a device only the second source reports
PANEL, PANEL_TYPE = (1, 40), 0x08E9
STUDY = 1  # index of one of the panel's floors
AC, AC_TYPE, AC_NUMBER = (1, 61), 0x0EE5, 1
AC_HEAT_25 = bytes.fromhex("01001714191919110101001900")  # on, heat 25 °C, fan auto
AC_FAN_LOW = bytes.fromhex("01001714191919110101031900")  # the same with fan low
FAN_AUTO, FAN_LOW, MODE_COOL, MODE_HEAT = 0, 3, 0, 1  # fan and mode bytes of the AC block
OTHER_HOST = "192.0.2.9"  # documentation address: a source that is not the gateway
GATEWAY_A, GATEWAY_B = "192.0.2.32", "192.0.2.42"  # documentation addresses (RFC 5737)


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind((LOCALHOST, 0))
        return probe.getsockname()[1]


class FakeGateway(asyncio.DatagramProtocol):
    """Relays datagrams between the link and the fake devices, like the bus gateway."""

    def __init__(self, devices, link_port):
        self.devices, self.link = devices, (LOCALHOST, link_port)
        self.received = []
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        request = decode(data)
        self.received.append(request)
        for device in self.devices:
            if request.target in (device.address, BROADCAST):
                for reply in device.answer(request):
                    self.transport.sendto(encode(reply), self.link)

    def chatter(self, source=RELAY, device_type=RELAY_TYPE):
        """A telegram the bus carries on its own: an overheard request."""
        self.raw(encode(Telegram(
            sender_ip=bytes(4), source=source, device_type=device_type,
            opcode=Opcode.READ_TEMPERATURE, target=(3, 1), payload=b"\x01")))

    def raw(self, data):
        self.transport.sendto(data, self.link)


def relay():
    return FakeDevice(address=RELAY, type_code=RELAY_TYPE, name="Küche",
                      levels=(0, 100), channel_names={1: "Łódź lamp", 2: "Ceiling"})


def panel():
    return FakeDevice(address=PANEL, type_code=PANEL_TYPE, name="Panel", temperature=23.0,
                      floors={STUDY: (1, 25)})


class ChooseGatewayTest(unittest.TestCase):
    def test_the_first_source_becomes_the_gateway(self):
        self.assertEqual(choose_gateway(None, None, GATEWAY_A, 10.0, GATEWAY_SILENCE), GATEWAY_A)

    def test_a_second_source_is_not_taken_while_the_gateway_talks(self):
        self.assertEqual(
            choose_gateway(GATEWAY_A, 10.0, GATEWAY_B, 10.0 + GATEWAY_SILENCE / 2, GATEWAY_SILENCE),
            GATEWAY_A)

    def test_a_silent_gateway_is_replaced_by_the_next_source(self):
        self.assertEqual(
            choose_gateway(GATEWAY_A, 10.0, GATEWAY_B, 10.0 + GATEWAY_SILENCE, GATEWAY_SILENCE),
            GATEWAY_B)


    def test_a_pinned_gateway_is_never_replaced(self):
        self.assertEqual(
            choose_gateway(None, None, GATEWAY_B, 10.0, GATEWAY_SILENCE, pinned=GATEWAY_A), GATEWAY_A)
        self.assertEqual(
            choose_gateway(GATEWAY_A, 10.0, GATEWAY_B, 10.0 + GATEWAY_SILENCE, GATEWAY_SILENCE,
                           pinned=GATEWAY_A), GATEWAY_A)


class LinkTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.changed = []
        self.device = relay()
        link_port = free_port()
        loop = asyncio.get_running_loop()
        self.gateway_transport, self.gateway = await loop.create_datagram_endpoint(
            lambda: FakeGateway([self.device], link_port), local_addr=(LOCALHOST, 0))
        self.settings = dict(
            listen_host=LOCALHOST, listen_port=link_port,
            gateway_port=self.gateway_transport.get_extra_info("sockname")[1],
            own_address=OWN, own_type=OWN_TYPE, send_pause=PAUSE, reply_timeout=TIMEOUT,
            reconcile_interval=60.0, silence_limit=TIMEOUT, tick=TICK,
            gateway_silence=GATEWAY_SILENCE, scans=2, scan_gap=PAUSE * 2)
        self.link = None

    async def asyncTearDown(self):
        if self.link is not None:
            await self.link.stop()
        self.gateway_transport.close()

    async def start(self, **changes):
        self.link = BusLink(LinkSettings(**{**self.settings, **changes}), self.changed.append)
        await self.link.start()
        return self.link

    async def until(self, condition):
        deadline = asyncio.get_running_loop().time() + PATIENCE
        while not condition():
            self.assertLess(asyncio.get_running_loop().time(), deadline, "the link did not get there")
            await asyncio.sleep(POLL)

    def synced(self):
        device = self.link.state.devices.get(RELAY)
        return device is not None and device.synced and device.name is not None

    async def test_nothing_is_sent_before_a_gateway_is_known(self):
        link = await self.start()
        await asyncio.sleep(QUIET)
        self.assertEqual(self.gateway.received, [])
        self.assertIsNone(link.gateway)
        self.assertIsNone(link.last_heard)

    async def test_a_telegram_from_our_own_bus_address_makes_no_gateway(self):
        link = await self.start()
        self.gateway.chatter(source=OWN, device_type=OWN_TYPE)
        await asyncio.sleep(QUIET)
        self.assertEqual((link.gateway, self.gateway.received), (None, []))

    async def test_another_source_is_dropped_while_the_gateway_talks(self):
        link = await self.start()
        self.gateway.chatter()
        await self.until(self.synced)
        link._on_datagram(encode(Telegram(
            sender_ip=bytes(4), source=STRANGER, device_type=RELAY_TYPE,
            opcode=Opcode.READ_TEMPERATURE, target=(3, 1), payload=b"\x01")), OTHER_HOST)
        self.assertEqual((link.gateway, STRANGER in link.state.devices), (LOCALHOST, False))

    async def test_only_the_pinned_gateway_is_listened_to(self):
        link = await self.start(pinned_gateway=OTHER_HOST)
        self.gateway.chatter()
        await asyncio.sleep(QUIET)
        self.assertEqual((link.gateway, self.gateway.received, link.state.devices), (None, [], {}))

    async def test_the_pinned_gateway_is_read(self):
        await self.start(pinned_gateway=LOCALHOST)
        self.gateway.chatter()
        await self.until(self.synced)

    async def test_the_link_finds_the_gateway_and_reads_a_device(self):
        link = await self.start()
        self.gateway.chatter()
        await self.until(lambda: self.synced() and len(
            [t for t in self.gateway.received if t.opcode == Opcode.DISCOVERY]) == 2)
        device = link.state.devices[RELAY]
        self.assertEqual((link.gateway, device.name, device.levels, dict(device.channel_names)),
                         (LOCALHOST, "Küche", (0, 100), {1: "Łódź lamp", 2: "Ceiling"}))
        discoveries = [t for t in self.gateway.received if t.opcode == Opcode.DISCOVERY]
        self.assertEqual(len(discoveries), 2)
        now = asyncio.get_running_loop().time()
        self.assertTrue(now - PATIENCE < link.last_heard <= now)
        self.assertEqual((discoveries[0].source, discoveries[0].sender_ip),
                         (OWN, socket.inet_aton(LOCALHOST)))

    async def test_changes_are_reported_after_the_state_holds_them(self):
        seen = []
        self.changed = type("Recorder", (), {"append": lambda _, address: seen.append(
            (address, self.link.state.devices[address].levels))})()
        await self.start()
        self.gateway.chatter()
        await self.until(self.synced)
        self.assertIn((RELAY, (0, 100)), seen)

    async def test_control_is_refused_by_default(self):
        link = await self.start()
        self.gateway.chatter()
        await self.until(self.synced)
        with self.assertRaises(ControlForbidden):
            await link.set_level(RELAY, 1, 100)
        self.assertEqual(tuple(self.device.levels), (0, 100))

    async def test_an_allowed_command_returns_the_device_verdict(self):
        link = await self.start(control_allowed=True)
        self.gateway.chatter()
        await self.until(self.synced)
        self.assertTrue(await asyncio.wait_for(link.set_level(RELAY, 1, 100), PATIENCE))
        self.assertEqual(tuple(self.device.levels), (100, 100))
        self.assertEqual(link.state.devices[RELAY].levels, (100, 100))
        self.device.ignore_requests = None
        self.assertFalse(await asyncio.wait_for(link.set_level(RELAY, 1, 0), PATIENCE))

    async def floor_panel(self, **changes):
        """A link that knows the panel and has read one of its floors."""
        self.gateway.devices.append(panel())
        link = await self.start(floor_heating=frozenset({(PANEL, STUDY)}), **changes)
        self.gateway.chatter(source=PANEL, device_type=PANEL_TYPE)
        await self.until(lambda: PANEL in link.state.devices and STUDY in link.state.devices[PANEL].floors)
        return link

    async def test_floor_commands_return_the_panel_verdict(self):
        link = await self.floor_panel(control_allowed=True)
        self.assertTrue(await asyncio.wait_for(link.set_floor_power(PANEL, STUDY, False), PATIENCE))
        await self.until(lambda: not link.state.devices[PANEL].floors[STUDY].power)
        self.assertTrue(await asyncio.wait_for(link.set_floor_setpoint(PANEL, STUDY, 27), PATIENCE))
        await self.until(lambda: link.state.devices[PANEL].floors[STUDY].setpoint == 27)
        self.assertEqual(self.gateway.devices[-1].floors[STUDY], (0, 27))

    async def test_floor_control_is_refused_by_default(self):
        link = await self.floor_panel()
        with self.assertRaises(ControlForbidden):
            await link.set_floor_power(PANEL, STUDY, False)
        with self.assertRaises(ControlForbidden):
            await link.set_floor_setpoint(PANEL, STUDY, 27)
        self.assertEqual(self.gateway.devices[-1].floors[STUDY], (1, 25))

    async def ac_unit(self, **changes):
        """A link that knows the AC controller and has its status block."""
        self.gateway.devices.append(FakeDevice(address=AC, type_code=AC_TYPE, name="AC", ac_block=AC_HEAT_25))
        link = await self.start(**changes)
        self.gateway.chatter(source=AC, device_type=AC_TYPE)
        await self.until(lambda: AC in link.state.devices and link.state.devices[AC].ac is not None)
        return link

    async def test_an_ac_command_returns_the_controller_verdict(self):
        link = await self.ac_unit(control_allowed=True)
        self.assertTrue(await asyncio.wait_for(link.set_ac(AC, AC_NUMBER, fan=FAN_LOW), PATIENCE))
        self.assertEqual(link.state.devices[AC].ac.fan, FAN_LOW)
        self.assertEqual(self.gateway.devices[-1].ac_block, AC_FAN_LOW)
        command = link.set_ac(AC, AC_NUMBER, power=False, mode=MODE_COOL, fan=FAN_AUTO, setpoint=21)
        self.assertTrue(await asyncio.wait_for(command, PATIENCE))
        self.assertEqual(self.gateway.devices[-1].ac_block, bytes.fromhex("01001715191919110000001500"))

    async def test_a_mode_change_respects_the_setpoint_range_of_the_settings(self):
        link = await self.ac_unit(control_allowed=True, ac_setpoint_range=(21, 26))
        self.assertTrue(await asyncio.wait_for(link.set_ac(AC, AC_NUMBER, mode=MODE_COOL), PATIENCE))
        self.assertEqual(link.state.devices[AC].ac.setpoint, 21)  # AC_HEAT_25 stores 20 for cooling

    async def test_the_heat_pump_s_word_reported_before_a_gateway_is_known_is_kept(self):
        self.link = BusLink(LinkSettings(**{**self.settings, "pump_relay": (RELAY, 1)}), self.changed.append)
        self.link.report_pump(MODE_COOL)
        self.assertEqual((self.link.pump_mode, self.link.pump_conflict), (None, False))
        await self.link.start()
        self.gateway.chatter()
        await self.until(self.synced)
        self.assertEqual((self.link.pump_mode, self.link.pump_conflict), (MODE_COOL, True))  # the relay is off: heating
        self.link.report_pump(None)
        self.assertEqual((self.link.pump_mode, self.link.pump_conflict), (MODE_HEAT, False))

    async def test_the_heat_pump_guard_of_the_settings_corrects_a_unit(self):
        link = await self.ac_unit(control_allowed=True, pump_relay=(RELAY, 1), guarded_acs=frozenset({AC}))
        self.gateway.chatter()
        await self.until(self.synced)
        link.report_pump(MODE_COOL)
        await self.until(lambda: link.state.devices[AC].ac.mode == MODE_COOL)
        with self.assertRaises(ControlForbidden):
            await link.set_ac(AC, AC_NUMBER, mode=MODE_HEAT)
        self.assertTrue(await asyncio.wait_for(link.set_ac(AC, AC_NUMBER, fan=FAN_LOW), PATIENCE))

    async def test_a_listener_that_raises_is_logged_and_stops_nothing(self):
        def broken(address):
            raise RuntimeError("an entity failed to write its state")
        self.link = BusLink(LinkSettings(**{**self.settings, "control_allowed": True}), broken)
        with self.assertLogs(level="ERROR"):
            await self.link.start()
            self.gateway.chatter()
            await self.until(self.synced)
            self.assertTrue(await asyncio.wait_for(self.link.set_level(RELAY, 1, 100), PATIENCE))
        self.device.ignore_requests = None  # only the tick can give this command up
        self.assertFalse(await asyncio.wait_for(self.link.set_level(RELAY, 1, 0), PATIENCE))

    async def test_a_lost_socket_is_opened_again(self):
        link = await self.start(control_allowed=True)
        self.gateway.chatter()
        await self.until(self.synced)
        with self.assertLogs(level="WARNING"):
            link._transport.abort()  # the socket dies under the link; nothing public can do that
            await asyncio.sleep(QUIET)
        self.assertTrue(await asyncio.wait_for(link.set_level(RELAY, 1, 100), PATIENCE))
        self.assertEqual(tuple(self.device.levels), (100, 100))

    async def test_ac_control_is_refused_by_default(self):
        link = await self.ac_unit()
        with self.assertRaises(ControlForbidden):
            await link.set_ac(AC, AC_NUMBER, fan=FAN_LOW)
        self.assertEqual(self.gateway.devices[-1].ac_block, AC_HEAT_25)

    async def test_garbage_is_dropped_and_counted(self):
        link = await self.start()
        self.gateway.raw(b"not a buspro datagram")
        self.gateway.chatter()
        await self.until(self.synced)
        self.assertEqual(link.dropped, 1)

    async def test_stop_frees_the_port(self):
        link = await self.start()
        await link.stop()
        self.link = None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((LOCALHOST, self.settings["listen_port"]))


if __name__ == "__main__":
    unittest.main()
