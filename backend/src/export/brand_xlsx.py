"""The Acme look for the dispatcher workbooks: manifest, exceptions and schedules.

``branding`` holds what every polished export shares (palette, Calibri fonts, the
approved logo, the brand bar). This module adds what these older workbooks need on
top of it, all of it styling: a masthead that works without inserting a row (the
logo floats at the top left, or top right, and the title lines are indented past
it), table, key value and severity styling, column widths and row heights fitted
to the content, print setup, and one styler per sheet layout (``style_*``).
``save`` finishes the file: it quiets Excel's green "number stored as text"
corners and stores each picture once, so the logo on fifty route sheets is one
file. Nothing here writes, moves or deletes a cell value or a formula, so the
tests and the customer tooling that read these workbooks by position keep working.

Styled-but-empty cells are kept inside the rectangle a sheet already occupies: a
reader that walks ``max_row`` / ``max_column`` sees the same sheet as before.
Pictures float, so they may sit anywhere.
"""
from __future__ import annotations

import hashlib
import io
import logging
import math
import zipfile
from dataclasses import dataclass
from datetime import datetime, time
from functools import lru_cache
from typing import Callable, Iterable, Mapping, Sequence

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XlsxImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
from openpyxl.drawing.xdr import XDRPositiveSize2D
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string
from openpyxl.utils.units import pixels_to_EMU
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.properties import PageSetupProperties
from openpyxl.worksheet.worksheet import Worksheet

from . import branding as brand

log = logging.getLogger("export.brand_xlsx")

PRODUCT = "Agentic Fleet Routing"
CREATOR = "Agentic Fleet Routing - Copilot plan"

# --------------------------------------------------------------------------- #
# Fonts, alignment and number formats
# --------------------------------------------------------------------------- #

TITLE = brand.font(20, bold=True, color=brand.BLUE)
SUBTITLE = brand.font(11, color=brand.MUTED)
LINE = brand.font(9, color=brand.MUTED)
LINE_INK = brand.font(10, color=brand.INK)
LABEL = brand.font(10, color=brand.MUTED)
VALUE = brand.font(10, bold=True)
BODY = brand.font(10)
BOLD = brand.font(10, bold=True)
NOTE = brand.font(9, italic=True, color=brand.MUTED)
SECTION = brand.font(12, bold=True, color=brand.DARK_BLUE)

NUMBER = "#,##0"
ONE_DECIMAL = "#,##0.0"
HOURS = "0.0"
HOURS_2 = "0.00"
USD = "$#,##0"
PERCENT = "0%"
CLOCK = "h:mm AM/PM"

BODY_HEIGHT = 20.0
HEADER_HEIGHT = 30.0
# A filter button takes about 17 px at the right of a header cell: leave room for it.
FILTER_PAD = 38.0
# Excel indents text by about 9 px a level at 100% zoom, whatever the font size.
INDENT_PX = 9.2


@lru_cache(maxsize=None)
def align(
    horizontal: str = "left", *, wrap: bool = False, indent: int = 0, vertical: str = "center",
) -> Alignment:
    return Alignment(horizontal=horizontal, vertical=vertical, wrap_text=wrap, indent=indent)


@dataclass(frozen=True)
class Col:
    """How one column of a table looks: its alignment, number format and font.

    ``min_width`` and ``max_width`` bound the width, in Excel column units, that
    ``fit_columns`` may choose. A wrapped column grows to its longest value, up to
    ``max_width``; past that its text wraps and the rows grow taller.
    """

    align: str = "left"
    fmt: str | None = None
    wrap: bool = False
    bold: bool = False
    color: str = brand.INK
    size: float = 10
    indent: int = 1
    min_width: float = 6.0
    max_width: float = 90.0

    def font(self) -> Font:
        return brand.font(self.size, bold=self.bold, color=self.color)

    def alignment(self) -> Alignment:
        # Centred text carries no indent; a figure keeps its indent off the right edge.
        return align(self.align, wrap=self.wrap, indent=0 if self.align == "center" else self.indent)


# --------------------------------------------------------------------------- #
# What a value looks like on the sheet (for sizing columns)
# --------------------------------------------------------------------------- #

def shown(value, fmt: str | None = None) -> str:
    if value is None:
        return ""
    if isinstance(value, time):
        return "12:00 AM"
    if isinstance(value, datetime):
        return "00/00/0000 00:00"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        if fmt == USD:
            return f"${value:,.0f}"
        if fmt == NUMBER:
            return f"{value:,.0f}"
        if fmt == ONE_DECIMAL:
            return f"{value:,.1f}"
        if fmt == HOURS:
            return f"{value:.1f}"
        if fmt == HOURS_2:
            return f"{value:.2f}"
        if fmt == PERCENT:
            return f"{value * 100:.0f}%"
        return f"{value:g}"
    return str(value)


def px_to_width(px: float) -> float:
    """Excel column width for ``px`` pixels of content, with the cell padding."""
    return round(px / 7 + 1.4, 1)


# --------------------------------------------------------------------------- #
# Logo
# --------------------------------------------------------------------------- #

LOGO_HEIGHT = 66          # px on screen, as in the Routed trips workbook
LOGO_MARGIN = (6, 4)      # px from the left (or right) and the top of the sheet


@lru_cache(maxsize=1)
def logo_ratio() -> float:
    """Width over height of the approved logo."""
    try:
        image = XlsxImage(io.BytesIO(brand.logo_png()))
        return image.width / image.height
    except Exception:  # no Pillow, or no asset: the workbooks still build, without a logo
        return 480 / 356


def logo_indent(
    height_px: int = LOGO_HEIGHT, offset_px: int = LOGO_MARGIN[0], gap_px: int = 12,
) -> int:
    """Indent levels that start text just right of a logo ``height_px`` tall."""
    return math.ceil((round(height_px * logo_ratio()) + offset_px + gap_px) / INDENT_PX)


def column_at(ws: Worksheet, x_px: float, last_col: int) -> tuple[int, float]:
    """The column that holds ``x_px`` from the sheet's left edge, and how far into it."""
    seen = 0.0
    for column in range(1, last_col + 1):
        width = brand.column_px(ws, column)
        if x_px < seen + width or column == last_col:
            return column, max(x_px - seen, 0.0)
        seen += width
    return 1, 0.0


