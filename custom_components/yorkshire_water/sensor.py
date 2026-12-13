"""Sensors for Yorkshire Water."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util
from yorkshirewater_client import Instalment, MeterStatus, PropertyDetail

from . import YorkshireWaterConfigEntry
from .const import (
    CONF_ACCOUNT_REFERENCE,
    CONF_ACCOUNT_STATUS,
    CONF_ADDRESS,
    CONF_DISPLAY_ACCOUNT_REFERENCE,
    CURRENCY,
)
from .coordinator import (
    PERIOD_LAST_MONTH,
    PERIOD_LAST_MONTH_TO_DATE,
    PERIOD_LAST_YEAR,
    PERIOD_LAST_YEAR_TO_DATE,
    PERIOD_MONTH,
    PERIOD_YEAR,
    YorkshireWaterCoordinator,
    YorkshireWaterData,
)
from .entity import YorkshireWaterEntity

PARALLEL_UPDATES = 0

PRICE_UNIT = f"{CURRENCY}/{UnitOfVolume.CUBIC_METERS}"
STANDING_UNIT = f"{CURRENCY}/d"

type ValueFn = Callable[[YorkshireWaterCoordinator, YorkshireWaterData], Any]
type AttrFn = Callable[[YorkshireWaterCoordinator, YorkshireWaterData], dict[str, Any]]


@dataclass(frozen=True, kw_only=True)
class YorkshireWaterSensorDescription(SensorEntityDescription):
    """Describes a Yorkshire Water sensor."""

    value_fn: ValueFn
    attr_fn: AttrFn | None = None


def _round(value: float | None, digits: int) -> float | None:
    return round(value, digits) if value is not None else None


def _dates(values: list[date]) -> list[str]:
    return [d.isoformat() for d in values]


def _latest_attrs(c: YorkshireWaterCoordinator, d: YorkshireWaterData) -> dict[str, Any]:
    day = d.latest_day
    if day is None:
        return {}
    attrs: dict[str, Any] = {
        "date": day.day.isoformat() if day.day else None,
        "estimated": day.estimated,
        "continuous_flow_alarm": day.leak_alarm,
        "priced": not day.unpriced,
    }
    if (a := d.latest_assessment) is not None and a.typical_litres is not None:
        attrs["typical_litres"] = a.typical_litres
    return attrs


def _meter_status(c: YorkshireWaterCoordinator, d: YorkshireWaterData) -> str:
    if d.current is not None and d.current.is_live:
        return MeterStatus.LIVE.value
    return MeterStatus.PENDING_ACTIVATION.value


def _last_reading(c: YorkshireWaterCoordinator, d: YorkshireWaterData) -> date | None:
    if d.current is not None and d.current.latest_data_date:
        return d.current.latest_data_date
    return d.latest_day.day if d.latest_day else None


def _entry(key: str) -> ValueFn:
    return lambda c, d: c.config_entry.data.get(key)


# ----------------------------------------------------------------- periods


def _period_attrs(period: str, include_cost: bool) -> AttrFn:
    def _attrs(c: YorkshireWaterCoordinator, d: YorkshireWaterData) -> dict[str, Any]:
        p = d.period(period)
        if p is None:
            return {}
        attrs: dict[str, Any] = {
            "start": p.start.isoformat(),
            "end": p.end.isoformat(),
            "days_with_data": p.days_with_data,
        }
        if include_cost:
            attrs["volumetric_cost"] = round(p.volumetric_cost, 2)
            attrs["standing_charge_cost"] = round(p.standing_cost, 2)
        return attrs

    return _attrs


def _period_sensors(
    period: str, prefix: str, *, enabled: bool = True
) -> tuple[YorkshireWaterSensorDescription, ...]:
    return (
        YorkshireWaterSensorDescription(
            key=f"{prefix}_consumption",
            translation_key=f"{prefix}_consumption",
            device_class=SensorDeviceClass.WATER,
            native_unit_of_measurement=UnitOfVolume.LITERS,
            suggested_display_precision=0,
            entity_registry_enabled_default=enabled,
            value_fn=lambda c, d: p.litres if (p := d.period(period)) else None,
            attr_fn=_period_attrs(period, include_cost=False),
        ),
        YorkshireWaterSensorDescription(
            key=f"{prefix}_cost",
            translation_key=f"{prefix}_cost",
            device_class=SensorDeviceClass.MONETARY,
            native_unit_of_measurement=CURRENCY,
            suggested_display_precision=2,
            entity_registry_enabled_default=enabled,
            value_fn=lambda c, d: p.cost if (p := d.period(period)) else None,
            attr_fn=_period_attrs(period, include_cost=True),
        ),
    )


def _change_sensor(
    key: str, current: str, previous: str, attr: str
) -> YorkshireWaterSensorDescription:
    def _attrs(c: YorkshireWaterCoordinator, d: YorkshireWaterData) -> dict[str, Any]:
        cur, prev = d.period(current), d.period(previous)
        if cur is None or prev is None:
            return {}
        return {
            "current_period": f"{cur.start.isoformat()}/{cur.end.isoformat()}",
            "previous_period": f"{prev.start.isoformat()}/{prev.end.isoformat()}",
            "current_value": round(getattr(cur, attr), 2),
            "previous_value": round(getattr(prev, attr), 2),
        }

    return YorkshireWaterSensorDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=lambda c, d: d.change_pct(current, previous, attr),
        attr_fn=_attrs,
    )


def _flag_sensor(
    key: str,
    value_fn: ValueFn,
    dates_fn: Callable[[YorkshireWaterData], list[date]],
    *,
    enabled: bool = True,
) -> YorkshireWaterSensorDescription:
    return YorkshireWaterSensorDescription(
        key=key,
        translation_key=key,
        native_unit_of_measurement="d",
        entity_registry_enabled_default=enabled,
        value_fn=value_fn,
        attr_fn=lambda c, d: {"dates_last_30_days": _dates(dates_fn(d))},
    )


SENSORS: tuple[YorkshireWaterSensorDescription, ...] = (
    # --- latest day -------------------------------------------------------
    YorkshireWaterSensorDescription(
        key="latest_day_consumption",
        translation_key="latest_day_consumption",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        suggested_display_precision=0,
        value_fn=lambda c, d: d.latest_day.litres if d.latest_day else None,
        attr_fn=_latest_attrs,
    ),
    YorkshireWaterSensorDescription(
        key="latest_day_cost",
        translation_key="latest_day_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda c, d: _round(d.latest_day_cost, 2),
        attr_fn=_latest_attrs,
    ),
    # --- periods ----------------------------------------------------------
    *_period_sensors(PERIOD_MONTH, "month"),
    *_period_sensors(PERIOD_LAST_MONTH_TO_DATE, "last_month_to_date", enabled=False),
    *_period_sensors(PERIOD_LAST_MONTH, "last_month", enabled=False),
    *_period_sensors(PERIOD_YEAR, "year"),
    *_period_sensors(PERIOD_LAST_YEAR_TO_DATE, "last_year_to_date", enabled=False),
    *_period_sensors(PERIOD_LAST_YEAR, "last_year", enabled=False),
    # --- comparisons ------------------------------------------------------
    _change_sensor("month_consumption_change", PERIOD_MONTH, PERIOD_LAST_MONTH_TO_DATE, "litres"),
    _change_sensor("month_cost_change", PERIOD_MONTH, PERIOD_LAST_MONTH_TO_DATE, "cost"),
    _change_sensor("year_consumption_change", PERIOD_YEAR, PERIOD_LAST_YEAR_TO_DATE, "litres"),
    _change_sensor("year_cost_change", PERIOD_YEAR, PERIOD_LAST_YEAR_TO_DATE, "cost"),
    # --- running totals ---------------------------------------------------
    YorkshireWaterSensorDescription(
        key="total_consumption",
        translation_key="total_consumption",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        suggested_display_precision=3,
        value_fn=lambda c, d: _round(d.total_m3, 3),
    ),
    YorkshireWaterSensorDescription(
        key="total_cost",
        translation_key="total_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda c, d: _round(d.total_cost, 2),
    ),
    # --- pricing and billing ---------------------------------------------
    YorkshireWaterSensorDescription(
        key="water_rate",
        translation_key="water_rate",
        native_unit_of_measurement=PRICE_UNIT,
        suggested_display_precision=4,
        value_fn=lambda c, d: d.water_rate,
        attr_fn=lambda c, d: {"includes_sewerage": c.include_sewerage},
    ),
    YorkshireWaterSensorDescription(
        key="clean_water_rate",
        translation_key="clean_water_rate",
        entity_registry_enabled_default=False,
        native_unit_of_measurement=PRICE_UNIT,
        suggested_display_precision=4,
        value_fn=lambda c, d: d.clean_water_rate,
    ),
    YorkshireWaterSensorDescription(
        key="sewerage_rate",
        translation_key="sewerage_rate",
        entity_registry_enabled_default=False,
        native_unit_of_measurement=PRICE_UNIT,
        suggested_display_precision=4,
        value_fn=lambda c, d: d.sewerage_rate,
    ),
    YorkshireWaterSensorDescription(
        key="standing_charge",
        translation_key="standing_charge",
        entity_registry_enabled_default=False,
        native_unit_of_measurement=STANDING_UNIT,
        suggested_display_precision=4,
        value_fn=lambda c, d: c.standing_charge,
        attr_fn=lambda c, d: {"annual": round(c.standing_charge * 365, 2)},
    ),
    # --- per person -------------------------------------------------------
    YorkshireWaterSensorDescription(
        key="latest_day_per_person",
        translation_key="latest_day_per_person",
        native_unit_of_measurement="L/person/d",
        suggested_display_precision=0,
        value_fn=lambda c, d: d.per_person_latest,
        attr_fn=lambda c, d: {"household_size": c.household_size},
    ),
    YorkshireWaterSensorDescription(
        key="average_per_person",
        translation_key="average_per_person",
        native_unit_of_measurement="L/person/d",
        suggested_display_precision=0,
        value_fn=lambda c, d: d.per_person_average,
        attr_fn=lambda c, d: {"household_size": c.household_size, "window_days": 30},
    ),
    # --- per-day flags ----------------------------------------------------
    _flag_sensor(
        "month_estimated_days",
        lambda c, d: d.month_estimated_days,
        lambda d: d.estimated_dates,
        enabled=False,
    ),
    _flag_sensor(
        "month_missing_days",
        lambda c, d: d.month_missing_days,
        lambda d: d.missing_dates,
        enabled=False,
    ),
    _flag_sensor("month_leak_days", lambda c, d: d.month_leak_days, lambda d: d.leak_dates),
    # --- account / meter info --------------------------------------------
    YorkshireWaterSensorDescription(
        key="account_number",
        translation_key="account_number",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_entry(CONF_DISPLAY_ACCOUNT_REFERENCE),
    ),
    YorkshireWaterSensorDescription(
        key="account_status",
        translation_key="account_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_entry(CONF_ACCOUNT_STATUS),
    ),
    YorkshireWaterSensorDescription(
        key="meter_reference",
        translation_key="meter_reference",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c, d: c.meter_reference,
    ),
    YorkshireWaterSensorDescription(
        key="meter_start_date",
        translation_key="meter_start_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c, d: c.meter_start_date,
    ),
    YorkshireWaterSensorDescription(
        key="meter_status",
        translation_key="meter_status",
        device_class=SensorDeviceClass.ENUM,
        options=[MeterStatus.LIVE.value, MeterStatus.PENDING_ACTIVATION.value],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_meter_status,
    ),
    YorkshireWaterSensorDescription(
        key="property_address",
        translation_key="property_address",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_entry(CONF_ADDRESS),
    ),
    YorkshireWaterSensorDescription(
        key="last_reading_date",
        translation_key="last_reading_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_last_reading,
    ),
    YorkshireWaterSensorDescription(
        key="last_refresh",
        translation_key="last_refresh",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c, d: d.last_refresh,
    ),
)


# ----------------------------------------------------------------- billing


def _next_instalment(d: YorkshireWaterData) -> Instalment | None:
    if d.billing is None:
        return None
    return d.billing.next_instalment(dt_util.now().date())


def _billing(fn: Callable[[PropertyDetail], Any]) -> ValueFn:
    return lambda c, d: fn(d.billing) if d.billing is not None else None


BILLING_SENSORS: tuple[YorkshireWaterSensorDescription, ...] = (
    YorkshireWaterSensorDescription(
        key="balance_outstanding",
        translation_key="balance_outstanding",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_billing(lambda b: b.balance_outstanding),
        attr_fn=lambda c, d: (
            {"in_credit": d.billing.balance_outstanding < 0}
            if d.billing and d.billing.balance_outstanding is not None
            else {}
        ),
    ),
    YorkshireWaterSensorDescription(
        key="last_payment_amount",
        translation_key="last_payment_amount",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Yorkshire Water reports money paid in as a negative number.
        value_fn=_billing(lambda b: abs(b.last_payment) if b.last_payment is not None else None),
    ),
    YorkshireWaterSensorDescription(
        key="last_payment_date",
        translation_key="last_payment_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_billing(lambda b: b.last_payment_date),
    ),
    YorkshireWaterSensorDescription(
        key="next_payment_date",
        translation_key="next_payment_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c, d: i.due if (i := _next_instalment(d)) else None,
    ),
    YorkshireWaterSensorDescription(
        key="next_payment_amount",
        translation_key="next_payment_amount",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c, d: i.amount if (i := _next_instalment(d)) else None,
    ),
    YorkshireWaterSensorDescription(
        key="payment_plan_end_date",
        translation_key="payment_plan_end_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_billing(lambda b: b.plan.end if b.plan else None),
        attr_fn=lambda c, d: (
            {
                "frequency": d.billing.plan.frequency,
                "instalments": d.billing.plan.instalment_count,
            }
            if d.billing and d.billing.plan
            else {}
        ),
    ),
    YorkshireWaterSensorDescription(
        key="payment_method",
        translation_key="payment_method",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_billing(lambda b: b.payment_method),
        attr_fn=lambda c, d: (
            {"direct_debit": d.billing.is_direct_debit, "paperless": d.billing.is_paperless}
            if d.billing
            else {}
        ),
    ),
    YorkshireWaterSensorDescription(
        key="account_start_date",
        translation_key="account_start_date",
        device_class=SensorDeviceClass.DATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_billing(lambda b: b.account_start_date),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: YorkshireWaterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    coordinator = entry.runtime_data
    descriptions = SENSORS
    if entry.data.get(CONF_ACCOUNT_REFERENCE):
        descriptions = (*SENSORS, *BILLING_SENSORS)
    async_add_entities(YorkshireWaterSensor(coordinator, d) for d in descriptions)


class YorkshireWaterSensor(YorkshireWaterEntity, SensorEntity):
    """A Yorkshire Water sensor."""

    entity_description: YorkshireWaterSensorDescription

    def __init__(
        self,
        coordinator: YorkshireWaterCoordinator,
        description: YorkshireWaterSensorDescription,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | int | float | date | datetime | None:
        """Return the state."""
        value: str | int | float | date | datetime | None = self.entity_description.value_fn(
            self.coordinator, self.coordinator.data
        )
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attr_fn is None:
            return None
        return self.entity_description.attr_fn(self.coordinator, self.coordinator.data) or None
