"""Provider-neutral data models for Irish waste collection accounts.

Nothing in this module imports Home Assistant, so the API client and the
models can be lifted out into a standalone package later.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
import hashlib
import re
from typing import Any


class WasteType(StrEnum):
    """Normalised waste stream."""

    GENERAL = "general"
    RECYCLING = "recycling"
    ORGANIC = "organic"
    GLASS = "glass"
    OTHER = "other"


WASTE_TYPE_LABELS: dict[WasteType, str] = {
    WasteType.GENERAL: "General waste",
    WasteType.RECYCLING: "Recycling",
    WasteType.ORGANIC: "Compost",
    WasteType.GLASS: "Glass",
    WasteType.OTHER: "Other",
}

WASTE_TYPE_ICONS: dict[WasteType, str] = {
    WasteType.GENERAL: "mdi:trash-can",
    WasteType.RECYCLING: "mdi:recycle",
    WasteType.ORGANIC: "mdi:leaf",
    WasteType.GLASS: "mdi:bottle-soda",
    WasteType.OTHER: "mdi:delete-variant",
}

_TYPE_PATTERNS: tuple[tuple[re.Pattern[str], WasteType], ...] = (
    (re.compile(r"recycl|green|dry\s*mixed|\bdmr\b", re.I), WasteType.RECYCLING),
    (re.compile(r"compost|organic|brown|food|garden", re.I), WasteType.ORGANIC),
    (re.compile(r"glass", re.I), WasteType.GLASS),
    (re.compile(r"waste|general|refuse|residual|black|grey|gray", re.I), WasteType.GENERAL),
)

_BIN_SIZE = re.compile(r"(\d+)\s*L\b", re.I)


def normalise_waste_type(raw: str | None) -> WasteType:
    """Map a provider bin description such as ``240L Recycling`` to a WasteType.

    Recycling and compost are checked before general waste because the
    general pattern (``waste``) also appears in phrases like "food waste".
    """
    if not raw:
        return WasteType.OTHER
    for pattern, waste_type in _TYPE_PATTERNS:
        if pattern.search(raw):
            return waste_type
    return WasteType.OTHER


def bin_size_litres(raw: str | None) -> int | None:
    """Extract the bin size in litres from a description, if present."""
    if raw and (match := _BIN_SIZE.search(raw)):
        return int(match.group(1))
    return None


def account_key(account_number: str) -> str:
    """Return a stable, pseudonymous short id for an account.

    Used in unique ids and statistic ids so the account number doesn't
    appear literally in entity ids, statistics or logs. Account numbers are
    short, so this hides them from casual view; it isn't strong anonymisation.
    """
    digest = hashlib.sha256(f"thorntons:{account_number}".encode()).hexdigest()
    return digest[:10]


def mask_account(account_number: str) -> str:
    """Return an account number masked for display, e.g. ``****42``."""
    return f"****{account_number[-2:]}" if len(account_number) > 2 else "****"


def to_ms(at: datetime) -> int:
    """Epoch milliseconds, the provider's own precision."""
    return round(at.timestamp() * 1000)


def from_ms(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1000, tz=UTC)


def _stored_time(data: dict[str, Any]) -> datetime:
    """Read a stored time: ``ms`` (current) or ``t`` in seconds (version 0.1.0 caches)."""
    if "ms" in data:
        return from_ms(int(data["ms"]))
    return datetime.fromtimestamp(int(data["t"]), tz=UTC)


def epoch_ms_to_utc(value: int | float) -> datetime:
    """Convert a provider epoch timestamp (milliseconds) to an aware UTC datetime."""
    return datetime.fromtimestamp(float(value) / 1000, tz=UTC)


