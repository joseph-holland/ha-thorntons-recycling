"""Period maths, weights, diversion, schedule and money."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from custom_components.thorntons.analytics import (
    Periods,
    covers,
    diversion_rate,
    next_collections,
    reconcile_charges,
    sum_amounts,
    summarise_weights,
    top_ups,
    types_on,
)
from custom_components.thorntons.models import (
    BalancePoint,
    Collection,
    CollectionDay,
    Transaction,
    WasteType,
)

DUBLIN = ZoneInfo("Europe/Dublin")


def lift(at: datetime, kg: float | None, raw: str = "240L Waste") -> Collection:
    return Collection(lifted_at=at.astimezone(UTC), weight_kg=kg, raw_type=raw)


def test_periods_in_local_time() -> None:
    p = Periods.at(datetime(2026, 12, 11, 20, 0, tzinfo=UTC), DUBLIN)
    assert p.week_start == datetime(2026, 12, 7, tzinfo=DUBLIN)
    assert p.month_start == datetime(2026, 12, 1, tzinfo=DUBLIN)
    assert p.last_month_start == datetime(2026, 11, 1, tzinfo=DUBLIN)
    assert p.year_start == datetime(2026, 1, 1, tzinfo=DUBLIN)
    assert p.last_year_start == datetime(2025, 1, 1, tzinfo=DUBLIN)


def test_periods_january_wraps_to_previous_december() -> None:
    p = Periods.at(datetime(2027, 1, 3, 12, tzinfo=UTC), DUBLIN)
    assert p.last_month_start == datetime(2026, 12, 1, tzinfo=DUBLIN)
    assert p.week_start == datetime(2026, 12, 28, tzinfo=DUBLIN)


def test_summer_time_month_boundary() -> None:
    # 00:30 Irish Summer Time on 1 July is 23:30 UTC on 30 June: it's July locally.
    now = datetime(2026, 7, 15, 12, tzinfo=UTC)
    p = Periods.at(now, DUBLIN)
    items = [
        lift(datetime(2026, 7, 1, 0, 30, tzinfo=DUBLIN), 10),
        lift(datetime(2026, 6, 30, 23, 30, tzinfo=DUBLIN), 5),
    ]
    s = summarise_weights(items, p)
    assert s is not None
    assert s.this_month == 10
    assert s.last_month == 5


def test_dst_change_week_start_offset() -> None:
    # Clocks go back on 25 Oct 2026; Monday 26 Oct midnight is GMT.
    p = Periods.at(datetime(2026, 10, 28, 12, tzinfo=UTC), DUBLIN)
    assert p.week_start.utcoffset() == timedelta(0)
    p = Periods.at(datetime(2026, 10, 21, 12, tzinfo=UTC), DUBLIN)
    assert p.week_start.utcoffset() == timedelta(hours=1)


def test_summarise_weights_by_type_and_total() -> None:
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    p = Periods.at(now, DUBLIN)
    items = [
        lift(datetime(2026, 12, 8, 16, tzinfo=UTC), 12, "240L Recycling"),
        lift(datetime(2026, 12, 8, 16, tzinfo=UTC), 8, "240L Recycling"),
        lift(datetime(2026, 12, 1, 10, tzinfo=UTC), 50),
        lift(datetime(2026, 11, 17, 10, tzinfo=UTC), 60),
        lift(datetime(2025, 6, 1, 10, tzinfo=UTC), 30),
        lift(datetime(2026, 10, 6, 10, tzinfo=UTC), None),
    ]
    general = summarise_weights(items, p, WasteType.GENERAL)
    assert general is not None
    assert general.this_month == 50
    assert general.last_month == 60
    assert general.this_year == 110
    assert general.last_year == 30
    assert general.rolling_30d == 110
    assert general.lifetime == 140
    assert general.count == 4
    assert general.average == round(140 / 3, 2)  # unweighed lift isn't averaged as zero
    assert general.last_weight == 50
    recycling = summarise_weights(items, p, WasteType.RECYCLING)
    assert recycling is not None
    assert recycling.this_week == 20
    assert recycling.last_weight == 8
    total = summarise_weights(items, p)
    assert total is not None
    assert total.lifetime == 160
    assert summarise_weights(items, p, WasteType.ORGANIC) is None


def test_covers() -> None:
    items = [lift(datetime(2026, 3, 1, tzinfo=UTC), 1)]
    assert covers(items, datetime(2026, 4, 1, tzinfo=UTC))
    assert not covers(items, datetime(2026, 1, 1, tzinfo=UTC))
    assert not covers([], datetime(2026, 1, 1, tzinfo=UTC))


def test_diversion_rate() -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    items = [
        lift(datetime(2026, 2, 1, tzinfo=UTC), 60),
        lift(datetime(2026, 2, 2, tzinfo=UTC), 30, "240L Recycling"),
        lift(datetime(2026, 2, 3, tzinfo=UTC), 10, "140L Compost"),
        lift(datetime(2025, 2, 3, tzinfo=UTC), 1000),
    ]
    assert diversion_rate(items, start) == 40.0
    assert diversion_rate([], start) is None


def test_schedule_helpers() -> None:
    schedule = [
        CollectionDay(date(2026, 12, 8), WasteType.RECYCLING),
        CollectionDay(date(2026, 12, 11), WasteType.ORGANIC),
        CollectionDay(date(2026, 12, 15), WasteType.GENERAL),
        CollectionDay(date(2026, 12, 15), WasteType.RECYCLING),
        CollectionDay(date(2026, 12, 19), WasteType.ORGANIC),
    ]
    nxt = next_collections(schedule, date(2026, 12, 12))
    assert nxt[None] == date(2026, 12, 15)
    assert nxt[WasteType.ORGANIC] == date(2026, 12, 19)
    assert nxt[WasteType.RECYCLING] == date(2026, 12, 15)
    assert types_on(schedule, date(2026, 12, 15)) == [WasteType.GENERAL, WasteType.RECYCLING]
    assert next_collections(schedule, date(2027, 1, 1)) == {}


def _payment(at: datetime, amount: float) -> Transaction:
    return Transaction(at=at, amount=amount, method="Visa Card", type_code="5", description="Front End Bill Payment")


def test_top_ups_and_sums() -> None:
    t = [_payment(datetime(2026, 12, 1, tzinfo=UTC), 50), _payment(datetime(2026, 2, 1, tzinfo=UTC), 80)]
    assert [x.amount for x in top_ups(t)] == [80, 50]
    assert sum_amounts(t, datetime(2026, 12, 1, tzinfo=UTC)) == 50
    assert sum_amounts(t, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)) == 80


def test_reconcile_charges_basic() -> None:
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    readings = [BalancePoint(t0, 40.0), BalancePoint(t0 + timedelta(hours=6), 33.8)]
    charges = reconcile_charges(readings, [])
    assert [(c.amount, c.since) for c in charges] == [(6.2, t0)]


def test_reconcile_top_up_and_charge_same_window() -> None:
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    readings = [BalancePoint(t0, 40.0), BalancePoint(t0 + timedelta(hours=6), 83.8)]
    charges = reconcile_charges(readings, [_payment(t0 + timedelta(hours=1), 50)])
    assert [c.amount for c in charges] == [6.2]


def test_reconcile_top_up_only_and_outside_window() -> None:
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    t1 = t0 + timedelta(hours=6)
    assert (
        reconcile_charges([BalancePoint(t0, 40), BalancePoint(t1, 90)], [_payment(t0 + timedelta(hours=1), 50)]) == []
    )
    assert (
        reconcile_charges([BalancePoint(t0, 40), BalancePoint(t1, 40)], [_payment(t0 - timedelta(hours=1), 50)]) == []
    )
    assert reconcile_charges([BalancePoint(t1, 40)], []) == []


def test_payment_listed_late_does_not_leave_phantom_charge() -> None:
    """Codex #1: balance read before a payment, payment history read after it."""
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    t1, t2 = t0 + timedelta(hours=6), t0 + timedelta(hours=12)
    paid_at = t1 - timedelta(seconds=5)  # inside (t0, t1], but the t1 balance missed it
    readings = [BalancePoint(t0, 40.0), BalancePoint(t1, 40.0), BalancePoint(t2, 90.0)]
    assert reconcile_charges(readings, [_payment(paid_at, 50)]) == []


