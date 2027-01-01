"""What a user can attach to a report: the devices the bus showed, known and unknown, and the options."""
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import HdlBusConfigEntry, device_identifier
from .bus import Device
from .const import CONF_GATEWAY

TO_REDACT = (CONF_GATEWAY,)  # an address inside the user's network


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: HdlBusConfigEntry) -> dict[str, Any]:
    link = entry.runtime_data.link
    return {
        "entry": async_redact_data(entry.data, TO_REDACT),
        "options": dict(entry.options),
        "devices": [_device(device) for _address, device in sorted(link.state.devices.items())],
        "unrecognized": [{"address": device_identifier(address), "type_code": _hex(type_code)}
                         for address, type_code in sorted(link.state.unrecognized.items())],
        "dropped_datagrams": link.dropped,
    }


def _device(device: Device) -> dict[str, Any]:
    return {
        "address": device_identifier(device.address), "type_code": _hex(device.type_code),
        "kind": device.kind.name.lower(), "name": device.name, "available": device.available,
        "levels": device.levels, "channel_names": dict(device.channel_names),
    }


def _hex(type_code: int) -> str:
    return f"0x{type_code:04X}"
