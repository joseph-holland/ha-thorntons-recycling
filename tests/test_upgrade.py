"""Upgrading from a 0.1.0 cache, and long-running charge reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
import pytest

from custom_components.thorntons.const import DOMAIN
from custom_components.thorntons.models import BalancePoint, Transaction, account_key

from .conftest import ACCOUNT

KEY = account_key(ACCOUNT)
NOW = datetime(2026, 12, 11, 20, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def _dublin(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/Dublin")
    freezer.move_to(NOW)


def _legacy_cache() -> dict:
    """What 0.1.0 wrote: second-precision 't' keys, a charge ledger, no coverage."""
    t = int((NOW - timedelta(hours=12)).timestamp())
    return {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{KEY}",
        "data": {
            "collections": [
                {"t": 1796121066, "w": 50.0, "type": "240L Waste", "veh": "X", "seq": 0},
                {"t": 1796121067, "w": "bad", "type": "240L Waste", "veh": "X", "seq": 0},
            ],
            "transactions": [
                # Same payment as the fixture's 1796121000000 ms one, keyed in seconds.
                {"t": 1796121000, "amount": 50.0, "method": "Visa Card", "code": "5", "desc": "x", "seq": 0}
            ],
            "schedule": [
                {"d": "2026-12-15", "type": "general", "src": "pdf"},
                {"d": "2027-01-05", "type": "general", "src": "pdf"},
                {"d": "2026-12-16", "type": "recycling", "src": "api"},
            ],
            "schedule_source": "pdf:calendar.pdf",
            "schedule_imported_at": t,
            "balances": [{"at": t - 3600, "balance": 52.5}, {"at": t, "balance": 42.5}],
            "charges": [{"at": t, "amount": 10.0}],
            "last_success": t,
        },
    }


async def test_upgrade_from_legacy_cache(hass: HomeAssistant, hass_storage, mock_entry, mock_client) -> None:
    hass_storage[f"{DOMAIN}.{KEY}"] = _legacy_cache()
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = mock_entry.runtime_data

    # The €10 legacy charge is recomputed from the readings once, not added twice.
    assert [c.amount for c in coordinator.data.charges] == [10.0]
    # The legacy second-keyed payment was replaced by its ms-keyed twin, not duplicated.
    assert len(coordinator.sync.transactions) == 2
    assert sum(t.amount for t in coordinator.sync.transactions.values()) == 130.0
    # Coverage derived from the legacy PDF days, so the PDF stays authoritative
    # and the API's 15 Dec recycling date (inside it) isn't added.
    assert coordinator.sync.schedule_coverage is not None
    assert coordinator.sync.schedule_coverage[0].isoformat() == "2026-12-01"
    assert coordinator.sync.schedule_coverage[1].isoformat() == "2027-01-31"
    assert all(d.source == "pdf" for d in coordinator.sync.schedule)


async def test_bad_cached_row_does_not_lose_other_sections(hass: HomeAssistant, hass_storage) -> None:
    from custom_components.thorntons.storage import ThorntonsStore

    hass_storage[f"{DOMAIN}.{KEY}"] = _legacy_cache()
    state = await ThorntonsStore(hass, KEY).async_load()
    assert len(state.collections) == 1  # the "bad" weight row is skipped
    assert len(state.balances) == 2
    assert len(state.transactions) == 1


async def test_cancelled_phantom_charge_never_comes_back(
    hass: HomeAssistant, mock_entry, mock_client, freezer: FrozenDateTimeFactory
) -> None:
    """Codex r2: a charge cancelled by a late payment stays cancelled weeks later."""
    mock_client.async_get_transactions.return_value = []
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = mock_entry.runtime_data
    t0 = NOW - timedelta(days=60)
    paid_at = t0 + timedelta(hours=6) - timedelta(seconds=5)
    coordinator.sync.balances = [
        BalancePoint(t0, 40.0),
        BalancePoint(t0 + timedelta(hours=6), 40.0),  # missed the payment
        BalancePoint(t0 + timedelta(hours=12), 90.0),  # sees it
        *[BalancePoint(t0 + timedelta(days=d), 90.0) for d in range(1, 59)],
        BalancePoint(NOW - timedelta(hours=6), 42.5 + 0),
    ]
    coordinator.sync.transactions["late"] = Transaction(paid_at, 50.0, "Visa Card", "5", "Front End Bill Payment")
    coordinator.sync.tracking_since = t0
    for _ in range(3):
        freezer.tick(timedelta(days=20))
        await coordinator.async_refresh()
    amounts = [c.amount for c in coordinator.data.charges]
    # Only the genuine fall from 90 to 42.5 is a charge; the skewed €50 never appears.
    assert 50.0 not in amounts
    assert round(sum(amounts), 2) == 47.5


async def test_upgrade_bootstraps_imported_hours(hass: HomeAssistant, hass_storage, mock_entry, mock_client) -> None:
    """Codex r2: a lift cached by 0.1.0 but gone from the provider gets its hour zeroed."""
    from unittest.mock import patch

    hass_storage[f"{DOMAIN}.{KEY}"] = _legacy_cache()
    # The provider no longer returns the cached 50 kg lift at 1796121066.
    mock_client.async_get_collections.return_value = [
        c for c in mock_client.async_get_collections.return_value if c.weight_kg != 50.0
    ]
    hass.config.components.add("recorder")
    mock_entry.add_to_hass(hass)
    with patch("custom_components.thorntons.statistics.async_add_external_statistics") as add:
        assert await hass.config_entries.async_setup(mock_entry.entry_id)
        await hass.async_block_till_done()
    rows = {call.args[1]["statistic_id"]: call.args[2] for call in add.call_args_list}[
        f"thorntons:{KEY}_general_weight"
    ]
    gone_hour = datetime.fromtimestamp(1796121066, UTC).replace(minute=0, second=0)
    assert any(r["start"] == gone_hour and r["state"] == 0.0 for r in rows)


def test_two_real_payments_in_one_second_both_kept() -> None:
    """Codex r3: de-duplication only applies to 0.1.0's whole-second entries."""
    from custom_components.thorntons.coordinator import merge_transactions

    base = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    first = Transaction(base + timedelta(milliseconds=100), 20.0, "Visa Card", "5", "x")
    second = Transaction(base + timedelta(milliseconds=900), 20.0, "Visa Card", "5", "x")
    merged = merge_transactions({first.key: first}, [second])
    assert len(merged) == 2
    legacy = Transaction(base, 20.0, "Visa Card", "5", "x")
    assert len(merge_transactions({legacy.key: legacy}, [second])) == 1


def test_recent_readings_not_compacted_before_late_payment() -> None:
    """Codex r3: compaction mustn't change how a late-listed payment reconciles."""
    from custom_components.thorntons.analytics import compact_balances, reconcile_charges

    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    readings = [BalancePoint(t0 + timedelta(days=d), b) for d, b in ((0, 40), (1, 40), (10, 40), (11, 90))]
    compacted = compact_balances(readings, [], older_than=t0 - timedelta(days=90))
    late = [Transaction(t0 + timedelta(hours=12), 50.0, "Visa Card", "5", "x")]
    assert reconcile_charges(compacted, late) == reconcile_charges(readings, late)
