"""The Acme look for generated workbooks.

One place for the palette, the Calibri fonts, the approved logo, the brand bar
and the print setup, so every polished export wears the same brand. Colours are
openpyxl hex strings (no ``#``); the palette matches the app's ``app.css``.
"""
from __future__ import annotations

import io
import logging
import math
from functools import lru_cache
from pathlib import Path
from typing import Mapping, Sequence

from openpyxl.drawing.image import Image as XlsxImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string
from openpyxl.utils.units import pixels_to_EMU
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.pagebreak import Break
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

log = logging.getLogger("export.branding")

BLUE = "003DA5"            # Acme blue, the primary colour
BRIGHT_BLUE = "0072CE"
DARK_BLUE = "002A75"
RED = "E4002B"
INK = "0F172A"
MUTED = "556069"
TINT = "EAF1FB"           # pale blue for totals and cards
ZEBRA = "F5F8FC"
GRID = "D5DDE8"
AMBER = "C47100"
AMBER_TINT = "FFF4E0"
RED_TINT = "FDECEC"
RED_TEXT = "941B25"
GREEN = "15803D"
GREEN_TINT = "E8F5EC"
WHITE = "FFFFFF"

FONT_NAME = "Calibri"
LOGO_PATH = Path(__file__).resolve().parent / "assets" / "acme-logo.png"

NUMBER_FORMAT = "#,##0"
DECIMAL_FORMAT = "#,##0.0"
PERCENT_FORMAT = "0%"
STAMP_FORMAT = "mm/dd/yyyy hh:mm"

HAIRLINE = Side(style="thin", color=GRID)
WHITE_RULE = Side(style="thin", color=WHITE)


@lru_cache(maxsize=None)
def font(size: float = 10, *, bold: bool = False, italic: bool = False, color: str = INK) -> Font:
    return Font(name=FONT_NAME, size=size, bold=bold, italic=italic, color=color)


@lru_cache(maxsize=None)
def fill(color: str) -> PatternFill:
    return PatternFill("solid", fgColor=color)


def zebra(index: int) -> PatternFill | None:
    """Alternate shading by group (a load, a route block): odd groups are tinted."""
    return fill(ZEBRA) if index % 2 else None


def body_border() -> Border:
    return Border(bottom=HAIRLINE)


def style_header(cell, *, color: str = BLUE, bottom: str = BRIGHT_BLUE) -> None:
    """Table header cell: white bold on a solid fill, white separators, a rule below.
    A white rule on top keeps the header apart from the brand bar above it."""
    cell.fill = fill(color)
    cell.font = font(10, bold=True, color=WHITE)
    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    cell.border = Border(
        left=WHITE_RULE, right=WHITE_RULE, top=Side(style="medium", color=WHITE),
        bottom=Side(style="medium", color=bottom),
    )


def span(ws: Worksheet, reference: str):
    """Every cell of ``reference`` (``F7:L7`` or ``B2``), merged cells included."""
    cells = ws[reference]
    if not isinstance(cells, tuple):
        return [cells]
    return [cell for row in cells for cell in (row if isinstance(row, tuple) else (row,))]


def status_chip(ws: Worksheet, reference: str, release_ready: bool, text: str) -> None:
    """A merged, filled badge: green when the plan can be released, amber for a draft."""
    if ":" in reference:
        ws.merge_cells(reference)
    color = GREEN if release_ready else AMBER
    for cell in span(ws, reference):
        cell.fill = fill(color)
        cell.border = Border(left=WHITE_RULE, right=WHITE_RULE, top=WHITE_RULE, bottom=WHITE_RULE)
    head = span(ws, reference)[0]
    head.value = text
    head.font = font(10, bold=True, color=WHITE)
    head.alignment = Alignment(horizontal="center", vertical="center")


def set_widths(ws: Worksheet, widths: Mapping[str, float], hidden: Sequence[str] = ()) -> None:
    for letter, width in widths.items():
        ws.column_dimensions[letter].width = width
    for letter in hidden:
        ws.column_dimensions[letter].hidden = True


