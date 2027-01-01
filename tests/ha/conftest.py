"""A fake bus behind the integration: the link talks to it on 127.0.0.1, never on port 6000."""
import asyncio
import dataclasses

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components import hdl_bus
from custom_components.hdl_bus import config_flow
from tests.bus_simulator import FakeDevice
from tests.test_link import FakeGateway, free_port

DOMAIN = "hdl_bus"
LOCALHOST = "127.0.0.1"
PATIENCE = 5.0  # seconds a test waits for the bus to get somewhere
POLL = 0.01
FAST = {"send_pause": 0.005, "reply_timeout": 0.2, "tick": 0.002, "scan_gap": 0.05}  # seconds; a real bus is slower
RCU, RELAY, AC, PANEL, PROBE, STRANGER = (3, 1), (3, 51), (3, 21), (3, 31), (3, 41), (9, 9)
RELAY_TYPE, STRANGER_TYPE = 0x01EC, 0x7A01  # the second: a made-up type code that is in no table
AC_HEATS = bytes.fromhex("01001714191919110101001900")  # on, heat 25 °C, fan auto
RCU_LEVELS = (0,) * 31 + (100, 0, 0, 100)  # channels 32 and 35 are on


def house():
    return [
        FakeDevice(address=RCU, type_code=0x0E16, name="Room controller", levels=RCU_LEVELS),
        FakeDevice(address=RELAY, type_code=RELAY_TYPE, name="Kitchen", levels=(0, 100),
                   channel_names={1: "Worktop", 2: "Ceiling"}),
        FakeDevice(address=AC, type_code=0x0EE5, name="Study AC", ac_block=AC_HEATS),
        FakeDevice(address=PANEL, type_code=0x08E9, name="Hall panel", temperature=22.5, floors={0: (1, 26)}),
        FakeDevice(address=PROBE, type_code=0x0173, name="Floor probe", temperature=24.5),
    ]


async def until(ready):
    """Returns once `ready()` is true; fails after PATIENCE seconds."""
    async with asyncio.timeout(PATIENCE):
        while not ready():
            await asyncio.sleep(POLL)


class Bus:
    """The fake gateway, and what a test asks of the integration that listens to it."""

    def __init__(self, hass, gateway, link_port):
        self.hass, self.gateway, self.link_port = hass, gateway, link_port

    async def set_up(self, **options):
        """A loaded entry with these options that has heard every device of the house."""
        entry = MockConfigEntry(domain=DOMAIN, data={"gateway": LOCALHOST}, options=options)
        entry.add_to_hass(self.hass)
        assert await self.hass.config_entries.async_setup(entry.entry_id)
        await self.heard(entry)
        return entry

    async def heard(self, entry):
        """Waits until every device of the house has answered all it was asked at first."""
        self.gateway.chatter(RELAY, RELAY_TYPE)
        self.gateway.chatter(STRANGER, STRANGER_TYPE)
        link = entry.runtime_data.link
        await until(lambda: len(link.state.devices) == len(self.gateway.devices) and link.state.unrecognized
                    and all(device.synced and device.name for device in link.state.devices.values()))
        await self.hass.async_block_till_done()

    def entity(self, unique_id):
        """Entity id of an entity of the integration, or None."""
        platform = unique_id.split("-")[1]
        return er.async_get(self.hass).async_get_entity_id(platform, DOMAIN, unique_id)

    def state(self, unique_id):
        return self.hass.states.get(self.entity(unique_id))

    async def call(self, service, unique_id, **data):
        platform = unique_id.split("-")[1]
        await self.hass.services.async_call(
            platform, service, {"entity_id": self.entity(unique_id), **data}, blocking=True)

    def commands(self, opcode):
        """(target, payload) of every telegram of this operation the integration sent."""
        return [(sent.target, sent.payload) for sent in self.gateway.received if sent.opcode == opcode]


@pytest.fixture(autouse=True)
def mock_bluetooth_adapters():
    """In place of the plugin's fixture: it patches a function Home Assistant 2026.12 no longer has, and no
    test here needs bluetooth."""


@pytest.fixture
async def bus(hass, enable_custom_integrations, socket_enabled, monkeypatch):
    """The fake bus; an entry a test leaves loaded is unloaded at the end."""
    link_port, gateway_port = free_port(), free_port()
    real_settings = hdl_bus.link_settings

    def local_settings(*args, **kwargs):
        return dataclasses.replace(
            real_settings(*args, **kwargs), listen_host=LOCALHOST, listen_port=link_port,
            gateway_port=gateway_port, **FAST)

    for module in (hdl_bus, config_flow):
        monkeypatch.setattr(module, "link_settings", local_settings)
    monkeypatch.setattr(hdl_bus, "BUS_PORT", gateway_port)
    transport, gateway = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: FakeGateway(house(), link_port), local_addr=(LOCALHOST, gateway_port))
    yield Bus(hass, gateway, link_port)
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)
    transport.close()
