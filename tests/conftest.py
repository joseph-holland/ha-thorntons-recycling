"""Shared fixtures."""

from __future__ import annotations

from collections.abc import Generator
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.thorntons.api import parse_account, parse_collections, parse_transactions
from custom_components.thorntons.const import CONF_ACCOUNT_NUMBER, CONF_PIN, DOMAIN

FIXTURES = Path(__file__).parent / "fixtures"
ACCOUNT = "123456"
PIN = "9999"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/thorntons."""


@pytest.fixture
def entry_data() -> dict[str, str]:
    return {CONF_ACCOUNT_NUMBER: ACCOUNT, CONF_PIN: PIN}


@pytest.fixture
def mock_entry(entry_data):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.thorntons.models import account_key

    return MockConfigEntry(domain=DOMAIN, title="Thorntons Recycling", data=entry_data, unique_id=account_key(ACCOUNT))


@pytest.fixture
def mock_client() -> Generator[AsyncMock]:
    """Patch the API client used by the integration and config flow."""
    with (
        patch("custom_components.thorntons.ThorntonsClient", autospec=True) as client_cls,
        patch("custom_components.thorntons.config_flow.ThorntonsClient", new=client_cls),
    ):
        client = client_cls.return_value
        client.account_number = ACCOUNT
        client.async_get_account.return_value = parse_account(load_fixture("validate.json"))
        client.async_get_collections.return_value = parse_collections(load_fixture("collections.json"))
        client.async_get_transactions.return_value = parse_transactions(load_fixture("payments.json"))
        yield client