def add_logo(
    ws: Worksheet, *, side: str = "left", last_col: int = 1, height_px: int = LOGO_HEIGHT,
    margin_px: tuple[int, int] = LOGO_MARGIN,
) -> XlsxImage | None:
    """Float the approved logo over the top ``side`` corner, ``height_px`` tall, aspect kept.

    The 480 px asset is embedded as is and drawn smaller, so it stays sharp when
    zoomed or printed. ``last_col`` is the sheet's last column, which the right
    corner needs: set the column widths first.
    """
    width_px = round(height_px * logo_ratio())
    column, dx = 1, float(margin_px[0])
    if side == "right":
        column, dx = column_at(ws, brand.range_px(ws, 1, last_col) - width_px - margin_px[0], last_col)
    return brand.add_logo(
        ws, f"{get_column_letter(column)}1", height_px, offset_px=(round(dx), margin_px[1]),
    )


def nudge_image(image, dx_px: int, dy_px: int) -> None:
    """Move a picture that ``ws.add_image(image, "C4")`` anchored flush to its cell."""
    anchor = image.anchor
    if isinstance(anchor, str):
        letters, row = coordinate_from_string(anchor)
        anchor = OneCellAnchor(
            _from=AnchorMarker(col=column_index_from_string(letters) - 1, row=row - 1),
            ext=XDRPositiveSize2D(pixels_to_EMU(image.width), pixels_to_EMU(image.height)),
        )
        image.anchor = anchor
    marker = getattr(anchor, "_from", None)
    if marker is not None:
        marker.colOff += pixels_to_EMU(dx_px)
        marker.rowOff += pixels_to_EMU(dy_px)


# --------------------------------------------------------------------------- #
# Masthead and brand bar
# --------------------------------------------------------------------------- #

def masthead(
    ws: Worksheet, lines: Mapping[int, tuple[Font, float]], *, side: str = "left",
    last_col: int = 1, height_px: int = LOGO_HEIGHT,
) -> int:
    """Style the title lines (text in column A, rows given as {row: (font, height)})
    and float the logo over the top corner. At the left the text is indented past
    the logo, so no row is inserted and no value moves; at the right the logo sits
    over empty cells. Returns the indent used."""
    indent = logo_indent(height_px) if side == "left" else 1
    for row, (font, height) in lines.items():
        cell = ws.cell(row=row, column=1)
        cell.font = font
        cell.alignment = align("left", indent=indent)
        ws.row_dimensions[row].height = height
    add_logo(ws, side=side, last_col=last_col, height_px=height_px)
    return indent


def bar_colors(ws: Worksheet, first_col: int, last_col: int) -> list[tuple[int, str]]:
    """Blue for the first 60% of the width, bright blue to 85%, red after: the
    app's brand bar, segmented by the columns."""
    widths = [brand.column_px(ws, column) for column in range(first_col, last_col + 1)]
    total = sum(widths) or 1.0
    seen = 0.0
    out = []
    for offset, width in enumerate(widths):
        centre = (seen + width / 2) / total
        seen += width
        color = brand.BLUE if centre < 0.60 else brand.BRIGHT_BLUE if centre < 0.85 else brand.RED
        out.append((first_col + offset, color))
    return out


def bar_row(ws: Worksheet, row: int, first_col: int, last_col: int, height_pt: float = 5.0) -> None:
    """The brand bar on an empty row (set the column widths first)."""
    ws.row_dimensions[row].height = height_pt
    for column, color in bar_colors(ws, first_col, last_col):
        ws.cell(row=row, column=column).fill = brand.fill(color)


def bar_edge(
    ws: Worksheet, row: int, first_col: int, last_col: int, *, edge: str = "bottom",
    style: str = "thick",
) -> None:
    """The brand bar as the edge of a row that holds content already: a thick
    border in the three brand colours. Keeps whatever else the cells carry."""
    for column, color in bar_colors(ws, first_col, last_col):
        cell = ws.cell(row=row, column=column)
        old = cell.border
        side = Side(style=style, color=color)
        cell.border = Border(
            left=old.left, right=old.right,
            top=side if edge == "top" else old.top,
            bottom=side if edge == "bottom" else old.bottom,
        )


@lru_cache(maxsize=8)
def bar_png(width_px: int, height_px: int) -> bytes:
    """The brand bar as a picture: blue, bright blue, red in the app's 60/25/15 split."""
    from PIL import Image

    image = Image.new("RGB", (width_px, height_px), "#" + brand.RED)
    for start, stop, color in ((0.0, 0.60, brand.BLUE), (0.60, 0.85, brand.BRIGHT_BLUE)):
        box = Image.new("RGB", (round(width_px * (stop - start)), height_px), "#" + color)
        image.paste(box, (round(width_px * start), 0))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def bar_image(ws: Worksheet, anchor: str, width_px: int, height_px: int = 6) -> None:
    """The brand bar floating at ``anchor``, for a sheet whose cells cannot carry it
    (a sheet one column wide has no room for three colours)."""
    try:
        picture = XlsxImage(io.BytesIO(bar_png(width_px, height_px)))
    except Exception as exc:  # no Pillow: the sheet is plainer, not broken
        log.warning("could not draw the brand bar: %s", exc)
        return
    picture.width, picture.height = width_px, height_px
    letters, row = coordinate_from_string(anchor)
    picture.anchor = OneCellAnchor(
        _from=AnchorMarker(col=column_index_from_string(letters) - 1, row=row - 1),
        ext=XDRPositiveSize2D(pixels_to_EMU(width_px), pixels_to_EMU(height_px)),
    )
    ws.add_image(picture)


def section_title(
    ws: Worksheet, row: int, first_col: int, last_col: int, *, font: Font = SECTION,
    rule: str = brand.BRIGHT_BLUE, height: float = 26.0,
) -> None:
    """A section label (the cell already holds its text) with a rule under it."""
    ws.row_dimensions[row].height = height
    head = ws.cell(row=row, column=first_col)
    head.font = font
    for column in range(first_col, last_col + 1):
        cell = ws.cell(row=row, column=column)
        cell.alignment = align("left", indent=1 if column == first_col else 0, vertical="bottom")
        cell.border = Border(bottom=Side(style="medium", color=rule))


# --------------------------------------------------------------------------- #
# Tables
# --------------------------------------------------------------------------- #

def header_cells(
    ws: Worksheet, row: int, first_col: int, last_col: int, *, height: float = HEADER_HEIGHT,
    color: str = brand.BLUE, rule: str = brand.BRIGHT_BLUE, left_align: Iterable[int] = (),
    muted: bool = False, separators: bool = True, gap: bool = False,
) -> None:
    """Header row: white bold on brand blue, centred and wrapped, white separators
    between the cells and a bright blue rule under them. ``muted`` is a light header
    for a block that is not in use. ``separators=False`` runs the band unbroken;
    ``gap`` adds a white rule on top, to keep the header apart from a bar above it."""
    left = set(left_align)
    divider = brand.WHITE_RULE if separators else None
    above = Side(style="medium", color=brand.WHITE) if gap else None
    for column in range(first_col, last_col + 1):
        cell = ws.cell(row=row, column=column)
        if muted:
            cell.fill = brand.fill(brand.TINT)
            cell.font = brand.font(10, bold=True, color=brand.MUTED)
            below = Side(style="medium", color=brand.GRID)
        else:
            cell.fill = brand.fill(color)
            cell.font = brand.font(10, bold=True, color=brand.WHITE)
            below = Side(style="medium", color=rule)
        cell.border = Border(left=divider, right=divider, top=above, bottom=below)
        cell.alignment = align(
            "left" if column in left else "center", wrap=True, indent=1 if column in left else 0,
        )
    ws.row_dimensions[row].height = height


