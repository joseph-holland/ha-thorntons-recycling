"""Data update coordinator: fetch, merge into the cache, import statistics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import statistics as stats
from .analytics import infer_charge
from .api import (
    ThorntonsApiError,
    ThorntonsAuthError,
    ThorntonsClient,
    ThorntonsConnectionError,
    async_fetch_all,
)
from .const import (
    BACKOFF_BASE,
    BACKOFF_MAX,
    CONF_IMPORT_STATISTICS,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_HOURS,
    DOMAIN,
    EVENT_NEW_COLLECTION,
    MAX_BALANCE_POINTS,
)
from .models import (
    AccountSummary,
    BalancePoint,
    CollectionDay,
    SyncState,
    WasteType,
    account_key,
    mask_account,
)
from .storage import ThorntonsStore

_LOGGER = logging.getLogger(__name__)

type ThorntonsConfigEntry = ConfigEntry[ThorntonsCoordinator]


@dataclass(slots=True)
class ThorntonsData:
    """What entities read: the latest account summary plus the cached history."""

    account: AccountSummary
    state: SyncState

    @property
    def schedule(self) -> list[CollectionDay]:
        return self.state.schedule

    @property
    def waste_types(self) -> set[WasteType]:
        """Streams this account has: its bins, plus anything in its history or schedule."""
        types = set(self.account.waste_types)
        types.update(c.waste_type for c in self.state.collections.values())
        types.update(d.waste_type for d in self.state.schedule)
        types.discard(WasteType.OTHER)
        return types


class ThorntonsCoordinator(DataUpdateCoordinator[ThorntonsData]):
    """Polls one Thorntons account."""

    config_entry: ThorntonsConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ThorntonsConfigEntry, client: ThorntonsClient) -> None:
        self.base_interval = timedelta(hours=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_HOURS))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {mask_account(client.account_number)}",
            update_interval=self.base_interval,
        )
        self.client = client
        self.key = account_key(client.account_number)
        self.store = ThorntonsStore(hass, self.key)
        self.sync = SyncState()
        self._failures = 0
        self._stats_fingerprint: str | None = None
        self._loaded = False

    async def async_load_cache(self) -> None:
        self.sync = await self.store.async_load()
        self._loaded = True

    def _backoff(self) -> None:
        self._failures += 1
        delay = min(BACKOFF_BASE * (2 ** (self._failures - 1)), BACKOFF_MAX)
        self.update_interval = min(delay, self.base_interval)

    async def _async_update_data(self) -> ThorntonsData:
        if not self._loaded:
            await self.async_load_cache()
        try:
            account, collections, transactions = await async_fetch_all(self.client)
        except ThorntonsAuthError as err:
            raise ConfigEntryAuthFailed("Thorntons rejected the account number or PIN") from err
        except (ThorntonsConnectionError, ThorntonsApiError) as err:
            self._backoff()
            raise UpdateFailed(str(err)) from err

        now = dt_util.utcnow()
        first_sync = not self.sync.collections
        new_lifts = [c for c in collections if c.key not in self.sync.collections]
        for c in collections:
            self.sync.collections[c.key] = c
        for t in transactions:
            self.sync.transactions[t.key] = t

        if account.balance is not None:
            point = BalancePoint(now, account.balance)
            previous = self.sync.balances[-1] if self.sync.balances else None
            if charge := infer_charge(previous, point, self.sync.transactions.values()):
                self.sync.charges.append(charge)
            self.sync.balances.append(point)
            del self.sync.balances[:-MAX_BALANCE_POINTS]

        self._merge_api_next_collection(account, dt_util.now().date())
        self.sync.last_success = now
        await self.store.async_save(self.sync)

        if not first_sync:
            for lift in sorted(new_lifts, key=lambda c: c.lifted_at):
                self.hass.bus.async_fire(
                    EVENT_NEW_COLLECTION,
                    {
                        "config_entry_id": self.config_entry.entry_id,
                        "waste_type": lift.waste_type.value,
                        "bin": lift.raw_type,
                        "weight_kg": lift.weight_kg,
                        "lifted_at": lift.lifted_at.isoformat(),
                    },
                )

        self._failures = 0
        self.update_interval = self.base_interval
        data = ThorntonsData(account=account, state=self.sync)
        self._import_statistics(data)
        return data

    def _merge_api_next_collection(self, account: AccountSummary, today: date) -> None:
        """Keep the API's "next collection" in the schedule.

        The PDF calendar is authoritative when imported. The API only knows
        the very next collection, so it's added only if the PDF doesn't
        already cover that day and type, and stale API entries are dropped.
        """
        schedule = [d for d in self.sync.schedule if d.source != "api" or d.day >= today]
        nxt, kind = account.next_collection_date, account.next_collection_type
        if nxt and kind and not any(d.day == nxt and d.waste_type == kind for d in schedule):
            schedule.append(CollectionDay(nxt, kind, "api"))
        self.sync.schedule = sorted(schedule, key=lambda d: d.day)

    def _import_statistics(self, data: ThorntonsData) -> None:
        if not self.config_entry.options.get(CONF_IMPORT_STATISTICS, True):
            return
        if "recorder" not in self.hass.config.components:
            return
        series = stats.build_statistics(
            self.key,
            self.config_entry.title,
            self.sync.collections.values(),
            self.sync.transactions.values(),
            self.sync.charges,
            data.account.currency,
        )
        fingerprint = stats.fingerprint(series)
        if fingerprint == self._stats_fingerprint:
            return
        stats.async_import(self.hass, series)
        self._stats_fingerprint = fingerprint

    async def async_set_schedule(self, days: list[CollectionDay], source: str) -> None:
        """Replace the imported schedule (keeps API-sourced entries the PDF doesn't cover)."""
        covered = {(d.day, d.waste_type) for d in days}
        keep = [d for d in self.sync.schedule if d.source == "api" and (d.day, d.waste_type) not in covered]
        self.sync.schedule = sorted([*days, *keep], key=lambda d: d.day)
        self.sync.schedule_source = source
        self.sync.schedule_imported_at = dt_util.utcnow()
        await self.store.async_save(self.sync)
        if self.data is not None:
            self.async_set_updated_data(ThorntonsData(account=self.data.account, state=self.sync))

    async def async_clear_schedule(self) -> None:
        self.sync.schedule = [d for d in self.sync.schedule if d.source == "api"]
        self.sync.schedule_source = None
        self.sync.schedule_imported_at = None
        await self.store.async_save(self.sync)
        if self.data is not None:
            self.async_set_updated_data(ThorntonsData(account=self.data.account, state=self.sync))

    @property
    def last_success(self) -> datetime | None:
        return self.sync.last_success
