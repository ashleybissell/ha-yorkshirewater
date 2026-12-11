"""Repair flow: paste fresh cookies straight from the Repairs panel."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult

from .config_flow import (
    COOKIE_SCHEMA,
    _async_validate,
    _async_validate_password,
    password_schema,
)
from .const import CONF_COOKIES, CONF_EMAIL, CONF_METER_REFERENCE, CONF_PASSWORD


class SessionRepairFlow(RepairsFlow):
    """Ask for new cookies, check them and reload the entry."""

    def __init__(self, entry_id: str) -> None:
        """Initialise the flow."""
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Show the cookie form."""
        errors: dict[str, str] = {}
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="unknown")
        use_password = CONF_PASSWORD in entry.data
        if user_input is not None:
            extra: dict[str, str] = {}
            if use_password:
                cookies, candidates, error = await _async_validate_password(
                    self.hass, user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
                )
                extra = {
                    CONF_EMAIL: user_input[CONF_EMAIL].strip(),
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
            else:
                cookies, candidates, error = await _async_validate(
                    self.hass, user_input[CONF_COOKIES]
                )
            if error:
                errors["base"] = error
            elif not any(c.meter_reference == entry.data[CONF_METER_REFERENCE] for c in candidates):
                errors["base"] = "wrong_account"
            else:
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_COOKIES: cookies, **extra}
                )
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_create_entry(data={})
        schema = password_schema(entry.data.get(CONF_EMAIL)) if use_password else COOKIE_SCHEMA
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "meter": str(entry.data[CONF_METER_REFERENCE]),
                "portal_url": "https://my.yorkshirewater.com",
                "cookie_url": "https://login.yorkshirewater.com",
            },
        )


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    """Create the fix flow."""
    return SessionRepairFlow(str((data or {})["entry_id"]))