def body_cells(
    ws: Worksheet, first_row: int, last_row: int, cols: Sequence[Col], *, first_col: int = 1,
    group_of: Callable[[int], int] | None = None, height: float | None = BODY_HEIGHT,
) -> None:
    """Style the rows of a table: font, alignment, number format, a hairline under
    each row and a tint on every other row (or every other group, when ``group_of``
    maps a row to its group index)."""
    border = brand.body_border()
    for row in range(first_row, last_row + 1):
        shade = brand.zebra(group_of(row) if group_of else row - first_row)
        for offset, spec in enumerate(cols):
            cell = ws.cell(row=row, column=first_col + offset)
            cell.font = spec.font()
            cell.alignment = spec.alignment()
            if spec.fmt:
                cell.number_format = spec.fmt
            if shade is not None:
                cell.fill = shade
            cell.border = border
        if height is not None:
            ws.row_dimensions[row].height = height


def fit_columns(
    ws: Worksheet, *, header_row: int, first_row: int, last_row: int, cols: Sequence[Col],
    first_col: int = 1, extra: Mapping[int, Iterable[str]] | None = None,
    pad_px: float = 22.0, skip: Iterable[int] = (),
) -> None:
    """Size each column to its longest value. ``extra`` adds texts that share a
    column with the table (the labels of a block above it, say), measured in the
    column's own font. The header may wrap, so only its longest word has to fit;
    ``pad_px`` leaves room for the indent and a filter button.

    A wrapped column grows to its longest value up to ``Col.max_width`` and never
    narrows below its longest word; past that limit its text wraps and
    ``fit_rows`` makes the rows taller. ``skip`` leaves columns as they are (the
    first column of a merged span, say).
    """
    skipped = set(skip)
    for offset, spec in enumerate(cols):
        column = first_col + offset
        if column in skipped:
            continue
        header = str(ws.cell(row=header_row, column=column).value or "")
        words = header.split()
        # A short header stays on one line; a long one wraps, so its longest word is what must fit.
        fits = len(words) <= 2 and len(header) <= 16
        need = (
            brand.text_px(header, 10, True) if fits
            else max((brand.text_px(word, 10, True) for word in words), default=0.0)
        ) + pad_px
        indent = 0 if spec.align == "center" else INDENT_PX * spec.indent
        texts = [shown(ws.cell(row=row, column=column).value, spec.fmt) for row in range(first_row, last_row + 1)]
        texts.extend((extra or {}).get(column, ()))
        for text in texts:
            if not text:
                continue
            line = brand.text_px(text, spec.size, spec.bold) + indent + 10
            if spec.wrap:
                word = max(brand.text_px(part, spec.size, spec.bold) for part in (text.split() or [text]))
                need = max(need, min(line, spec.max_width * 7), word + indent + 10)
            else:
                need = max(need, line)
        width = min(max(px_to_width(need), spec.min_width), spec.max_width)
        ws.column_dimensions[get_column_letter(column)].width = width


def fit_rows(
    ws: Worksheet, *, first_row: int, last_row: int, cols: Sequence[Col], first_col: int = 1,
    minimum: float = BODY_HEIGHT, spans: Mapping[int, int] | None = None,
) -> None:
    """Row heights for tables with wrapped columns: as tall as the longest wrapped
    cell, and never below ``minimum``. ``spans`` maps a column to the last column of
    the merged range its text runs across. Excel does not autofit wrapped text, so
    the height is worked out here from the final column widths."""
    wrapped = [(first_col + offset, spec) for offset, spec in enumerate(cols) if spec.wrap]
    spans = spans or {}
    for row in range(first_row, last_row + 1):
        lines = 1
        for column, spec in wrapped:
            value = ws.cell(row=row, column=column).value
            if value in (None, ""):
                continue
            width = brand.range_px(ws, column, spans.get(column, column)) - INDENT_PX * spec.indent
            lines = max(lines, brand.text_lines(shown(value, spec.fmt), width, spec.size, spec.bold))
        ws.row_dimensions[row].height = brand.row_height(lines, 10, minimum)


def groups(values: Sequence) -> Callable[[int], int]:
    """Map a position in ``values`` to the index of its run of equal values: the
    zebra of a table that lists several rows for one route or load alternates by group."""
    index, previous, out = -1, object(), []
    for value in values:
        if value != previous:
            index += 1
            previous = value
        out.append(index)
    return out.__getitem__


def table(
    ws: Worksheet, *, header_row: int, first_row: int, last_row: int, cols: Sequence[Col],
    first_col: int = 1, group_of: Callable[[int], int] | None = None,
    decorate: Callable[[int], None] | None = None, extra: Mapping[int, Iterable[str]] | None = None,
    spans: Mapping[int, int] | None = None, header_height: float = HEADER_HEIGHT,
    body_height: float = BODY_HEIGHT, header_color: str = brand.BLUE, pad_px: float = 22.0,
    skip: Iterable[int] = (), header_gap: bool = False,
) -> None:
    """Header, body, widths and heights of one table in a single call.

    ``group_of`` maps a body row to its zebra group (the row offset by default);
    ``decorate(row)`` runs for each body row after the base styling, for the cells
    that carry a status; ``spans`` and ``skip`` are for merged ranges; ``header_gap``
    keeps the header apart from a brand bar on the row above it.
    """
    last_col = first_col + len(cols) - 1
    fit_columns(
        ws, header_row=header_row, first_row=first_row, last_row=last_row, cols=cols,
        first_col=first_col, extra=extra, pad_px=pad_px, skip=skip,
    )
    header_cells(
        ws, header_row, first_col, last_col, height=header_height, color=header_color,
        gap=header_gap,
    )
    body_cells(
        ws, first_row, last_row, cols, first_col=first_col,
        group_of=(lambda row: group_of(row - first_row)) if group_of else None, height=body_height,
    )
    if decorate is not None:
        for row in range(first_row, last_row + 1):
            decorate(row)
    fit_rows(
        ws, first_row=first_row, last_row=last_row, cols=cols, first_col=first_col,
        minimum=body_height, spans=spans,
    )


