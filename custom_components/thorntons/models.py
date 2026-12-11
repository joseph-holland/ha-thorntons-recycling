"""Provider-neutral data models for Irish waste collection accounts.

Nothing in this module imports Home Assistant, so the API client and the
models can be lifted out into a standalone package later.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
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
    """Return a stable, non-reversible short id for an account.

    Used in unique ids and statistic ids so the full account number never
    appears in entity ids, statistics or logs.
    """
    digest = hashlib.sha256(f"thorntons:{account_number}".encode()).hexdigest()
    return digest[:10]


def mask_account(account_number: str) -> str:
    """Return an account number masked for display, e.g. ``****42``."""
    return f"****{account_number[-2:]}" if len(account_number) > 2 else "****"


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
        return f"{int(self.lifted_at.timestamp())}|{self.raw_type}|{self.seq}"

    def to_store(self) -> dict[str, Any]:
        return {
            "t": int(self.lifted_at.timestamp()),
            "w": self.weight_kg,
            "type": self.raw_type,
            "veh": self.vehicle,
            "seq": self.seq,
        }

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> Collection:
        return cls(
            lifted_at=datetime.fromtimestamp(data["t"], tz=UTC),
            weight_kg=data.get("w"),
            raw_type=data["type"],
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
        return f"{int(self.at.timestamp())}|{self.type_code}|{self.amount}|{self.seq}"

    def to_store(self) -> dict[str, Any]:
        return {
            "t": int(self.at.timestamp()),
            "amount": self.amount,
            "method": self.method,
            "code": self.type_code,
            "desc": self.description,
            "seq": self.seq,
        }

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> Transaction:
        return cls(
            at=datetime.fromtimestamp(data["t"], tz=UTC),
            amount=data["amount"],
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
        return asdict(self) | {"at": int(self.at.timestamp())}

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> BalancePoint:
        return cls(datetime.fromtimestamp(data["at"], tz=UTC), data["balance"])


@dataclass(slots=True)
class InferredCharge:
    """A drop in balance not explained by a top-up between two observations."""

    at: datetime
    amount: float

    def to_store(self) -> dict[str, Any]:
        return {"at": int(self.at.timestamp()), "amount": self.amount}

    @classmethod
    def from_store(cls, data: dict[str, Any]) -> InferredCharge:
        return cls(datetime.fromtimestamp(data["at"], tz=UTC), data["amount"])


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
    balances: list[BalancePoint] = field(default_factory=list)
    charges: list[InferredCharge] = field(default_factory=list)
    last_success: datetime | None = None
