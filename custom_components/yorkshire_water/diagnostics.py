"""Diagnostics for Yorkshire Water.

Besides the usual summary, this includes the raw responses from Yorkshire
Water, the library's recent request log (paths and status codes only) and its
rate-limit state, so API changes can be diagnosed without a debugger.
Personal data is redacted by key name.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from typing import Any

from homeassistant.core import HomeAssistant
from yorkshirewater_client import YorkshireWaterError

from . import YorkshireWaterConfigEntry
from .const import CONF_ACCOUNT_REFERENCE

_LOGGER = logging.getLogger(__name__)

REDACTED = "**REDACTED**"

# Any key containing one of these (case-insensitive, ignoring _ and -) has
# its value redacted. Money, dates, flags and tariff names are kept.
_SENSITIVE_PARTS = (
    "cookie",
    "password",
    "secret",
    "token",
    "idsrv",
    "name",
    "email",
    "phone",
    "mobile",
    "telephone",
    "address",
    "postcode",
    "house",
    "street",
    "town",
    "county",
    "city",
    "accountreference",
    "accountnumber",
    "customerreference",
    "customerid",
    "meterreference",
    "meterserial",
    "serial",
    "bank",
    "sortcode",
    "iban",
    "dateofbirth",
    "dob",
    "uprn",
    "latitude",
    "longitude",
)


def _is_sensitive(key: str) -> bool:
    norm = key.lower().replace("_", "").replace("-", "")
    return any(part in norm for part in _SENSITIVE_PARTS)


def redact(value: Any) -> Any:
    """Recursively redact values under sensitive keys."""
    if isinstance(value, dict):
        return {
            k: (REDACTED if _is_sensitive(str(k)) and v not in (None, "") else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: YorkshireWaterConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    client = coordinator.client
    data = coordinator.data

    raw: dict[str, Any] = {}

    async def _capture(label: str, coro: Any) -> None:
        try:
            result = await coro
        except YorkshireWaterError as err:
            raw[label] = {"error": f"{type(err).__name__}: {err}"}
            return
        raw[label] = getattr(result, "raw", result)

    account_reference = entry.data.get(CONF_ACCOUNT_REFERENCE)
    if account_reference:
        await _capture("property_detail", client.get_property_detail(account_reference))
    else:
        raw["property_detail"] = {"error": "No account reference stored for this entry"}
    await _capture("meter_details", client.get_meter_details(account_reference))
    await _capture(
        "current_consumption", client.get_current_consumption(coordinator.meter_reference)
    )
    await _capture("monthly_usage", client.get_monthly_usage(coordinator.meter_reference))
    if isinstance(raw.get("monthly_usage"), list):
        raw["monthly_usage"] = [getattr(p, "raw", p) for p in raw["monthly_usage"]]
    await _capture("customer_detail_keys", client.get_customer())
    if isinstance(raw.get("customer_detail_keys"), dict):
        # Only the field names: everything here is personal.
        raw["customer_detail_keys"] = sorted(raw["customer_detail_keys"])
    latest = data.latest_day.raw if data and data.latest_day else None

    summary: dict[str, Any] = {}
    if data is not None:
        summary = {
            "as_of": data.as_of,
            "periods": data.periods,
            "total_m3": data.total_m3,
            "total_cost": data.total_cost,
            "rates": {
                "water": data.water_rate,
                "clean": data.clean_water_rate,
                "sewerage": data.sewerage_rate,
            },
            "flags": {
                "month_estimated_days": data.month_estimated_days,
                "month_missing_days": data.month_missing_days,
                "month_leak_days": data.month_leak_days,
                "estimated_dates": data.estimated_dates,
                "missing_dates": data.missing_dates,
                "leak_dates": data.leak_dates,
            },
            "latest_assessment": data.latest_assessment,
            "unusual_dates": data.unusual_dates,
            "last_refresh": data.last_refresh,
        }

    result: dict[str, Any] = redact(
        _jsonable(
            {
                "entry": {
                    "title": REDACTED,
                    "data": dict(entry.data),
                    "options": dict(entry.options),
                },
                "coordinator": {
                    "last_update_success": coordinator.last_update_success,
                    "history_from": coordinator._history_from,  # noqa: SLF001
                    "history_days": len(coordinator._history),  # noqa: SLF001
                    "statistic_ids": [
                        coordinator.consumption_statistic_id,
                        coordinator.cost_statistic_id,
                    ],
                },
                "summary": summary,
                "library": {
                    "recent_calls": client.calls,
                    "rate_limit": client.rate_limit,
                },
                "latest_day_raw": latest,
                "raw": raw,
            }
        )
    )
    return result
