"""Deterministic parser for the Thorntons annual collection calendar PDF.

The PDF from the customer website draws a month grid per month. Each
day is a text number sitting on a filled rectangle; the rectangle's fill
colour says which bin goes out that day (white = no collection). A legend
line names the colours, e.g. "Recycling Collection Lift Dates (Green)".

The parser reads the page's drawing operators directly with pypdf (BSD
licence, pure Python). No OCR, rendering or network access is involved.
No Home Assistant imports here.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date
import io
import math
import re

from pypdf import PdfReader
from pypdf.generic import ContentStream

from .models import CollectionDay, WasteType, normalise_waste_type

MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTH_HEADER = re.compile(rf"\b({'|'.join(MONTHS)})\s+(\d{{4}})\b", re.I)
_LEGEND = re.compile(
    r"([A-Za-z][A-Za-z &/-]*?)\s*(?:Collection)?\s*(?:Lift)?\s*(?:Dates?)?\s*\(\s*([A-Za-z ]+?)\s*\)",
    re.I,
)

# Reference colours for legend names. Matching is nearest-colour, so the
# exact shades Thorntons uses don't matter as long as the names are right.
NAMED_COLOURS: dict[str, tuple[float, float, float]] = {
    "black": (0.12, 0.12, 0.12),
    "grey": (0.5, 0.5, 0.5),
    "gray": (0.5, 0.5, 0.5),
    "green": (0.15, 0.53, 0.12),
    "brown": (0.37, 0.27, 0.06),
    "blue": (0.1, 0.3, 0.8),
    "purple": (0.5, 0.2, 0.6),
    "red": (0.8, 0.1, 0.1),
    "yellow": (0.95, 0.85, 0.1),
    "orange": (0.95, 0.55, 0.1),
}

# Used when a PDF has no legend line.
DEFAULT_LEGEND: dict[str, WasteType] = {
    "black": WasteType.GENERAL,
    "green": WasteType.RECYCLING,
    "brown": WasteType.ORGANIC,
}

MAX_COLOUR_DISTANCE = 0.35
BACKGROUND_THRESHOLD = 0.85


class PdfCalendarError(ValueError):
    """The PDF couldn't be read as a collection calendar."""


@dataclass(slots=True)
class CalendarParseResult:
    days: list[CollectionDay]
    months: list[tuple[int, int]]
    legend: dict[str, WasteType]
    warnings: list[str] = field(default_factory=list)

    @property
    def first_day(self) -> date | None:
        return min((d.day for d in self.days), default=None)

    @property
    def last_day(self) -> date | None:
        return max((d.day for d in self.days), default=None)


