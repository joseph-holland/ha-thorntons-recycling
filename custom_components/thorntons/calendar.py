"""Calendar entities: one for all collections and one per waste type."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import ThorntonsConfigEntry, ThorntonsCoordinator
from .entity import ThorntonsEntity
from .models import WASTE_TYPE_LABELS, CollectionDay, WasteType

ICONS = {
    WasteType.GENERAL: "⚫",
    WasteType.RECYCLING: "🟢",
    WasteType.ORGANIC: "🟤",
    WasteType.GLASS: "🔵",
    WasteType.OTHER: "⚪",
}
SOURCES = {"pdf": "Thorntons calendar PDF", "api": "Thorntons app (next collection)"}


def to_event(item: CollectionDay) -> CalendarEvent:
    label = WASTE_TYPE_LABELS[item.waste_type]
    return CalendarEvent(
        start=item.day,
        end=item.day + timedelta(days=1),
        summary=f"{ICONS[item.waste_type]} {label} collection",
        description=f"Thorntons Recycling {label.lower()} collection. Source: {SOURCES.get(item.source, item.source)}.",
        uid=f"thorntons-{item.day.isoformat()}-{item.waste_type.value}",
    )


class CollectionCalendar(ThorntonsEntity, CalendarEntity):
    """All-day collection events."""

    def __init__(self, coordinator: ThorntonsCoordinator, waste_type: WasteType | None) -> None:
        super().__init__(coordinator, f"calendar_{waste_type.value if waste_type else 'all'}")
        self.waste_type = waste_type
        if waste_type is None:
            self._attr_translation_key = "all_collections"
        else:
            self._attr_translation_key = "bin_calendar"
            self._attr_translation_placeholders = {"bin": WASTE_TYPE_LABELS[waste_type]}

    def _items(self) -> list[CollectionDay]:
        return [d for d in self.coordinator.data.schedule if self.waste_type is None or d.waste_type == self.waste_type]

    @property
    def event(self) -> CalendarEvent | None:
        today = dt_util.now().date()
        upcoming = sorted((d for d in self._items() if d.day >= today), key=lambda d: d.day)
        return to_event(upcoming[0]) if upcoming else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        start: date = dt_util.as_local(start_date).date()
        end: date = dt_util.as_local(end_date).date()
        return [to_event(d) for d in sorted(self._items(), key=lambda d: d.day) if start <= d.day <= end]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThorntonsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    types = sorted(coordinator.data.waste_types, key=list(WasteType).index)
    async_add_entities([CollectionCalendar(coordinator, None), *(CollectionCalendar(coordinator, t) for t in types)])
