"""The Yorkshire Water smart meter integration."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import slugify
from yorkshirewater_client import YorkshireWaterClient

from .const import CONF_COOKIES, CONF_EMAIL, CONF_METER_REFERENCE, CONF_PASSWORD, DOMAIN
from .coordinator import YorkshireWaterCoordinator
from .http_client import create_http_client

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]

SERVICE_REIMPORT = "reimport"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_START_DATE = "start_date"

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type YorkshireWaterConfigEntry = ConfigEntry[YorkshireWaterCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the re-import action."""

    async def _reimport(call: ServiceCall) -> None:
        entry = hass.config_entries.async_get_entry(call.data[ATTR_CONFIG_ENTRY_ID])
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="entry_not_found"
            )
        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="entry_not_loaded"
            )
        await entry.runtime_data.async_reimport(call.data[ATTR_START_DATE])

    hass.services.async_register(
        DOMAIN,
        SERVICE_REIMPORT,
        _reimport,
        schema=vol.Schema(
            {
                vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
                vol.Required(ATTR_START_DATE): cv.date,
            }
        ),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: YorkshireWaterConfigEntry) -> bool:
    """Set up Yorkshire Water from a config entry."""
    http = create_http_client(hass)

    client = YorkshireWaterClient(
        http,
        cookies=dict(entry.data.get(CONF_COOKIES) or {}),
        email=entry.data.get(CONF_EMAIL),
        password=entry.data.get(CONF_PASSWORD),
    )
    coordinator = YorkshireWaterCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: YorkshireWaterConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: YorkshireWaterConfigEntry) -> None:
    """Delete imported statistics when the integration is removed."""
    for key in ("session_expired", "session_at_risk"):
        ir.async_delete_issue(hass, DOMAIN, f"{key}_{entry.entry_id}")
    slug = slugify(entry.data[CONF_METER_REFERENCE])
    get_instance(hass).async_clear_statistics(
        [
            f"{DOMAIN}:{slug}_water_consumption",
            f"{DOMAIN}:{slug}_water_cost",
        ]
    )