Matrix = tuple[float, float, float, float, float, float]
_IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mul(m: Matrix, n: Matrix) -> Matrix:
    """Return m * n (PDF row-vector convention: apply m first, then n)."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (
        a * a2 + b * c2,
        a * b2 + b * d2,
        c * a2 + d * c2,
        c * b2 + d * d2,
        e * a2 + f * c2 + e2,
        e * b2 + f * d2 + f2,
    )


def _apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


@dataclass(frozen=True, slots=True)
class _Rect:
    x0: float
    y0: float
    x1: float
    y1: float
    colour: tuple[float, float, float]

    @property
    def centre(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2)

    @property
    def area(self) -> float:
        return (self.x1 - self.x0) * (self.y1 - self.y0)

    def contains(self, x: float, y: float, pad: float = 0.0) -> bool:
        return self.x0 - pad <= x <= self.x1 + pad and self.y0 - pad <= y <= self.y1 + pad

    @property
    def is_background(self) -> bool:
        return min(self.colour) >= BACKGROUND_THRESHOLD


@dataclass(frozen=True, slots=True)
class _Text:
    text: str
    x: float
    y: float
    size: float


def _to_rgb(operands: list[float]) -> tuple[float, float, float] | None:
    if len(operands) == 1:
        g = operands[0]
        return (g, g, g)
    if len(operands) == 3:
        return (operands[0], operands[1], operands[2])
    if len(operands) == 4:
        c, m, y, k = operands
        return ((1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k))
    return None


def _numbers(args: list) -> list[float]:
    out = []
    for arg in args:
        try:
            out.append(float(arg))
        except (TypeError, ValueError):
            continue
    return out


def _filled_rects(reader: PdfReader, page) -> list[_Rect]:
    """Collect every filled rectangle on the page in page coordinates."""
    contents = page.get_contents()
    if contents is None:
        return []
    ops = ContentStream(contents, reader).operations
    ctm: Matrix = _IDENTITY
    stack: list[tuple[Matrix, tuple[float, float, float]]] = []
    fill = (0.0, 0.0, 0.0)
    pending: list[tuple[float, float, float, float]] = []
    rects: list[_Rect] = []
    for args, op in ops:
        if op == b"q":
            stack.append((ctm, fill))
        elif op == b"Q":
            if stack:
                ctm, fill = stack.pop()
        elif op == b"cm":
            nums = _numbers(args)
            if len(nums) == 6:
                ctm = _mul(tuple(nums), ctm)  # type: ignore[arg-type]
        elif op in (b"rg", b"g", b"k", b"sc", b"scn"):
            if (rgb := _to_rgb(_numbers(args))) is not None:
                fill = rgb
        elif op == b"re":
            nums = _numbers(args)
            if len(nums) == 4:
                x, y, w, h = nums
                pts = [_apply(ctm, px, py) for px, py in ((x, y), (x + w, y), (x, y + h), (x + w, y + h))]
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                pending.append((min(xs), min(ys), max(xs), max(ys)))
        elif op in (b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"):
            rects.extend(_Rect(*box, colour=fill) for box in pending)
            pending = []
        elif op in (b"n", b"S", b"s"):
            pending = []
    return rects


def _text_items(page) -> list[_Text]:
    items: list[_Text] = []

    def visitor(text, cm, tm, font_dict, font_size):
        if not text or not text.strip():
            return
        x, y = _apply(tuple(cm), tm[4], tm[5])  # type: ignore[arg-type]
        scale = math.hypot(cm[0], cm[1]) * math.hypot(tm[0], tm[1])
        items.append(_Text(text, x, y, (font_size or 10) * scale))

    page.extract_text(visitor_text=visitor)
    return items


def _parse_legend(texts: list[_Text]) -> dict[str, WasteType]:
    joined = " ".join(t.text.strip() for t in texts if not _MONTH_HEADER.search(t.text))
    legend: dict[str, WasteType] = {}
    for raw_label, raw_colour in _LEGEND.findall(joined):
        colour = raw_colour.strip().lower()
        if colour not in NAMED_COLOURS:
            continue
        label = raw_label.strip(" ,;")
        # A label like "Waste" alone is general waste; normalise_waste_type
        # handles "Recycling", "Compost", "Glass" and friends.
        legend[colour] = normalise_waste_type(label)
    return legend


def _distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.dist(a, b)


def _classify(colour: tuple[float, float, float], legend: dict[str, WasteType]) -> tuple[WasteType, float]:
    best_type = WasteType.OTHER
    best = math.inf
    for name, waste_type in legend.items():
        dist = _distance(colour, NAMED_COLOURS[name])
        if dist < best:
            best, best_type = dist, waste_type
    return best_type, best


def _assign_days(texts: list[_Text], warnings: list[str]) -> tuple[list[tuple[date, _Text]], list[tuple[int, int]]]:
    """Pair day numbers with dates using the month headers.

    Text is emitted month by month: the header, the weekday names, then
    the day numbers 1..N in order. We follow that sequence and check it.
    """
    days: list[tuple[date, _Text]] = []
    months: list[tuple[int, int]] = []
    current: tuple[int, int] | None = None
    expected = 1
    for item in texts:
        if match := _MONTH_HEADER.search(item.text):
            if current and expected - 1 != calendar.monthrange(*current)[1]:
                warnings.append(f"{calendar.month_name[current[1]]} {current[0]}: found {expected - 1} day numbers")
            current = (int(match.group(2)), MONTHS[match.group(1).lower()])
            months.append(current)
            expected = 1
            continue
        if current is None:
            continue
        token = item.text.strip()
        if not token.isdigit():
            continue
        number = int(token)
        if number != expected:
            continue
        if number > calendar.monthrange(*current)[1]:
            continue
        days.append((date(current[0], current[1], number), item))
        expected += 1
    if current and expected - 1 != calendar.monthrange(*current)[1]:
        warnings.append(f"{calendar.month_name[current[1]]} {current[0]}: found {expected - 1} day numbers")
    return days, months


def _glyph_centre(text: _Text) -> tuple[float, float]:
    """Approximate centre of a day number from its baseline origin."""
    width = len(text.text.strip()) * text.size * 0.55
    return text.x + width / 2, text.y + text.size * 0.35


def _cell_size(day_texts: list[tuple[date, _Text]], rects: list[_Rect]) -> tuple[float, float] | None:
    """Typical calendar cell size: the median of the smallest rects around day numbers."""
    widths: list[float] = []
    heights: list[float] = []
    for _, text in day_texts:
        gx, gy = _glyph_centre(text)
        containing = [r for r in rects if r.contains(gx, gy, pad=1.0)]
        if containing:
            cell = min(containing, key=lambda r: r.area)
            widths.append(cell.x1 - cell.x0)
            heights.append(cell.y1 - cell.y0)
    if not widths:
        return None
    widths.sort()
    heights.sort()
    return widths[len(widths) // 2], heights[len(heights) // 2]


def _marks_for(text: _Text, coloured: list[_Rect], size: tuple[float, float]) -> list[_Rect]:
    """Coloured rects belonging to a day: those centred within one cell of its number.

    Working from a cell-sized box around the number (rather than the rect
    drawn behind it) also catches a cell split into two coloured halves for
    two collections on the same day.
    """
    gx, gy = _glyph_centre(text)
    half_w, half_h = size[0] / 2, size[1] / 2
    return [r for r in coloured if abs(r.centre[0] - gx) <= half_w and abs(r.centre[1] - gy) <= half_h]


def parse_calendar_pdf(data: bytes) -> CalendarParseResult:
    """Parse a Thorntons collection calendar PDF into collection days."""
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = list(reader.pages)
    except Exception as err:  # pypdf raises a variety of errors on bad input
        raise PdfCalendarError(f"Not a readable PDF: {err}") from err
    if not pages:
        raise PdfCalendarError("The PDF has no pages")

    warnings: list[str] = []
    found: set[CollectionDay] = set()
    all_months: list[tuple[int, int]] = []
    legend: dict[str, WasteType] = {}
    unknown_colours: set[tuple[float, float, float]] = set()

    page_data = []
    for page in pages:
        texts = _text_items(page)
        legend.update(_parse_legend(texts))
        page_data.append((page, texts))
    if not legend:
        warnings.append("No colour legend found; assuming black = waste, green = recycling, brown = compost")
        legend = dict(DEFAULT_LEGEND)

    for page, texts in page_data:
        rects = _filled_rects(reader, page)
        day_texts, months = _assign_days(texts, warnings)
        all_months.extend(months)
        coloured = [r for r in rects if not r.is_background]
        size = _cell_size(day_texts, rects)
        if size is None:
            warnings.append("No calendar cells found behind the day numbers")
            continue
        for day, text in day_texts:
            marks = _marks_for(text, coloured, size)
            for mark in marks:
                waste_type, dist = _classify(mark.colour, legend)
                if dist > MAX_COLOUR_DISTANCE:
                    unknown_colours.add(tuple(round(c, 2) for c in mark.colour))  # type: ignore[arg-type]
                    waste_type = WasteType.OTHER
                found.add(CollectionDay(day, waste_type, "pdf"))

    if not all_months:
        raise PdfCalendarError("No month headings (e.g. 'January 2027') found in the PDF")
    if not found:
        raise PdfCalendarError("No coloured collection days found in the PDF")
    for colour in sorted(unknown_colours):
        warnings.append(f"Colour {colour} isn't in the legend; those days are marked 'Other'")

    return CalendarParseResult(
        days=sorted(found, key=lambda d: (d.day, list(WasteType).index(d.waste_type))),
        months=all_months,
        legend=legend,
        warnings=warnings,
    )


def legend_colour_for(waste_type: WasteType) -> str:
    """Display colour used in the dashboard for a waste type."""
    return {
        WasteType.GENERAL: "#212121",
        WasteType.RECYCLING: "#27871d",
        WasteType.ORGANIC: "#5e440e",
        WasteType.GLASS: "#1e4fd0",
    }.get(waste_type, "#757575")


__all__ = ["CalendarParseResult", "PdfCalendarError", "normalise_waste_type", "parse_calendar_pdf"]
