"""API client: parsing, errors and privacy."""

from __future__ import annotations

import asyncio

import aiohttp
import pytest

from custom_components.thorntons.api import (
    DEFAULT_BASE_URL,
    ThorntonsApiError,
    ThorntonsAuthError,
    ThorntonsClient,
    ThorntonsConnectionError,
    async_fetch_all,
    parse_account,
    parse_collections,
    parse_transactions,
)
from custom_components.thorntons.models import TransactionKind, WasteType

from .conftest import ACCOUNT, PIN, load_fixture

VALIDATE = f"{DEFAULT_BASE_URL}api/customer/validate"
COLLECTIONS = f"{DEFAULT_BASE_URL}api/customer/getbincollection"
PAYMENTS = f"{DEFAULT_BASE_URL}api/customer/getpaymenthistory"


@pytest.fixture
async def client(aioclient_mock):
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    yield ThorntonsClient(session, f" {ACCOUNT} ", PIN)
    await session.close()


async def test_get_account_parses_and_drops_personal_data(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, json=load_fixture("validate.json"))
    account = await client.async_get_account()
    assert aioclient_mock.mock_calls[0][2] == {"accountNumber": ACCOUNT, "pin": PIN}
    assert account.balance == 42.5
    assert account.currency == "EUR"
    assert account.calendar_route == "Exampletown A"
    assert account.waste_types == {WasteType.GENERAL, WasteType.RECYCLING, WasteType.ORGANIC}
    assert account.next_collection_type is WasteType.RECYCLING
    assert str(account.next_collection_date) == "2026-12-15"
    text = repr(account)
    for personal in ("Example Road", "customer@example.invalid", "Test", "0800000000", PIN):
        assert personal not in text


async def test_invalid_credentials(client, aioclient_mock) -> None:
    aioclient_mock.post(
        VALIDATE,
        status=401,
        json={"error": "VALIDATION_ERROR", "description": "The user credentials are invalid."},
    )
    with pytest.raises(ThorntonsAuthError):
        await client.async_get_account()


async def test_application_error_with_http_200(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, json={"error": "SOMETHING_ELSE", "description": "Nope"})
    with pytest.raises(ThorntonsApiError):
        await client.async_get_account()


async def test_validation_error_with_http_200_is_auth(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, json={"error": "VALIDATION_ERROR"})
    with pytest.raises(ThorntonsAuthError):
        await client.async_get_account()


async def test_server_error_is_connection_error(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, status=500, json={"error": "INTERNAL_ERROR", "description": "Sorry"})
    with pytest.raises(ThorntonsConnectionError):
        await client.async_get_account()


async def test_server_error_without_json(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, status=502, text="<html>Bad gateway</html>")
    with pytest.raises(ThorntonsConnectionError):
        await client.async_get_account()


async def test_not_found_is_api_error(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, status=404, json={"status": 404, "error": "Not Found"})
    with pytest.raises(ThorntonsApiError):
        await client.async_get_account()


async def test_timeout(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, exc=TimeoutError())
    with pytest.raises(ThorntonsConnectionError):
        await client.async_get_account()


async def test_network_error(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, exc=aiohttp.ClientConnectionError("boom"))
    with pytest.raises(ThorntonsConnectionError) as err:
        await client.async_get_account()
    assert PIN not in str(err.value)


async def test_malformed_json(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, status=200, text="{not json")
    with pytest.raises(ThorntonsApiError):
        await client.async_get_account()


async def test_unexpected_top_level_type(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, json=[1, 2, 3])
    with pytest.raises(ThorntonsApiError):
        await client.async_get_account()


async def test_fetch_all(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, json=load_fixture("validate.json"))
    aioclient_mock.post(COLLECTIONS, json=load_fixture("collections.json"))
    aioclient_mock.post(PAYMENTS, json=load_fixture("payments.json"))
    account, collections, transactions = await async_fetch_all(client)
    assert account.balance == 42.5
    assert len(collections) == 9
    assert len(transactions) == 2


async def test_auth_failure_stops_before_history(client, aioclient_mock) -> None:
    aioclient_mock.post(VALIDATE, status=401, json={"error": "VALIDATION_ERROR"})
    with pytest.raises(ThorntonsAuthError):
        await async_fetch_all(client)
    assert not any("getbincollection" in str(call[1]) for call in aioclient_mock.mock_calls)


def test_collections_two_bins_same_second_are_kept() -> None:
    collections = parse_collections(load_fixture("collections.json"))
    same = [c for c in collections if c.raw_type == "240L Recycling"]
    assert len(same) == 2
    assert {c.seq for c in same} == {0, 1}
    assert len({c.key for c in collections}) == len(collections)


def test_collections_keys_are_stable_between_fetches() -> None:
    first = {c.key for c in parse_collections(load_fixture("collections.json"))}
    second = {c.key for c in parse_collections(load_fixture("collections.json"))}
    assert first == second


def test_collections_malformed_rows_skipped() -> None:
    data = {
        "collections": [
            {"liftDate": 1796746291000, "liftWeight": "12.5", "type": "240L Waste"},
            {"liftWeight": 3, "type": "240L Waste"},
            {"liftDate": "garbage", "type": "240L Waste"},
            {"liftDate": 1796746291000, "type": ""},
            "not a dict",
            {"liftDate": 1796746292000, "liftWeight": None, "type": "240L Waste"},
        ]
    }
    collections = parse_collections(data)
    assert [c.weight_kg for c in collections] == [12.5, None]


def test_collections_missing_list() -> None:
    with pytest.raises(ThorntonsApiError):
        parse_collections({"description": "", "error": ""})


def test_transactions() -> None:
    transactions = parse_transactions(load_fixture("payments.json"))
    assert [t.amount for t in transactions] == [50.0, 80.0]
    assert all(t.kind is TransactionKind.TOP_UP for t in transactions)


def test_duplicate_transactions_get_distinct_keys() -> None:
    row = {"amount": 20.0, "timestamp": 1796121000000, "type": "Visa Card", "type_code": "5"}
    transactions = parse_transactions({"transactions": [row, dict(row), {"timestamp": 1}]})
    assert len(transactions) == 2
    assert transactions[0].key != transactions[1].key


def test_transactions_missing_list() -> None:
    with pytest.raises(ThorntonsApiError):
        parse_transactions({})


def test_account_with_missing_fields() -> None:
    account = parse_account({"currentBalance": None, "nextCollectionDate": "soon"})
    assert account.balance is None
    assert account.next_collection_date is None
    assert account.waste_types == frozenset()
    assert account.next_collection_type is None