def column_px(ws: Worksheet, column: int) -> float:
    """Pixel width of a column at 100% zoom: a width unit is 7 px, padding included."""
    dimension = ws.column_dimensions.get(get_column_letter(column))
    width = 8.43 if dimension is None or dimension.width is None else dimension.width
    if dimension is not None and dimension.hidden:
        return 0.0
    return max(width, 0.0) * 7


def range_px(ws: Worksheet, first_col: int, last_col: int) -> float:
    return sum(column_px(ws, column) for column in range(first_col, last_col + 1))


# --------------------------------------------------------------------------- #
# Logo and brand bar
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=1)
def logo_png() -> bytes | None:
    try:
        return LOGO_PATH.read_bytes()
    except OSError as exc:
        log.warning("Acme logo missing at %s: %s", LOGO_PATH, exc)
        return None


def add_logo(
    ws: Worksheet, anchor: str = "A1", height_px: int = 66, offset_px: tuple[int, int] = (6, 3),
) -> XlsxImage | None:
    """Place the approved logo at ``anchor``, ``height_px`` tall on screen.

    The 480 px asset is embedded as is and drawn smaller, so it stays sharp when
    zoomed in. Each call builds a fresh image: openpyxl cannot share one.
    """
    data = logo_png()
    if data is None:
        return None
    try:
        image = XlsxImage(io.BytesIO(data))
    except Exception as exc:  # Pillow missing or an unreadable asset: the workbook still builds
        log.warning("could not embed the Acme logo: %s", exc)
        return None
    width_px = round(height_px * image.width / image.height)
    image.width, image.height = width_px, height_px
    letters, row = coordinate_from_string(anchor)
    image.anchor = OneCellAnchor(
        _from=AnchorMarker(
            col=column_index_from_string(letters) - 1, colOff=pixels_to_EMU(offset_px[0]),
            row=row - 1, rowOff=pixels_to_EMU(offset_px[1]),
        ),
        ext=XDRPositiveSize2D(pixels_to_EMU(width_px), pixels_to_EMU(height_px)),
    )
    ws.add_image(image)
    return image


def brand_bar(ws: Worksheet, row: int, first_col: int, last_col: int, height_pt: float = 5.0) -> None:
    """A thin rule echoing the app's brand bar: blue for the first 60% of the
    width, bright blue for the next 25% and red for the last 15%. Set the column
    widths first, so the segments follow what is visible."""
    ws.row_dimensions[row].height = height_pt
    columns = list(range(first_col, last_col + 1))
    widths = [column_px(ws, column) for column in columns]
    total = sum(widths) or 1.0
    seen = 0.0
    for column, width in zip(columns, widths):
        centre = (seen + width / 2) / total
        seen += width
        color = BLUE if centre < 0.60 else BRIGHT_BLUE if centre < 0.85 else RED
        ws.cell(row=row, column=column).fill = fill(color)


# --------------------------------------------------------------------------- #
# Sizing wrapped text (Excel does not autofit merged cells)
# --------------------------------------------------------------------------- #

# Calibri advance widths in em, for the characters a routing report holds.
_EM = {
    " ": .226, "!": .326, '"': .401, "#": .498, "$": .507, "%": .715, "&": .682, "'": .221,
    "(": .303, ")": .303, "*": .498, "+": .498, ",": .250, "-": .306, ".": .252, "/": .386,
    ":": .268, ";": .268, "<": .498, "=": .498, ">": .498, "?": .463, "@": .894, "[": .325,
    "\\": .386, "]": .325, "_": .498, "|": .460, "·": .252, "—": .905, "–": .498,
    "A": .579, "B": .544, "C": .533, "D": .615, "E": .488, "F": .459, "G": .631, "H": .623,
    "I": .252, "J": .319, "K": .520, "L": .420, "M": .855, "N": .646, "O": .662, "P": .517,
    "Q": .673, "R": .543, "S": .459, "T": .487, "U": .642, "V": .567, "W": .890, "X": .519,
    "Y": .487, "Z": .468,
    "a": .479, "b": .525, "c": .423, "d": .525, "e": .498, "f": .305, "g": .471, "h": .525,
    "i": .229, "j": .239, "k": .455, "l": .229, "m": .799, "n": .525, "o": .527, "p": .525,
    "q": .525, "r": .349, "s": .391, "t": .335, "u": .525, "v": .452, "w": .715, "x": .433,
    "y": .453, "z": .395,
}
_DIGIT_EM = .507
# Hinting and bold faces run a little wider than the font's nominal advances.
_SAFETY = 1.06
_BOLD = 1.05


