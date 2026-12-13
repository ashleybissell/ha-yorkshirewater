"""Cookie parsing, entry removal/unload and action validation tests."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.yorkshire_water.const import DOMAIN
from custom_components.yorkshire_water.cookies import parse_cookies


def test_parse_cookies_json_edge_cases() -> None:
    # Wrapped export, entries without usable fields, and foreign domains.
    wrapped = (
        '{"cookies": [1, {"name": "", "value": "x"}, {"name": "n", "value": ""},'
        ' {"name": "ok", "value": "v"}]}'
    )
    assert parse_cookies(wrapped) == {"ok": "v"}
    # Plain object with nested/empty values dropped.
    assert parse_cookies('{"a": "1", "b": "", "c": {"x": 1}, "d": [1]}') == {"a": "1"}
    with pytest.raises(ValueError):
        parse_cookies("{not json")
    with pytest.raises(ValueError):
        parse_cookies("[1, 2]")
    with pytest.raises(ValueError):
        parse_cookies("[]")
    with pytest.raises(ValueError):
        parse_cookies("novalue; =x")
    assert parse_cookies("a=1\nb=2") == {"a": "1", "b": "2"}


def test_parse_cookies_non_object_json() -> None:
    # A JSON array of non-dicts is rejected; a scalar-in-brackets cannot be a dict/list.
    with pytest.raises(ValueError):
        parse_cookies("[true]")


async def test_reimport_rejects_unloaded_entry(hass: HomeAssistant) -> None:
    from custom_components.yorkshire_water import async_setup

    await async_setup(hass, {})
    entry = MockConfigEntry(domain=DOMAIN, data={}, state=ConfigEntryState.NOT_LOADED)
    entry.add_to_hass(hass)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "reimport",
            {"config_entry_id": entry.entry_id, "start_date": "2026-11-01"},
            blocking=True,
        )
    assert err.value.translation_key == "entry_not_loaded"


async def test_remove_entry_clears_statistics_and_issues(
    hass: HomeAssistant, recorder_mock
) -> None:
    from homeassistant.helpers import issue_registry as ir

    from custom_components.yorkshire_water import async_remove_entry

    entry = MockConfigEntry(domain=DOMAIN, data={"meter_reference": "YW123456"})
    entry.add_to_hass(hass)
    ir.async_create_issue(
        hass,
        DOMAIN,
        f"session_expired_{entry.entry_id}",
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="session_expired",
    )
    with patch("custom_components.yorkshire_water.get_instance") as get_instance:
        await async_remove_entry(hass, entry)
    cleared = get_instance.return_value.async_clear_statistics.call_args.args[0]
    assert cleared == [
        f"{DOMAIN}:yw123456_water_consumption",
        f"{DOMAIN}:yw123456_water_cost",
    ]
    assert not ir.async_get(hass).issues
