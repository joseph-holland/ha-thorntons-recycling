"""Integration setup, entities, services, events and unload."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.thorntons.api import ThorntonsAuthError, ThorntonsConnectionError
from custom_components.thorntons.const import DOMAIN, EVENT_NEW_COLLECTION
from custom_components.thorntons.models import Collection, account_key

from .conftest import ACCOUNT
from .pdf_factory import build_calendar_pdf

NOW = "2026-12-11 20:00:00+00:00"
KEY = account_key(ACCOUNT)


@pytest.fixture(autouse=True)
async def _dublin(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await hass.config.async_set_time_zone("Europe/Dublin")
    freezer.move_to(NOW)


def _entity(hass: HomeAssistant, unique_suffix: str, platform: str = "sensor") -> str:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{KEY}_{unique_suffix}")
    assert entity_id, unique_suffix
    return entity_id


def _state(hass: HomeAssistant, unique_suffix: str, platform: str = "sensor"):
    return hass.states.get(_entity(hass, unique_suffix, platform))


async def _setup(hass, mock_entry) -> None:
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()


async def test_setup_creates_entities(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    assert mock_entry.state is ConfigEntryState.LOADED

    balance = _state(hass, "balance")
    assert balance.state == "42.5"
    assert balance.attributes["unit_of_measurement"] == "EUR"

    # From the API's next collection (no PDF imported yet).
    assert _state(hass, "next_collection").state == "2026-12-15"
    assert _state(hass, "next_collection_type").state == "recycling"
    assert _state(hass, "days_until_next_collection").state == "4"
    assert _state(hass, "recycling_next_collection").state == "2026-12-15"
    assert _state(hass, "recycling_next_collection").attributes["days_until"] == 4
    assert _state(hass, "recycling_next_collection").attributes["daysTo"] == 4
    assert _state(hass, "general_next_collection").state == "unknown"
    assert _state(hass, "calendar_source").state == "api_next_only"

    # Weights from the history fixture.
    assert _state(hass, "general_weight_this_month").state == "50.0"
    assert _state(hass, "general_weight_last_month").state == "60.0"
    assert _state(hass, "recycling_weight_this_week").state == "20.0"
    assert _state(hass, "recycling_last_weight").state == "8.0"
    assert _state(hass, "organic_weight_this_year").state == "6.5"
    assert _state(hass, "total_weight_lifetime").state == "226.5"
    assert _state(hass, "general_collection_count").state == "6"
    # History reaches back to 2021, so last year is a real number.
    assert _state(hass, "general_weight_last_year").state == "30.0"

    # Money.
    assert _state(hass, "last_top_up").state == "50.0"
    assert _state(hass, "top_ups_this_year").state == "50.0"
    assert _state(hass, "top_up_page").state.startswith("https://thorntonsrecycling.wis.ie/")
    # Charge tracking only starts now: this month and year show what's been seen so
    # far, flagged incomplete; last month had no tracking at all, so it's unavailable.
    this_month = _state(hass, "charges_this_month")
    assert this_month.state == "0.0"
    assert this_month.attributes["complete"] is False
    assert this_month.attributes["counting_since"] == this_month.attributes["tracking_since"]
    assert _state(hass, "charges_this_year").attributes["complete"] is False
    assert _state(hass, "charges_last_month").state == "unavailable"
    assert _state(hass, "charges_tracked").state == "0"

    assert _state(hass, "low_balance", "binary_sensor").state == "off"
    assert _state(hass, "api_connected", "binary_sensor").state == "on"
    assert _state(hass, "any_collection_today", "binary_sensor").state == "off"
    assert _state(hass, "calendar_all", "calendar") is not None
    assert _state(hass, "calendar_organic", "calendar") is not None
    assert er.async_get(hass).async_get_entity_id("calendar", DOMAIN, f"{KEY}_calendar_glass") is None


async def test_no_personal_data_in_states(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    dump = repr([(s.state, s.attributes) for s in hass.states.async_all()])
    for personal in ("Example Road", "customer@example.invalid", "0800000000", ACCOUNT, "9999"):
        assert personal not in dump


async def test_auth_failure_starts_reauth(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_client.async_get_account.side_effect = ThorntonsAuthError
    mock_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == SOURCE_REAUTH for f in flows)


async def test_connection_failure_retries(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_client.async_get_account.side_effect = ThorntonsConnectionError
    mock_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.SETUP_RETRY


async def test_backoff_then_recovery(
    hass: HomeAssistant, mock_entry, mock_client, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, mock_entry)
    coordinator = mock_entry.runtime_data
    mock_client.async_get_account.side_effect = ThorntonsConnectionError
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(minutes=15)
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(minutes=30)
    assert _state(hass, "api_connected", "binary_sensor").state == "off"
    # Cached history keeps entities useful while the service is down.
    mock_client.async_get_account.side_effect = None
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(hours=6)
    assert _state(hass, "api_connected", "binary_sensor").state == "on"


async def test_new_collection_fires_event_and_infers_charge(
    hass: HomeAssistant, mock_entry, mock_client, freezer: FrozenDateTimeFactory
) -> None:
    await _setup(hass, mock_entry)
    events = []
    hass.bus.async_listen(EVENT_NEW_COLLECTION, events.append)

    from datetime import UTC, datetime

    new = Collection(datetime(2026, 12, 15, 10, tzinfo=UTC), 72.0, "240L Waste")
    mock_client.async_get_collections.return_value = [new, *mock_client.async_get_collections.return_value]
    account = mock_client.async_get_account.return_value
    from dataclasses import replace

    mock_client.async_get_account.return_value = replace(account, balance=35.0)
    freezer.tick(timedelta(hours=6))
    await mock_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data["weight_kg"] == 72.0
    assert events[0].data["waste_type"] == "general"
    assert _state(hass, "last_charge").state == "7.5"
    assert _state(hass, "charges_tracked").state == "7.5"


async def test_cache_survives_restart(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    assert await hass.config_entries.async_unload(mock_entry.entry_id)
    # Provider now returns nothing new: cached history is still there.
    mock_client.async_get_collections.return_value = []
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, "total_collection_count").state == "9"


async def test_import_calendar_pdf_service(hass: HomeAssistant, mock_entry, mock_client, tmp_path: Path) -> None:
    from datetime import date

    await _setup(hass, mock_entry)
    pdf = tmp_path / "calendar.pdf"
    pdf.write_bytes(
        build_calendar_pdf(
            [(2026, 12), (2027, 1)],
            {
                date(2026, 12, 11): ["brown"],
                date(2026, 12, 15): ["black"],
                date(2026, 12, 22): ["green"],
                date(2026, 12, 19): ["brown"],
                date(2027, 1, 5): ["black", "green"],
            },
        )
    )
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    result = await hass.services.async_call(
        DOMAIN, "import_calendar_pdf", {"path": str(pdf)}, blocking=True, return_response=True
    )
    assert result["collections"] == 6
    assert result["warnings"] == []

    assert _state(hass, "calendar_source").state == "pdf"
    assert _state(hass, "any_collection_today", "binary_sensor").state == "on"
    assert _state(hass, "organic_collection_today", "binary_sensor").state == "on"
    assert _state(hass, "general_next_collection").state == "2026-12-15"
    # It's 20:00, past the 10:00 day switch, so today's compost is done.
    assert _state(hass, "organic_next_collection").state == "2026-12-19"
    assert _state(hass, "next_collection").state == "2026-12-15"
    assert _state(hass, "next_collection").attributes["waste_types"] == ["general"]
    # The API said recycling on the 15th, but the PDF covers December and
    # says general waste: the PDF wins (Codex #2).
    assert _state(hass, "recycling_next_collection").state == "2026-12-22"

    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {"start_date_time": "2027-01-01 00:00:00", "end_date_time": "2027-01-31 00:00:00"},
        target={"entity_id": _entity(hass, "calendar_all", "calendar")},
        blocking=True,
        return_response=True,
    )
    summaries = [e["summary"] for e in next(iter(events.values()))["events"]]
    assert summaries == ["General waste", "Recycling"]

    await hass.services.async_call(DOMAIN, "clear_calendar", {}, blocking=True)
    assert _state(hass, "calendar_source").state == "api_next_only"


async def test_import_calendar_rejects_disallowed_path(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "import_calendar_pdf", {"path": "/etc/passwd"}, blocking=True, return_response=True
        )


async def test_refresh_service_and_button(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    calls = mock_client.async_get_account.call_count
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await hass.services.async_call(
        "button", "press", target={"entity_id": _entity(hass, "refresh", "button")}, blocking=True
    )
    await hass.async_block_till_done()
    assert mock_client.async_get_account.call_count > calls


async def test_low_balance_threshold_option(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_entry, options={"low_balance_threshold": 50})
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    state = _state(hass, "low_balance", "binary_sensor")
    assert state.state == "on"
    assert state.attributes["threshold"] == 50


async def test_unload_and_remove(hass: HomeAssistant, mock_entry, mock_client, hass_storage) -> None:
    await _setup(hass, mock_entry)
    assert f"{DOMAIN}.{KEY}" in hass_storage
    assert await hass.config_entries.async_unload(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.NOT_LOADED
    await hass.config_entries.async_remove(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{KEY}" not in hass_storage


async def test_statistics_imported_once(hass: HomeAssistant, mock_entry, mock_client) -> None:
    hass.config.components.add("recorder")
    with patch("custom_components.thorntons.statistics.async_add_external_statistics") as add:
        await _setup(hass, mock_entry)
        ids = {call.args[1]["statistic_id"] for call in add.call_args_list}
        assert f"thorntons:{KEY}_general_weight" in ids
        assert f"thorntons:{KEY}_total_weight" in ids
        assert f"thorntons:{KEY}_top_ups" in ids
        count = add.call_count
        await mock_entry.runtime_data.async_refresh()
        assert add.call_count == count  # nothing changed, nothing re-imported


async def test_today_counts_as_next_before_day_switch(
    hass: HomeAssistant, mock_entry, mock_client, freezer: FrozenDateTimeFactory
) -> None:
    from dataclasses import replace
    from datetime import date

    freezer.move_to("2026-12-15 08:00:00+00:00")
    account = mock_client.async_get_account.return_value
    mock_client.async_get_account.return_value = replace(account, next_collection_date=date(2026, 12, 15))
    await _setup(hass, mock_entry)
    assert _state(hass, "next_collection").state == "2026-12-15"
    assert _state(hass, "days_until_next_collection").state == "0"


async def test_starts_from_cache_when_provider_down(hass: HomeAssistant, mock_entry, mock_client, tmp_path) -> None:
    """Codex #6: a restart during an outage keeps the calendar and history."""
    await _setup(hass, mock_entry)
    pdf = tmp_path / "calendar.pdf"
    from datetime import date

    pdf.write_bytes(build_calendar_pdf([(2026, 12)], {date(2026, 12, 15): ["black"]}))
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    await hass.services.async_call(DOMAIN, "import_calendar_pdf", {"path": str(pdf)}, blocking=True)
    assert await hass.config_entries.async_unload(mock_entry.entry_id)

    mock_client.async_get_account.side_effect = ThorntonsConnectionError
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_entry.state is ConfigEntryState.LOADED
    assert _state(hass, "general_next_collection").state == "2026-12-15"
    assert _state(hass, "total_collection_count").state == "9"
    assert _state(hass, "balance").state == "unavailable"
    assert _state(hass, "api_connected", "binary_sensor").state == "off"

    mock_client.async_get_account.side_effect = None
    await mock_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "balance").state == "42.5"


