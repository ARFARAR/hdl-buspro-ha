"""Setup from the UI: search for the gateway, the user confirms the address found. Options: whether commands
are allowed, and the profile of the house."""
import asyncio
from typing import Any

import probatio

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers.selector import ObjectSelector

from . import link_settings
from .const import (
    BUS_PORT, CONF_CONTROL, CONF_GATEWAY, CONF_PROFILE, CONTROL_DEFAULT, DOMAIN, SEARCH_POLL, SEARCH_SECONDS,
)
from .link import BusLink
from .profile import Profile, ProfileError, parse_profile

OPTIONS_SCHEMA = probatio.Schema({
    probatio.Required(CONF_CONTROL, default=CONTROL_DEFAULT): bool,
    probatio.Optional(CONF_PROFILE): ObjectSelector(),
})


class HdlBusConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._gateway: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> "HdlBusOptionsFlow":
        return HdlBusOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        try:
            self._gateway = await _search()
        except OSError as error:  # the port is held by a program that does not share it
            return self.async_abort(
                reason="cannot_listen", description_placeholders={"port": str(BUS_PORT), "error": str(error)})
        if self._gateway is None:
            return self.async_abort(reason="no_gateway")
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Stores the gateway only once the user confirmed it."""
        if user_input is not None:
            return self.async_create_entry(title=self._gateway, data={CONF_GATEWAY: self._gateway})
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm", description_placeholders={"gateway": self._gateway})


class HdlBusOptionsFlow(OptionsFlowWithReload):
    """One form; a profile that does not parse is shown again as it was typed, with what is wrong in it."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors, problem = {}, ""
        if user_input is not None:
            try:
                parse_profile(user_input.get(CONF_PROFILE))
            except ProfileError as error:
                errors, problem = {CONF_PROFILE: "bad_profile"}, str(error)
            else:
                return self.async_create_entry(data=user_input)
        shown = self.config_entry.options if user_input is None else user_input
        return self.async_show_form(
            step_id="init", data_schema=self.add_suggested_values_to_schema(OPTIONS_SCHEMA, shown),
            errors=errors, description_placeholders={"error": problem})


async def _search() -> str | None:
    """The gateway heard within SEARCH_SECONDS, or None; the link of the search is always stopped."""
    link = BusLink(link_settings(None, Profile(), control_allowed=False), _no_entities)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SEARCH_SECONDS
    await link.start()
    try:
        while link.gateway is None and loop.time() < deadline:
            await asyncio.sleep(SEARCH_POLL)
    finally:
        await link.stop()
    return link.gateway


def _no_entities(_address) -> None:
    """The search only needs the gateway: device changes are not shown anywhere yet."""
