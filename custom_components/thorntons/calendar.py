"""Calendar entities: one for all collections and one per waste type."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import ThorntonsConfigEntry, ThorntonsCoordinator
from .entity import ThorntonsEntity
from .models import WASTE_TYPE_ICONS, WASTE_TYPE_LABELS, CollectionDay, WasteType

SOURCES = {"pdf": "Thorntons calendar PDF", "api": "Thorntons app (next collection)"}


def to_event(item: CollectionDay) -> CalendarEvent:
    # Plain, stable titles ("Recycling") so cards such as trash-card can
    # match events to bins by name.
    label = WASTE_TYPE_LABELS[item.waste_type]
    return CalendarEvent(
        start=item.day,
        end=item.day + timedelta(days=1),
        summary=label,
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
            self._attr_icon = WASTE_TYPE_ICONS[waste_type]

    def _items(self) -> list[CollectionDay]:
        return [d for d in self.coordinator.data.schedule if self.waste_type is None or d.waste_type == self.waste_type]

    @property
    def event(self) -> CalendarEvent | None:
        p = self.periods()
        upcoming = sorted(
            (d for d in self._items() if d.day > p.today or (d.day == p.today and p.include_today)),
            key=lambda d: d.day,
        )
        return to_event(upcoming[0]) if upcoming else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        # An all-day event covers [day 00:00, next day 00:00) local time; return
        # the ones that overlap [start_date, end_date).
        tz = dt_util.get_default_time_zone()
        events = []
        for item in sorted(self._items(), key=lambda d: d.day):
            begins = datetime.combine(item.day, time.min, tz)
            ends = datetime.combine(item.day + timedelta(days=1), time.min, tz)
            if begins < end_date and ends > start_date:
                events.append(to_event(item))
        return events


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThorntonsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    types = sorted(coordinator.data.waste_types, key=list(WasteType).index)
    async_add_entities([CollectionCalendar(coordinator, None), *(CollectionCalendar(coordinator, t) for t in types)])