@dataclass(frozen=True, slots=True)
class AccountSummary:
    """The non-personal parts of the customer account."""

    balance: float | None
    currency: str | None
    bins: tuple[str, ...]
    waste_types: frozenset[WasteType]
    calendar_route: str | None
    next_collection_date: date | None
    next_collection_raw_type: str | None
    status: str | None

    @property
    def next_collection_type(self) -> WasteType | None:
        """Normalised type of the next collection, if known."""
        if self.next_collection_raw_type is None:
            return None
        return normalise_waste_type(self.next_collection_raw_type)

    def to_store(self) -> dict[str, Any]:
        """Cache the summary so cached entities keep working during an outage."""
        return {
            "balance": self.balance,
            "currency": self.currency,
            "bins": list(self.bins),
            "waste_types": sorted(t.value for t in self.waste_types),
            "route": self.calendar_route,
            "next_date": self.next_collection_date.isoformat() if self.next_collection_date else None,
            "next_type": self.next_collection_raw_type,
            "status": self.status,
        }

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> AccountSummary:
        return cls(
            balance=float(data["balance"]) if data.get("balance") is not None else None,
            currency=data.get("currency"),
            bins=tuple(str(b) for b in data.get("bins") or ()),
            waste_types=frozenset(WasteType(t) for t in data.get("waste_types") or ()),
            calendar_route=data.get("route"),
            next_collection_date=date.fromisoformat(data["next_date"]) if data.get("next_date") else None,
            next_collection_raw_type=data.get("next_type"),
            status=data.get("status"),
        )


@dataclass(frozen=True, slots=True)
class Collection:
    """One bin lift weighed by the truck."""

    lifted_at: datetime
    weight_kg: float | None
    raw_type: str
    vehicle: str | None = None
    seq: int = 0
    """Disambiguates identical lifts in the same second (e.g. two recycling bins)."""

    @property
    def waste_type(self) -> WasteType:
        return normalise_waste_type(self.raw_type)

    @property
    def key(self) -> str:
        """Deduplication key, stable across fetches."""
        return f"{to_ms(self.lifted_at)}|{self.raw_type}|{self.seq}"

    @property
    def group(self) -> tuple[int, str]:
        """Lifts sharing a timestamp and bin type (e.g. two recycling bins)."""
        return (to_ms(self.lifted_at), self.raw_type)

    def to_store(self) -> dict[str, Any]:
        return {
            "ms": to_ms(self.lifted_at),
            "w": self.weight_kg,
            "type": self.raw_type,
            "veh": self.vehicle,
            "seq": self.seq,
        }

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> Collection:
        return cls(
            lifted_at=_stored_time(data),
            weight_kg=float(data["w"]) if data.get("w") is not None else None,
            raw_type=str(data["type"]),
            vehicle=data.get("veh"),
            seq=data.get("seq", 0),
        )


class TransactionKind(StrEnum):
    """What a money movement on the account represents."""

    TOP_UP = "top_up"
    CHARGE = "charge"
    REFUND = "refund"
    SUBSCRIPTION = "subscription"
    OTHER = "other"


# type_code values observed on live accounts. "5" is a card payment made in
# the app or on the website ("Front End Bill Payment"). Unknown codes are
# kept as OTHER rather than guessed.
_TRANSACTION_CODES: dict[str, TransactionKind] = {
    "5": TransactionKind.TOP_UP,
}


def classify_transaction(type_code: str | None, description: str | None, amount: float) -> TransactionKind:
    """Classify a transaction from its code, falling back to its description."""
    if type_code and type_code in _TRANSACTION_CODES:
        return _TRANSACTION_CODES[type_code]
    text = (description or "").lower()
    if "refund" in text:
        return TransactionKind.REFUND
    if "subscription" in text or "annual" in text or "service charge" in text:
        return TransactionKind.SUBSCRIPTION
    if "payment" in text or "top up" in text or "top-up" in text:
        return TransactionKind.TOP_UP
    if "lift" in text or "collection" in text:
        return TransactionKind.CHARGE
    return TransactionKind.OTHER