async def test_entities_stay_available_during_outage(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    mock_client.async_get_account.side_effect = ThorntonsConnectionError
    await mock_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "recycling_next_collection").state == "2026-12-15"
    assert _state(hass, "general_weight_this_month").state == "50.0"
    assert _state(hass, "balance").state == "unavailable"
    assert _state(hass, "low_balance", "binary_sensor").state == "unavailable"


async def test_backoff_never_overflows(hass: HomeAssistant, mock_entry, mock_client) -> None:
    """Codex #16."""
    await _setup(hass, mock_entry)
    coordinator = mock_entry.runtime_data
    coordinator._failures = 100
    coordinator._backoff()
    assert coordinator.update_interval == timedelta(hours=6)


async def test_import_needs_account_when_several(hass: HomeAssistant, mock_entry, mock_client, tmp_path) -> None:
    """Codex #3: one route's PDF mustn't overwrite every account's calendar."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    await _setup(hass, mock_entry)
    other = MockConfigEntry(domain=DOMAIN, title="Other", data={"account_number": "654321", "pin": "1"}, unique_id="x")
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    pdf = tmp_path / "calendar.pdf"
    from datetime import date

    pdf.write_bytes(build_calendar_pdf([(2026, 12)], {date(2026, 12, 15): ["black"]}))
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "import_calendar_pdf", {"path": str(pdf)}, blocking=True)
    await hass.services.async_call(
        DOMAIN, "import_calendar_pdf", {"path": str(pdf), "config_entry_id": mock_entry.entry_id}, blocking=True
    )
    assert mock_entry.runtime_data.sync.schedule_source == "pdf:calendar.pdf"
    assert other.runtime_data.sync.schedule_source is None


async def test_incomplete_pdf_keeps_existing_calendar(hass: HomeAssistant, mock_entry, mock_client, tmp_path) -> None:
    from datetime import date

    from homeassistant.exceptions import HomeAssistantError

    from .test_pdf_calendar import _patch

    await _setup(hass, mock_entry)
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    good = tmp_path / "good.pdf"
    good.write_bytes(build_calendar_pdf([(2026, 12)], {date(2026, 12, 1): ["black"], date(2026, 12, 15): ["black"]}))
    await hass.services.async_call(DOMAIN, "import_calendar_pdf", {"path": str(good)}, blocking=True)
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(_patch(good.read_bytes(), b"(2) Tj", b"(x) Tj"))
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, "import_calendar_pdf", {"path": str(bad)}, blocking=True)
    assert mock_entry.runtime_data.sync.schedule_source == "pdf:good.pdf"
    await hass.services.async_call(
        DOMAIN, "import_calendar_pdf", {"path": str(bad), "allow_partial": True}, blocking=True
    )
    assert mock_entry.runtime_data.sync.schedule_source == "pdf:bad.pdf"


async def test_weight_correction_and_removal_replace_cache(hass: HomeAssistant, mock_entry, mock_client) -> None:
    """Codex #8: the full history replaces the cache, so corrections and removals stick."""
    from dataclasses import replace

    await _setup(hass, mock_entry)
    lifts = list(mock_client.async_get_collections.return_value)
    # Drop one of the two same-second recycling lifts and correct a waste weight.
    corrected = [lifts[0], *[replace(c, weight_kg=45.0) if c.weight_kg == 50.0 else c for c in lifts[2:]]]
    mock_client.async_get_collections.return_value = corrected
    await mock_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "recycling_collection_count").state == "1"
    assert _state(hass, "general_weight_this_month").state == "45.0"


