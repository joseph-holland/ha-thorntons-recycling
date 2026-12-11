"""Diagnostics never include credentials or personal data."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.thorntons.diagnostics import async_get_config_entry_diagnostics

from .conftest import ACCOUNT, PIN


async def test_diagnostics_redacted(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    diag = await async_get_config_entry_diagnostics(hass, mock_entry)
    text = repr(diag)
    for secret in (ACCOUNT, PIN, "Example Road", "customer@example.invalid"):
        assert secret not in text
    assert diag["history"]["collections"] == 9
    assert diag["account"]["calendar_route"] == "Exampletown A"
