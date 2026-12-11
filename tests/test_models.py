"""Model helpers."""

from __future__ import annotations

import pytest

from custom_components.thorntons.models import (
    TransactionKind,
    WasteType,
    account_key,
    bin_size_litres,
    classify_transaction,
    mask_account,
    normalise_waste_type,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("240L Waste", WasteType.GENERAL),
        ("240L Recycling", WasteType.RECYCLING),
        ("140L Compost", WasteType.ORGANIC),
        ("Food Waste", WasteType.ORGANIC),
        ("Brown bin", WasteType.ORGANIC),
        ("Glass", WasteType.GLASS),
        ("General Refuse", WasteType.GENERAL),
        ("Mystery", WasteType.OTHER),
        ("", WasteType.OTHER),
        (None, WasteType.OTHER),
    ],
)
def test_normalise(raw, expected) -> None:
    assert normalise_waste_type(raw) is expected


def test_bin_size() -> None:
    assert bin_size_litres("240L Waste") == 240
    assert bin_size_litres("Compost") is None


def test_account_key_is_stable_and_hides_number() -> None:
    key = account_key("123456")
    assert key == account_key("123456")
    assert key != account_key("123457")
    assert "123456" not in key
    assert mask_account("123456") == "****56"
    assert mask_account("1") == "****"


@pytest.mark.parametrize(
    ("code", "description", "expected"),
    [
        ("5", "Front End Bill Payment", TransactionKind.TOP_UP),
        ("99", "Refund of overpayment", TransactionKind.REFUND),
        ("98", "Annual service charge", TransactionKind.SUBSCRIPTION),
        ("97", "Bin lift", TransactionKind.CHARGE),
        ("96", "Online payment", TransactionKind.TOP_UP),
        (None, "Something new", TransactionKind.OTHER),
    ],
)
def test_classify_transaction(code, description, expected) -> None:
    assert classify_transaction(code, description, 10.0) is expected