def merge_wrapped(
    ws: Worksheet, row: int, first_col: int, last_col: int, *, font: Font = BODY,
    fill=None, border: Border | None = None, minimum: float = BODY_HEIGHT, indent: int = 1,
) -> None:
    """Merge ``first_col``..``last_col`` of a row whose text sits in ``first_col``
    (the rest of the span is empty), wrap it and size the row to fit. Excel does not
    autofit merged cells, so the height is worked out here."""
    for column in range(first_col, last_col + 1):
        cell = ws.cell(row=row, column=column)
        cell.font = font
        cell.alignment = align("left", wrap=True, indent=indent)
        if fill is not None:
            cell.fill = fill
        if border is not None:
            cell.border = border
    ws.merge_cells(start_row=row, start_column=first_col, end_row=row, end_column=last_col)
    text = ws.cell(row=row, column=first_col).value
    width = brand.range_px(ws, first_col, last_col) - INDENT_PX * indent
    lines = brand.text_lines(shown(text), width, font.size or 10, bool(font.bold)) if text else 1
    ws.row_dimensions[row].height = brand.row_height(lines, font.size or 10, minimum)


# --------------------------------------------------------------------------- #
# Severity and status
# --------------------------------------------------------------------------- #

# level -> (text colour, tint behind it). Red is a violation, amber a warning, blue an
# information note and green all clear; a finding the router accepted goes quiet grey.
LEVELS = {
    "violation": (brand.RED_TEXT, brand.RED_TINT),
    "warning": (brand.AMBER, brand.AMBER_TINT),
    "info": (brand.BLUE, brand.TINT),
    "ok": (brand.GREEN, brand.GREEN_TINT),
    "muted": (brand.MUTED, None),
}


def severity_level(severity: str, acknowledged: bool = False) -> str:
    if acknowledged:
        return "muted"
    return {"VIOLATION": "violation", "WARNING": "warning"}.get(severity, "info")


def chip(cell, level: str, *, size: float = 10, center: bool = True) -> None:
    """Colour a status cell: bold text in the level's colour on its tint."""
    color, tint = LEVELS[level]
    cell.font = brand.font(size, bold=True, color=color)
    if tint is not None:
        cell.fill = brand.fill(tint)
    if center:
        cell.alignment = align("center")


def key_values(
    ws: Worksheet, first_row: int, last_row: int, label_col: int, last_col: int, *,
    value_col: int | None = None, height: float = BODY_HEIGHT, value_font: Font = VALUE,
    value_align: str = "left", formats: Mapping[int, str] | None = None,
) -> None:
    """A label/value list: muted labels in ``label_col``, bold values in ``value_col``
    (the next column by default), ruled and banded across ``last_col`` so a value
    that runs on into empty cells stays on its band. ``formats`` maps a row to the
    number format of its value."""
    value_col = value_col or label_col + 1
    border = brand.body_border()
    for row in range(first_row, last_row + 1):
        shade = brand.zebra(row - first_row)
        for column in range(label_col, last_col + 1):
            cell = ws.cell(row=row, column=column)
            if column == label_col:
                cell.font, cell.alignment = LABEL, align("left", indent=1)
            elif column == value_col:
                cell.font, cell.alignment = value_font, align(value_align, indent=1)
                if formats and row in formats:
                    cell.number_format = formats[row]
            else:
                cell.font, cell.alignment = value_font, align("left")
            cell.border = border
            if shade is not None:
                cell.fill = shade
        ws.row_dimensions[row].height = height


# --------------------------------------------------------------------------- #
# Printing
# --------------------------------------------------------------------------- #

def _escape(text: str) -> str:
    return text.replace("&", "&&")


def print_setup(
    ws: Worksheet, *, title: str, last_col: int, last_row: int, header_row: int | None = None,
    orientation: str = "landscape", one_page: bool = False,
) -> None:
    """Letter, one page wide, the table header repeated on every printed page and a
    branded page header: product, sheet title and page count. ``footers`` adds the
    plan status, the session or route and the generated time below."""
    ws.page_setup.orientation = orientation
    ws.page_setup.paperSize = ws.PAPERSIZE_LETTER
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 1 if one_page else 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_margins = PageMargins(left=0.4, right=0.4, top=0.65, bottom=0.6, header=0.25, footer=0.25)
    ws.print_options.horizontalCentered = True
    ws.print_area = f"A1:{get_column_letter(last_col)}{last_row}"
    if header_row:
        ws.print_title_rows = f"{header_row}:{header_row}"
    for part, text in (
        (ws.oddHeader.left, PRODUCT),
        (ws.oddHeader.center, _escape(title)),
        (ws.oddHeader.right, "Page &P of &N"),
    ):
        _small(part, text)


def _small(part, text: str) -> None:
    """A header or footer part: eight point muted Calibri."""
    part.text = text
    part.font = f"{brand.FONT_NAME},Regular"
    part.size = 8
    part.color = brand.MUTED


def prepare(
    ws: Worksheet, tab_color: str, freeze: str | None = None, filter_ref: str | None = None,
) -> None:
    """Sheet furniture: no gridlines, full zoom, a tab colour, and optionally frozen
    panes and a filter on the header row."""
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 100
    ws.sheet_properties.tabColor = tab_color
    if freeze:
        ws.freeze_panes = freeze
    if filter_ref:
        ws.auto_filter.ref = filter_ref


def document_properties(wb: Workbook, title: str, subject: str = "") -> None:
    wb.properties.creator = CREATOR
    wb.properties.lastModifiedBy = PRODUCT
    wb.properties.title = title
    if subject:
        wb.properties.subject = subject
    wb.properties.keywords = "Acme, routing, dispatch"


# --------------------------------------------------------------------------- #
# Saving
# --------------------------------------------------------------------------- #

# Where the schema puts <ignoredErrors>: before the drawing and whatever follows it.
_AFTER_IGNORED = (
    b"<smartTags", b"<drawing ", b"<legacyDrawing", b"<legacyDrawingHF", b"<drawingHF", b"<picture",
    b"<oleObjects", b"<controls", b"<webPublishItems", b"<tableParts", b"<extLst", b"</worksheet>",
)