def test_payment_appearing_late_in_history_is_reattributed() -> None:
    """A payment missing from the history at first shows up on a later refresh."""
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    t1 = t0 + timedelta(hours=6)
    readings = [BalancePoint(t0, 40.0), BalancePoint(t1, 83.8)]
    # Before the payment is listed, the rise is an unexplained credit: no charge.
    assert reconcile_charges(readings, []) == []
    # Once listed, the real 6.20 charge appears.
    assert [c.amount for c in reconcile_charges(readings, [_payment(t0 + timedelta(hours=1), 50)])] == [6.2]


def test_old_credit_does_not_cancel_old_charges() -> None:
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    readings = [
        BalancePoint(t0, 40.0),
        BalancePoint(t0 + timedelta(days=1), 30.0),
        BalancePoint(t0 + timedelta(days=20), 35.0),  # unexplained credit, outside the window
    ]
    assert [c.amount for c in reconcile_charges(readings, [])] == [10.0]


def test_next_collections_day_switch() -> None:
    schedule = [
        CollectionDay(date(2026, 12, 11), WasteType.ORGANIC),
        CollectionDay(date(2026, 12, 15), WasteType.GENERAL),
    ]
    assert next_collections(schedule, date(2026, 12, 11))[None] == date(2026, 12, 11)
    assert next_collections(schedule, date(2026, 12, 11), include_today=False)[None] == date(2026, 12, 15)


def test_compact_balances_keeps_charge_maths() -> None:
    from custom_components.thorntons.analytics import compact_balances

    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    readings = [BalancePoint(t0 + timedelta(hours=6 * i), b) for i, b in enumerate([40, 40, 40, 40, 33.8, 33.8, 90.0])]
    payments = [_payment(t0 + timedelta(hours=33), 56.2)]
    compacted = compact_balances(readings, payments)
    assert len(compacted) < len(readings)
    assert reconcile_charges(compacted, payments) == reconcile_charges(readings, payments)
