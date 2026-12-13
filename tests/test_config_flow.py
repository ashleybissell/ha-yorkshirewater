"""Config flow, options flow and repair flow tests (100% of config_flow.py)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yorkshirewater_client import (
    AuthError,
    CallRecord,
    CannotConnectError,
    CaptchaRequiredError,
    CurrentConsumption,
    Discovery,
    InvalidCredentialsError,
    LoginPageChangedError,
    Meter,
    MeterDetails,
    Property,
    RateLimitError,
    SessionExpiredError,
    YorkshireWaterError,
)

from custom_components.yorkshire_water.config_flow import (
    MeterCandidate,
    _async_validate,
    _async_validate_password,
    async_discover_meters,
)
from custom_components.yorkshire_water.const import (
    CONF_COOKIES,
    CONF_EMAIL,
    CONF_METER_REFERENCE,
    CONF_PASSWORD,
    DOMAIN,
)
from custom_components.yorkshire_water.repairs import async_create_fix_flow

METER = "YW123456"
CFG = "custom_components.yorkshire_water.config_flow"


def _meter(ref: str | None = METER, live: bool = True, **kw) -> MeterCandidate:
    return MeterCandidate(
        account_reference=kw.get("account", "opaque"),
        display_account_reference=kw.get("display", "1234567890123456"),
        account_status="Live",
        address=kw.get("address", "1 Test Street"),
        meter_reference=ref,
        meter_start_date="2026-11-01",
        live=live,
    )


def _entry(password: bool = False, hass: HomeAssistant | None = None) -> MockConfigEntry:
    data = _meter().as_entry_data({"idsrv": "old"})
    if password:
        data |= {CONF_EMAIL: "me@example.com", CONF_PASSWORD: "pw"}
    entry = MockConfigEntry(domain=DOMAIN, unique_id=METER, data=data)
    if hass:
        entry.add_to_hass(hass)
    return entry


async def _start(hass: HomeAssistant, step: str) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": step})


# ---------------------------------------------------------------- discovery


def _lib_meter(ref: str | None = METER, live: bool = True, with_prop: bool = True) -> Meter:
    prop = (
        Property.from_api(
            {
                "accountReference": "opaque",
                "displayAccountReference": "1234567890123456",
                "accountStatus": "Live",
                "address": {
                    "houseNumber": "1",
                    "addressLine1": "Test Street",
                    "postcode": "LS1 1AA",
                },
            }
        )
        if with_prop
        else None
    )
    details = (
        MeterDetails.from_api({"meterReference": ref, "installedDate": "2026-11-01T00:00:00"})
        if ref
        else MeterDetails.empty()
    )
    current = CurrentConsumption.from_api({"isMeterBau": live}) if ref else None
    return Meter(prop, details, current, "123456789012345")


def _fake_client(meters: list[Meter], calls: list[CallRecord] | None = None) -> MagicMock:
    client = MagicMock()
    client.cookies = {"idsrv": "rotated"}
    client.sign_in = AsyncMock()
    client.discover_meters = AsyncMock(return_value=Discovery(meters, calls or []))
    return client


async def test_discover_meters(hass: HomeAssistant) -> None:
    client = _fake_client(
        [_lib_meter(), _lib_meter(ref=None), _lib_meter(live=False, with_prop=False)]
    )
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client) as cls:
        cookies, candidates = await async_discover_meters(
            hass, cookies={"idsrv": "a"}, email="me@example.com", password="pw"
        )
    assert cookies == {"idsrv": "rotated"}
    assert cls.call_args.kwargs == {
        "cookies": {"idsrv": "a"},
        "email": "me@example.com",
        "password": "pw",
    }
    client.sign_in.assert_awaited_once()
    first, second, third = candidates
    assert first.meter_reference == METER
    assert first.live
    assert first.meter_start_date == "2026-11-01"
    # The opaque token is what billing needs; the display number is for titles.
    assert first.account_reference == "opaque"
    assert first.display_account_reference == "1234567890123456"
    assert first.address == "1, Test Street, LS1 1AA"
    assert second.meter_reference is None
    assert not second.live
    assert third.account_reference is None
    assert third.address is None
    assert not third.live


async def test_discover_meters_none_found_logs_calls(hass: HomeAssistant) -> None:
    calls = [
        CallRecord("/account/smartmeter/meter-details", 404, []),
        CallRecord("/x", None, [], "boom"),
    ]
    client = _fake_client([_lib_meter(ref=None)], calls)
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client), patch(f"{CFG}._LOGGER") as log:
        _, candidates = await async_discover_meters(hass, cookies={"idsrv": "a"})
    assert candidates[0].meter_reference is None
    message = log.warning.call_args.args[0] % log.warning.call_args.args[1:]
    assert "returned no smart meter" in message
    assert "meter-details -> 404" in message
    assert "/x -> boom" in message

    # Nothing at all (no properties, no calls) still logs rather than crashing.
    client = _fake_client([])
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        _, candidates = await async_discover_meters(hass, cookies={"idsrv": "a"})
    assert candidates == []


# --------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("exc", "key"),
    [
        (SessionExpiredError("x"), "cookies_expired"),
        (InvalidCredentialsError("x"), "invalid_auth"),
        (CaptchaRequiredError("x"), "captcha_required"),
        (LoginPageChangedError("x"), "login_page_changed"),
        (AuthError("x"), "invalid_auth"),
        (RateLimitError("x", retry_after=5), "rate_limited"),
        (CannotConnectError("x"), "cannot_connect"),
        (YorkshireWaterError("x"), "cannot_connect"),
        (RuntimeError("x"), "unknown"),
    ],
)
async def test_validate_errors(hass: HomeAssistant, exc: Exception, key: str) -> None:
    with patch(f"{CFG}.async_discover_meters", side_effect=exc):
        assert await _async_validate(hass, "idsrv=a") == (None, [], key)
        assert await _async_validate_password(hass, " me@example.com ", "pw") == (None, [], key)


async def test_validate_bad_cookie_text(hass: HomeAssistant) -> None:
    assert await _async_validate(hass, "garbage") == (None, [], "invalid_cookie_format")


async def test_validate_success(hass: HomeAssistant) -> None:
    with patch(f"{CFG}.async_discover_meters", return_value=({"a": "b"}, [_meter()])) as discover:
        cookies, candidates, error = await _async_validate(hass, "idsrv=a")
        assert (cookies, len(candidates), error) == ({"a": "b"}, 1, None)
        assert discover.call_args.kwargs["cookies"] == {"idsrv": "a"}
        await _async_validate_password(hass, " me@example.com ", "pw")
        assert discover.call_args.kwargs["email"] == "me@example.com"
        assert discover.call_args.kwargs["password"] == "pw"


# ------------------------------------------------------------- user config


async def test_menu_and_cookie_flow_single_meter(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cookies"}
    )
    with (
        patch(f"{CFG}.async_discover_meters", return_value=({"idsrv": "a"}, [_meter(display="")])),
        patch("custom_components.yorkshire_water.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # No display reference, so the title falls back to the meter reference.
    assert result["title"] == f"Yorkshire Water {METER}"
    assert "password" not in result["data"]


@pytest.mark.parametrize(
    ("exc", "key"),
    [(SessionExpiredError("x"), "cookies_expired"), (YorkshireWaterError("x"), "cannot_connect")],
)
async def test_cookie_flow_error_then_retry(hass: HomeAssistant, exc, key) -> None:
    result = await _start(hass, "cookies")
    with patch(f"{CFG}.async_discover_meters", side_effect=exc):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": key}


async def test_password_flow_error(hass: HomeAssistant) -> None:
    result = await _start(hass, "password")
    with patch(f"{CFG}.async_discover_meters", side_effect=InvalidCredentialsError("bad")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "me@example.com", CONF_PASSWORD: "bad"}
        )
    assert result["errors"] == {"base": "invalid_auth"}


async def test_no_smart_meter_aborts(hass: HomeAssistant) -> None:
    result = await _start(hass, "cookies")
    with patch(f"{CFG}.async_discover_meters", return_value=({"a": "b"}, [_meter(ref=None)])):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_smart_meter"


async def test_meter_not_live_aborts(hass: HomeAssistant) -> None:
    result = await _start(hass, "cookies")
    with patch(f"{CFG}.async_discover_meters", return_value=({"a": "b"}, [_meter(live=False)])):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "meter_not_live"
    assert result["description_placeholders"] == {"meter": METER}


async def test_already_configured_aborts(hass: HomeAssistant) -> None:
    _entry(hass=hass)
    result = await _start(hass, "cookies")
    with patch(f"{CFG}.async_discover_meters", return_value=({"a": "b"}, [_meter()])):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_multiple_meters_show_picker(hass: HomeAssistant) -> None:
    result = await _start(hass, "cookies")
    meters = [
        _meter(ref="M1", address="1 Test Street"),
        _meter(ref="M2", live=False, address=None, display="999"),
        _meter(ref="M3", address=None, display=None),
    ]
    with patch(f"{CFG}.async_discover_meters", return_value=({"idsrv": "a"}, meters)):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "meter"
    labels = [
        o["label"] for o in result["data_schema"].schema[CONF_METER_REFERENCE].config["options"]
    ]
    assert labels == [
        "1 Test Street (meter M1)",
        "999 (meter M2, not live yet)",
        "Property (meter M3)",
    ]
    with patch("custom_components.yorkshire_water.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_METER_REFERENCE: "M3"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_METER_REFERENCE] == "M3"


# ------------------------------------------------------ reauth / reconfigure


async def test_reauth_cookie_entry(hass: HomeAssistant) -> None:
    entry = _entry(hass=hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with (
        patch(f"{CFG}.async_discover_meters", return_value=({"idsrv": "new"}, [_meter()])),
        patch("custom_components.yorkshire_water.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=new"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_COOKIES] == {"idsrv": "new"}


async def test_reauth_password_entry(hass: HomeAssistant) -> None:
    entry = _entry(password=True, hass=hass)
    result = await entry.start_reauth_flow(hass)
    # The saved email is pre-filled.
    assert result["data_schema"] is not None
    with (
        patch(f"{CFG}.async_discover_meters", return_value=({"idsrv": "n"}, [_meter()])),
        patch("custom_components.yorkshire_water.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: " new@example.com ", CONF_PASSWORD: "newpw"}
        )
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_EMAIL] == "new@example.com"
    assert entry.data[CONF_PASSWORD] == "newpw"


async def test_reconfigure_errors(hass: HomeAssistant) -> None:
    entry = _entry(hass=hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"

    with patch(f"{CFG}.async_discover_meters", side_effect=SessionExpiredError("x")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["errors"] == {"base": "cookies_expired"}

    with patch(f"{CFG}.async_discover_meters", return_value=({"a": "b"}, [_meter(ref="OTHER")])):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["errors"] == {"base": "wrong_account"}


# ------------------------------------------------------------------ options


async def test_options_flow(hass: HomeAssistant) -> None:
    entry = _entry(hass=hass)
    with patch("custom_components.yorkshire_water.async_setup_entry", return_value=True):
        await hass.config_entries.async_setup(entry.entry_id)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "include_sewerage": False,
                "standing_charge": 0.5,
                "household_size": 3,
                "unusual_factor": 2.5,
                "unusual_min_excess": 200,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["household_size"] == 3
    assert entry.options["include_sewerage"] is False


# ------------------------------------------------------------- repair flow


async def test_repair_flow_cookie_entry(hass: HomeAssistant) -> None:
    entry = _entry(hass=hass)
    flow = await async_create_fix_flow(hass, "session_expired", {"entry_id": entry.entry_id})
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.FORM

    # Wrong cookies for another account
    with patch(
        "custom_components.yorkshire_water.repairs._async_validate",
        return_value=({"a": "b"}, [_meter(ref="OTHER")], None),
    ):
        result = await flow.async_step_init({CONF_COOKIES: "idsrv=a"})
    assert result["errors"] == {"base": "wrong_account"}

    with patch(
        "custom_components.yorkshire_water.repairs._async_validate",
        return_value=(None, [], "cookies_expired"),
    ):
        result = await flow.async_step_init({CONF_COOKIES: "idsrv=a"})
    assert result["errors"] == {"base": "cookies_expired"}

    with (
        patch(
            "custom_components.yorkshire_water.repairs._async_validate",
            return_value=({"idsrv": "new"}, [_meter()], None),
        ),
        patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload,
    ):
        result = await flow.async_step_init({CONF_COOKIES: "idsrv=new"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_COOKIES] == {"idsrv": "new"}
    reload.assert_awaited_once_with(entry.entry_id)


async def test_repair_flow_password_entry(hass: HomeAssistant) -> None:
    entry = _entry(password=True, hass=hass)
    flow = await async_create_fix_flow(hass, "session_expired", {"entry_id": entry.entry_id})
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.FORM
    with (
        patch(
            "custom_components.yorkshire_water.repairs._async_validate_password",
            return_value=({"idsrv": "new"}, [_meter()], None),
        ),
        patch.object(hass.config_entries, "async_reload", AsyncMock()),
    ):
        result = await flow.async_step_init(
            {CONF_EMAIL: " new@example.com", CONF_PASSWORD: "newpw"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_EMAIL] == "new@example.com"
    assert entry.data[CONF_PASSWORD] == "newpw"


async def test_repair_flow_entry_missing(hass: HomeAssistant) -> None:
    flow = await async_create_fix_flow(hass, "session_expired", {"entry_id": "nope"})
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["type"] is FlowResultType.ABORT


async def test_password_flow_captcha_error(hass: HomeAssistant) -> None:
    result = await _start(hass, "password")
    with patch(f"{CFG}.async_discover_meters", side_effect=CaptchaRequiredError("c")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "me@example.com", CONF_PASSWORD: "pw"}
        )
    assert result["errors"] == {"base": "captcha_required"}