def quiet_text_numbers(blob: bytes, ranges: Mapping[str, str]) -> bytes:
    """Tell Excel that the numbers written as text in ``ranges`` (sheet part name to
    cell range) are meant: store codes, route numbers and ``93%`` are text on
    purpose, and Excel would mark every one of them with a green corner.
    openpyxl cannot write ``ignoredErrors``, so it goes into the worksheet XML where
    the schema puts it. A workbook that cannot be rewritten is returned as it was:
    this is cosmetic."""
    try:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(blob)) as source, zipfile.ZipFile(
            out, "w", zipfile.ZIP_DEFLATED,
        ) as target:
            for item in source.infolist():
                data = source.read(item.filename)
                sqref = ranges.get(item.filename)
                if sqref and b"<ignoredErrors" not in data:
                    tag = (
                        f'<ignoredErrors><ignoredError sqref="{sqref}" numberStoredAsText="1"/>'
                        "</ignoredErrors>"
                    ).encode()
                    spot = min((at for at in (data.find(mark) for mark in _AFTER_IGNORED) if at >= 0), default=-1)
                    if spot >= 0:
                        data = data[:spot] + tag + data[spot:]
                target.writestr(item, data)
        return out.getvalue()
    except (OSError, zipfile.BadZipFile, KeyError):
        return blob


def share_pictures(blob: bytes) -> bytes:
    """Store each distinct picture once.

    openpyxl writes a media file for every picture it is given, so the logo on each
    route sheet is a copy of the same 19 KB: a manifest with fifty routes would carry
    fifty of it. Drawings may point at one media file as often as they like (Excel
    saves them that way), so the copies are dropped and their drawings re-pointed.
    A workbook that cannot be rewritten is returned as it was: this only saves space."""
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as source:
            first: dict[str, str] = {}
            copies: dict[str, str] = {}
            for item in source.infolist():
                if item.filename.startswith("xl/media/"):
                    digest = hashlib.sha256(source.read(item.filename)).hexdigest()
                    kept = first.setdefault(digest, item.filename)
                    if kept != item.filename:
                        copies[item.filename] = kept
            if not copies:
                return blob
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
                for item in source.infolist():
                    if item.filename in copies:
                        continue
                    data = source.read(item.filename)
                    if item.filename.startswith("xl/drawings/_rels/"):
                        text = data.decode("utf-8")
                        for copy, kept in copies.items():
                            text = text.replace(f'"/{copy}"', f'"/{kept}"')
                        data = text.encode("utf-8")
                    target.writestr(item, data)
            return out.getvalue()
    except (OSError, zipfile.BadZipFile, KeyError, UnicodeDecodeError):
        return blob


def save(wb: Workbook) -> bytes:
    """The workbook's bytes, with the green corners on text numbers switched off and
    each picture stored once."""
    buf = io.BytesIO()
    wb.save(buf)
    ranges = {
        f"xl/worksheets/sheet{index}.xml": ws.dimensions for index, ws in enumerate(wb.worksheets, start=1)
    }
    return share_pictures(quiet_text_numbers(buf.getvalue(), ranges))


def plan_status(result) -> str:
    """DRAFT or RELEASE READY, as the plan's readiness says; blank when it has none."""
    try:
        return "RELEASE READY" if result.readiness.release_ready else "DRAFT"
    except Exception:  # a result that cannot say: make no claim either way
        return ""


def footers(wb: Workbook, *, status: str = "", ident: str = "", generated: str = "") -> None:
    """The printed footer of every sheet: the plan's status on the left, the session
    or route the workbook belongs to in the middle, the generated time on the right."""
    left = "Copilot plan" + (f" - {status}" if status else "")
    right = f"Generated {generated}" if generated else ""
    for ws in wb.worksheets:
        for part, text in (
            (ws.oddFooter.left, left), (ws.oddFooter.center, ident), (ws.oddFooter.right, right),
        ):
            _small(part, _escape(text))


# --------------------------------------------------------------------------- #
# Sheet styles: one per layout. Each takes a sheet that is already written and
# only styles it; the rows and columns it needs come from the builder that wrote it.
# --------------------------------------------------------------------------- #

CODE = brand.font(10, bold=True)
ROUTE_TITLE = brand.font(18, bold=True, color=brand.BLUE)
LINK = Font(name=brand.FONT_NAME, size=10, bold=True, color=brand.BLUE, underline="single")


def stamp_of(ws: Worksheet, cell: str = "A2") -> str:
    """The generated time a sheet already carries in a line like "Generated 2026-10-14 19:05 UTC"."""
    text = str(ws[cell].value or "")
    return text.removeprefix("Generated ")


def sheet_link(cell, sheet: str, tip: str = "") -> None:
    """Make ``cell`` jump to the first cell of ``sheet`` (a link inside the workbook; the
    value stays what it was)."""
    quoted = "'" + sheet.replace("'", "''") + "'!A1"
    cell.hyperlink = Hyperlink(ref=cell.coordinate, location=quoted, tooltip=tip or None)
    cell.font = LINK


def link_routes(summary: Worksheet, sheets: Sequence[Worksheet]) -> None:
    """Link each route's first cell on the Summary to that route's own sheet.

    ``sheets`` are the route sheets in the order of the Summary's route rows, which
    start two rows under the "ROUTE" label (its table header sits between them).
    """
    label = next(
        (row for row in range(1, summary.max_row + 1) if summary.cell(row=row, column=1).value == "ROUTE"),
        None,
    )
    if label is None:
        return
    for offset, sheet in enumerate(sheets):
        sheet_link(summary.cell(row=label + 2 + offset, column=1), sheet.title, f"Open {sheet.title}")


SUMMARY_COLS: Mapping[str, Col] = {
    "Route #": Col(wrap=True, bold=True, color=brand.BLUE, min_width=10, max_width=26),
    "Route ID": Col(min_width=14),
    "Trailer": Col("center"),
    "Temp Group": Col(),
    "Stops": Col("right", "0"),
    "Miles": Col("right", ONE_DECIMAL),
    "Hours": Col("right", HOURS),
    "Weight lb": Col("right", NUMBER),
    "Cube": Col("right", ONE_DECIMAL),
    "Wt %": Col("right"),
    "Cube %": Col("right"),
    "Cost USD": Col("right", USD),
    "On-time": Col("center"),
    "States": Col("center"),
    "Violations": Col("right", "0"),
}