def text_px(text: str, size: float = 10, bold: bool = False) -> float:
    """Width of ``text`` at 100% zoom, on the generous side."""
    em = sum(_DIGIT_EM if char.isdigit() else _EM.get(char, .52) for char in text)
    return em * size * 96 / 72 * _SAFETY * (_BOLD if bold else 1.0)


def text_lines(text: str, width_px: float, size: float = 10, bold: bool = False) -> int:
    """How many lines ``text`` takes when it wraps inside ``width_px`` pixels."""
    available = max(width_px - 8, 1.0)
    space = text_px(" ", size, bold)
    total = 0
    for paragraph in str(text).split("\n"):
        lines, used = 1, 0.0
        for word in paragraph.split(" "):
            width = text_px(word, size, bold)
            gap = space if used else 0.0
            if used + gap + width <= available:
                used += gap + width
            elif width <= available:
                lines += 1
                used = width
            else:  # a word wider than the cell breaks mid-word
                combined = used + gap + width
                extra = math.ceil(combined / available) - 1
                lines += extra
                used = combined - extra * available
        total += lines
    return total


def row_height(lines: int, size: float = 10, minimum: float = 20.0) -> float:
    return max(minimum, round(lines * size * 1.35 + 6, 1))


def row_points(ws: Worksheet, row: int) -> float:
    dimension = ws.row_dimensions.get(row)
    height = dimension.height if dimension is not None else None
    return height if height is not None else float(ws.sheet_format.defaultRowHeight or 15)


def page_breaks(
    ws: Worksheet, groups: Sequence[tuple[int, int]], *, last_col: int, start_used: float = 0.0,
    repeat_height: float = 0.0,
) -> None:
    """Break pages between groups of rows (a route's block) so none straddles two pages.

    ``groups`` are (first row, last row) in sheet order. ``start_used`` is the
    height of the rows above the first group on the first page, ``repeat_height``
    that of the print-title rows every later page starts with. The page is
    estimated from the sheet's width and Letter landscape fit to one page wide,
    with a little room to spare, so a manual break always falls before Excel's own.
    """
    margin = 0.4
    width_pt = range_px(ws, 1, last_col) * 0.75
    scale = min(1.0, math.floor((11 - 2 * margin) * 72 / width_pt * 100) / 100) if width_pt else 1.0
    capacity = (8.5 - 2 * margin) * 72 / scale * 0.96
    used = start_used
    for first, last in groups:
        height = sum(row_points(ws, row) for row in range(first, last + 1))
        if used > repeat_height and used + height > capacity:
            ws.row_breaks.append(Break(id=first - 1))
            used = repeat_height
        used += height


# --------------------------------------------------------------------------- #
# Sheet furniture and printing
# --------------------------------------------------------------------------- #

def prepare_sheet(ws: Worksheet, tab_color: str, freeze: str | None = None) -> None:
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 100
    ws.sheet_properties.tabColor = tab_color
    if freeze:
        ws.freeze_panes = freeze


def page_setup(
    ws: Worksheet, *, title: str, status: str, generated: str, last_col: int, last_row: int,
    header_row: int | None = None,
) -> None:
    """Letter landscape, one page wide, header row repeated, a branded header and footer."""
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_LETTER
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_margins = PageMargins(left=0.4, right=0.4, top=0.4, bottom=0.4, header=0.2, footer=0.2)
    ws.print_options.horizontalCentered = True
    ws.print_area = f"A1:{get_column_letter(last_col)}{last_row}"
    if header_row:
        ws.print_title_rows = f"{header_row}:{header_row}"
    for part, text in (
        (ws.oddHeader.left, "Agentic Fleet Routing"),
        (ws.oddHeader.center, title),
        (ws.oddHeader.right, "Page &P of &N"),
        (ws.oddFooter.left, f"Copilot plan - {status}"),
        (ws.oddFooter.right, f"Generated {generated}"),
    ):
        part.text = text
        part.font = f"{FONT_NAME},Regular"
        part.size = 8
        part.color = MUTED
