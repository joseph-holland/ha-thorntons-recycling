"""Async client for the Thorntons Recycling mobile customer API.

This is the API the official Thorntons mobile app uses. It authenticates
every request with the account number and PIN; there is no session or
token. See docs/api.md for the verified request and response formats.

No Home Assistant imports here: the client only needs aiohttp.
"""

from __future__ import annotations

import asyncio
from datetime import date
import logging
from typing import Any

import aiohttp

from .models import (
    AccountSummary,
    Collection,
    Transaction,
    assign_sequence,
    epoch_ms_to_utc,
    normalise_waste_type,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://thorntons.puca.com/thorntons/"
DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=30)
# The endpoint ignores this for collections (it returns the full history)
# and caps payments to roughly the last 12 months regardless.
MAX_TRANSACTIONS = 100


class ThorntonsError(Exception):
    """Base error for the Thorntons client."""


class ThorntonsAuthError(ThorntonsError):
    """The account number or PIN was rejected."""


class ThorntonsConnectionError(ThorntonsError):
    """The service couldn't be reached or timed out."""


class ThorntonsApiError(ThorntonsError):
    """The service returned an error or a response we can't use."""


class ThorntonsClient:
    """Read-only client for one Thorntons account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        account_number: str,
        pin: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: aiohttp.ClientTimeout = DEFAULT_TIMEOUT,
    ) -> None:
        self._session = session
        self._account = account_number.strip()
        self._pin = pin.strip()
        self._base = base_url if base_url.endswith("/") else f"{base_url}/"
        self._timeout = timeout

    @property
    def account_number(self) -> str:
        return self._account

    def _credentials(self) -> dict[str, Any]:
        return {"accountNumber": self._account, "pin": self._pin}

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base}{path}"
        try:
            async with self._session.post(
                url,
                json=body,
                headers={"Accept": "application/json"},
                timeout=self._timeout,
            ) as resp:
                status = resp.status
                text = await resp.text()
        except TimeoutError as err:
            raise ThorntonsConnectionError(f"Timed out calling {path}") from err
        except aiohttp.ClientError as err:
            raise ThorntonsConnectionError(f"Error calling {path}: {type(err).__name__}") from err

        try:
            payload = _parse_json(text)
        except ValueError as err:
            if status >= 500:
                raise ThorntonsConnectionError(f"{path} returned HTTP {status}") from err
            raise ThorntonsApiError(f"{path} returned HTTP {status} without JSON") from err

        error = payload.get("error") if isinstance(payload, dict) else None
        if status == 401 or error in ("VALIDATION_ERROR", "AUTHENTICATION_ERROR", "UNAUTHORIZED"):
            raise ThorntonsAuthError("The account number or PIN was rejected")
        if status >= 500:
            raise ThorntonsConnectionError(f"{path} returned HTTP {status} ({error or 'no error code'})")
        if status >= 400 or error:
            raise ThorntonsApiError(f"{path} returned HTTP {status} ({error or 'no error code'})")
        if not isinstance(payload, dict):
            raise ThorntonsApiError(f"{path} returned an unexpected response")
        return payload

    async def async_get_account(self) -> AccountSummary:
        """Validate the credentials and return the account summary."""
        data = await self._post("api/customer/validate", self._credentials())
        return parse_account(data)

    async def async_get_collections(self) -> list[Collection]:
        """Return every weighed lift the service knows about, newest first."""
        body = self._credentials() | {"maxNumberTransactions": MAX_TRANSACTIONS, "priorToDate": 0}
        data = await self._post("api/customer/getbincollection", body)
        return parse_collections(data)

    async def async_get_transactions(self) -> list[Transaction]:
        """Return recent payments on the account, newest first."""
        body = self._credentials() | {"maxNumberTransactions": MAX_TRANSACTIONS, "priorToDate": 0}
        data = await self._post("api/customer/getpaymenthistory", body)
        return parse_transactions(data)


def _parse_json(text: str) -> Any:
    import json

    if not text.strip():
        raise ValueError("empty body")
    return json.loads(text)


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_account(data: dict[str, Any]) -> AccountSummary:
    """Build an AccountSummary, keeping only the fields the integration uses.

    Name, address, email and phone fields are deliberately dropped here so
    they never reach Home Assistant state, storage or diagnostics.
    """
    bins_raw = data.get("bins") or ""
    bins = tuple(b.strip() for b in str(bins_raw).split(",") if b.strip())
    waste_types = {normalise_waste_type(b) for b in bins}
    if data.get("brownBin"):
        waste_types.add(normalise_waste_type("compost"))

    next_date: date | None = None
    if raw_date := data.get("nextCollectionDate"):
        try:
            next_date = date.fromisoformat(str(raw_date)[:10])
        except ValueError:
            _LOGGER.debug("Unrecognised nextCollectionDate format")

    return AccountSummary(
        balance=_as_float(data.get("currentBalance")),
        currency=data.get("currency") or None,
        bins=bins,
        waste_types=frozenset(waste_types),
        calendar_route=data.get("calendar") or None,
        next_collection_date=next_date,
        next_collection_raw_type=data.get("nextCollectionWasteType") or None,
        status=str(data["status"]) if data.get("status") is not None else None,
    )


def parse_collections(data: dict[str, Any]) -> list[Collection]:
    """Parse the lift history, skipping malformed rows rather than failing."""
    rows = data.get("collections")
    if not isinstance(rows, list):
        raise ThorntonsApiError("Collection history missing 'collections' list")
    parsed: list[Collection] = []
    for row in rows:
        if not isinstance(row, dict) or "liftDate" not in row or not row.get("type"):
            _LOGGER.debug("Skipping malformed collection row")
            continue
        try:
            lifted_at = epoch_ms_to_utc(row["liftDate"])
        except (TypeError, ValueError, OverflowError, OSError):
            _LOGGER.debug("Skipping collection row with bad liftDate")
            continue
        parsed.append(
            Collection(
                lifted_at=lifted_at,
                weight_kg=_as_float(row.get("liftWeight")),
                raw_type=str(row["type"]).strip(),
                vehicle=row.get("vehicle_no") or None,
            )
        )
    return assign_sequence(parsed, lambda c: (c.lifted_at, c.raw_type))


def parse_transactions(data: dict[str, Any]) -> list[Transaction]:
    """Parse the payment history, skipping malformed rows."""
    rows = data.get("transactions")
    if not isinstance(rows, list):
        raise ThorntonsApiError("Payment history missing 'transactions' list")
    parsed: list[Transaction] = []
    for row in rows:
        if not isinstance(row, dict) or "timestamp" not in row:
            continue
        amount = _as_float(row.get("amount"))
        if amount is None:
            continue
        try:
            at = epoch_ms_to_utc(row["timestamp"])
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        parsed.append(
            Transaction(
                at=at,
                amount=amount,
                method=row.get("type") or None,
                type_code=str(row["type_code"]) if row.get("type_code") is not None else None,
                description=row.get("type_description") or None,
            )
        )
    return assign_sequence(parsed, lambda t: (t.at, t.type_code, t.amount))


async def async_fetch_all(client: ThorntonsClient) -> tuple[AccountSummary, list[Collection], list[Transaction]]:
    """Fetch the account first (it validates credentials), then the histories."""
    account = await client.async_get_account()
    collections, transactions = await asyncio.gather(client.async_get_collections(), client.async_get_transactions())
    return account, collections, transactions
