"""Base entity for Yorkshire Water."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import YorkshireWaterCoordinator


class YorkshireWaterEntity(CoordinatorEntity[YorkshireWaterCoordinator]):
    """Common device info and unique IDs."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: YorkshireWaterCoordinator, key: str) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        meter = coordinator.meter_reference
        self._attr_unique_id = f"{meter}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, meter)},
            manufacturer=MANUFACTURER,
            model="Smart water meter",
            name="Yorkshire Water meter",
            serial_number=meter,
            configuration_url="https://my.yorkshirewater.com",
        )
