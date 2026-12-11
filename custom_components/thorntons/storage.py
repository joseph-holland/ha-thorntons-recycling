"""Persistent cache of synced history, using Home Assistant's Store helper."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
import logging
import math
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, STORAGE_VERSION
from .models import (
    AccountSummary,
    BalancePoint,
    Collection,
    CollectionDay,
    InferredCharge,
    SyncState,
    Transaction,
)

_LOGGER = logging.getLogger(__name__)

_ROW_ERRORS = (KeyError, TypeError, ValueError, OverflowError, OSError, AttributeError)


def _rows[T](data: dict[str, Any], section: str, parse: Callable[[dict[str, Any]], T]) -> list[T]:
    """Parse one list section, skipping (and counting) unreadable rows."""
    raw = data.get(section)
    if not isinstance(raw, list):
        return []
    parsed: list[T] = []
    bad = 0
    for row in raw:
        try:
            if not isinstance(row, dict):
                raise TypeError
            parsed.append(parse(row))
        except _ROW_ERRORS:
            bad += 1
    if bad:
        _LOGGER.warning("Skipped %d unreadable %s rows in the Thorntons cache", bad, section)
    return parsed


def _finite(value: float | None) -> bool:
    return value is None or math.isfinite(value)


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), tz=UTC) if value else None
    except _ROW_ERRORS:
        return None


class ThorntonsStore:
    """Load and save one account's SyncState under .storage/thorntons.<key>."""

    def __init__(self, hass: HomeAssistant, key: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{key}", private=True)

    async def async_load(self) -> SyncState:
        data = await self._store.async_load()
        state = SyncState()
        if not isinstance(data, dict):
            if data is not None:
                _LOGGER.warning("Ignoring unreadable Thorntons cache; it will be rebuilt")
            return state
        # Each section is recovered independently, so one bad row can't
        # throw away the inferred charge ledger, which can't be re-fetched.
        for c in _rows(data, "collections", Collection.from_store):
            if _finite(c.weight_kg):
                state.collections[c.key] = c
        for t in _rows(data, "transactions", Transaction.from_store):
            if _finite(t.amount):
                state.transactions[t.key] = t
        state.schedule = _rows(data, "schedule", CollectionDay.from_store)
        state.balances = [b for b in _rows(data, "balances", BalancePoint.from_store) if _finite(b.balance)]
        state.charges = [c for c in _rows(data, "charges", InferredCharge.from_store) if _finite(c.amount)]
        state.schedule_source = data.get("schedule_source") if isinstance(data.get("schedule_source"), str) else None
        state.schedule_imported_at = _time(data.get("schedule_imported_at"))
        state.tracking_since = _time(data.get("tracking_since"))
        state.last_success = _time(data.get("last_success"))
        coverage = data.get("schedule_coverage")
        try:
            if isinstance(coverage, list) and len(coverage) == 2:
                state.schedule_coverage = (date.fromisoformat(coverage[0]), date.fromisoformat(coverage[1]))
        except _ROW_ERRORS:
            state.schedule_coverage = None
        if isinstance(data.get("account"), dict):
            try:
                state.account = AccountSummary.from_store(data["account"])
            except _ROW_ERRORS:
                state.account = None
        hours = data.get("imported_hours")
        if isinstance(hours, dict):
            state.imported_hours = {
                str(k): [int(h) for h in v if isinstance(h, int)] for k, v in hours.items() if isinstance(v, list)
            }
        if state.tracking_since is None and state.balances:
            state.tracking_since = state.balances[0].at
        return state

    @staticmethod
    def serialise(state: SyncState) -> dict[str, Any]:
        return {
            "collections": [c.to_store() for c in sorted(state.collections.values(), key=lambda c: c.lifted_at)],
            "transactions": [t.to_store() for t in sorted(state.transactions.values(), key=lambda t: t.at)],
            "schedule": [d.to_store() for d in state.schedule],
            "schedule_source": state.schedule_source,
            "schedule_imported_at": int(state.schedule_imported_at.timestamp()) if state.schedule_imported_at else None,
            "schedule_coverage": [d.isoformat() for d in state.schedule_coverage] if state.schedule_coverage else None,
            "account": state.account.to_store() if state.account else None,
            "balances": [b.to_store() for b in state.balances],
            "charges": [c.to_store() for c in state.charges],
            "tracking_since": int(state.tracking_since.timestamp()) if state.tracking_since else None,
            "imported_hours": state.imported_hours,
            "last_success": int(state.last_success.timestamp()) if state.last_success else None,
        }

    async def async_save(self, state: SyncState) -> None:
        await self._store.async_save(self.serialise(state))

    async def async_remove(self) -> None:
        await self._store.async_remove()
