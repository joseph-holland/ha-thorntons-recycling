"""Statistics import against a real (in-memory) recorder."""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.thorntons.models import account_key

from .conftest import ACCOUNT


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations) -> None:
    """The recorder has to start before hass, so request it first."""


async def test_history_backfilled_and_idempotent(recorder_mock, hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    stat_id = f"thorntons:{account_key(ACCOUNT)}_general_weight"

    def fetch():
        return statistics_during_period(
            hass, datetime(2021, 1, 1, tzinfo=UTC), None, {stat_id}, "month", None, {"change", "sum"}
        )

    stats = await hass.async_add_executor_job(fetch)
    rows = stats[stat_id]
    assert rows[-1]["sum"] == 200.0  # 50 + 60 + 20 + 0 + 30 + 40
    by_month = {datetime.fromtimestamp(r["start"], UTC).strftime("%Y-%m"): r["change"] for r in rows}
    assert by_month["2021-11"] == 40.0
    assert by_month["2026-11"] == 60.0

    # A forced re-import (e.g. after a restart) mustn't double count.
    coordinator = mock_entry.runtime_data
    coordinator._stats_fingerprint = None
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    stats = await hass.async_add_executor_job(fetch)
    assert stats[stat_id][-1]["sum"] == 200.0