async def test_suspiciously_short_history_keeps_cache(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    mock_client.async_get_collections.return_value = mock_client.async_get_collections.return_value[:2]
    await mock_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "total_collection_count").state == "9"


async def test_new_waste_stream_reloads_entry(hass: HomeAssistant, mock_entry, mock_client) -> None:
    """Codex #20."""
    from datetime import UTC, datetime

    await _setup(hass, mock_entry)
    glass = Collection(datetime(2026, 12, 9, 10, tzinfo=UTC), 4.0, "Glass")
    mock_client.async_get_collections.return_value = [glass, *mock_client.async_get_collections.return_value]
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await mock_entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    reload.assert_called_once_with(mock_entry.entry_id)


async def test_remove_clears_statistics(hass: HomeAssistant, mock_entry, mock_client) -> None:
    await _setup(hass, mock_entry)
    hass.config.components.add("recorder")
    with patch("custom_components.thorntons.stats.async_clear") as clear:
        await hass.config_entries.async_remove(mock_entry.entry_id)
        await hass.async_block_till_done()
    clear.assert_called_once()


async def test_charge_periods_complete_once_tracked_from_start(
    hass: HomeAssistant, mock_entry, mock_client, freezer: FrozenDateTimeFactory
) -> None:
    """A month that began after tracking started is complete; the one before isn't."""
    from dataclasses import replace

    await _setup(hass, mock_entry)
    account = mock_client.async_get_account.return_value
    start = account.balance
    coordinator = mock_entry.runtime_data

    async def balance_at(when: str, balance: float) -> None:
        freezer.move_to(when)
        mock_client.async_get_account.return_value = replace(account, balance=balance)
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    await balance_at("2026-12-20 12:00:00+00:00", start - 7.5)  # a December charge
    await balance_at("2027-01-05 12:00:00+00:00", start - 10.0)  # a January charge
    this_month = _state(hass, "charges_this_month")
    assert float(this_month.state) == 2.5
    assert this_month.attributes["complete"] is True
    assert this_month.attributes["counting_since"].startswith("2027-01-01")
    last_month = _state(hass, "charges_last_month")
    assert float(last_month.state) == 7.5
    assert last_month.attributes["complete"] is False
    assert float(_state(hass, "charges_tracked").state) == 10.0
