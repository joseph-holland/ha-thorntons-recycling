"""Base entity shared by all Thorntons platforms."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, PORTAL_URL
from .coordinator import ThorntonsCoordinator


class ThorntonsEntity(CoordinatorEntity[ThorntonsCoordinator]):
    """An entity belonging to one Thorntons account device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: ThorntonsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.key}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.key)},
            name=coordinator.config_entry.title,
            manufacturer=MANUFACTURER,
            model="Household account",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=PORTAL_URL,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Day-relative values ("days until", "tomorrow") change at midnight
        # even when nothing new has been fetched.
        self.async_on_remove(async_track_time_change(self.hass, self._midnight, hour=0, minute=0, second=5))

    @callback
    def _midnight(self, _now) -> None:
        self.async_write_ha_state()
