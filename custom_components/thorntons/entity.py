"""Base entity shared by all Thorntons platforms."""

from __future__ import annotations

from datetime import time

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .analytics import Periods
from .const import CONF_DAY_SWITCH, DEFAULT_DAY_SWITCH, DOMAIN, MANUFACTURER, PORTAL_URL
from .coordinator import ThorntonsCoordinator


class ThorntonsEntity(CoordinatorEntity[ThorntonsCoordinator]):
    """An entity belonging to one Thorntons account device.

    Most entities are computed from cached history and the imported
    calendar, so they stay available while Thorntons is unreachable.
    Entities showing live account values set ``_live = True`` and go
    unavailable when the last refresh failed.
    """

    _attr_has_entity_name = True
    _live = False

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

    @property
    def available(self) -> bool:
        if self.coordinator.data is None:
            return False
        return self.coordinator.last_update_success or not self._live

    @property
    def day_switch(self) -> time:
        """Time after which today's collection no longer counts as "next"."""
        raw = self.coordinator.config_entry.options.get(CONF_DAY_SWITCH, DEFAULT_DAY_SWITCH)
        return dt_util.parse_time(raw) or time(10)

    def periods(self) -> Periods:
        """Local period boundaries now, with the day-switch applied."""
        now = dt_util.now()
        return Periods.at(now, dt_util.get_default_time_zone(), include_today=now.time() < self.day_switch)
