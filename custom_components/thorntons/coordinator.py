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
from .analytics import compact_balances, reconcile_charges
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
    BALANCE_COMPACT_AFTER,
    CONF_IMPORT_STATISTICS,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_HOURS,
    DOMAIN,
    EVENT_NEW_COLLECTION,
    HISTORY_SHRINK_LIMIT,
)
from .models import (
    AccountSummary,
    BalancePoint,
    Collection,
    CollectionDay,
    InferredCharge,
    SyncState,
    Transaction,
    WasteType,
    account_key,
    mask_account,
    to_ms,
)
from .storage import ThorntonsStore

_LOGGER = logging.getLogger(__name__)

type ThorntonsConfigEntry = ConfigEntry[ThorntonsCoordinator]


@dataclass(slots=True)
class ThorntonsData:
    """What entities read: the latest account summary plus the cached history."""

    account: AccountSummary
    state: SyncState
    charges: list[InferredCharge]
    """Charges inferred from the balance readings, oldest first."""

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


def merge_collections(cached: dict[str, Collection], fetched: list[Collection]) -> dict[str, Collection]:
    """Merge a fetched lift history into the cache.

    The provider returns the account's whole history every time, so a
    normal fetch replaces the cache outright: weight corrections and
    removed lifts are picked up. A fetch that's much smaller than the cache
    looks like a provider glitch, so then only the timestamp/bin groups it
    contains are replaced (a group is swapped as a whole, so two same-second
    lifts can't end up half old and half new) and nothing else is dropped.
    """
    if not fetched:
        return cached
    if len(fetched) >= HISTORY_SHRINK_LIMIT * len(cached):
        return {c.key: c for c in fetched}
    _LOGGER.warning("Thorntons returned %d lifts but %d are cached; keeping the cached ones", len(fetched), len(cached))
    groups = {c.group for c in fetched}
    merged = {k: c for k, c in cached.items() if c.group not in groups}
    merged.update({c.key: c for c in fetched})
    return merged


