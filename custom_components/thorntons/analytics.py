"""Pure calculations over the synced history (no Home Assistant imports).

All calendar periods (week, month, year) are evaluated in the local time
zone passed in, so a lift at 00:30 Irish summer time on the 1st counts in
the new month even though it's still the previous day in UTC.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

from .models import (
    BalancePoint,
    Collection,
    CollectionDay,
    InferredCharge,
    Transaction,
    TransactionKind,
    WasteType,
)

CHARGE_TOLERANCE = 0.005


@dataclass(frozen=True, slots=True)
class Periods:
    """Local period boundaries for a given moment."""

    now: datetime
    week_start: datetime
    month_start: datetime
    last_month_start: datetime
    year_start: datetime
    last_year_start: datetime

    @classmethod
    def at(cls, now: datetime, tz: tzinfo) -> Periods:
        local = now.astimezone(tz)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = midnight.replace(day=1)
        last_month_start = (month_start - timedelta(days=1)).replace(day=1)
        year_start = month_start.replace(month=1)
        return cls(
            now=local,
            week_start=_local_midnight(midnight.date() - timedelta(days=midnight.weekday()), tz),
            month_start=_local_midnight(month_start.date(), tz),
            last_month_start=_local_midnight(last_month_start.date(), tz),
            year_start=_local_midnight(year_start.date(), tz),
            last_year_start=_local_midnight(year_start.date().replace(year=year_start.year - 1), tz),
        )


def _local_midnight(day: date, tz: tzinfo) -> datetime:
    # Building from a date (rather than subtracting timedeltas from an aware
    # datetime) gets the right UTC offset on both sides of a DST change.
    return datetime(day.year, day.month, day.day, tzinfo=tz)


@dataclass(frozen=True, slots=True)
class WeightSummary:
    """Weight metrics for one waste stream (or all streams combined)."""

    this_week: float
    this_month: float
    last_month: float
    this_year: float
    last_year: float
    rolling_30d: float
    rolling_90d: float
    rolling_365d: float
    lifetime: float
    count: int
    average: float | None
    last_weight: float | None
    last_date: datetime | None
    first_date: datetime | None


def _sum(items: Iterable[Collection], start: datetime, end: datetime | None = None) -> float:
    total = 0.0
    for c in items:
        if c.weight_kg is None or c.lifted_at < start:
            continue
        if end is not None and c.lifted_at >= end:
            continue
        total += c.weight_kg
    return round(total, 2)


def summarise_weights(
    collections: Iterable[Collection],
    periods: Periods,
    waste_type: WasteType | None = None,
) -> WeightSummary | None:
    """Summarise lifts of one type, or all lifts when ``waste_type`` is None.

    Returns None when there's no history at all for that stream, so the
    caller can report "unknown" rather than a misleading zero.
    """
    items = sorted(
        (c for c in collections if waste_type is None or c.waste_type == waste_type),
        key=lambda c: c.lifted_at,
    )
    if not items:
        return None
    now = periods.now
    weighed = [c for c in items if c.weight_kg is not None]
    lifetime = round(sum(c.weight_kg for c in weighed if c.weight_kg is not None), 2)
    last = items[-1]
    return WeightSummary(
        this_week=_sum(items, periods.week_start),
        this_month=_sum(items, periods.month_start),
        last_month=_sum(items, periods.last_month_start, periods.month_start),
        this_year=_sum(items, periods.year_start),
        last_year=_sum(items, periods.last_year_start, periods.year_start),
        rolling_30d=_sum(items, now - timedelta(days=30)),
        rolling_90d=_sum(items, now - timedelta(days=90)),
        rolling_365d=_sum(items, now - timedelta(days=365)),
        lifetime=lifetime,
        count=len(items),
        average=round(lifetime / len(weighed), 2) if weighed else None,
        last_weight=last.weight_kg,
        last_date=last.lifted_at,
        first_date=items[0].lifted_at,
    )


def diversion_rate(collections: Iterable[Collection], start: datetime) -> float | None:
    """Share of weight (percent) that went to recycling or compost since ``start``."""
    total = diverted = 0.0
    for c in collections:
        if c.weight_kg is None or c.lifted_at < start:
            continue
        total += c.weight_kg
        if c.waste_type in (WasteType.RECYCLING, WasteType.ORGANIC, WasteType.GLASS):
            diverted += c.weight_kg
    if total <= 0:
        return None
    return round(100 * diverted / total, 1)


def covers(collections: Iterable[Collection], start: datetime) -> bool:
    """True if the history reaches back to ``start``.

    Used to mark period totals such as "last year" as unknown when the
    account (or the provider's history) only starts part-way through it.
    """
    first = min((c.lifted_at for c in collections), default=None)
    return first is not None and first <= start


# --- Schedule -----------------------------------------------------------


def next_collections(schedule: Iterable[CollectionDay], today: date) -> dict[WasteType | None, date]:
    """Next scheduled date per waste type, plus the overall next date under ``None``."""
    result: dict[WasteType | None, date] = {}
    for item in sorted(schedule, key=lambda s: s.day):
        if item.day < today:
            continue
        result.setdefault(item.waste_type, item.day)
        result.setdefault(None, item.day)
    return result


def types_on(schedule: Iterable[CollectionDay], day: date) -> list[WasteType]:
    """Waste types collected on a given day, in a stable order."""
    order = list(WasteType)
    return sorted({s.waste_type for s in schedule if s.day == day}, key=order.index)


# --- Money ----------------------------------------------------------------


def top_ups(transactions: Iterable[Transaction]) -> list[Transaction]:
    return sorted(
        (t for t in transactions if t.kind == TransactionKind.TOP_UP and t.amount > 0),
        key=lambda t: t.at,
    )


def sum_amounts(items: Iterable[Transaction | InferredCharge], start: datetime, end: datetime | None = None) -> float:
    total = 0.0
    for item in items:
        if item.at < start or (end is not None and item.at >= end):
            continue
        total += abs(item.amount)
    return round(total, 2)


def infer_charge(
    previous: BalancePoint | None,
    current: BalancePoint,
    transactions: Iterable[Transaction],
) -> InferredCharge | None:
    """Work out how much was charged between two balance readings.

    The mobile API has no charge history, only the current balance and
    payments. A fall in balance that payments don't explain is a charge.
    """
    if previous is None or current.at <= previous.at:
        return None
    paid_in = sum(
        t.amount
        for t in transactions
        if t.kind in (TransactionKind.TOP_UP, TransactionKind.REFUND) and previous.at < t.at <= current.at
    )
    charged = round(previous.balance + paid_in - current.balance, 2)
    if charged > CHARGE_TOLERANCE:
        return InferredCharge(at=current.at, amount=charged)
    return None
