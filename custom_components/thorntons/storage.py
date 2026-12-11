"""Persistent cache of synced history, using Home Assistant's Store helper."""

from __future__ import annotations

from datetime import UTC, datetime
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, MAX_BALANCE_POINTS, STORAGE_VERSION
from .models import (
    BalancePoint,
    Collection,
    CollectionDay,
    InferredCharge,
    SyncState,
    Transaction,
)

_LOGGER = logging.getLogger(__name__)


class ThorntonsStore:
    """Load and save one account's SyncState under .storage/thorntons.<key>."""

    def __init__(self, hass: HomeAssistant, key: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{key}", private=True)

    async def async_load(self) -> SyncState:
        data = await self._store.async_load()
        state = SyncState()
        if not data:
            return state
        try:
            for raw in data.get("collections", []):
                c = Collection.from_store(raw)
                state.collections[c.key] = c
            for raw in data.get("transactions", []):
                t = Transaction.from_store(raw)
                state.transactions[t.key] = t
            state.schedule = [CollectionDay.from_store(raw) for raw in data.get("schedule", [])]
            state.schedule_source = data.get("schedule_source")
            if ts := data.get("schedule_imported_at"):
                state.schedule_imported_at = datetime.fromtimestamp(ts, tz=UTC)
            state.balances = [BalancePoint.from_store(raw) for raw in data.get("balances", [])]
            state.charges = [InferredCharge.from_store(raw) for raw in data.get("charges", [])]
            if ts := data.get("last_success"):
                state.last_success = datetime.fromtimestamp(ts, tz=UTC)
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.warning("Ignoring unreadable Thorntons cache (%s); it will be rebuilt", type(err).__name__)
            return SyncState()
        return state

    def _serialise(self, state: SyncState) -> dict[str, Any]:
        return {
            "collections": [c.to_store() for c in sorted(state.collections.values(), key=lambda c: c.lifted_at)],
            "transactions": [t.to_store() for t in sorted(state.transactions.values(), key=lambda t: t.at)],
            "schedule": [d.to_store() for d in state.schedule],
            "schedule_source": state.schedule_source,
            "schedule_imported_at": int(state.schedule_imported_at.timestamp()) if state.schedule_imported_at else None,
            "balances": [b.to_store() for b in state.balances[-MAX_BALANCE_POINTS:]],
            "charges": [c.to_store() for c in state.charges],
            "last_success": int(state.last_success.timestamp()) if state.last_success else None,
        }

    async def async_save(self, state: SyncState) -> None:
        await self._store.async_save(self._serialise(state))

    async def async_remove(self) -> None:
        await self._store.async_remove()
