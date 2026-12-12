"""Sensors for collections, weights and money."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfMass, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .analytics import (
    Periods,
    WeightSummary,
    covers,
    diversion_rate,
    next_collections,
    sum_amounts,
    summarise_weights,
    top_ups,
    types_on,
)
from .const import PAY_URL
from .coordinator import ThorntonsConfigEntry, ThorntonsCoordinator, ThorntonsData
from .entity import ThorntonsEntity
from .models import WASTE_TYPE_ICONS, WASTE_TYPE_LABELS, WasteType

WASTE_OPTIONS = [t.value for t in WasteType]


@dataclass(frozen=True, kw_only=True)
class ThorntonsSensorDescription(SensorEntityDescription):
    """Describes a sensor computed from ThorntonsData."""

    value_fn: Callable[[ThorntonsData, Periods], Any]
    attrs_fn: Callable[[ThorntonsData, Periods], dict[str, Any] | None] | None = None
    available_fn: Callable[[ThorntonsData, Periods], bool] | None = None
    live: bool = False
    """Shows a live account value: unavailable while Thorntons can't be reached."""


def _days_until(day: date | None, p: Periods) -> int | None:
    return (day - p.today).days if day else None


def _collections(data: ThorntonsData):
    return data.state.collections.values()


def _next(data: ThorntonsData, waste_type: WasteType | None, p: Periods) -> date | None:
    return next_collections(data.schedule, p.today, p.include_today).get(waste_type)


def _currency(data: ThorntonsData) -> str:
    return data.account.currency or "EUR"


# --- Account / schedule sensors ------------------------------------------

ACCOUNT_SENSORS: tuple[ThorntonsSensorDescription, ...] = (
    ThorntonsSensorDescription(
        key="balance",
        translation_key="balance",
        live=True,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda d, p: d.account.balance,
    ),
    ThorntonsSensorDescription(
        key="next_collection",
        translation_key="next_collection",
        device_class=SensorDeviceClass.DATE,
        value_fn=lambda d, p: _next(d, None, p),
        attrs_fn=lambda d, p: {
            "waste_types": [t.value for t in types_on(d.schedule, n)] if (n := _next(d, None, p)) else []
        },
    ),
    ThorntonsSensorDescription(
        key="next_collection_type",
        translation_key="next_collection_type",
        device_class=SensorDeviceClass.ENUM,
        options=WASTE_OPTIONS,
        value_fn=lambda d, p: types_on(d.schedule, n)[0].value if (n := _next(d, None, p)) else None,
        attrs_fn=lambda d, p: {
            "all_types": [t.value for t in types_on(d.schedule, n)] if (n := _next(d, None, p)) else []
        },
    ),
    ThorntonsSensorDescription(
        key="days_until_next_collection",
        translation_key="days_until_next_collection",
        native_unit_of_measurement=UnitOfTime.DAYS,
        value_fn=lambda d, p: _days_until(_next(d, None, p), p),
    ),
    ThorntonsSensorDescription(
        key="diversion_this_year",
        translation_key="diversion_this_year",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda d, p: diversion_rate(_collections(d), p.year_start),
    ),
    ThorntonsSensorDescription(
        key="diversion_365d",
        translation_key="diversion_365d",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda d, p: diversion_rate(_collections(d), p.now - timedelta(days=365)),
    ),
    # Money
    ThorntonsSensorDescription(
        key="last_top_up",
        translation_key="last_top_up",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda d, p: t[-1].amount if (t := top_ups(d.state.transactions.values())) else None,
    ),
    ThorntonsSensorDescription(
        key="last_top_up_date",
        translation_key="last_top_up_date",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d, p: t[-1].at if (t := top_ups(d.state.transactions.values())) else None,
    ),
    ThorntonsSensorDescription(
        key="top_ups_this_month",
        translation_key="top_ups_this_month",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda d, p: sum_amounts(top_ups(d.state.transactions.values()), p.month_start),
    ),
    ThorntonsSensorDescription(
        key="top_ups_this_year",
        translation_key="top_ups_this_year",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda d, p: sum_amounts(top_ups(d.state.transactions.values()), p.year_start),
    ),
    ThorntonsSensorDescription(
        key="last_charge",
        translation_key="last_charge",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda d, p: d.charges[-1].amount if d.charges else None,
        attrs_fn=lambda d, p: _charge_attrs(d),
    ),
    ThorntonsSensorDescription(
        key="charges_this_month",
        translation_key="charges_this_month",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda d, p: sum_amounts(d.charges, p.month_start),
        available_fn=lambda d, p: _tracked_during(d, None),
        attrs_fn=lambda d, p: _period_charge_attrs(d, p.month_start),
    ),
    ThorntonsSensorDescription(
        key="charges_last_month",
        translation_key="charges_last_month",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda d, p: sum_amounts(d.charges, p.last_month_start, p.month_start),
        available_fn=lambda d, p: _tracked_during(d, p.month_start),
        attrs_fn=lambda d, p: _period_charge_attrs(d, p.last_month_start),
    ),
    ThorntonsSensorDescription(
        key="charges_this_year",
        translation_key="charges_this_year",
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
        value_fn=lambda d, p: sum_amounts(d.charges, p.year_start),
        available_fn=lambda d, p: _tracked_during(d, None),
        attrs_fn=lambda d, p: _period_charge_attrs(d, p.year_start),
    ),
    ThorntonsSensorDescription(
        key="charges_tracked",
        translation_key="charges_tracked",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda d, p: round(sum(c.amount for c in d.charges), 2),
        attrs_fn=lambda d, p: _charge_attrs(d),
    ),
    # Diagnostics
    ThorntonsSensorDescription(
        key="last_refresh",
        translation_key="last_refresh",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d, p: d.state.last_success,
    ),
    ThorntonsSensorDescription(
        key="top_up_page",
        translation_key="top_up_page",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d, p: PAY_URL,
    ),
    ThorntonsSensorDescription(
        key="bins",
        translation_key="bins",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d, p: len(d.account.bins),
        attrs_fn=lambda d, p: {"bins": list(d.account.bins), "calendar_route": d.account.calendar_route},
    ),
    ThorntonsSensorDescription(
        key="calendar_source",
        translation_key="calendar_source",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.ENUM,
        options=["pdf", "api_next_only", "none"],
        value_fn=lambda d, p: "pdf" if d.state.schedule_source else ("api_next_only" if d.schedule else "none"),
        attrs_fn=lambda d, p: {
            "imported_from": d.state.schedule_source,
            "imported_at": d.state.schedule_imported_at.isoformat() if d.state.schedule_imported_at else None,
            "last_scheduled_day": max((s.day for s in d.schedule), default=None),
        },
    ),
)


