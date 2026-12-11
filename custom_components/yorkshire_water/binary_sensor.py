"""Leak (continuous flow) binary sensor for Yorkshire Water."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import YorkshireWaterConfigEntry
from .coordinator import YorkshireWaterCoordinator
from .entity import YorkshireWaterEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: YorkshireWaterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    async_add_entities(
        [
            ContinuousFlowSensor(entry.runtime_data),
            UnusualUsageSensor(entry.runtime_data),
            SessionSensor(entry.runtime_data),
        ]
    )


class UnusualUsageSensor(YorkshireWaterEntity, BinarySensorEntity):
    """On when the latest published day used far more water than usual.

    "Usual" is the median of the previous 30 days with data. The thresholds
    (multiple of a typical day, and minimum extra litres) are options.
    """

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "unusual_usage"

    def __init__(self, coordinator: YorkshireWaterCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, "unusual_usage")

    @property
    def is_on(self) -> bool | None:
        """Return True if the latest day is unusual (None until 7 days of history)."""
        assessment = self.coordinator.data.latest_assessment
        return assessment.unusual if assessment else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return how the latest day compares."""
        data = self.coordinator.data
        assessment = data.latest_assessment
        if assessment is None:
            return None
        return {
            "date": assessment.day.isoformat(),
            "litres": assessment.litres,
            "typical_litres": assessment.typical_litres,
            "ratio_to_typical": assessment.ratio,
            "threshold_factor": self.coordinator.unusual_factor,
            "threshold_min_extra_litres": self.coordinator.unusual_min_excess,
            "unusual_dates_last_30_days": [d.isoformat() for d in data.unusual_dates],
        }


class ContinuousFlowSensor(YorkshireWaterEntity, BinarySensorEntity):
    """On when Yorkshire Water reports continuous flow (a likely leak)."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "continuous_flow"

    def __init__(self, coordinator: YorkshireWaterCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, "continuous_flow")

    @property
    def is_on(self) -> bool | None:
        """Return True if a continuous flow alarm is active."""
        current = self.coordinator.data.current
        return current.continuous_flow_alarm_state if current else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return leak details."""
        current = self.coordinator.data.current
        if not current or not current.continuous_flow_alarm_details:
            return None
        alarm = current.continuous_flow_alarm_details[0]
        return {
            "flow_litres_per_hour": alarm.continuous_flow_l_per_h,
            "estimated_cost_per_day": alarm.cost_per_day,
            "alarm_start": alarm.alarm_start.isoformat() if alarm.alarm_start else None,
        }


class SessionSensor(YorkshireWaterEntity, BinarySensorEntity):
    """On while the Yorkshire Water login session is being renewed fine.

    Turns off when renewals fail, at the same time a Repairs issue is raised,
    so it can trigger a phone notification.
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "session"

    def __init__(self, coordinator: YorkshireWaterCoordinator) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, "session")

    @property
    def available(self) -> bool:
        """Stay available even when updates fail, so the problem is visible."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True while the session is healthy."""
        return self.coordinator.session_ok