def style_summary(
    ws: Worksheet, *, last_col: int, kpi_row: int, kpi_rows: int, label_row: int, header_row: int,
    routes: int,
) -> None:
    """The manifest's Summary: masthead (rows 1 to 5), the KPI list, and the route table.

    Rows 1 to 5 hold the title lines in column A, ``kpi_row`` the "KPI / Value"
    header, then ``kpi_rows`` label/value rows; ``label_row`` holds "ROUTE", the
    table header is ``header_row`` and ``routes`` rows follow it.
    """
    last_row = header_row + routes
    headers = [str(ws.cell(row=header_row, column=column).value) for column in range(1, last_col + 1)]
    cols = [SUMMARY_COLS.get(name, Col()) for name in headers]
    labels = [str(ws.cell(row=row, column=1).value or "") for row in range(kpi_row + 1, kpi_row + kpi_rows + 1)]
    violations, on_time = headers.index("Violations") + 1, headers.index("On-time") + 1

    def decorate(row: int) -> None:
        cell = ws.cell(row=row, column=violations)
        if (cell.value or 0) > 0:
            chip(cell, "violation", center=False)
            cell.alignment = cols[violations - 1].alignment()
        else:
            cell.font = brand.font(10, color=brand.MUTED)
        mark = ws.cell(row=row, column=on_time)
        if mark.value == "✓":
            mark.font = brand.font(10, bold=True, color=brand.GREEN)
        else:
            chip(mark, "violation")

    table(
        ws, header_row=header_row, first_row=header_row + 1, last_row=last_row, cols=cols,
        extra={1: labels}, decorate=decorate,
    )
    masthead(
        ws, {1: (TITLE, 34.0), 2: (LINE, 16.0), 3: (LINE, 16.0), 4: (LINE, 18.0)}, last_col=last_col,
    )
    bar_edge(ws, 4, 1, last_col)
    setting = ws.cell(row=5, column=1)
    setting.font, setting.alignment = LINE_INK, align("left", indent=1)
    ws.row_dimensions[5].height = 24.0
    header_cells(ws, kpi_row, 1, last_col, height=24.0, left_align=(1, 2), separators=False)
    key_values(ws, kpi_row + 1, kpi_row + kpi_rows, 1, last_col)
    section_title(ws, label_row, 1, last_col)
    prepare(ws, brand.BLUE)
    print_setup(
        ws, title="Dispatch manifest - Summary", last_col=last_col, last_row=last_row,
        header_row=header_row,
    )


ROUTE_LAST_COL = 10
STOP_HEADER_ROW = 13
# Rows 4 to 11 of a route sheet: Stops, Miles, Hours, Weight lb, Cube, Wt util, Cube util, Cost USD.
_ROUTE_FIGURES = {4: "0", 5: ONE_DECIMAL, 6: HOURS, 7: NUMBER, 8: ONE_DECIMAL, 11: USD}
_STOP_COLS = (
    Col("center", "0", min_width=11),                          # Seq
    Col("center", bold=True, color=brand.BLUE, min_width=11),  # Store
    Col(min_width=24),                                         # Location
    Col("center"),                                             # Arrive
    Col("center"),                                             # Depart
    Col("right", NUMBER),                                      # Weight lb
    Col("right", ONE_DECIMAL),                                 # Cube
    Col(wrap=True, size=9, color=brand.MUTED),                 # the order ids; I and J merge into it
    Col("center"),
    Col(),
)


def style_route_sheet(ws: Worksheet, *, stops: int, exceptions_row: int | None, worst: str) -> None:
    """One route's sheet: title lines (rows 1 and 2), the key figures (rows 4 to 11),
    the stop table (header row 13) and, from ``exceptions_row``, the route's findings.

    A route preview picture embedded before this runs is placed beside the key
    figures, and those rows grow to hold it. ``worst`` is the route's worst
    severity: a violation turns the tab red.
    """
    previews = list(ws._images)
    last_col, last_row = ROUTE_LAST_COL, ws.max_row
    first, last_stop = STOP_HEADER_ROW + 1, STOP_HEADER_ROW + stops
    found = range(exceptions_row + 1, last_row + 1) if exceptions_row else range(0)
    labels = [str(ws.cell(row=row, column=1).value or "") for row in range(4, 12)]
    figures = [shown(ws.cell(row=row, column=2).value, _ROUTE_FIGURES.get(row)) for row in range(4, 12)]
    codes = [str(ws.cell(row=row, column=2).value or "") for row in found]
    brand.set_widths(ws, {"H": 11.0, "I": 10.0, "J": 34.0})
    table(
        ws, header_row=STOP_HEADER_ROW, first_row=first, last_row=last_stop, cols=_STOP_COLS,
        extra={1: [*labels, "VIOLATION"], 2: [*figures, *codes]}, spans={8: 10}, skip=(8, 9, 10),
    )
    for row in range(first, last_stop + 1):
        ws.merge_cells(start_row=row, start_column=8, end_row=row, end_column=10)

    masthead(ws, {1: (ROUTE_TITLE, 34.0), 2: (SUBTITLE, 20.0)}, last_col=last_col)
    bar_row(ws, 3, 1, last_col)
    key_values(
        ws, 4, 11, 1, 2, height=30.0 if previews else 22.0, value_font=brand.font(11, bold=True),
        value_align="right", formats=_ROUTE_FIGURES,
    )
    ws.row_dimensions[12].height = 10.0
    for picture in previews:
        nudge_image(picture, 14, 4)

    if exceptions_row:
        section_title(ws, exceptions_row, 1, last_col)
        border = brand.body_border()
        for row in found:
            severity = ws.cell(row=row, column=1)
            chip(severity, severity_level(str(severity.value)))
            severity.border = border
            code = ws.cell(row=row, column=2)
            code.font, code.alignment, code.border = CODE, align("left", indent=1), border
            merge_wrapped(ws, row, 3, last_col, border=border, minimum=24.0)
    prepare(ws, brand.RED if worst == "VIOLATION" else brand.BLUE)
    print_setup(
        ws, title=str(ws["A1"].value), last_col=last_col, last_row=last_row, header_row=STOP_HEADER_ROW,
    )


_TRAILER_COLS = (
    Col("center", bold=True, color=brand.BLUE),   # Trailer route #
    Col("center"),                                # Lead / pup
    Col(),                                        # Route ID
    Col("center"),                                # Trailer
    Col("center", bold=True),                     # Store
    Col(),                                        # Store name
    Col(),                                        # Order ID
    Col(),                                        # Commodity
    Col("right", NUMBER),                         # Cases
    Col("right", NUMBER),                         # Weight lb
    Col("right", ONE_DECIMAL),                    # Cube
    Col("right"),                                 # Share of line
    Col("center"),                                # Store on both trailers
)


def style_trailer_loads(ws: Worksheet) -> None:
    """Trailer Loads: one row per order line, shaded by trailer so a load reads as a block."""
    last_row, last_col = ws.max_row, len(_TRAILER_COLS)
    runs = [(ws.cell(row=row, column=1).value, ws.cell(row=row, column=2).value) for row in range(2, last_row + 1)]

    def decorate(row: int) -> None:
        if ws.cell(row=row, column=last_col).value == "Yes":
            chip(ws.cell(row=row, column=last_col), "info")

    table(
        ws, header_row=1, first_row=2, last_row=last_row, cols=_TRAILER_COLS, group_of=groups(runs),
        decorate=decorate, pad_px=FILTER_PAD,
    )
    prepare(ws, brand.BRIGHT_BLUE, freeze="A2", filter_ref=f"A1:{get_column_letter(last_col)}{last_row}")
    print_setup(ws, title="Dispatch manifest - Trailer loads", last_col=last_col, last_row=last_row, header_row=1)