def _tracking_since(data: ThorntonsData) -> datetime | None:
    return data.state.tracking_since


def _tracked_during(data: ThorntonsData, end: datetime | None) -> bool:
    """True once tracking covers at least part of a period ending at ``end`` (None: now).

    A period that began before tracking started shows the charges seen so far,
    flagged ``complete: false``, rather than going unavailable for weeks.
    """
    since = _tracking_since(data)
    return since is not None and (end is None or since < end)


def _period_charge_attrs(data: ThorntonsData, start: datetime) -> dict[str, Any]:
    since = _tracking_since(data)
    complete = since is not None and since <= start
    return {
        **_charge_attrs(data),
        "complete": complete,
        "counting_since": (start if complete or since is None else since).isoformat(),
    }


def _charge_attrs(data: ThorntonsData) -> dict[str, Any]:
    since = _tracking_since(data)
    return {
        "method": "inferred from balance changes",
        "note": "a charge is dated when the integration first saw it, which can be a refresh or two after it happened",
        "tracking_since": since.isoformat() if since else None,
    }


# --- Per waste type ---------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class WeightMetric:
    key: str
    translation_key: str
    value_fn: Callable[[WeightSummary], Any]
    unit: str | None = UnitOfMass.KILOGRAMS
    device_class: SensorDeviceClass | None = SensorDeviceClass.WEIGHT
    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT
    precision: int | None = 1
    # Period start that history must reach back to for the value to be meaningful
    needs_history_from: Callable[[Periods], datetime] | None = None


WEIGHT_METRICS: tuple[WeightMetric, ...] = (
    WeightMetric(key="weight_this_week", translation_key="weight_this_week", value_fn=lambda s: s.this_week),
    WeightMetric(key="weight_this_month", translation_key="weight_this_month", value_fn=lambda s: s.this_month),
    WeightMetric(
        key="weight_last_month",
        translation_key="weight_last_month",
        value_fn=lambda s: s.last_month,
        needs_history_from=lambda p: p.last_month_start,
    ),
    WeightMetric(key="weight_this_year", translation_key="weight_this_year", value_fn=lambda s: s.this_year),
    WeightMetric(
        key="weight_last_year",
        translation_key="weight_last_year",
        value_fn=lambda s: s.last_year,
        needs_history_from=lambda p: p.last_year_start,
    ),
    WeightMetric(
        key="weight_30d",
        translation_key="weight_30d",
        value_fn=lambda s: s.rolling_30d,
        needs_history_from=lambda p: p.now - timedelta(days=30),
    ),
    WeightMetric(
        key="weight_90d",
        translation_key="weight_90d",
        value_fn=lambda s: s.rolling_90d,
        needs_history_from=lambda p: p.now - timedelta(days=90),
    ),
    WeightMetric(
        key="weight_365d",
        translation_key="weight_365d",
        value_fn=lambda s: s.rolling_365d,
        needs_history_from=lambda p: p.now - timedelta(days=365),
    ),
    WeightMetric(
        key="weight_lifetime",
        translation_key="weight_lifetime",
        value_fn=lambda s: s.lifetime,
        # TOTAL, not TOTAL_INCREASING: the provider can correct weights downwards.
        state_class=SensorStateClass.TOTAL,
    ),
    WeightMetric(
        key="collection_count",
        translation_key="collection_count",
        value_fn=lambda s: s.count,
        unit=None,
        device_class=None,
        state_class=SensorStateClass.TOTAL,
        precision=None,
    ),
    WeightMetric(key="average_weight", translation_key="average_weight", value_fn=lambda s: s.average),
    WeightMetric(key="last_weight", translation_key="last_weight", value_fn=lambda s: s.last_weight),
    WeightMetric(
        key="last_collected",
        translation_key="last_collected",
        value_fn=lambda s: s.last_date,
        unit=None,
        device_class=SensorDeviceClass.TIMESTAMP,
        state_class=None,
        precision=None,
    ),
)


