"""Statistics series building (pure) and import idempotence."""

from __future__ import annotations

from datetime import UTC, datetime

from custom_components.thorntons.models import Collection, InferredCharge, Transaction
from custom_components.thorntons.statistics import build_statistics, fingerprint, hourly_sums, imported_hours


def test_hourly_sums_bucket_and_accumulate() -> None:
    rows = hourly_sums(
        [
            (datetime(2026, 12, 8, 16, 11, tzinfo=UTC), 12.0),
            (datetime(2026, 12, 8, 16, 11, tzinfo=UTC), 8.0),
            (datetime(2026, 12, 1, 10, 31, tzinfo=UTC), 50.0),
        ]
    )
    assert [(r["start"], r["state"], r["sum"]) for r in rows] == [
        (datetime(2026, 12, 1, 10, tzinfo=UTC), 50.0, 50.0),
        (datetime(2026, 12, 8, 16, tzinfo=UTC), 20.0, 70.0),
    ]


def _series():
    collections = [
        Collection(datetime(2026, 12, 8, 16, tzinfo=UTC), 12.0, "240L Recycling"),
        Collection(datetime(2026, 12, 1, 10, tzinfo=UTC), 50.0, "240L Waste"),
        Collection(datetime(2026, 11, 1, 10, tzinfo=UTC), None, "240L Waste"),
    ]
    transactions = [Transaction(datetime(2026, 12, 1, tzinfo=UTC), 50.0, "Visa Card", "5", "Front End Bill Payment")]
    charges = [InferredCharge(datetime(2026, 12, 2, tzinfo=UTC), 6.2)]
    return build_statistics("abc123", "Thorntons ****56", collections, transactions, charges, "EUR")


def test_build_statistics_series() -> None:
    series = {meta["statistic_id"]: (meta, rows) for meta, rows in _series()}
    assert set(series) == {
        "thorntons:abc123_general_weight",
        "thorntons:abc123_recycling_weight",
        "thorntons:abc123_total_weight",
        "thorntons:abc123_top_ups",
        "thorntons:abc123_charges",
    }
    meta, rows = series["thorntons:abc123_total_weight"]
    assert meta["unit_of_measurement"] == "kg"
    assert meta["unit_class"] == "mass"
    assert meta["has_sum"] is True
    assert rows[-1]["sum"] == 62.0
    meta, rows = series["thorntons:abc123_top_ups"]
    assert meta["unit_of_measurement"] == "EUR"
    assert rows[-1]["sum"] == 50.0


def test_fingerprint_is_deterministic() -> None:
    assert fingerprint(_series()) == fingerprint(_series())


def test_removed_hours_are_zeroed_with_sum_carried() -> None:
    """Codex #9: an hour imported before but now empty gets a zero-change row."""
    gone = int(datetime(2026, 11, 1, 10, tzinfo=UTC).timestamp())
    rows = hourly_sums([(datetime(2026, 12, 1, 10, tzinfo=UTC), 50.0)], [gone])
    assert [(r["state"], r["sum"]) for r in rows] == [(0.0, 0.0), (50.0, 50.0)]


def test_stream_that_disappears_is_zeroed() -> None:
    first = build_statistics(
        "abc123", "T", [Collection(datetime(2026, 12, 1, 10, tzinfo=UTC), 5.0, "Glass")], [], [], "EUR"
    )
    previous = imported_hours(first)
    second = {m["statistic_id"]: rows for m, rows in build_statistics("abc123", "T", [], [], [], "EUR", previous)}
    assert [r["sum"] for r in second["thorntons:abc123_glass_weight"]] == [0.0]


def test_fingerprint_includes_metadata() -> None:
    """Codex #18."""
    collections = [Collection(datetime(2026, 12, 1, 10, tzinfo=UTC), 5.0, "240L Waste")]
    transactions = [Transaction(datetime(2026, 12, 1, tzinfo=UTC), 50.0, "Visa Card", "5", "Payment")]
    eur = build_statistics("k", "T", collections, transactions, [], "EUR")
    gbp = build_statistics("k", "T", collections, transactions, [], "GBP")
    assert fingerprint(eur) != fingerprint(gbp)