_WINDOW_COLS = (
    Col(),                          # Route
    Col("center"),                  # Trailer
    Col("center", "0"),             # Stop
    Col("center", bold=True),       # Store
    Col(),                          # Location
    Col("center"),                  # Window closes
    Col("right", ONE_DECIMAL),      # Minutes late
    Col("right", HOURS_2),          # Hours late
    Col("center"),                  # Status
)


def style_window_misses(ws: Worksheet, *, empty: bool) -> None:
    """Window Misses: worst first. ``empty`` is the sheet that only says every stop makes its window."""
    last_row, last_col = ws.max_row, len(_WINDOW_COLS)

    def decorate(row: int) -> None:
        cell = ws.cell(row=row, column=last_col)
        chip(cell, "violation" if cell.value == "MISSES WINDOW" else "warning")

    table(
        ws, header_row=1, first_row=2, last_row=last_row, cols=_WINDOW_COLS,
        decorate=None if empty else decorate, pad_px=FILTER_PAD,
    )
    if empty:
        for column in range(1, last_col + 1):
            cell = ws.cell(row=2, column=column)
            cell.fill = brand.fill(brand.GREEN_TINT)
            cell.font = brand.font(10, bold=True, color=brand.GREEN)
            cell.alignment = align("left", indent=1 if column == 1 else 0)
    prepare(
        ws, brand.AMBER, freeze="A2",
        filter_ref=None if empty else f"A1:{get_column_letter(last_col)}{last_row}",
    )
    print_setup(ws, title="Window misses", last_col=last_col, last_row=last_row, header_row=1)


_EXCEPTION_COLS = (
    Col("center", bold=True),                      # Severity
    Col(bold=True),                                # Code
    Col(),                                         # Route
    Col("center"),                                 # Location
    Col(wrap=True, max_width=72),                  # Message
    Col("center", min_width=12),                   # Accepted by router
    Col(wrap=True, max_width=40),                  # Reason
    Col(),                                         # Accepted at
)


def style_exceptions(ws: Worksheet, *, title: str = "Exceptions") -> None:
    """Exceptions: every validator finding, worst first; the ones the router accepted go quiet."""
    last_row, last_col = ws.max_row, len(_EXCEPTION_COLS)

    def decorate(row: int) -> None:
        accepted = ws.cell(row=row, column=6)
        severity = ws.cell(row=row, column=1)
        chip(severity, severity_level(str(severity.value), acknowledged=accepted.value == "Yes"))
        if accepted.value == "Yes":
            chip(accepted, "ok")

    table(
        ws, header_row=1, first_row=2, last_row=last_row, cols=_EXCEPTION_COLS, decorate=decorate,
        pad_px=FILTER_PAD,
    )
    prepare(ws, brand.RED, freeze="A2", filter_ref=f"A1:{get_column_letter(last_col)}{last_row}")
    print_setup(ws, title=title, last_col=last_col, last_row=last_row, header_row=1)


_LEG_COLS = (
    Col(max_width=34),                              # Route
    Col("center", bold=True, color=brand.BLUE),     # Route #
    Col(wrap=True, max_width=24),                   # Lane
    Col(wrap=True, max_width=22),                   # Driver
    Col("center"),                                  # Role
    Col(wrap=True, max_width=22),                   # Origin
    Col(wrap=True, max_width=22),                   # Destination
    Col("right", "0"),                              # Stops
    Col("right", ONE_DECIMAL),                      # Miles
    Col("right", HOURS),                            # Drive hours
    Col("center"),                                  # Within HOS
    Col("right", USD),                              # Cost USD
    Col("right", HOURS),                            # Duty hours
    Col("right", NUMBER),                           # Start minute
    Col("right", "0"),                              # Same-driver delivery tours
    Col(wrap=True, max_width=48),                   # Full driver path
)


def style_relay_legs(ws: Worksheet) -> None:
    """Relay Legs: one row per driver leg, shaded by the route the relay serves."""
    last_row, last_col = ws.max_row, len(_LEG_COLS)
    runs = [ws.cell(row=row, column=1).value for row in range(2, last_row + 1)]

    def decorate(row: int) -> None:
        cell = ws.cell(row=row, column=11)
        if cell.value == "No":
            chip(cell, "violation")
        else:
            cell.font = brand.font(10, bold=True, color=brand.GREEN)

    table(
        ws, header_row=1, first_row=2, last_row=last_row, cols=_LEG_COLS, group_of=groups(runs),
        decorate=decorate, pad_px=FILTER_PAD,
    )
    prepare(ws, brand.BRIGHT_BLUE, freeze="A2", filter_ref=f"A1:{get_column_letter(last_col)}{last_row}")
    print_setup(ws, title="Dispatch manifest - Relay legs", last_col=last_col, last_row=last_row, header_row=1)


COVER_WIDTH = 96.0


def style_cover(ws: Worksheet) -> None:
    """The exception report's cover: a masthead over the four lines in column A
    (title, scenario, session, generated). The sheet is one column wide, so the
    brand bar is a picture under it."""
    ws.column_dimensions["A"].width = COVER_WIDTH
    masthead(ws, {1: (TITLE, 38.0), 2: (LINE_INK, 20.0), 3: (LINE_INK, 20.0), 4: (LINE, 20.0)})
    bar_image(ws, "A5", round(COVER_WIDTH * 7))
    prepare(ws, brand.BLUE)
    print_setup(ws, title="Exception report", last_col=1, last_row=5, orientation="portrait", one_page=True)


# The three blocks of the customer's Driver Schedule template: label, first column, band tint.
# Fresh is green, Frozen blue and Grocery orange there; the tints are the brand's.
SCHEDULE_BLOCKS = (
    ("Fresh", 1, brand.GREEN_TINT), ("Frozen", 7, brand.TINT), ("Grocery", 13, brand.AMBER_TINT),
)
SCHEDULE_LAST_COL = 17
_SCHEDULE_COLS = (Col(), Col(), Col("center", "0"), Col("center", "0"), Col("center", CLOCK))


