"""Refresh button for Yorkshire Water."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import YorkshireWaterConfigEntry
from .coordinator import YorkshireWaterCoordinator
from .entity import YorkshireWaterEntity

# Pressing the button refreshes the shared coordinator: one at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: YorkshireWaterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up buttons."""
    async_add_entities([RefreshButton(entry.runtime_data)])


class RefreshButton(YorkshireWaterEntity, ButtonEntity):
    """Pull the latest data from Yorkshire Water now."""

    _attr_translation_key = "refresh"

    def __init__(self, coordinator: YorkshireWaterCoordinator) -> None:
        """Initialise the button."""
        super().__init__(coordinator, "refresh")

    @property
    def available(self) -> bool:
        """Always allow pressing, even after a failed update."""
        return True

    async def async_press(self) -> None:
        """Refresh everything."""
        await self.coordinator.async_refresh_now()
