"""Setup, options, unload and diagnostics of the integration in a real Home Assistant."""
import asyncio
import json
import socket
from datetime import timedelta

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry

from custom_components.hdl_bus import config_flow
from custom_components.hdl_bus.const import WATCH_SECONDS
from custom_components.hdl_bus.link import shell

from .conftest import DOMAIN, LOCALHOST

PROFILE = {"channels": {"3.1": {"switch": [32], "protect": [25, 26]}}}
BAD_PROFILE = {"channels": {"3.1": {"switch": [25], "protect": [25, 26]}}}  # a relay of a curtain pair as a switch
CHATTER_PAUSE = 0.02  # seconds between two telegrams the bus carries by itself


async def test_the_flow_finds_the_gateway_and_asks_before_it_adds_it(hass, bus):
    async def chatter():
        while True:
            bus.gateway.chatter()
            await asyncio.sleep(CHATTER_PAUSE)

    chatting = asyncio.create_task(chatter())
    found = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    chatting.cancel()
    assert (found["type"], found["step_id"]) == (FlowResultType.FORM, "confirm")
    assert found["description_placeholders"] == {"gateway": LOCALHOST}
    assert hass.config_entries.async_entries(DOMAIN) == []

    added = await hass.config_entries.flow.async_configure(found["flow_id"], {})
    await hass.async_block_till_done()
    assert added["type"] is FlowResultType.CREATE_ENTRY
    assert added["data"] == {"gateway": LOCALHOST}
    assert dict(added["options"]) == {}
    assert added["result"].state is ConfigEntryState.LOADED


async def test_the_flow_ends_when_no_gateway_is_heard(hass, bus, monkeypatch):
    monkeypatch.setattr(config_flow, "SEARCH_SECONDS", CHATTER_PAUSE)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "no_gateway")


async def test_the_flow_tells_that_the_port_is_taken(hass, bus, monkeypatch):
    def taken(_host, _port):
        raise OSError("address already in use")

    monkeypatch.setattr(shell, "_shared_socket", taken)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "cannot_listen")
    assert "address already in use" in result["description_placeholders"]["error"]


async def test_the_options_refuse_a_bad_profile_and_take_a_good_one(hass, bus):
    entry = await bus.set_up()
    assert bus.entity("3.1-switch-32") is None
    form = await hass.config_entries.options.async_init(entry.entry_id)
    assert (form["type"], form["step_id"]) == (FlowResultType.FORM, "init")

    typed = {"control": True, "profile": BAD_PROFILE}
    refused = await hass.config_entries.options.async_configure(form["flow_id"], typed)
    assert refused["type"] is FlowResultType.FORM
    assert refused["errors"] == {"profile": "bad_profile"}
    assert "3.1/25" in refused["description_placeholders"]["error"]
    assert {str(key): key.description["suggested_value"] for key in refused["data_schema"].schema} == typed
    assert dict(entry.options) == {}

    taken = await hass.config_entries.options.async_configure(
        form["flow_id"], {"control": True, "profile": PROFILE})
    assert taken["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert dict(entry.options) == {"control": True, "profile": PROFILE}
    await bus.heard(entry)  # loaded again with the new options
    assert bus.state("3.1-switch-32").state == "on"


async def test_a_stored_profile_that_no_longer_parses_stops_the_setup(hass, bus):
    """The default instead would open the protected channels to commands."""
    entry = MockConfigEntry(domain=DOMAIN, data={"gateway": LOCALHOST}, options={"profile": BAD_PROFILE})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "3.1/25" in entry.reason


async def test_unload_stops_the_link(hass, bus):
    entry = await bus.set_up()
    link = entry.runtime_data.link
    assert await hass.config_entries.async_unload(entry.entry_id)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as alone:
        alone.bind((LOCALHOST, bus.link_port))  # refused while the link holds the port
    heard, asked = link.last_heard, len(bus.gateway.received)
    bus.gateway.chatter()
    await asyncio.sleep(CHATTER_PAUSE)
    assert (link.last_heard, len(bus.gateway.received)) == (heard, asked)


async def test_diagnostics_tell_the_devices_and_hide_the_gateway(hass, bus, hass_client):
    entry = await bus.set_up(profile=PROFILE)
    bus.gateway.raw(b"not a telegram")
    await asyncio.sleep(CHATTER_PAUSE)
    told = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert told["unrecognized"] == [{"address": "9.9", "type_code": "0x7A01"}]
    assert told["dropped_datagrams"] == 1
    assert told["options"] == {"profile": PROFILE}
    kitchen = next(device for device in told["devices"] if device["address"] == "3.51")
    assert kitchen == {
        "address": "3.51", "type_code": "0x01EC", "kind": "relay", "name": "Kitchen", "available": True,
        "levels": [0, 100], "channel_names": {"1": "Worktop", "2": "Ceiling"}}
    assert LOCALHOST not in json.dumps(told)


async def test_an_unknown_device_is_logged_once(hass, bus, caplog):
    await bus.set_up()
    for rounds in (1, 2):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=rounds * WATCH_SECONDS + 1))
        await hass.async_block_till_done()
    told = [record.getMessage() for record in caplog.records if "unknown type code" in record.getMessage()]
    assert len(told) == 1
    assert "9.9" in told[0] and "0x7A01" in told[0]
