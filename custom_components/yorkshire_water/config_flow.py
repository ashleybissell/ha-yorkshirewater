"""Config flow for the Yorkshire Water integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from pyyorkshirewater import (
    CookieSessionExpiredError,
    YorkshireWaterAuthError,
    YorkshireWaterClient,
    YorkshireWaterError,
)

from .const import (
    CONF_ACCOUNT_REFERENCE,
    CONF_ACCOUNT_STATUS,
    CONF_ADDRESS,
    CONF_COOKIES,
    CONF_DISPLAY_ACCOUNT_REFERENCE,
    CONF_EMAIL,
    CONF_HOUSEHOLD_SIZE,
    CONF_INCLUDE_SEWERAGE,
    CONF_METER_REFERENCE,
    CONF_METER_START_DATE,
    CONF_PASSWORD,
    CONF_STANDING_CHARGE,
    CONF_UNUSUAL_FACTOR,
    CONF_UNUSUAL_MIN_EXCESS,
    DEFAULT_HOUSEHOLD_SIZE,
    DEFAULT_INCLUDE_SEWERAGE,
    DEFAULT_STANDING_CHARGE,
    DEFAULT_UNUSUAL_FACTOR,
    DEFAULT_UNUSUAL_MIN_EXCESS,
    DOMAIN,
)
from .cookies import parse_cookies
from .http_client import create_http_client
from .password_login import PasswordLoginError, async_password_login

_LOGGER = logging.getLogger(__name__)

COOKIE_SCHEMA = vol.Schema(
    {vol.Required(CONF_COOKIES): TextSelector(TextSelectorConfig(multiline=True))}
)


def password_schema(email: str | None = None) -> vol.Schema:
    """Email and password form."""
    key = vol.Required(CONF_EMAIL, default=email) if email else vol.Required(CONF_EMAIL)
    return vol.Schema(
        {
            key: TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")),
            vol.Required(CONF_PASSWORD): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
            ),
        }
    )


PLACEHOLDERS = {
    "portal_url": "https://my.yorkshirewater.com",
    "cookie_url": "https://login.yorkshirewater.com",
}


@dataclass(slots=True)
class MeterCandidate:
    """A property on the account and its smart meter, if it has one."""

    account_reference: str | None
    display_account_reference: str | None
    account_status: str | None
    address: str | None
    meter_reference: str | None
    meter_start_date: str | None
    live: bool

    def as_entry_data(self, cookies: dict[str, str]) -> dict[str, Any]:
        """Return config entry data for this meter."""
        return {
            CONF_COOKIES: cookies,
            CONF_ACCOUNT_REFERENCE: self.account_reference,
            CONF_DISPLAY_ACCOUNT_REFERENCE: self.display_account_reference,
            CONF_ACCOUNT_STATUS: self.account_status,
            CONF_ADDRESS: self.address,
            CONF_METER_REFERENCE: self.meter_reference,
            CONF_METER_START_DATE: self.meter_start_date,
        }


async def async_discover_meters(
    hass: HomeAssistant, cookies: dict[str, str]
) -> tuple[dict[str, str], list[MeterCandidate]]:
    """Log in and list each property's meter. Returns the rotated cookies too."""
    http = create_http_client(hass)
    client = YorkshireWaterClient(cookies=cookies, http_client=http)
    await client.login()
    candidates: list[MeterCandidate] = []
    properties = await client.iter_properties()
    if not properties:
        details = await client.get_meter_details()
        current = await client.get_current_consumption()
        candidates.append(
            MeterCandidate(
                account_reference=None,
                display_account_reference=None,
                account_status=None,
                address=None,
                meter_reference=details.meter_reference,
                meter_start_date=(
                    details.start_date.isoformat() if details.start_date else None
                ),
                live=current.is_meter_bau,
            )
        )
    for prop in properties:
        details = await client.get_meter_details(
            account_reference=prop.account_reference or None
        )
        _LOGGER.debug(
            "Property %s: scoped meter details -> meter %s (raw keys %s)",
            prop.display_account_reference or "?",
            details.meter_reference,
            sorted(details.raw),
        )
        live = False
        if details.meter_reference:
            current = await client.get_current_consumption(
                meter_reference=details.meter_reference
            )
            live = current.is_meter_bau
        candidates.append(
            MeterCandidate(
                account_reference=prop.account_reference or None,
                display_account_reference=prop.display_account_reference or None,
                account_status=prop.account_status,
                address=prop.address.formatted() or None,
                meter_reference=details.meter_reference,
                meter_start_date=(
                    details.start_date.isoformat() if details.start_date else None
                ),
                live=live,
            )
        )
    if properties and not any(c.meter_reference for c in candidates):
        # Yorkshire Water sometimes only answers the unscoped meter-details
        # call (the one the website itself makes) and returns "not found"
        # when it is scoped to a property. Try that before giving up.
        try:
            details = await client.get_meter_details()
            _LOGGER.debug(
                "Unscoped meter details -> meter %s (raw keys %s)",
                details.meter_reference,
                sorted(details.raw),
            )
            if details.meter_reference:
                current = await client.get_current_consumption(
                    meter_reference=details.meter_reference
                )
                first = candidates[0]
                first.meter_reference = details.meter_reference
                first.meter_start_date = (
                    details.start_date.isoformat() if details.start_date else None
                )
                first.live = current.is_meter_bau
        except YorkshireWaterError as err:
            _LOGGER.warning("Unscoped meter lookup failed: %s", err)
    if not any(c.meter_reference for c in candidates):
        _LOGGER.warning(
            "Yorkshire Water returned no smart meter for this login "
            "(%d properties found). Enable debug logging for "
            "custom_components.yorkshire_water.config_flow to see what "
            "each lookup returned",
            len(properties),
        )
    return client.cookies, candidates


