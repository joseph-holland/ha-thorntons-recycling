"""Long-term statistics backfill via Home Assistant's external statistics API.

Each waste stream gets an external statistic (``thorntons:<key>_<type>_weight``)
with one hourly row per hour that had a lift. Rows are rebuilt from the full
cached history every time and upserted by their start time, so importing
is idempotent: re-running it never double counts.

The recorder only upserts, so a row for an hour that no longer has data
(a lift the provider removed, or a charge cancelled by a late payment)
would otherwise linger with its old sum. Hours imported before are
remembered, and any that drop out are rewritten as zero-change rows that
carry the running sum forward. Nothing writes to the recorder database
directly.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
import hashlib
import json
import logging

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import async_add_external_statistics
from homeassistant.const import UnitOfMass
from homeassistant.core import HomeAssistant

from .analytics import top_ups
from .const import DOMAIN
from .models import WASTE_TYPE_LABELS, Collection, InferredCharge, Transaction, WasteType

_LOGGER = logging.getLogger(__name__)

Series = tuple[StatisticMetaData, list[StatisticData]]


def statistic_id(key: str, suffix: str) -> str:
    return f"{DOMAIN}:{key}_{suffix}"


def _bucket(points: Iterable[tuple[datetime, float]]) -> dict[datetime, float]:
    buckets: dict[datetime, float] = defaultdict(float)
    for at, value in points:
        buckets[at.replace(minute=0, second=0, microsecond=0)] += value
    return buckets


def hourly_sums(points: Iterable[tuple[datetime, float]], previous_hours: Iterable[int] = ()) -> list[StatisticData]:
    """Bucket values into UTC hours and build cumulative rows.

    ``previous_hours`` (epoch seconds) are hours imported before; any that
    no longer have data get a zero-change row so the recorder's copy is
    corrected rather than left stale.
    """
    buckets = _bucket(points)
    for hour in previous_hours:
        buckets.setdefault(datetime.fromtimestamp(hour, tz=UTC), 0.0)
    rows: list[StatisticData] = []
    running = 0.0
    for start in sorted(buckets):
        running = round(running + buckets[start], 3)
        rows.append(StatisticData(start=start, state=round(buckets[start], 3), sum=running))
    return rows


def _weight_meta(key: str, title: str, suffix: str, name: str) -> StatisticMetaData:
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"{title} {name}",
        source=DOMAIN,
        statistic_id=statistic_id(key, suffix),
        unit_class="mass",
        unit_of_measurement=UnitOfMass.KILOGRAMS,
    )


def _money_meta(key: str, title: str, suffix: str, name: str, unit: str) -> StatisticMetaData:
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"{title} {name}",
        source=DOMAIN,
        statistic_id=statistic_id(key, suffix),
        unit_class=None,
        unit_of_measurement=unit,
    )


def build_statistics(
    key: str,
    title: str,
    collections: Iterable[Collection],
    transactions: Iterable[Transaction],
    charges: Iterable[InferredCharge],
    currency: str | None,
    previous: dict[str, list[int]] | None = None,
) -> list[Series]:
    """Build every statistic series for one account (pure, testable).

    A stream that has disappeared entirely but was imported before still
    gets its rows zeroed, so its chart doesn't keep showing stale data.
    """
    previous = previous or {}
    weighed = [c for c in collections if c.weight_kg is not None]
    unit = currency or "EUR"

    points: dict[str, tuple[StatisticMetaData, list[tuple[datetime, float]]]] = {}
    for waste_type in WasteType:
        suffix = f"{waste_type.value}_weight"
        points[suffix] = (
            _weight_meta(key, title, suffix, f"{WASTE_TYPE_LABELS[waste_type].lower()} weight"),
            [(c.lifted_at, c.weight_kg or 0.0) for c in weighed if c.waste_type == waste_type],
        )
    points["total_weight"] = (
        _weight_meta(key, title, "total_weight", "total weight"),
        [(c.lifted_at, c.weight_kg or 0.0) for c in weighed],
    )
    points["top_ups"] = (
        _money_meta(key, title, "top_ups", "top-ups", unit),
        [(t.at, t.amount) for t in top_ups(transactions)],
    )
    points["charges"] = (
        _money_meta(key, title, "charges", "charges", unit),
        [(c.at, c.amount) for c in charges],
    )

    series: list[Series] = []
    for meta, values in points.values():
        before = previous.get(meta["statistic_id"], [])
        if not values and not before:
            continue
        series.append((meta, hourly_sums(values, before)))
    return series


def imported_hours(series: list[Series]) -> dict[str, list[int]]:
    """Hours each series now covers, to remember for the next reconciliation."""
    return {meta["statistic_id"]: [int(row["start"].timestamp()) for row in rows] for meta, rows in series}


def fingerprint(series: list[Series]) -> str:
    """Change detector so unchanged history isn't re-imported (metadata included)."""
    digest = hashlib.sha256()
    for meta, rows in sorted(series, key=lambda s: s[0]["statistic_id"]):
        digest.update(json.dumps(dict(meta), sort_keys=True, default=str).encode())
        for row in rows:
            digest.update(f"{row['start'].isoformat()}={row.get('state')}={row.get('sum')}".encode())
    return digest.hexdigest()


def async_import(hass: HomeAssistant, series: list[Series]) -> None:
    """Hand every series to the recorder (it upserts by start time)."""
    for meta, rows in series:
        if rows:
            async_add_external_statistics(hass, meta, rows)
    _LOGGER.debug("Imported %d statistic series", len(series))


async def async_clear(hass: HomeAssistant, key: str) -> None:
    """Remove this account's statistics (used when the account is removed)."""
    from homeassistant.helpers.recorder import get_instance

    ids = [statistic_id(key, f"{t.value}_weight") for t in WasteType]
    ids += [statistic_id(key, s) for s in ("total_weight", "top_ups", "charges")]
    get_instance(hass).async_clear_statistics(ids)
