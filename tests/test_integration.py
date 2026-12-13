"""Tests for the Yorkshire Water integration."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from yorkshirewater_client import (
    AuthError,
    CurrentConsumption,
    DailyUsage,
    InvalidCredentialsError,
    PropertyDetail,
    RateLimitError,
    SessionExpiredError,
)

from custom_components.yorkshire_water.config_flow import MeterCandidate
from custom_components.yorkshire_water.const import (
    CONF_COOKIES,
    CONF_INCLUDE_SEWERAGE,
    CONF_METER_REFERENCE,
    CONF_STANDING_CHARGE,
    DOMAIN,
)
from custom_components.yorkshire_water.cookies import parse_cookies

METER = "YW123456"
CONS_ID = f"{DOMAIN}:yw123456_water_consumption"
COST_ID = f"{DOMAIN}:yw123456_water_cost"


def _day(d: date, litres: float, missing: bool = False) -> DailyUsage:
    m3 = litres / 1000
    return DailyUsage.from_api(
        {
            "date": d.isoformat(),
            "totalConsumptionLitres": litres,
            "standardTariffCleanWaterCost": round(m3 * 2.0, 2),
            "standardTariffSewerageCost": round(m3 * 3.0, 2),
            "totalCostIncludingSewerage": round(m3 * 5.0, 2),
            "isMissingConsumption": missing,
        }
    )


BILLING = {
    "balanceOutstanding": -12.5,
    "lastPaymentValue": -30.0,
    "lastPaymentDate": "2026-11-20T00:00:00",
    "paymentMethod": "Direct Debit",
    "paymentFrequency": "Monthly",
    "isDirectDebit": True,
    "isBillingPaperless": True,
    "accountStartDate": "2025-09-01T00:00:00",
    "livePaymentPlan": {
        "paymentPlanEndDate": "2027-03-31T00:00:00",
        "paymentFrequency": "Monthly",
        "numberOfInstalments": 3,
        "lineItems": [
            {"paymentDate": "2026-11-20T00:00:00", "paymentAmount": 30.0, "paymentStatus": "Yes"},
            {"paymentDate": "2026-12-20T00:00:00", "paymentAmount": 31.0, "paymentStatus": ""},
        ],
    },
}


def _entry_data() -> dict:
    return MeterCandidate(
        account_reference="opaque",
        display_account_reference="1234567890123456",
        account_status="Live",
        address="1 Test Street, Leeds, LS1 1AA",
        meter_reference=METER,
        meter_start_date="2026-11-01",
        live=True,
    ).as_entry_data({"idsrv": "a", "idsrv.session": "b"})


def _mock_client(days_by_call):
    client = MagicMock()
    client.cookies = {"idsrv": "rotated", "idsrv.session": "b"}
    client.calls = []
    client.rate_limit = None
    client.keepalive = AsyncMock()
    client.get_property_detail = AsyncMock(return_value=PropertyDetail.from_api(BILLING))
    client.get_current_consumption = AsyncMock(
        return_value=CurrentConsumption.from_api(
            {
                "isMeterBau": True,
                "currentContinuousFlowAlarmState": True,
                "currentContinuousFlowAlarmDetails": {
                    "alarmStartDate": "2026-12-04T10:00:00",
                    "continuousFlowLperH": 6.5,
                    "continuousFlowStandardTariffCostPerDay": 0.78,
                },
                "latestDataDate": "12/4/2026",
            }
        )
    )
    state = {"i": 0}

    async def _daily(meter, start, end, *, move_in):
        days = days_by_call[min(state["i"], len(days_by_call) - 1)]
        state["i"] += 1
        return [d for d in days if start <= d.day <= end]

    client.get_daily_usage = AsyncMock(side_effect=_daily)
    return client


def _pre_enable(hass: HomeAssistant, entry: MockConfigEntry, ids: dict[str, str]) -> None:
    """Enable disabled-by-default sensors: {key: object_id suffix}."""
    from homeassistant.helpers import entity_registry as er

    reg = er.async_get(hass)
    for key, object_id in ids.items():
        reg.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{METER}_{key}",
            suggested_object_id=f"yorkshire_water_meter_{object_id}",
            config_entry=entry,
            disabled_by=None,
        )


ALL_OPTIONAL = {
    "clean_water_rate": "clean_water_price",
    "standing_charge": "standing_charge",
    "last_month_consumption": "consumption_last_month",
    "last_month_to_date_consumption": "consumption_last_month_to_date",
    "last_year_consumption": "consumption_last_year",
    "last_year_to_date_consumption": "consumption_last_year_to_date",
    "month_estimated_days": "estimated_days_this_month",
    "month_missing_days": "missing_days_this_month",
}


def test_parse_cookies() -> None:
    assert parse_cookies("Cookie: idsrv=abc; idsrv.session=def") == {
        "idsrv": "abc",
        "idsrv.session": "def",
    }
    assert parse_cookies('{"idsrv": "abc"}') == {"idsrv": "abc"}
    assert parse_cookies(
        '[{"name":"idsrv","value":"abc","domain":"login.yorkshirewater.com"},'
        '{"name":"other","value":"x","domain":"example.com"},'
        '{"name":"parent","value":"p","domain":".yorkshirewater.com"}]'
    ) == {"idsrv": "abc", "parent": "p"}
    with pytest.raises(ValueError):
        parse_cookies("   ")


async def test_config_flow(hass: HomeAssistant, recorder_mock) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cookies"}
    )
    assert result["type"] is FlowResultType.FORM

    with (
        patch(
            "custom_components.yorkshire_water.config_flow.async_discover_meters",
            return_value=(
                {"idsrv": "a"},
                [
                    MeterCandidate(
                        "r", "1234567890123456", "Live", "addr", METER, "2026-11-01", True
                    ),
                    MeterCandidate("r2", "999", "Live", "other", None, None, False),
                ],
            ),
        ),
        patch("custom_components.yorkshire_water.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=a"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Yorkshire Water 1234567890123456"
    assert result["data"][CONF_METER_REFERENCE] == METER
    assert result["result"].unique_id == METER


async def test_config_flow_bad_cookie(hass: HomeAssistant, recorder_mock) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cookies"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COOKIES: "garbage"}
    )
    assert result["errors"] == {"base": "invalid_cookie_format"}


async def _stats(hass: HomeAssistant, statistic_id: str) -> list:
    await async_wait_recording_done(hass)
    start = dt_util.start_of_local_day(date(2026, 10, 1))
    from homeassistant.components.recorder import get_instance

    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, start, None, {statistic_id}, "hour", None, {"sum", "state"}
    )
    return result.get(statistic_id, [])


async def test_setup_imports_statistics_and_sensors(
    hass: HomeAssistant, recorder_mock, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-05 12:00:00+00:00")

    first = [_day(date(2026, 11, 1) + timedelta(days=i), 100.0) for i in range(34)]
    # Day 2026-12-03 is revised upwards on the second pull, a new day arrives,
    # and 2026-12-02 turns into a missing day.
    second = [
        *[_day(date(2026, 11, 1) + timedelta(days=i), 100.0) for i in range(31)],
        _day(date(2026, 12, 2), 0, missing=True),
        _day(date(2026, 12, 3), 300.0),
        _day(date(2026, 12, 4), 100.0),
        _day(date(2026, 12, 5), 200.0),
    ]
    client = _mock_client([first, second])

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=METER,
        data=_entry_data(),
        options={CONF_INCLUDE_SEWERAGE: True, CONF_STANDING_CHARGE: 0.5},
    )
    entry.add_to_hass(hass)
    _pre_enable(hass, entry, ALL_OPTIONAL)
    with patch("custom_components.yorkshire_water.YorkshireWaterClient", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    # Rotated cookies are written back to the entry.
    assert entry.data[CONF_COOKIES]["idsrv"] == "rotated"

    rows = await _stats(hass, CONS_ID)
    assert len(rows) == 34
    assert rows[-1]["sum"] == pytest.approx(3.4)
    assert dt_util.utc_from_timestamp(rows[0]["start"]) == dt_util.start_of_local_day(
        date(2026, 11, 1)
    )
    cost_rows = await _stats(hass, COST_ID)
    # 0.1 m³ × £5 + £0.50 standing = £1.00 per day.
    assert cost_rows[-1]["sum"] == pytest.approx(34.0)

    def state(entity_id: str):
        return hass.states.get(entity_id).state

    assert state("sensor.yorkshire_water_meter_latest_day_consumption") == "100.0"
    assert float(state("sensor.yorkshire_water_meter_latest_day_cost")) == pytest.approx(1.0)
    assert float(state("sensor.yorkshire_water_meter_water_price")) == pytest.approx(5.0)
    assert float(state("sensor.yorkshire_water_meter_clean_water_price")) == pytest.approx(2.0)
    assert float(state("sensor.yorkshire_water_meter_consumption_this_month")) == 400
    assert float(state("sensor.yorkshire_water_meter_cost_this_month")) == pytest.approx(4.0)
    assert float(state("sensor.yorkshire_water_meter_total_cost")) == pytest.approx(34.0)
    assert state("sensor.yorkshire_water_meter_account_number") == "1234567890123456"
    assert state("sensor.yorkshire_water_meter_meter_reference") == METER
    assert state("sensor.yorkshire_water_meter_meter_status") == "live"
    assert state("sensor.yorkshire_water_meter_meter_start_date") == "2026-11-01"
    assert state("sensor.yorkshire_water_meter_last_reading_date") == "2026-12-04"
    assert hass.states.get("sensor.yorkshire_water_meter_property_address") is None
    assert state("binary_sensor.yorkshire_water_meter_continuous_flow") == "on"

    # Heartbeat only renews the session.
    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert client.keepalive.await_count == 1
    assert client.get_daily_usage.await_count == 1

    # After three hours a full refresh re-imports the rolling window.
    freezer.tick(timedelta(hours=3))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert client.get_daily_usage.await_count == 2

    rows = await _stats(hass, CONS_ID)
    by_day = {dt_util.as_local(dt_util.utc_from_timestamp(r["start"])).date(): r for r in rows}
    # 30 days to 30 Nov = 3.0, 1 Dec = 3.1, 2 Dec missing (old row stays),
    # 3 Dec = 3.4, 4 Dec = 3.5, 5 Dec = 3.7
    assert by_day[date(2026, 12, 1)]["sum"] == pytest.approx(3.1)
    assert by_day[date(2026, 12, 3)]["sum"] == pytest.approx(3.4)
    assert by_day[date(2026, 12, 5)]["sum"] == pytest.approx(3.7)
    assert float(state("sensor.yorkshire_water_meter_total_consumption")) == pytest.approx(3.7)


async def test_expired_cookies_start_reauth(hass: HomeAssistant, recorder_mock) -> None:
    client = _mock_client([[]])
    client.get_daily_usage = AsyncMock(side_effect=SessionExpiredError("expired"))
    entry = MockConfigEntry(domain=DOMAIN, unique_id=METER, data=_entry_data())
    entry.add_to_hass(hass)
    with patch("custom_components.yorkshire_water.YorkshireWaterClient", return_value=client):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_reauth_and_options(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=METER, data=_entry_data())
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    discovered = (
        {"idsrv": "fresh"},
        [MeterCandidate("opaque", "1234567890123456", "Live", "addr", METER, "2026-11-01", True)],
    )
    with (
        patch(
            "custom_components.yorkshire_water.config_flow.async_discover_meters",
            return_value=discovered,
        ),
        patch("custom_components.yorkshire_water.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=fresh"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_COOKIES] == {"idsrv": "fresh"}

    with patch("custom_components.yorkshire_water.async_setup_entry", return_value=True):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_INCLUDE_SEWERAGE: False,
                CONF_STANDING_CHARGE: 0.42,
                "unusual_factor": 3.0,
                "unusual_min_excess": 200,
            },
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_STANDING_CHARGE] == 0.42
    assert entry.options["unusual_factor"] == 3.0


async def _setup(hass, client, options=None, start="2026-11-01", enable=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=METER,
        data={**_entry_data(), "meter_start_date": start},
        options=options or {},
    )
    entry.add_to_hass(hass)
    if enable:
        _pre_enable(hass, entry, enable)
    with patch("custom_components.yorkshire_water.YorkshireWaterClient", return_value=client):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_comparisons_flags_and_unusual(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-05 12:00:00+00:00")
    days = []
    d = date(2025, 1, 1)
    while d <= date(2026, 12, 5):
        if d == date(2026, 12, 2):
            days.append(_day(d, 0, missing=True))
        elif d == date(2026, 12, 5):
            days.append(_day(d, 900.0))  # unusual
        else:
            p = _day(d, 100.0)
            p.estimated = d == date(2026, 12, 3)
            p.leak_alarm = d == date(2026, 12, 4)
            days.append(p)
        d += timedelta(days=1)
    entry = await _setup(
        hass,
        _mock_client([days]),
        {CONF_STANDING_CHARGE: 0.5},
        start="2025-01-01",
        enable=ALL_OPTIONAL,
    )
    assert entry.state is ConfigEntryState.LOADED

    def st(key):
        return hass.states.get(f"sensor.yorkshire_water_meter_{key}")

    # Dec 1-5 this month: 100 + 100 + 100 + 900 = 1200 L (Dec 2 missing)
    assert float(st("consumption_this_month").state) == 1200
    # Last month to date (Nov 1-5): 500 L
    assert float(st("consumption_last_month_to_date").state) == 500
    assert float(st("consumption_vs_last_month").state) == pytest.approx(140.0)
    assert float(st("consumption_last_month").state) == 3000
    assert float(st("consumption_last_year").state) == 36500  # 365 x 100 L
    assert (
        float(st("consumption_last_year_to_date").state) == 33900
    )  # 1 Jan to 5 Dec 2025: 339 days
    assert float(st("standing_charge").state) == 0.5
    assert st("estimated_days_this_month").state == "1"
    assert st("missing_days_this_month").state == "1"
    assert st("leak_alarm_days_this_month").state == "1"
    unusual = hass.states.get("binary_sensor.yorkshire_water_meter_unusual_usage")
    assert unusual.state == "on"
    assert unusual.attributes["typical_litres"] == 100.0
    assert hass.states.get("binary_sensor.yorkshire_water_meter_session").state == "on"


async def test_session_issue_raised_and_cleared(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    from homeassistant.helpers import issue_registry as ir

    days = [_day(date(2026, 12, 1) + timedelta(days=i), 100.0) for i in range(5)]
    client = _mock_client([days])
    entry = await _setup(hass, client)
    reg = ir.async_get(hass)
    issue_id = f"session_at_risk_{entry.entry_id}"

    client.keepalive = AsyncMock(side_effect=AuthError("boom"))
    for _ in range(2):
        freezer.tick(timedelta(minutes=10, seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert reg.async_get_issue(DOMAIN, issue_id) is not None
    assert hass.states.get("binary_sensor.yorkshire_water_meter_session").state == "off"

    client.keepalive = AsyncMock()
    freezer.tick(timedelta(minutes=10, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert reg.async_get_issue(DOMAIN, issue_id) is None
    assert hass.states.get("binary_sensor.yorkshire_water_meter_session").state == "on"


async def test_expired_raises_issue(hass: HomeAssistant) -> None:
    from homeassistant.helpers import issue_registry as ir

    client = _mock_client([[]])
    client.get_daily_usage = AsyncMock(side_effect=SessionExpiredError("expired"))
    entry = await _setup(hass, client)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"session_expired_{entry.entry_id}")


async def test_diagnostics_redacts(hass: HomeAssistant) -> None:
    from custom_components.yorkshire_water.diagnostics import (
        async_get_config_entry_diagnostics,
        redact,
    )

    days = [_day(date(2026, 12, 1) + timedelta(days=i), 100.0) for i in range(5)]
    client = _mock_client([days])
    client.get_property_detail = AsyncMock(
        return_value=PropertyDetail.from_api(
            {
                "accountReference": "SECRET",
                "paymentMethod": "DD",
                "balanceOutstanding": 12.5,
                "address": {"postcode": "LS1"},
            }
        )
    )
    client.get_monthly_usage = AsyncMock(return_value=[])
    client.get_meter_details = AsyncMock(
        return_value=MagicMock(raw={"meterReference": METER, "startDate": "2026-11-01"})
    )
    client.get_customer = AsyncMock(return_value=MagicMock(raw={"forename": "A", "email": "a@b.c"}))
    entry = await _setup(hass, client)
    out = await async_get_config_entry_diagnostics(hass, entry)
    text = str(out)
    for secret in ("SECRET", "LS1", METER, "a@b.c", "rotated"):
        assert secret not in text
    assert out["raw"]["property_detail"]["paymentMethod"] == "DD"
    assert out["raw"]["property_detail"]["balanceOutstanding"] == 12.5
    assert redact({"cookies": {"idsrv": "x"}})["cookies"] == "**REDACTED**"


async def test_reconfigure(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=METER, data=_entry_data())
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    found = ({"idsrv": "new"}, [MeterCandidate("o", "1", "Live", "a", METER, "2026-11-01", True)])
    with (
        patch(
            "custom_components.yorkshire_water.config_flow.async_discover_meters",
            return_value=found,
        ),
        patch("custom_components.yorkshire_water.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_COOKIES: "idsrv=new"}
        )
    assert result["reason"] == "reauth_successful" or result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_COOKIES] == {"idsrv": "new"}


async def test_password_config_flow(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "password"}
    )
    with (
        patch(
            "custom_components.yorkshire_water.config_flow.async_discover_meters",
            return_value=(
                {"idsrv": "a"},
                [MeterCandidate("r", "1234", "Live", "addr", METER, "2026-11-01", True)],
            ),
        ),
        patch("custom_components.yorkshire_water.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "me@example.com", "password": "pw"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["email"] == "me@example.com"
    assert result["data"]["password"] == "pw"
    assert result["data"][CONF_COOKIES] == {"idsrv": "a"}


def test_manifest_pin_matches_test_requirements() -> None:
    import json
    import pathlib

    root = pathlib.Path(__file__).parent.parent
    manifest = json.loads((root / "custom_components/yorkshire_water/manifest.json").read_text())
    pins = [r for r in manifest["requirements"] if r.startswith("yorkshirewater-client")]
    assert pins
    assert pins[0] in (root / "requirements_test.txt").read_text().splitlines()


async def test_per_person_refresh_button_and_reimport(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-05 12:00:00+00:00")
    first = [_day(date(2026, 11, 1) + timedelta(days=i), 200.0) for i in range(34)]
    corrected = [_day(date(2026, 11, 1) + timedelta(days=i), 300.0) for i in range(34)]
    client = _mock_client([first, corrected])
    entry = await _setup(hass, client, {"household_size": 2})

    assert hass.states.get("sensor.yorkshire_water_meter_latest_day_per_person").state == "100.0"
    assert (
        hass.states.get("sensor.yorkshire_water_meter_average_per_person_30_days").state == "100.0"
    )

    rows = await _stats(hass, CONS_ID)
    assert rows[-1]["sum"] == pytest.approx(6.8)

    # Button: pulls everything again (the mock now returns the corrected data).
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.yorkshire_water_meter_refresh_now"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert client.get_daily_usage.await_count == 2
    # The button re-imports a rolling window (Nov 24 onwards, at 300 L); the
    # 23 days before it keep their old 200 L: 23 x 0.2 + 11 x 0.3 = 7.9.
    rows = await _stats(hass, CONS_ID)
    assert rows[-1]["sum"] == pytest.approx(7.9)
    assert hass.states.get("sensor.yorkshire_water_meter_latest_day_per_person").state == "150.0"

    # Service: re-import from a date, up to today.
    client.get_daily_usage.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        "reimport",
        {"config_entry_id": entry.entry_id, "start_date": "2026-11-20"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert client.get_daily_usage.await_count == 1
    args = client.get_daily_usage.await_args.args
    assert args[1] == date(2026, 11, 20)
    assert args[2] == date(2026, 12, 5)
    # Nov 1-19 stay at 200 L (19 x 0.2), Nov 20 - Dec 4 become 300 L (15 x 0.3).
    rows = await _stats(hass, CONS_ID)
    assert rows[-1]["sum"] == pytest.approx(8.3)


async def test_reimport_unknown_entry(hass: HomeAssistant) -> None:
    from homeassistant.exceptions import ServiceValidationError

    entry = await _setup(hass, _mock_client([[_day(date(2026, 12, 1), 100.0)]]))
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "reimport",
            {"config_entry_id": "nope", "start_date": "2026-11-20"},
            blocking=True,
        )
    assert entry.state is ConfigEntryState.LOADED


async def test_expired_session_with_rejected_password_needs_user(hass: HomeAssistant) -> None:
    """The library already tried the saved password; the user has to act."""
    from homeassistant.helpers import issue_registry as ir

    client = _mock_client([[]])
    client.get_daily_usage = AsyncMock(side_effect=InvalidCredentialsError("bad"))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=METER,
        data={**_entry_data(), "email": "me@example.com", "password": "changed"},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.yorkshire_water.YorkshireWaterClient", return_value=client
    ) as cls:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    # The saved credentials are handed to the library so it can sign in itself.
    assert cls.call_args.kwargs["email"] == "me@example.com"
    assert cls.call_args.kwargs["password"] == "changed"
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"session_expired_{entry.entry_id}")


async def test_rate_limit_is_a_quiet_retry(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    from homeassistant.helpers import issue_registry as ir

    days = [_day(date(2026, 12, 1) + timedelta(days=i), 100.0) for i in range(5)]
    client = _mock_client([days])
    client.keepalive = AsyncMock(side_effect=RateLimitError("budget", retry_after=120))
    entry = await _setup(hass, client)
    freezer.tick(timedelta(minutes=10, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert not entry.runtime_data.last_update_success
    assert "120" in str(entry.runtime_data.last_exception)
    assert not ir.async_get(hass).issues


async def test_unpriced_day_is_not_counted_as_free(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-05 12:00:00+00:00")
    days = [_day(date(2026, 12, 1) + timedelta(days=i), 100.0) for i in range(4)]
    days.append(
        DailyUsage.from_api(
            {
                "date": "2026-12-05",
                "totalConsumptionLitres": 391,
                "standardTariffCleanWaterCost": 0,
                "standardTariffSewerageCost": 0,
                "totalCostIncludingSewerage": 0,
            }
        )
    )
    await _setup(hass, _mock_client([days]))
    cost_rows = await _stats(hass, COST_ID)
    assert len(cost_rows) == 4  # the unpriced day is left out
    vol_rows = await _stats(hass, CONS_ID)
    assert len(vol_rows) == 5  # but its litres are real
    assert vol_rows[-1]["sum"] == pytest.approx(0.791)
    assert hass.states.get("sensor.yorkshire_water_meter_latest_day_cost").state == "unknown"
    assert float(
        hass.states.get("sensor.yorkshire_water_meter_water_price").state
    ) == pytest.approx(5.0)
    assert (
        hass.states.get("sensor.yorkshire_water_meter_latest_day_consumption").attributes["priced"]
        is False
    )


async def test_billing_sensors(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-05 12:00:00+00:00")
    days = [_day(date(2026, 12, 1) + timedelta(days=i), 100.0) for i in range(4)]
    client = _mock_client([days])
    entry = await _setup(
        hass,
        client,
        enable={"payment_method": "payment_method", "account_start_date": "account_start_date"},
    )

    def st(key):
        return hass.states.get(f"sensor.yorkshire_water_meter_{key}")

    assert float(st("balance_outstanding").state) == -12.5
    assert st("balance_outstanding").attributes["in_credit"] is True
    assert float(st("last_payment").state) == 30.0  # reported negative, shown positive
    assert st("last_payment_date").state == "2026-11-20"
    assert st("next_payment_date").state == "2026-12-20"
    assert float(st("next_payment_amount").state) == 31.0
    assert st("payment_plan_end_date").state == "2027-03-31"
    assert st("payment_method").state == "Direct Debit"
    assert st("account_start_date").state == "2025-09-01"

    # A failed billing call keeps the last good values.
    client.get_property_detail = AsyncMock(side_effect=RateLimitError("x", retry_after=1))
    await entry.runtime_data.async_refresh_now()
    assert float(st("balance_outstanding").state) == -12.5


async def test_no_billing_sensors_without_account_reference(hass: HomeAssistant) -> None:
    days = [_day(date(2026, 12, 1), 100.0)]
    client = _mock_client([days])
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=METER,
        data={**_entry_data(), "account_reference": None},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.yorkshire_water.YorkshireWaterClient", return_value=client):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get("sensor.yorkshire_water_meter_balance_outstanding") is None
    client.get_property_detail.assert_not_awaited()