@dataclass(frozen=True, slots=True)
class Transaction:
    """A payment or charge on the account."""

    at: datetime
    amount: float
    method: str | None
    type_code: str | None
    description: str | None
    seq: int = 0

    @property
    def kind(self) -> TransactionKind:
        return classify_transaction(self.type_code, self.description, self.amount)

    @property
    def key(self) -> str:
        return f"{to_ms(self.at)}|{self.type_code}|{self.amount}|{self.seq}"

    def to_store(self) -> dict[str, Any]:
        return {
            "ms": to_ms(self.at),
            "amount": self.amount,
            "method": self.method,
            "code": self.type_code,
            "desc": self.description,
            "seq": self.seq,
        }

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> Transaction:
        return cls(
            at=_stored_time(data),
            amount=float(data["amount"]),
            method=data.get("method"),
            type_code=data.get("code"),
            description=data.get("desc"),
            seq=data.get("seq", 0),
        )


@dataclass(frozen=True, slots=True)
class CollectionDay:
    """A scheduled collection of one waste stream on one day."""

    day: date
    waste_type: WasteType
    source: str = "pdf"

    def to_store(self) -> dict[str, Any]:
        return {"d": self.day.isoformat(), "type": self.waste_type.value, "src": self.source}

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> CollectionDay:
        return cls(date.fromisoformat(data["d"]), WasteType(data["type"]), data.get("src", "pdf"))


@dataclass(slots=True)
class BalancePoint:
    """A balance observed at a point in time, used to infer charges."""

    at: datetime
    balance: float

    def to_store(self) -> dict[str, Any]:
        return {"at": int(self.at.timestamp()), "balance": self.balance}

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> BalancePoint:
        return cls(datetime.fromtimestamp(int(data["at"]), tz=UTC), float(data["balance"]))


@dataclass(slots=True)
class InferredCharge:
    """A fall in balance that payments don't explain, between two observations.

    ``at`` is when the fall was observed; the charge happened somewhere in
    ``(since, at]``.
    """

    at: datetime
    amount: float
    since: datetime | None = None

    def to_store(self) -> dict[str, Any]:
        return {
            "at": int(self.at.timestamp()),
            "amount": self.amount,
            "since": int(self.since.timestamp()) if self.since else None,
        }

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> InferredCharge:
        since = data.get("since")
        return cls(
            datetime.fromtimestamp(int(data["at"]), tz=UTC),
            float(data["amount"]),
            datetime.fromtimestamp(int(since), tz=UTC) if since else None,
        )


def assign_sequence[T](items: list[T], key: Any) -> list[T]:
    """Give items that share the same natural key increasing ``seq`` values.

    The provider returns two lifts with the same timestamp and type when a
    household has two bins of that type, so the timestamp alone isn't unique.
    Order within the response is preserved.
    """
    counts: dict[Any, int] = {}
    result = []
    for item in items:
        natural = key(item)
        seq = counts.get(natural, 0)
        counts[natural] = seq + 1
        result.append(_replace_seq(item, seq))
    return result


def _replace_seq(item: Any, seq: int) -> Any:
    from dataclasses import replace

    return replace(item, seq=seq)


@dataclass(slots=True)
class SyncState:
    """Everything the integration persists between restarts."""

    collections: dict[str, Collection] = field(default_factory=dict)
    transactions: dict[str, Transaction] = field(default_factory=dict)
    schedule: list[CollectionDay] = field(default_factory=list)
    schedule_source: str | None = None
    schedule_imported_at: datetime | None = None
    schedule_coverage: tuple[date, date] | None = None
    """First and last day the imported PDF covers; it's authoritative inside this range."""
    account: AccountSummary | None = None
    balances: list[BalancePoint] = field(default_factory=list)
    """Balance readings since tracking began (runs of unchanged readings are compacted).

    Charges are always recomputed from these plus the cached payments, never
    stored, so a late-listed payment can't leave a charge locked in.
    """
    tracking_since: datetime | None = None
    imported_hours: dict[str, list[int]] = field(default_factory=dict)
    """Statistic id -> hour starts (epoch s) already imported, for reconciling removed rows."""
    last_success: datetime | None = None
