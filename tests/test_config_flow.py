"""Config flow, options flow and repair flow tests (100% of config_flow.py)."""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pyyorkshirewater import (
    CookieSessionExpiredError,
    YorkshireWaterAuthError,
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
from custom_components.yorkshire_water.password_login import PasswordLoginError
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


def _fake_property(account: str | None = "acc", display: str | None = "disp"):
    prop = MagicMock()
    prop.account_reference = account
    prop.display_account_reference = display
    prop.account_status = "Live"
    prop.address.formatted.return_value = "1 Test Street"
    return prop


def _fake_client(properties, meter_ref=METER, live=True, start=date(2026, 11, 1)):
    client = MagicMock()
    client.cookies = {"idsrv": "rotated"}
    client.login = AsyncMock()
    client.iter_properties = AsyncMock(return_value=properties)
    details = MagicMock(meter_reference=meter_ref, start_date=start)
    client.get_meter_details = AsyncMock(return_value=details)
    client.get_current_consumption = AsyncMock(return_value=MagicMock(is_meter_bau=live))
    return client


async def test_discover_meters_with_properties(hass: HomeAssistant) -> None:
    client = _fake_client([_fake_property(), _fake_property("b", "d2")])
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        cookies, candidates = await async_discover_meters(hass, {"idsrv": "a"})
    assert cookies == {"idsrv": "rotated"}
    assert [c.meter_reference for c in candidates] == [METER, METER]
    assert candidates[0].live
    assert candidates[0].meter_start_date == "2026-11-01"


async def test_discover_meters_property_without_meter(hass: HomeAssistant) -> None:
    client = _fake_client([_fake_property("", "")], meter_ref=None, start=None)
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        _, candidates = await async_discover_meters(hass, {"idsrv": "a"})
    assert candidates[0].meter_reference is None
    assert candidates[0].account_reference is None
    assert candidates[0].meter_start_date is None
    assert not candidates[0].live
    client.get_current_consumption.assert_not_awaited()


async def test_discover_meters_unscoped_fallback(hass: HomeAssistant) -> None:
    """Scoped lookups find nothing but the unscoped one does."""
    client = _fake_client([_fake_property()])
    scoped = MagicMock(meter_reference=None, start_date=None, raw={})
    unscoped = MagicMock(meter_reference=METER, start_date=date(2026, 11, 1), raw={"meterReference": METER})
    client.get_meter_details = AsyncMock(side_effect=[scoped, unscoped])
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        _, candidates = await async_discover_meters(hass, {"idsrv": "a"})
    assert candidates[0].meter_reference == METER
    assert candidates[0].live
    assert candidates[0].account_reference == "acc"

    # The unscoped call erroring must not abort setup with a network error.
    client = _fake_client([_fake_property()])
    client.get_meter_details = AsyncMock(
        side_effect=[MagicMock(meter_reference=None, start_date=None, raw={}), YorkshireWaterError("500")]
    )
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        _, candidates = await async_discover_meters(hass, {"idsrv": "a"})
    assert candidates[0].meter_reference is None

    # Still nothing: no meter, and a warning is logged rather than a crash.
    client = _fake_client([_fake_property()], meter_ref=None)
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        _, candidates = await async_discover_meters(hass, {"idsrv": "a"})
    assert candidates[0].meter_reference is None


async def test_discover_meters_no_properties(hass: HomeAssistant) -> None:
    client = _fake_client([])
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        _, candidates = await async_discover_meters(hass, {"idsrv": "a"})
    assert len(candidates) == 1
    assert candidates[0].account_reference is None
    assert candidates[0].live

    client = _fake_client([], start=None)
    with patch(f"{CFG}.YorkshireWaterClient", return_value=client):
        _, candidates = await async_discover_meters(hass, {"idsrv": "a"})
    assert candidates[0].meter_start_date is None


# --------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("exc", "key"),
    [
        (CookieSessionExpiredError("x"), "cookies_expired"),
        (YorkshireWaterAuthError("x"), "invalid_auth"),
        (YorkshireWaterError("x"), "cannot_connect"),
        (RuntimeError("x"), "unknown"),
    ],
)
async def test_validate_cookie_errors(hass: HomeAssistant, exc: Exception, key: str) -> None:
    with patch(f"{CFG}.async_discover_meters", side_effect=exc):
        assert await _async_validate(hass, "idsrv=a") == (None, [], key)


async def test_validate_cookie_success(hass: HomeAssistant) -> None:
    with patch(f"{CFG}.async_discover_meters", return_value=({"a": "b"}, [_meter()])):
        cookies, candidates, error = await _async_validate(hass, "idsrv=a")
    assert (cookies, len(candidates), error) == ({"a": "b"}, 1, None)


@pytest.mark.parametrize(
    ("login_exc", "discover_exc", "key"),
    [
        (PasswordLoginError("invalid_auth"), None, "invalid_auth"),
        (PasswordLoginError("login_page_changed"), None, "login_page_changed"),
        (RuntimeError("x"), None, "unknown"),
        (None, YorkshireWaterError("x"), "cannot_connect"),
        (None, RuntimeError("x"), "unknown"),
    ],
)
async def test_validate_password_errors(
    hass: HomeAssistant, login_exc, discover_exc, key: str
) -> None:
    with (
        patch(f"{CFG}.async_password_login", side_effect=login_exc, return_value={"idsrv": "a"}),
        patch(f"{CFG}.async_discover_meters", side_effect=discover_exc, return_value=({}, [])),
    ):
        assert await _async_validate_password(hass, " me@example.com ", "pw") == (None, [], key)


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
    [(CookieSessionExpiredError("x"), "cookies_expired"), (YorkshireWaterError("x"), "cannot_connect")],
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
    with patch(f"{CFG}.async_password_login", side_effect=PasswordLoginError("invalid_auth")):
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
    labels = [o["label"] for o in result["data_schema"].schema[CONF_METER_REFERENCE].config["options"]]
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
    with patch(f"{CFG}.async_discover_meters", return_value=({"idsrv": "new"}, [_meter()])), patch(
        "custom_components.yorkshire_water.async_setup_entry", return_value=True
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
        patch(f"{CFG}.async_password_login", return_value={"idsrv": "n"}),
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

    with patch(f"{CFG}.async_discover_meters", side_effect=CookieSessionExpiredError("x")):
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
