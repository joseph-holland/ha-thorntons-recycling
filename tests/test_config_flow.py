"""Config, reauth and options flows."""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.thorntons.api import ThorntonsApiError, ThorntonsAuthError, ThorntonsConnectionError
from custom_components.thorntons.const import DOMAIN

from .conftest import ACCOUNT, PIN


async def test_user_flow_success(hass: HomeAssistant, mock_client) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_number": f" {ACCOUNT} ", "pin": PIN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Thorntons Recycling"
    assert ACCOUNT not in result["title"]
    assert result["data"] == {"account_number": ACCOUNT, "pin": PIN}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ThorntonsAuthError, "invalid_auth"),
        (ThorntonsConnectionError, "cannot_connect"),
        (ThorntonsApiError, "unknown"),
        (RuntimeError, "unknown"),
    ],
)
async def test_user_flow_errors(hass: HomeAssistant, mock_client, error, expected) -> None:
    mock_client.async_get_account.side_effect = error
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"account_number": ACCOUNT, "pin": PIN})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}

    mock_client.async_get_account.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"account_number": ACCOUNT, "pin": PIN})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_second_account_title_is_masked(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"account_number": "654321", "pin": PIN})
    assert result["title"] == "Thorntons Recycling ****21"


async def test_duplicate_account_aborts(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"account_number": ACCOUNT, "pin": PIN})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_entry.add_to_hass(hass)
    result = await mock_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert ACCOUNT not in str(result["description_placeholders"])

    mock_client.async_get_account.side_effect = ThorntonsAuthError
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "0000"})
    assert result["errors"] == {"base": "invalid_auth"}

    mock_client.async_get_account.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "4321"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_entry.data["pin"] == "4321"
    # The reauth reloads the entry in the background; let it finish and clean up.
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(mock_entry.entry_id)
    await hass.async_block_till_done()


async def test_options_flow(hass: HomeAssistant, mock_entry, mock_client) -> None:
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(mock_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"scan_interval_hours": 12, "low_balance_threshold": 20, "import_statistics": False},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert mock_entry.options["scan_interval_hours"] == 12
    from datetime import timedelta

    assert mock_entry.runtime_data.update_interval == timedelta(hours=12)