def style_driver_schedule(
    ws: Worksheet, *, target_col: int, stops: int, total_row: int | None, footer_row: int,
    map_row: int | None, map_height_px: int,
) -> None:
    """The customer's Driver Schedule template in the Acme look. Every cell
    stays where the template has it; the logo sits in the empty top right corner.

    ``target_col`` is the first column of the block the route fills (rows 7 and
    on, ``stops`` of them); the other two blocks stay empty, with a quiet header.
    ``map_row`` is where the route preview picture starts, if there is one.
    """
    first, last = 7, 6 + stops
    store = ws.column_dimensions[get_column_letter(target_col + 1)]
    labels = [shown(ws.cell(row=row, column=target_col + 1).value) for row in range(first, last + 1)]
    need = max((brand.text_px(text, 10) for text in labels), default=0.0) + INDENT_PX + 14
    store.width = max(store.width or 0.0, px_to_width(need))

    for _, start, tint in SCHEDULE_BLOCKS:
        for column in range(start, start + 5):
            ws.cell(row=5, column=column).fill = brand.fill(tint)
        title = ws.cell(row=5, column=start + 1)
        title.font = brand.font(11, bold=True)
        title.alignment = align("center")
        header_cells(ws, 6, start, start + 4, height=26.0, muted=start != target_col)
    ws.row_dimensions[5].height = 24.0

    box = Border(left=brand.HAIRLINE, right=brand.HAIRLINE, top=brand.HAIRLINE, bottom=brand.HAIRLINE)
    body_cells(ws, first, last, _SCHEDULE_COLS, first_col=target_col)
    for row in range(first, last + 1):
        for column in range(target_col, target_col + 5):
            ws.cell(row=row, column=column).border = box
    if total_row:
        for column in range(target_col, target_col + 5):
            cell = ws.cell(row=total_row, column=column)
            cell.fill = brand.fill(brand.TINT)
            cell.font = brand.font(10, bold=True, color=brand.BLUE if column == target_col else brand.INK)
            cell.alignment = align("left", indent=1) if column == target_col else align("center")
            cell.border = Border(
                left=brand.HAIRLINE, right=brand.HAIRLINE, bottom=brand.HAIRLINE,
                top=Side(style="medium", color=brand.BRIGHT_BLUE),
            )
            if column in (target_col + 2, target_col + 3):
                cell.number_format = "0"
        ws.row_dimensions[total_row].height = BODY_HEIGHT
    ws.cell(row=footer_row, column=1).font = LINE
    if map_row:
        ws.cell(row=map_row, column=8).font = NOTE

    masthead(
        ws, {1: (ROUTE_TITLE, 34.0), 2: (SUBTITLE, 18.0), 3: (LINE_INK, 16.0)}, side="right",
        last_col=SCHEDULE_LAST_COL,
    )
    bar_row(ws, 4, 1, SCHEDULE_LAST_COL)
    bottom = footer_row + (math.ceil((map_height_px + 8) / 20) + 2 if map_row else 0)
    prepare(ws, brand.BLUE)
    print_setup(
        ws, title="Driver schedule", last_col=SCHEDULE_LAST_COL, last_row=bottom, one_page=True,
    )


_LEG_WIDTHS = {"A": 11.0, "B": 12.0, "C": 44.0, "D": 10.0, "E": 10.0, "F": 12.0, "G": 10.0, "H": 12.0}
_LEG_STOP_COLS = (
    Col("center", "0"),                            # Sequence
    Col("center", bold=True, color=brand.BLUE),    # Store
    Col(),                                         # Location
    Col("center"), Col("center"),                  # Arrive, Depart
    Col("right", NUMBER),                          # Weight lb
    Col("right", ONE_DECIMAL),                     # Cube
    Col("center"),                                 # Status
)
_LEG_TOUR_COLS = (Col(bold=True), Col("center"), Col(wrap=True), Col("center"), Col("center"), Col(), Col(), Col())


def style_relay_leg(
    ws: Worksheet, *, stops: int, tours: int, tour_row: int | None, note_row: int | None,
    within_hos: bool,
) -> None:
    """One driver leg's schedule: title lines (rows 1 to 4), the HOS banner (row 5),
    the stop table (header row 7), the sequential tours from ``tour_row`` and the
    notes from ``note_row``. A leg that exceeds solo HOS turns red."""
    last_col = 8
    brand.set_widths(ws, _LEG_WIDTHS)
    first, last = 8, 7 + stops

    def decorate(row: int) -> None:
        cell = ws.cell(row=row, column=8)
        if cell.value == "LATE":
            chip(cell, "violation")
        else:
            cell.font = brand.font(10, bold=True, color=brand.GREEN)

    table(
        ws, header_row=7, first_row=first, last_row=last, cols=_LEG_STOP_COLS, skip=range(1, 9),
        decorate=decorate, header_gap=True,
    )
    if not stops:
        for column in range(1, last_col + 1):
            cell = ws.cell(row=8, column=column)
            cell.fill = brand.fill(brand.TINT)
            cell.border = brand.body_border()
        note = ws["A8"]
        note.font = brand.font(10, italic=True, color=brand.MUTED)
        note.alignment = align("left", indent=1)
        ws.row_dimensions[8].height = 26.0

    indent = masthead(ws, {1: (ROUTE_TITLE, 34.0), 2: (brand.font(12, bold=True, color=brand.DARK_BLUE), 22.0)})
    merge_wrapped(ws, 3, 1, last_col, font=LINE_INK, indent=indent, minimum=18.0)
    merge_wrapped(ws, 4, 1, last_col, font=LINE_INK, indent=indent, minimum=18.0)
    color, tint = LEVELS["ok" if within_hos else "violation"]
    for column in range(1, last_col + 1):
        ws.cell(row=5, column=column).fill = brand.fill(tint)
    banner = ws["A5"]
    banner.font = brand.font(11, bold=True, color=color)
    banner.alignment = align("left", indent=1)
    ws.row_dimensions[5].height = 26.0
    bar_row(ws, 6, 1, last_col)

    if tour_row:
        section_title(ws, tour_row, 1, last_col)
        body_cells(ws, tour_row + 1, tour_row + tours, _LEG_TOUR_COLS)
        fit_rows(ws, first_row=tour_row + 1, last_row=tour_row + tours, cols=_LEG_TOUR_COLS)
    if note_row:
        section_title(ws, note_row, 1, last_col)
        text = ws.cell(row=note_row + 1, column=1)
        text.font = BODY
        text.fill = brand.fill(brand.TINT)
        text.alignment = align("left", wrap=True, indent=1, vertical="top")
        lines = brand.text_lines(str(text.value or ""), brand.range_px(ws, 1, last_col) - INDENT_PX, 10)
        for row in (note_row + 1, note_row + 2):
            ws.row_dimensions[row].height = max(BODY_HEIGHT, brand.row_height(lines) / 2)
    prepare(ws, brand.BLUE if within_hos else brand.RED)
    print_setup(
        ws, title="Relay driver schedule", last_col=last_col, last_row=ws.max_row, header_row=7,
        orientation="portrait",
    )