def _type_label(waste_type: WasteType | None) -> str:
    return "All bins" if waste_type is None else WASTE_TYPE_LABELS[waste_type]


class ThorntonsSensor(ThorntonsEntity, SensorEntity):
    """A sensor driven by a description."""

    entity_description: ThorntonsSensorDescription

    def __init__(self, coordinator: ThorntonsCoordinator, description: ThorntonsSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._live = description.live

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        fn = self.entity_description.available_fn
        return fn is None or fn(self.coordinator.data, self.periods())

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data, self.periods())

    @property
    def native_unit_of_measurement(self) -> str | None:
        if self.entity_description.device_class == SensorDeviceClass.MONETARY:
            return _currency(self.coordinator.data)
        return self.entity_description.native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        fn = self.entity_description.attrs_fn
        return fn(self.coordinator.data, self.periods()) if fn else None


class WeightSensor(ThorntonsEntity, SensorEntity):
    """A weight metric for one waste type, or all bins combined."""

    def __init__(self, coordinator: ThorntonsCoordinator, metric: WeightMetric, waste_type: WasteType | None) -> None:
        suffix = waste_type.value if waste_type else "total"
        super().__init__(coordinator, f"{suffix}_{metric.key}")
        self.metric = metric
        self.waste_type = waste_type
        self._attr_translation_key = metric.translation_key
        self._attr_translation_placeholders = {"bin": _type_label(waste_type)}
        self._attr_native_unit_of_measurement = metric.unit
        self._attr_device_class = metric.device_class
        self._attr_state_class = metric.state_class
        self._attr_suggested_display_precision = metric.precision

    @property
    def available(self) -> bool:
        if not super().available or not self.coordinator.data.state.collections:
            return False
        needs = self.metric.needs_history_from
        if needs is None:
            return True
        return covers(self.coordinator.data.state.collections.values(), needs(self.periods()))

    @property
    def native_value(self) -> Any:
        summary = summarise_weights(self.coordinator.data.state.collections.values(), self.periods(), self.waste_type)
        if summary is None:
            # History exists for other bins but none for this one: that's a
            # true zero for weights and counts, and unknown for "last" values.
            if self.metric.key in ("last_weight", "last_collected", "average_weight"):
                return None
            return 0
        return self.metric.value_fn(summary)


class NextCollectionSensor(ThorntonsEntity, SensorEntity):
    """Next collection date for one waste type."""

    _attr_device_class = SensorDeviceClass.DATE

    def __init__(self, coordinator: ThorntonsCoordinator, waste_type: WasteType) -> None:
        super().__init__(coordinator, f"{waste_type.value}_next_collection")
        self.waste_type = waste_type
        self._attr_translation_key = "next_bin_collection"
        # Mid-sentence placeholder: "Next general waste collection"
        self._attr_translation_placeholders = {"bin": WASTE_TYPE_LABELS[waste_type].lower()}
        self._attr_icon = WASTE_TYPE_ICONS[waste_type]

    @property
    def native_value(self) -> date | None:
        return _next(self.coordinator.data, self.waste_type, self.periods())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # Both spellings, for templates and cards written for other waste integrations.
        p = self.periods()
        days = _days_until(_next(self.coordinator.data, self.waste_type, p), p)
        return {"days_until": days, "daysTo": days}


class DaysUntilSensor(ThorntonsEntity, SensorEntity):
    """Days until the next collection of one waste type."""

    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    def __init__(self, coordinator: ThorntonsCoordinator, waste_type: WasteType) -> None:
        super().__init__(coordinator, f"{waste_type.value}_days_until")
        self.waste_type = waste_type
        self._attr_translation_key = "days_until_bin"
        self._attr_translation_placeholders = {"bin": WASTE_TYPE_LABELS[waste_type].lower()}

    @property
    def native_value(self) -> int | None:
        p = self.periods()
        return _days_until(_next(self.coordinator.data, self.waste_type, p), p)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ThorntonsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    types = sorted(coordinator.data.waste_types, key=list(WasteType).index)
    entities: list[SensorEntity] = [ThorntonsSensor(coordinator, d) for d in ACCOUNT_SENSORS]
    for waste_type in [*types, None]:
        entities.extend(WeightSensor(coordinator, m, waste_type) for m in WEIGHT_METRICS)
    for waste_type in types:
        entities.append(NextCollectionSensor(coordinator, waste_type))
        entities.append(DaysUntilSensor(coordinator, waste_type))
    async_add_entities(entities)
