"""Calendar PDF parsing on synthetic PDFs (and the real one, if present locally)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from custom_components.thorntons.models import WasteType
from custom_components.thorntons.pdf_calendar import PdfCalendarError, parse_calendar_pdf

from .pdf_factory import build_calendar_pdf

G, R, C = WasteType.GENERAL, WasteType.RECYCLING, WasteType.ORGANIC


def _days(result) -> set[tuple[date, WasteType]]:
    return {(d.day, d.waste_type) for d in result.days}


def test_year_boundary_and_christmas_shift() -> None:
    collections = {
        date(2026, 12, 22): ["black"],
        date(2026, 12, 19): ["brown"],  # Saturday after Christmas week shift
        date(2026, 12, 29): ["green"],
        date(2027, 1, 2): ["brown"],
        date(2027, 1, 5): ["black"],
    }
    result = parse_calendar_pdf(build_calendar_pdf([(2026, 12), (2027, 1)], collections))
    assert result.months == [(2026, 12), (2027, 1)]
    assert _days(result) == {
        (date(2026, 12, 22), G),
        (date(2026, 12, 19), C),
        (date(2026, 12, 29), R),
        (date(2027, 1, 2), C),
        (date(2027, 1, 5), G),
    }
    assert result.warnings == []
    assert result.problems == []
    assert result.coverage == (date(2026, 12, 1), date(2027, 1, 31))
    assert result.first_day == date(2026, 12, 19)
    assert result.last_day == date(2027, 1, 5)


def test_two_collections_same_day() -> None:
    collections = {date(2027, 3, 2): ["black", "green"], date(2027, 3, 9): ["brown"]}
    result = parse_calendar_pdf(build_calendar_pdf([(2027, 3)], collections))
    assert _days(result) == {(date(2027, 3, 2), G), (date(2027, 3, 2), R), (date(2027, 3, 9), C)}


def test_leap_year_february() -> None:
    result = parse_calendar_pdf(build_calendar_pdf([(2028, 2)], {date(2028, 2, 29): ["green"]}))
    assert _days(result) == {(date(2028, 2, 29), R)}
    assert result.warnings == []


def test_twelve_months() -> None:
    months = [(2026, 12)] + [(2027, m) for m in range(1, 12)]
    collections = {date(y, m, 10): ["black"] for y, m in months}
    result = parse_calendar_pdf(build_calendar_pdf(months, collections))
    assert len(result.days) == 12
    assert len(result.months) == 12


def test_missing_legend_falls_back_with_warning() -> None:
    result = parse_calendar_pdf(build_calendar_pdf([(2027, 4)], {date(2027, 4, 6): ["green"]}, legend=None))
    assert _days(result) == {(date(2027, 4, 6), R)}
    assert any("legend" in w for w in result.warnings)


def test_legend_with_extra_type() -> None:
    legend = (
        "Waste Collection Lift Dates (Black),Recycling Collection Lift Dates (Green),Glass Collection Lift Dates (Blue)"
    )
    result = parse_calendar_pdf(build_calendar_pdf([(2027, 5)], {date(2027, 5, 4): ["blue"]}, legend=legend))
    assert _days(result) == {(date(2027, 5, 4), WasteType.GLASS)}


def test_unknown_colour_is_other_with_warning() -> None:
    result = parse_calendar_pdf(build_calendar_pdf([(2027, 6)], {date(2027, 6, 1): ["pink"]}))
    assert _days(result) == {(date(2027, 6, 1), WasteType.OTHER)}
    assert any("isn't in the legend" in w for w in result.problems)


def test_not_a_pdf() -> None:
    with pytest.raises(PdfCalendarError):
        parse_calendar_pdf(b"hello")


def test_pdf_without_months() -> None:
    pdf = build_calendar_pdf([], {})
    with pytest.raises(PdfCalendarError, match="month"):
        parse_calendar_pdf(pdf)


def test_pdf_with_no_collections() -> None:
    with pytest.raises(PdfCalendarError, match="coloured"):
        parse_calendar_pdf(build_calendar_pdf([(2027, 7)], {}))


REAL_PDF = Path(__file__).parent.parent / ".secrets" / "calendar.pdf"


@pytest.mark.skipif(not REAL_PDF.exists(), reason="real calendar PDF is local-only")
def test_real_calendar_pdf() -> None:
    result = parse_calendar_pdf(REAL_PDF.read_bytes())
    assert result.warnings == []
    assert result.problems == []
    assert len(result.months) == 12
    assert {d.waste_type for d in result.days} == {G, R, C}


def _patch(pdf: bytes, old: bytes, new: bytes) -> bytes:
    """Edit the content stream and fix its /Length so the PDF stays valid."""
    head, rest = pdf.split(b"stream\n", 1)
    body, tail = rest.split(b"\nendstream", 1)
    body = body.replace(old, new, 1)
    import re

    head = re.sub(rb"/Length \d+", b"/Length " + str(len(body)).encode(), head)
    return head + b"stream\n" + body + b"\nendstream" + tail


def test_missing_day_number_is_a_problem() -> None:
    """Codex #13: a damaged month must not silently replace a good calendar."""
    pdf = build_calendar_pdf([(2027, 3)], {date(2027, 3, 1): ["black"], date(2027, 3, 9): ["green"]})
    broken = _patch(pdf, b"(2) Tj", b"(x) Tj")
    result = parse_calendar_pdf(broken)
    assert any("March 2027" in p for p in result.problems)


def test_colour_space_change_resets_fill() -> None:
    """Codex #14: 'cs' resets the fill colour to black, which is a collection here."""
    pdf = build_calendar_pdf([(2027, 3)], {date(2027, 3, 9): ["green"]})
    # Replace day 2's white fill with: set colour space (=> initial black), then fill.
    white_day2 = b"1 1 1 rg"
    _, rest = pdf.split(b"stream\n", 1)
    body = rest.split(b"\nendstream", 1)[0]
    index = [i for i in range(len(body)) if body.startswith(white_day2, i)][1]
    patched_body = body[:index] + b"/DeviceRGB cs" + body[index + len(white_day2) :]
    patched = _patch(pdf, body, patched_body)
    result = parse_calendar_pdf(patched)
    assert (date(2027, 3, 2), G) in _days(result)


def test_pattern_fill_is_reported_not_guessed() -> None:
    pdf = build_calendar_pdf([(2027, 3)], {date(2027, 3, 9): ["green"]})
    patched = _patch(pdf, b"1 1 1 rg", b"/Pattern cs /P0 scn")
    result = parse_calendar_pdf(patched)
    assert any("colour format" in p for p in result.problems)


def test_oversized_file_rejected() -> None:
    with pytest.raises(PdfCalendarError, match="too large"):
        parse_calendar_pdf(b"%PDF-1.4" + b"0" * 6_000_000)


def test_unexpected_parser_errors_are_wrapped(monkeypatch) -> None:
    from custom_components.thorntons import pdf_calendar

    def boom(*_args, **_kwargs):
        raise RuntimeError("bad stream")

    monkeypatch.setattr(pdf_calendar, "_text_items", boom)
    with pytest.raises(PdfCalendarError, match="RuntimeError"):
        parse_calendar_pdf(build_calendar_pdf([(2027, 3)], {date(2027, 3, 9): ["green"]}))