async def _async_validate(
    hass: HomeAssistant, raw_cookies: str
) -> tuple[dict[str, str] | None, list[MeterCandidate], str | None]:
    """Return (cookies, candidates, error_key)."""
    try:
        cookies = parse_cookies(raw_cookies)
    except ValueError:
        return None, [], "invalid_cookie_format"
    try:
        cookies, candidates = await async_discover_meters(hass, cookies)
    except CookieSessionExpiredError:
        return None, [], "cookies_expired"
    except YorkshireWaterAuthError as err:
        _LOGGER.warning("Yorkshire Water rejected the cookies: %r", err)
        return None, [], "invalid_auth"
    except YorkshireWaterError as err:
        _LOGGER.warning("Could not reach Yorkshire Water with cookies: %r", err)
        return None, [], "cannot_connect"
    except Exception:
        _LOGGER.exception("Unexpected error validating Yorkshire Water cookies")
        return None, [], "unknown"
    return cookies, candidates, None


async def _async_validate_password(
    hass: HomeAssistant, email: str, password: str
) -> tuple[dict[str, str] | None, list[MeterCandidate], str | None]:
    """Sign in with a password, then look up meters. Returns (cookies, candidates, error)."""
    try:
        cookies = await async_password_login(hass, email.strip(), password)
    except PasswordLoginError as err:
        _LOGGER.warning("Yorkshire Water password sign-in failed: %s", err.reason)
        return None, [], err.reason
    except Exception:
        _LOGGER.exception("Unexpected error during Yorkshire Water login")
        return None, [], "unknown"
    try:
        cookies, candidates = await async_discover_meters(hass, cookies)
    except YorkshireWaterError as err:
        _LOGGER.warning("Signed in, but looking up meters failed: %r", err)
        return None, [], "cannot_connect"
    except Exception:
        _LOGGER.exception("Unexpected error looking up Yorkshire Water meters")
        return None, [], "unknown"
    return cookies, candidates, None


class YorkshireWaterConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Yorkshire Water."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise the flow."""
        self._cookies: dict[str, str] = {}
        self._meters: list[MeterCandidate] = []
        self._credentials: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> YorkshireWaterOptionsFlow:
        """Return the options flow."""
        return YorkshireWaterOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how to sign in."""
        return self.async_show_menu(step_id="user", menu_options=["password", "cookies"])

    async def async_step_password(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in with email and password (recommended)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            cookies, candidates, error = await _async_validate_password(
                self.hass, user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
            )
            if error:
                errors["base"] = error
            else:
                self._credentials = {
                    CONF_EMAIL: user_input[CONF_EMAIL].strip(),
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
                return await self._async_after_login(cookies, candidates)
        return self.async_show_form(
            step_id="password",
            data_schema=password_schema(),
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )

    async def async_step_cookies(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Paste browser cookies (fallback if password login stops working)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            cookies, candidates, error = await _async_validate(
                self.hass, user_input[CONF_COOKIES]
            )
            if error:
                errors["base"] = error
            else:
                return await self._async_after_login(cookies, candidates)
        return self.async_show_form(
            step_id="cookies",
            data_schema=COOKIE_SCHEMA,
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )

    async def _async_after_login(
        self, cookies: dict[str, str] | None, candidates: list[MeterCandidate]
    ) -> ConfigFlowResult:
        assert cookies is not None
        self._cookies = cookies
        self._meters = [c for c in candidates if c.meter_reference]
        if not self._meters:
            return self.async_abort(reason="no_smart_meter")
        if len(self._meters) == 1:
            return await self._async_create(self._meters[0])
        return await self.async_step_meter()

    async def async_step_meter(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a meter when the account has more than one property."""
        if user_input is not None:
            chosen = next(
                m for m in self._meters if m.meter_reference == user_input[CONF_METER_REFERENCE]
            )
            return await self._async_create(chosen)

        options = [
            SelectOptionDict(
                value=m.meter_reference or "",
                label=f"{m.address or m.display_account_reference or 'Property'} "
                f"(meter {m.meter_reference}{'' if m.live else ', not live yet'})",
            )
            for m in self._meters
        ]
        return self.async_show_form(
            step_id="meter",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_METER_REFERENCE): SelectSelector(
                        SelectSelectorConfig(options=options)
                    )
                }
            ),
        )

    async def _async_create(self, meter: MeterCandidate) -> ConfigFlowResult:
        assert meter.meter_reference
        await self.async_set_unique_id(meter.meter_reference)
        self._abort_if_unique_id_configured()
        if not meter.live:
            return self.async_abort(
                reason="meter_not_live",
                description_placeholders={"meter": meter.meter_reference},
            )
        title = (
            f"Yorkshire Water {meter.display_account_reference}"
            if meter.display_account_reference
            else f"Yorkshire Water {meter.meter_reference}"
        )
        return self.async_create_entry(
            title=title, data={**meter.as_entry_data(self._cookies), **self._credentials}
        )

    # ------------------------------------------------- reauth and reconfigure

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle an expired session or rejected password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a fresh login."""
        return await self._async_refresh_login("reauth_confirm", user_input, self._get_reauth_entry())

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user update the login at any time."""
        return await self._async_refresh_login(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    async def _async_refresh_login(
        self, step_id: str, user_input: dict[str, Any] | None, entry: Any
    ) -> ConfigFlowResult:
        use_password = CONF_PASSWORD in entry.data
        errors: dict[str, str] = {}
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
            match = next(
                (c for c in candidates if c.meter_reference == entry.data[CONF_METER_REFERENCE]),
                None,
            )
            if error:
                errors["base"] = error
            elif match is None:
                errors["base"] = "wrong_account"
            else:
                assert cookies is not None
                return self.async_update_reload_and_abort(
                    entry, data_updates={**match.as_entry_data(cookies), **extra}
                )

        schema = password_schema(entry.data.get(CONF_EMAIL)) if use_password else COOKIE_SCHEMA
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=PLACEHOLDERS,
        )


class YorkshireWaterOptionsFlow(OptionsFlowWithReload):
    """Cost options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_INCLUDE_SEWERAGE,
                        default=options.get(CONF_INCLUDE_SEWERAGE, DEFAULT_INCLUDE_SEWERAGE),
                    ): BooleanSelector(),
                    vol.Required(
                        CONF_STANDING_CHARGE,
                        default=options.get(CONF_STANDING_CHARGE, DEFAULT_STANDING_CHARGE),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=0,
                            max=10,
                            step="any",
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="GBP/day",
                        )
                    ),
                    vol.Required(
                        CONF_HOUSEHOLD_SIZE,
                        default=options.get(CONF_HOUSEHOLD_SIZE, DEFAULT_HOUSEHOLD_SIZE),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=0, max=30, step=1, mode=NumberSelectorMode.BOX
                        )
                    ),
                    vol.Required(
                        CONF_UNUSUAL_FACTOR,
                        default=options.get(CONF_UNUSUAL_FACTOR, DEFAULT_UNUSUAL_FACTOR),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=1.1, max=10, step=0.1, mode=NumberSelectorMode.BOX, unit_of_measurement="×"
                        )
                    ),
                    vol.Required(
                        CONF_UNUSUAL_MIN_EXCESS,
                        default=options.get(CONF_UNUSUAL_MIN_EXCESS, DEFAULT_UNUSUAL_MIN_EXCESS),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=0, max=5000, step=10, mode=NumberSelectorMode.BOX, unit_of_measurement="L"
                        )
                    ),
                }
            ),
        )
