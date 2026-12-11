"""Build small synthetic calendar PDFs shaped like the Thorntons one.

Each month is a 7-column grid of 27x19 cells. A day's cell is filled with
the colour for its collection (white otherwise) and the day number is
drawn on top, followed by a legend line, matching the real layout.
"""

from __future__ import annotations

import calendar
from datetime import date

COLOURS = {
    "black": (0.129, 0.129, 0.129),
    "green": (0.153, 0.529, 0.114),
    "brown": (0.369, 0.267, 0.055),
    "blue": (0.1, 0.3, 0.8),
    "pink": (0.95, 0.4, 0.7),
}

DEFAULT_LEGEND = (
    "Waste Collection Lift Dates (Black),Recycling Collection Lift Dates (Green),Compost Collection Lift Dates (Brown)"
)

CELL_W, CELL_H = 27, 19


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_calendar_pdf(
    months: list[tuple[int, int]],
    collections: dict[date, list[str]],
    legend: str | None = DEFAULT_LEGEND,
) -> bytes:
    """Return PDF bytes. ``collections`` maps a day to colour names; two
    colours on one day are drawn as a split cell."""
    ops: list[str] = []
    for index, (year, month) in enumerate(months):
        col, row = index % 3, index // 3
        ox, oy = 40 + col * 200, 780 - row * 170
        ops.append(f"BT /F1 12 Tf {ox + 40} {oy} Td ({_esc(f'{calendar.month_name[month]} {year}')}) Tj ET")
        ops.append(f"BT /F1 8 Tf {ox} {oy - 18} Td (Mo Tu We Th Fr Sa Su) Tj ET")
        first_weekday, days = calendar.monthrange(year, month)
        cells = []
        for day in range(1, days + 1):
            slot = first_weekday + day - 1
            x = ox + (slot % 7) * (CELL_W + 1)
            y = oy - 40 - (slot // 7) * (CELL_H + 1)
            colours = collections.get(date(year, month, day), [])
            if len(colours) <= 1:
                rgb = COLOURS[colours[0]] if colours else (1, 1, 1)
                ops.append(f"{rgb[0]} {rgb[1]} {rgb[2]} rg {x} {y} {CELL_W} {CELL_H} re f")
            else:
                ops.append(f"1 1 1 rg {x} {y} {CELL_W} {CELL_H} re f")
                part = CELL_W / len(colours)
                for i, name in enumerate(colours):
                    rgb = COLOURS[name]
                    ops.append(f"{rgb[0]} {rgb[1]} {rgb[2]} rg {x + i * part} {y} {part} {CELL_H} re f")
            cells.append((day, x, y))
        for day, x, y in cells:
            ops.append(f"0 0 0 rg BT /F1 9 Tf {x + 9} {y + 6} Td ({day}) Tj ET")
    if legend:
        ops.append(f"0 0 0 rg BT /F1 8 Tf 40 40 Td ({_esc(legend)}) Tj ET")
    content = "\n".join(ops).encode()

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 640 842] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)