def merge_transactions(cached: dict[str, Transaction], fetched: list[Transaction]) -> dict[str, Transaction]:
    """Union the payment history with the cache.

    The API only returns about 12 months, so older payments live on in the
    cache; charge reconciliation needs them. A cached payment matching a
    fetched one to the second (same code and amount) but under a different
    key is the same payment cached with 0.1.0's second-precision key, and is
    replaced rather than kept twice.
    """
    fetched_keys = {t.key for t in fetched}
    fetched_seconds = {(int(t.at.timestamp()), t.type_code, t.amount, t.seq) for t in fetched}

    def legacy_duplicate(key: str, t: Transaction) -> bool:
        # Only entries cached by 0.1.0 have whole-second times; modern keys
        # keep milliseconds, so two real payments in one second both survive.
        whole_second = to_ms(t.at) % 1000 == 0
        return (
            whole_second
            and key not in fetched_keys
            and (int(t.at.timestamp()), t.type_code, t.amount, t.seq) in fetched_seconds
        )

    merged = {k: t for k, t in cached.items() if not legacy_duplicate(k, t)}
    merged.update({t.key: t for t in fetched})
    return merged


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

    @property
    def has_cache(self) -> bool:
        return self.sync.account is not None

    def async_use_cache(self) -> None:
        """Serve cached data after a failed first refresh, and keep retrying.

        The calendar and history are local, so reminders keep working while
        Thorntons is down. Live values (balance) report unavailable.
        """
        assert self.sync.account is not None
        self.data = self._snapshot(self.sync.account)
        self.last_update_success = False
        # Polling starts when the first entity subscribes.
        self._backoff()

    def _backoff(self) -> None:
        self._failures += 1
        exponent = min(self._failures - 1, 10)
        self.update_interval = min(BACKOFF_BASE * (2**exponent), BACKOFF_MAX, self.base_interval)

    def _snapshot(self, account: AccountSummary) -> ThorntonsData:
        recent = reconcile_charges(self.sync.balances, self.sync.transactions.values())
        # Charges are recomputed from every reading and every cached payment
        return ThorntonsData(account=account, state=self.sync, charges=recent)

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
        if not self.sync.imported_hours and self.sync.collections:
            # Upgrading from 0.1.0, which didn't record imported hours: take
            # them from the cache before it's replaced, so lifts the provider
            # has since removed still get their recorder rows corrected.
            self.sync.imported_hours = stats.imported_hours(self._build_series(self.sync.account))
        first_sync = not self.sync.collections
        previous_keys = set(self.sync.collections)
        self.sync.collections = merge_collections(self.sync.collections, collections)
        self.sync.transactions = merge_transactions(self.sync.transactions, transactions)
        new_lifts = [c for k, c in self.sync.collections.items() if k not in previous_keys]

        if account.balance is not None:
            self.sync.balances.append(BalancePoint(now, account.balance))
            self.sync.tracking_since = self.sync.tracking_since or now
            self.sync.balances = compact_balances(
                self.sync.balances, self.sync.transactions.values(), older_than=now - BALANCE_COMPACT_AFTER
            )

        self.sync.account = account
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
        data = self._snapshot(account)
        await self._async_import_statistics(data)
        return data

    def _merge_api_next_collection(self, account: AccountSummary, today: date) -> None:
        """Add the API's next collection, unless an imported PDF covers that day.

        Inside the PDF's date range the PDF is authoritative. Only the API's
        current next collection is kept; earlier API dates are replaced.
        """
        schedule = [d for d in self.sync.schedule if d.source != "api"]
        nxt, kind = account.next_collection_date, account.next_collection_type
        coverage = self.sync.schedule_coverage
        covered = coverage is not None and coverage[0] <= (nxt or today) <= coverage[1]
        if nxt and kind and nxt >= today and not covered:
            schedule.append(CollectionDay(nxt, kind, "api"))
        self.sync.schedule = sorted(schedule, key=lambda d: d.day)

    async def _async_import_statistics(self, data: ThorntonsData) -> None:
        if not self.config_entry.options.get(CONF_IMPORT_STATISTICS, True):
            return
        if "recorder" not in self.hass.config.components:
            return
        series = self._build_series(data.account)
        fingerprint = stats.fingerprint(series)
        if fingerprint == self._stats_fingerprint:
            return
        stats.async_import(self.hass, series)
        self._stats_fingerprint = fingerprint
        self.sync.imported_hours = stats.imported_hours(series)
        await self.store.async_save(self.sync)

    def _build_series(self, account: AccountSummary | None) -> list[stats.Series]:
        return stats.build_statistics(
            self.key,
            self.config_entry.title,
            self.sync.collections.values(),
            self.sync.transactions.values(),
            reconcile_charges(self.sync.balances, self.sync.transactions.values()),
            account.currency if account else None,
            self.sync.imported_hours,
        )

    async def async_set_schedule(self, days: list[CollectionDay], coverage: tuple[date, date], source: str) -> None:
        """Replace the schedule with a parsed PDF, authoritative over ``coverage``."""
        self.sync.schedule = sorted(days, key=lambda d: d.day)
        self.sync.schedule_coverage = coverage
        self.sync.schedule_source = source
        self.sync.schedule_imported_at = dt_util.utcnow()
        if self.sync.account:
            self._merge_api_next_collection(self.sync.account, dt_util.now().date())
        await self._async_save_and_publish()

    async def async_clear_schedule(self) -> None:
        self.sync.schedule = []
        self.sync.schedule_coverage = None
        self.sync.schedule_source = None
        self.sync.schedule_imported_at = None
        if self.sync.account:
            self._merge_api_next_collection(self.sync.account, dt_util.now().date())
        await self._async_save_and_publish()

    async def _async_save_and_publish(self) -> None:
        await self.store.async_save(self.sync)
        if self.data is not None:
            # Push local changes to entities without claiming a successful poll.
            self.data = self._snapshot(self.data.account)
            self.async_update_listeners()

    @property
    def last_success(self) -> datetime | None:
        return self.sync.last_success
