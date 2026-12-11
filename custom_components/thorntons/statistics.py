"""Long-term statistics backfill via Home Assistant's external statistics API.

Each waste stream gets an external statistic (``thorntons:<key>_<type>_weight``)
with one hourly row per hour that had a lift. Rows are rebuilt from the full
cached history every time and upserted by their start time, so importing
is idempotent: re-running it never double counts. Nothing writes to the
recorder database directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
import hashlib
import logging

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.const import UnitOfMass
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .models import WASTE_TYPE_LABELS, Collection, InferredCharge, Transaction, WasteType

_LOGGER = logging.getLogger(__name__)


def statistic_id(key: str, suffix: str) -> str:
    return f"{DOMAIN}:{key}_{suffix}"


def hourly_sums(points: Iterable[tuple[datetime, float]]) -> list[StatisticData]:
    """Bucket values into UTC hours and build cumulative rows."""
    buckets: dict[datetime, float] = defaultdict(float)
    for at, value in points:
        buckets[at.replace(minute=0, second=0, microsecond=0)] += value
    rows: list[StatisticData] = []
    running = 0.0
    for start in sorted(buckets):
        running = round(running + buckets[start], 3)
        rows.append(StatisticData(start=start, state=round(buckets[start], 3), sum=running))
    return rows


def build_statistics(
    key: str,
    title: str,
    collections: Iterable[Collection],
    transactions: Iterable[Transaction],
    charges: Iterable[InferredCharge],
    currency: str | None,
) -> list[tuple[StatisticMetaData, list[StatisticData]]]:
    """Build every statistic series for one account (pure, testable)."""
    collections = [c for c in collections if c.weight_kg is not None]
    series: list[tuple[StatisticMetaData, list[StatisticData]]] = []

    def weight_meta(suffix: str, name: str) -> StatisticMetaData:
        return StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"{title} {name}",
            source=DOMAIN,
            statistic_id=statistic_id(key, suffix),
            unit_class="mass",
            unit_of_measurement=UnitOfMass.KILOGRAMS,
        )

    by_type: dict[WasteType, list[Collection]] = defaultdict(list)
    for c in collections:
        by_type[c.waste_type].append(c)
    for waste_type, items in by_type.items():
        series.append(
            (
                weight_meta(f"{waste_type.value}_weight", f"{WASTE_TYPE_LABELS[waste_type].lower()} weight"),
                hourly_sums((c.lifted_at, c.weight_kg or 0.0) for c in items),
            )
        )
    if collections:
        series.append(
            (
                weight_meta("total_weight", "total weight"),
                hourly_sums((c.lifted_at, c.weight_kg or 0.0) for c in collections),
            )
        )

    unit = currency or "EUR"

    def money_meta(suffix: str, name: str) -> StatisticMetaData:
        return StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=f"{title} {name}",
            source=DOMAIN,
            statistic_id=statistic_id(key, suffix),
            unit_class=None,
            unit_of_measurement=unit,
        )

    from .analytics import top_ups

    paid = top_ups(transactions)
    if paid:
        series.append((money_meta("top_ups", "top-ups"), hourly_sums((t.at, t.amount) for t in paid)))
    charges = list(charges)
    if charges:
        series.append((money_meta("charges", "charges"), hourly_sums((c.at, c.amount) for c in charges)))
    return series


def fingerprint(series: list[tuple[StatisticMetaData, list[StatisticData]]]) -> str:
    """Cheap change detector so unchanged history isn't re-imported."""
    digest = hashlib.sha256()
    for meta, rows in series:
        digest.update(meta["statistic_id"].encode())
        for row in rows:
            digest.update(f"{row['start'].isoformat()}={row.get('sum')}".encode())
    return digest.hexdigest()


def async_import(hass: HomeAssistant, series: list[tuple[StatisticMetaData, list[StatisticData]]]) -> None:
    """Hand every series to the recorder (it upserts by start time)."""
    for meta, rows in series:
        if rows:
            async_add_external_statistics(hass, meta, rows)
    _LOGGER.debug("Imported %d statistic series", len(series))
