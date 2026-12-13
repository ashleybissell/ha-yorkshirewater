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
from yorkshirewater_client import (
    AuthError,
    CaptchaRequiredError,
    InvalidCredentialsError,
    LoginPageChangedError,
    Meter,
    MeterStatus,
    RateLimitError,
    SessionExpiredError,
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

_LOGGER = logging.getLogger(__name__)

COOKIE_SCHEMA = vol.Schema(
    {vol.Required(CONF_COOKIES): TextSelector(TextSelectorConfig(multiline=True))}
)


def password_schema(email: str | None = None) -> vol.Schema:
    """Email and password form."""
    key = vol.Required(CONF_EMAIL, default=email) if email else vol.Required(CONF_EMAIL)
    return vol.Schema(
        {
            key: TextSelector(
                TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
            ),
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


def _candidate(meter: Meter) -> MeterCandidate:
    prop = meter.prop
    start = meter.details.start_date
    return MeterCandidate(
        account_reference=prop.account_reference if prop else None,
        display_account_reference=prop.display_account_reference if prop else None,
        account_status=prop.account_status if prop else None,
        address=(prop.address.formatted() or None) if prop else None,
        meter_reference=meter.reference,
        meter_start_date=start.isoformat() if start else None,
        live=meter.status is MeterStatus.LIVE,
    )


async def async_discover_meters(
    hass: HomeAssistant,
    *,
    cookies: dict[str, str] | None = None,
    email: str | None = None,
    password: str | None = None,
) -> tuple[dict[str, str], list[MeterCandidate]]:
    """Sign in and list each property's meter. Returns the rotated cookies too."""
    client = YorkshireWaterClient(
        create_http_client(hass), cookies=cookies, email=email, password=password
    )
    await client.sign_in()
    discovery = await client.discover_meters()
    candidates = [_candidate(m) for m in discovery.meters]
    if not any(c.meter_reference for c in candidates):
        _LOGGER.warning(
            "Yorkshire Water returned no smart meter for this login "
            "(%d properties found). Requests made: %s",
            len([m for m in discovery.meters if m.prop]),
            "; ".join(f"{c.path} -> {c.status or c.error}" for c in discovery.calls) or "none",
        )
    return client.cookies, candidates


def _error_key(err: YorkshireWaterError) -> str:
    """Translate a library error into a config flow error key."""
    if isinstance(err, InvalidCredentialsError):
        return "invalid_auth"
    if isinstance(err, CaptchaRequiredError):
        return "captcha_required"
    if isinstance(err, LoginPageChangedError):
        return "login_page_changed"
    if isinstance(err, SessionExpiredError):
        return "cookies_expired"
    if isinstance(err, RateLimitError):
        return "rate_limited"
    if isinstance(err, AuthError):
        return "invalid_auth"
    return "cannot_connect"


async def _async_validate(
    hass: HomeAssistant, raw_cookies: str
) -> tuple[dict[str, str] | None, list[MeterCandidate], str | None]:
    """Return (cookies, candidates, error_key) for pasted cookies."""
    try:
        cookies = parse_cookies(raw_cookies)
    except ValueError:
        return None, [], "invalid_cookie_format"
    return await _async_run(hass, cookies=cookies)


async def _async_validate_password(
    hass: HomeAssistant, email: str, password: str
) -> tuple[dict[str, str] | None, list[MeterCandidate], str | None]:
    """Sign in with a password. Returns (cookies, candidates, error_key)."""
    return await _async_run(hass, email=email.strip(), password=password)


async def _async_run(
    hass: HomeAssistant,
    *,
    cookies: dict[str, str] | None = None,
    email: str | None = None,
    password: str | None = None,
) -> tuple[dict[str, str] | None, list[MeterCandidate], str | None]:
    try:
        rotated, candidates = await async_discover_meters(
            hass, cookies=cookies, email=email, password=password
        )
    except YorkshireWaterError as err:
        key = _error_key(err)
        _LOGGER.warning("Yorkshire Water sign-in or lookup failed (%s): %r", key, err)
        return None, [], key
    except Exception:
        _LOGGER.exception("Unexpected error talking to Yorkshire Water")
        return None, [], "unknown"
    return rotated, candidates, None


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

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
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
            cookies, candidates, error = await _async_validate(self.hass, user_input[CONF_COOKIES])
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

    async def async_step_meter(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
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

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Handle an expired session or rejected password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a fresh login."""
        return await self._async_refresh_login(
            "reauth_confirm", user_input, self._get_reauth_entry()
        )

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

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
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
                        NumberSelectorConfig(min=0, max=30, step=1, mode=NumberSelectorMode.BOX)
                    ),
                    vol.Required(
                        CONF_UNUSUAL_FACTOR,
                        default=options.get(CONF_UNUSUAL_FACTOR, DEFAULT_UNUSUAL_FACTOR),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=1.1,
                            max=10,
                            step=0.1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="×",
                        )
                    ),
                    vol.Required(
                        CONF_UNUSUAL_MIN_EXCESS,
                        default=options.get(CONF_UNUSUAL_MIN_EXCESS, DEFAULT_UNUSUAL_MIN_EXCESS),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=0,
                            max=5000,
                            step=10,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="L",
                        )
                    ),
                }
            ),
        )
