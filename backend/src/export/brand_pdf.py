"""The Acme look for generated PDFs.

The PDF twin of :mod:`branding`: the same palette (reportlab colours built from
its hex strings), the approved logo, the blue / bright-blue / red brand bar, and
the page furniture every polished PDF shares: a footer with "Page X of Y" on
every page (a two-pass numbered canvas) and a slim running header after page
one. Tables, cards, chips and callouts here keep the driver sheets and the relay
sheets looking like one family. Helvetica only, so no font files ship.
"""
from __future__ import annotations

import io
import logging
import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Sequence
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import (
    BaseDocTemplate, Flowable, Frame, NextPageTemplate, PageTemplate, Paragraph, Table, TableStyle,
)

from . import branding as brand

log = logging.getLogger("export.brand_pdf")


def _hex(value: str) -> colors.Color:
    return colors.HexColor("#" + value)


def css(color: colors.Color) -> str:
    """``#003DA5`` for Paragraph markup (``<font color="...">``)."""
    return "#" + color.hexval()[2:].upper()


BLUE = _hex(brand.BLUE)
BRIGHT_BLUE = _hex(brand.BRIGHT_BLUE)
DARK_BLUE = _hex(brand.DARK_BLUE)
RED = _hex(brand.RED)
INK = _hex(brand.INK)
MUTED = _hex(brand.MUTED)
TINT = _hex(brand.TINT)
ZEBRA = _hex(brand.ZEBRA)
GRID = _hex(brand.GRID)
AMBER = _hex(brand.AMBER)
AMBER_TINT = _hex(brand.AMBER_TINT)
RED_TINT = _hex(brand.RED_TINT)
RED_TEXT = _hex(brand.RED_TEXT)
GREEN = _hex(brand.GREEN)
GREEN_TINT = _hex(brand.GREEN_TINT)
WHITE = colors.white

FONT = "Helvetica"
BOLD = "Helvetica-Bold"

SUBTITLE = "Agentic Fleet Routing - Copilot plan"
DRAFT_LABEL = "DRAFT - not released"
AUTHOR = "Agentic Fleet Routing"
KEYWORDS = "routing, Copilot, Acme"

PAGE_W, PAGE_H = LETTER
MARGIN_X = 0.6 * inch
CONTENT_W = PAGE_W - 2 * MARGIN_X
MARGIN_TOP_FIRST = 0.5 * inch
MARGIN_TOP_LATER = 1.05 * inch
MARGIN_BOTTOM = 0.75 * inch
FOOTER_RULE_Y = 0.62 * inch

# Severity semantics shared with the workbooks: red VIOLATION, amber WARNING,
# blue INFO. ``bar`` is the accent on the left edge of a finding.
SEVERITY_RANK = {"VIOLATION": 0, "WARNING": 1, "INFO": 2}
_SEVERITY = {
    "VIOLATION": {"fg": WHITE, "bg": RED, "tint": RED_TINT, "bar": RED},
    "WARNING": {"fg": WHITE, "bg": AMBER, "tint": AMBER_TINT, "bar": AMBER},
    "INFO": {"fg": BLUE, "bg": TINT, "tint": WHITE, "bar": BRIGHT_BLUE},
}
_TONES = {
    "info": (TINT, BRIGHT_BLUE),
    "warn": (AMBER_TINT, AMBER),
    "alert": (RED_TINT, RED),
    "ok": (GREEN_TINT, GREEN),
}


# --------------------------------------------------------------------------- #
# Logo, brand bar, chips
# --------------------------------------------------------------------------- #

def logo_reader() -> ImageReader | None:
    """The approved logo, or ``None`` when the asset is missing or unreadable."""
    data = brand.logo_png()
    if data is None:
        return None
    try:
        return ImageReader(io.BytesIO(data))
    except Exception as exc:  # Pillow missing or a bad asset: the PDF still builds
        log.warning("could not read the Acme logo: %s", exc)
        return None


def draw_logo(c: pdfcanvas.Canvas, x: float, y: float, height: float) -> float:
    """Draw the logo ``height`` tall with its bottom-left at (x, y); returns its width."""
    reader = logo_reader()
    if reader is None:
        return 0.0
    pixel_w, pixel_h = reader.getSize()
    width = height * pixel_w / pixel_h
    c.drawImage(reader, x, y, width=width, height=height, mask="auto")
    return width


def draw_brand_bar(c: pdfcanvas.Canvas, x: float, y: float, width: float, height: float = 4.0) -> None:
    """Blue for the first 60% of the width, bright blue for the next 25%, red for the last 15%."""
    c.saveState()
    c.setLineWidth(0)
    for start, color in ((0.0, BLUE), (0.60, BRIGHT_BLUE), (0.85, RED)):
        c.setFillColor(color)
        c.rect(x + width * start, y, width * (1 - start), height, stroke=0, fill=1)
    c.restoreState()


def chip_width(text: str, size: float = 8, pad: float = 7, min_width: float = 0.0) -> float:
    return max(min_width, stringWidth(text, BOLD, size) + 2 * pad)


def draw_chip(
    c: pdfcanvas.Canvas, x: float, y: float, text: str, *, fg: colors.Color, bg: colors.Color,
    size: float = 8, height: float = 15, pad: float = 7, min_width: float = 0.0,
    radius: float = 3.5, outline: colors.Color | None = None,
) -> float:
    """A filled badge with bold centred text; its bottom-left is (x, y). Returns its width."""
    width = chip_width(text, size, pad, min_width)
    c.saveState()
    c.setFillColor(bg)
    if outline is not None:
        c.setStrokeColor(outline)
        c.setLineWidth(0.6)
    c.roundRect(x, y, width, height, radius, stroke=1 if outline is not None else 0, fill=1)
    c.setFillColor(fg)
    c.setFont(BOLD, size)
    c.drawCentredString(x + width / 2, y + (height - size * 0.72) / 2, text)
    c.restoreState()
    return width


class Chip(Flowable):
    """A badge that sits in a table cell (a severity, a status)."""

    def __init__(
        self, text: str, *, fg: colors.Color, bg: colors.Color, size: float = 7.5,
        height: float = 14, min_width: float = 0.0, outline: colors.Color | None = None,
    ) -> None:
        super().__init__()
        self.text, self.fg, self.bg, self.size = text, fg, bg, size
        self._height, self._min_width, self._outline = height, min_width, outline

    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:
        self.width = chip_width(self.text, self.size, min_width=self._min_width)
        self.height = self._height
        return self.width, self.height

    def draw(self) -> None:
        draw_chip(
            self.canv, 0, 0, self.text, fg=self.fg, bg=self.bg, size=self.size,
            height=self._height, min_width=self._min_width, outline=self._outline,
        )


def severity_chip(severity: str, *, min_width: float = 0.0) -> Chip:
    style = _SEVERITY.get(severity, _SEVERITY["INFO"])
    outline = BRIGHT_BLUE if severity not in ("VIOLATION", "WARNING") else None
    return Chip(severity, fg=style["fg"], bg=style["bg"], min_width=min_width, outline=outline)


class Badge(Flowable):
    """A round numbered marker, for the leg of a relay a page belongs to."""

    def __init__(self, label: str, size: float = 26, color: colors.Color = BLUE) -> None:
        super().__init__()
        self.label, self.size, self.color = label, size, color

    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:
        self.width = self.height = self.size
        return self.size, self.size

    def draw(self) -> None:
        c, r = self.canv, self.size / 2
        c.setFillColor(self.color)
        c.circle(r, r, r, stroke=0, fill=1)
        c.setFillColor(WHITE)
        font_size = self.size * 0.5
        c.setFont(BOLD, font_size)
        c.drawCentredString(r, r - font_size * 0.36, self.label)


# --------------------------------------------------------------------------- #
# Text styles
# --------------------------------------------------------------------------- #

@lru_cache(maxsize=1)
def styles() -> dict[str, ParagraphStyle]:
    def make(name: str, **kwargs: Any) -> ParagraphStyle:
        base: dict[str, Any] = {
            "fontName": FONT, "fontSize": 9.5, "leading": 12.5, "textColor": INK,
            "alignment": TA_LEFT,
        }
        base.update(kwargs)
        return ParagraphStyle(name, **base)

    return {
        "body": make("brand-body"),
        "muted": make("brand-muted", fontSize=8.5, leading=11, textColor=MUTED),
        "cell": make("brand-cell", fontSize=9.5, leading=11.5),
        "note": make("brand-note", fontSize=8.5, leading=10.5),
        "section": make("brand-section", fontName=BOLD, fontSize=12, leading=15, textColor=DARK_BLUE),
        "card-value": make(
            "brand-card-value", fontName=BOLD, fontSize=15, leading=18, textColor=BLUE,
            alignment=TA_CENTER,
        ),
        "card-label": make(
            "brand-card-label", fontSize=8, leading=10, textColor=MUTED, alignment=TA_CENTER,
        ),
        "fact-label": make(
            "brand-fact-label", fontName=BOLD, fontSize=7, leading=9, textColor=MUTED,
        ),
        "fact-value": make("brand-fact-value", fontName=BOLD, fontSize=10, leading=12.5),
        "leg-title": make(
            "brand-leg-title", fontName=BOLD, fontSize=15, leading=18.5, textColor=BLUE,
        ),
    }


# --------------------------------------------------------------------------- #
# Masthead (page one)
# --------------------------------------------------------------------------- #

def _fit_title(text: str, width: float, *, max_lines: int = 2) -> tuple[float, list[str]]:
    """The title size and lines: one line when it fits at 17pt or more, else the
    largest size whose wrapped lines all fit ``width``."""
    for size in (22.0, 21.0, 20.0, 19.0, 18.0, 17.0):
        if stringWidth(text, BOLD, size) <= width:
            return size, [text]
    for size in (22.0, 20.0, 18.0, 16.0, 14.0, 12.0):
        lines = simpleSplit(text, BOLD, size, width) or [text]
        if len(lines) <= max_lines and all(stringWidth(line, BOLD, size) <= width for line in lines):
            return size, lines
    return 12.0, _hard_wrap(text, BOLD, 12.0, width)


def _hard_wrap(text: str, font: str, size: float, width: float) -> list[str]:
    """Wrap at spaces, and inside a word that is wider than the line."""
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}".strip()
        if stringWidth(candidate, font, size) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = ""
        while stringWidth(word, font, size) > width and len(word) > 1:
            cut = len(word) - 1
            while cut > 1 and stringWidth(word[:cut], font, size) > width:
                cut -= 1
            lines.append(word[:cut])
            word = word[cut:]
        current = word
    if current:
        lines.append(current)
    return lines or [text]


def _fit_line(text: str, font: str, size: float, width: float, *, min_size: float = 6.0) -> tuple[str, float]:
    """Shrink ``text`` toward ``min_size`` to fit ``width``; ellipsise as a last resort."""
    current = size
    while stringWidth(text, font, current) > width and current > min_size:
        current -= 0.25
    if stringWidth(text, font, current) <= width:
        return text, current
    ellipsis = "\u2026"
    cut = len(text)
    while cut > 1 and stringWidth(text[:cut] + ellipsis, font, current) > width:
        cut -= 1
    return text[:cut] + ellipsis, current


def _wrap_segments(parts: Sequence[str], font: str, size: float, width: float, sep: str = " | ") -> list[str]:
    """Join ``parts`` with ``sep`` and wrap only between parts, so a date or a name is never split."""
    lines: list[str] = []
    current = ""
    for part in parts:
        candidate = f"{current}{sep}{part}" if current else part
        if current and stringWidth(candidate, font, size) > width:
            lines.append(current)
            candidate = part
        current = candidate
    if current:
        lines.append(current)
    wrapped: list[str] = []
    for line in lines:  # one part wider than the line still has to wrap
        wrapped += simpleSplit(line, font, size, width) if stringWidth(line, font, size) > width else [line]
    return wrapped


class Masthead(Flowable):
    """Page one's banner: the logo, a kicker, the title (with a smaller detail
    line under it), the subtitle and a provenance line, an optional status chip,
    and the brand bar underneath."""

    LOGO_HEIGHT = 46.0
    LOGO_GAP = 16.0
    CHIP_HEIGHT = 17.0
    BAR_HEIGHT = 5.0
    BAR_GAP = 8.0

    def __init__(
        self, *, kicker: str, title: str, title_detail: str | None = None,
        subtitle: str = SUBTITLE, provenance: str | Sequence[str] = "", chip: str | None = None,
    ) -> None:
        super().__init__()
        self.kicker, self.title, self.title_detail = kicker, title, title_detail
        self.subtitle, self.provenance, self.chip = subtitle, provenance, chip

    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:
        self.width = availWidth
        reader = logo_reader()
        logo_w = 0.0
        if reader is not None:
            pixel_w, pixel_h = reader.getSize()
            logo_w = self.LOGO_HEIGHT * pixel_w / pixel_h
        self._logo_w = logo_w
        self._text_x = logo_w + (self.LOGO_GAP if logo_w else 0.0)
        text_w = availWidth - self._text_x
        self._title_size, self._title_lines = _fit_title(self.title, text_w)
        self._detail = _fit_line(self.title_detail, BOLD, 12.5, text_w) if self.title_detail else None
        provenance = self.provenance
        if isinstance(provenance, str):
            self._prov_lines = simpleSplit(provenance, FONT, 8.5, text_w) if provenance else []
        else:
            self._prov_lines = _wrap_segments(provenance, FONT, 8.5, text_w)

        # Baselines measured down from the top of the banner. A status chip owns
        # the top-right corner, so the title starts below its bottom edge.
        leading = self._title_size * 1.12
        self._kicker_y = 8.0
        first = self._kicker_y + 5.0 + self._title_size
        if self.chip:
            first = max(first, self.CHIP_HEIGHT + 4.0 + 0.74 * self._title_size)
        self._title_ys = [first + index * leading for index in range(len(self._title_lines))]
        y = self._title_ys[-1]
        if self._detail:
            y += 5.0 + 12.5
            self._detail_y = y
        y += 7.0 + 10.5
        self._subtitle_y = y
        self._prov_ys = []
        y += 2.0
        for _ in self._prov_lines:
            y += 11.5
            self._prov_ys.append(y)
        body = max(y + 3.0, self.LOGO_HEIGHT)
        self.height = body + self.BAR_GAP + self.BAR_HEIGHT
        return self.width, self.height

    def draw(self) -> None:
        c, top = self.canv, self.height
        if self._logo_w:
            draw_logo(c, 0, top - self.LOGO_HEIGHT, self.LOGO_HEIGHT)
        x = self._text_x

        c.saveState()
        text = c.beginText(x, top - self._kicker_y)
        text.setFont(BOLD, 8)
        text.setCharSpace(1.4)
        text.setFillColor(BRIGHT_BLUE)
        text.textOut(self.kicker.upper())
        c.drawText(text)
        c.restoreState()

        c.setFillColor(BLUE)
        c.setFont(BOLD, self._title_size)
        for line, y in zip(self._title_lines, self._title_ys):
            c.drawString(x, top - y, line)
        if self._detail:
            label, size = self._detail
            c.setFillColor(MUTED)
            c.setFont(BOLD, size)
            c.drawString(x, top - self._detail_y, label)

        c.setFillColor(MUTED)
        c.setFont(FONT, 10.5)
        c.drawString(x, top - self._subtitle_y, self.subtitle)
        c.setFont(FONT, 8.5)
        for line, y in zip(self._prov_lines, self._prov_ys):
            c.drawString(x, top - y, line)

        if self.chip:
            width = chip_width(self.chip, 9, 10)
            draw_chip(
                c, self.width - width, top - self.CHIP_HEIGHT, self.chip, fg=WHITE, bg=AMBER,
                size=9, height=self.CHIP_HEIGHT, pad=10, radius=2.5,
            )
        draw_brand_bar(c, 0, 0, self.width, self.BAR_HEIGHT)


# --------------------------------------------------------------------------- #
# Page furniture: footer on every page, running header after the first
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class PdfSpec:
    """What the page furniture and the document metadata say."""
    title: str            # document title (metadata, and the viewer's title bar)
    subject: str
    running_title: str    # the slim header after page one
    footer_id: str        # the route or session id in the footer
    generated: str        # "2026-10-14 19:05 UTC"
    keywords: str = KEYWORDS


def _draw_footer(c: pdfcanvas.Canvas, spec: PdfSpec, page: int, total: int) -> None:
    c.saveState()
    c.setStrokeColor(GRID)
    c.setLineWidth(0.6)
    c.line(MARGIN_X, FOOTER_RULE_Y, PAGE_W - MARGIN_X, FOOTER_RULE_Y)
    base = FOOTER_RULE_Y - 11.5
    size, gap = 7.5, 14.0
    right_x = PAGE_W - MARGIN_X

    page_text = f"Page {page} of {total}"
    c.setFillColor(INK)
    c.setFont(BOLD, size)
    c.drawRightString(right_x, base, page_text)
    stamp = f"Generated {spec.generated}"
    stamp_x = right_x - stringWidth(page_text, BOLD, size) - gap
    c.setFillColor(MUTED)
    c.setFont(FONT, size)
    c.drawRightString(stamp_x, base, stamp)
    left_end = stamp_x - stringWidth(stamp, FONT, size) - gap

    c.drawString(MARGIN_X, base, SUBTITLE)
    middle_start = MARGIN_X + stringWidth(SUBTITLE, FONT, size) + gap
    available = left_end - middle_start
    if spec.footer_id and available > 40:
        label, label_size = _fit_line(spec.footer_id, BOLD, size, available)
        c.setFillColor(INK)
        c.setFont(BOLD, label_size)
        c.drawCentredString(middle_start + available / 2, base, label)
    c.restoreState()


def _draw_running_header(c: pdfcanvas.Canvas, spec: PdfSpec) -> None:
    c.saveState()
    height = 22.0
    top = PAGE_H - 0.42 * inch
    logo_w = draw_logo(c, MARGIN_X, top - height, height)
    label_x = MARGIN_X + logo_w + 14
    label, size = _fit_line(spec.running_title, FONT, 8.5, PAGE_W - MARGIN_X - label_x)
    c.setFillColor(MUTED)
    c.setFont(FONT, size)
    c.drawRightString(PAGE_W - MARGIN_X, top - height + 6, label)
    draw_brand_bar(c, MARGIN_X, top - height - 8, CONTENT_W, 2.5)
    c.restoreState()


class _NumberedCanvas(pdfcanvas.Canvas):
    """Holds each page until the last one is known, then stamps the furniture,
    so every footer can say "Page X of Y"."""

    spec: PdfSpec

    def __init__(self, *args: Any, spec: PdfSpec, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.spec = spec
        self._saved_page_states: list[dict[str, Any]] = []

    def showPage(self) -> None:  # noqa: N802 - reportlab's name
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            page = self._pageNumber
            if page > 1:
                _draw_running_header(self, self.spec)
            _draw_footer(self, self.spec, page, total)
            super().showPage()
        super().save()


def build_pdf(story: Sequence[Flowable], spec: PdfSpec) -> bytes:
    """Lay ``story`` out on letter pages with the brand furniture; returns the PDF bytes."""
    buf = io.BytesIO()
    doc = BaseDocTemplate(
        buf, pagesize=LETTER, leftMargin=MARGIN_X, rightMargin=MARGIN_X,
        topMargin=MARGIN_TOP_FIRST, bottomMargin=MARGIN_BOTTOM,
        title=spec.title, author=AUTHOR, subject=spec.subject, creator=AUTHOR,
        keywords=spec.keywords, displayDocTitle=1, lang="en-US", printScaling="None",
    )
    flush = {"leftPadding": 0, "rightPadding": 0, "topPadding": 0, "bottomPadding": 0}
    doc.addPageTemplates([
        PageTemplate(id="first", frames=[Frame(
            MARGIN_X, MARGIN_BOTTOM, CONTENT_W, PAGE_H - MARGIN_TOP_FIRST - MARGIN_BOTTOM,
            id="first", **flush)]),
        PageTemplate(id="later", frames=[Frame(
            MARGIN_X, MARGIN_BOTTOM, CONTENT_W, PAGE_H - MARGIN_TOP_LATER - MARGIN_BOTTOM,
            id="later", **flush)]),
    ])
    def numbered_canvas(*args: Any, **kwargs: Any) -> _NumberedCanvas:
        return _NumberedCanvas(*args, spec=spec, **kwargs)

    doc.build([NextPageTemplate("later"), *story], canvasmaker=numbered_canvas)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Building blocks
# --------------------------------------------------------------------------- #

def _heading(title: str, width: float) -> Table:
    """A section heading: bold dark blue over a blue rule."""
    heading = Table([[Paragraph(escape(title), styles()["section"])]], colWidths=[width])
    heading.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LINEBELOW", (0, 0), (-1, -1), 1.2, BLUE, 0),
    ]))
    return heading


class Headed(Flowable):
    """A section heading kept with the first rows of the table under it. When the
    page cannot hold the heading and at least one row, both start on the next
    page, so a heading never sits alone at the foot of a page. A table that runs
    on carries its header row onto each new page."""

    GAP = 5.0

    def __init__(self, title: str, table: Table, *, width: float = CONTENT_W) -> None:
        super().__init__()
        self.title, self.table, self._width = title, table, width
        self._heading = _heading(title, width)
        self._heading_height = 0.0

    def wrap(self, availWidth: float, availHeight: float) -> tuple[float, float]:
        _, self._heading_height = self._heading.wrap(self._width, availHeight)
        _, table_height = self.table.wrap(self._width, availHeight - self._heading_height - self.GAP)
        self.width = self._width
        self.height = self._heading_height + self.GAP + table_height
        return self.width, self.height

    def split(self, availWidth: float, availHeight: float) -> list[Flowable]:
        _, heading_height = self._heading.wrap(self._width, availHeight)
        parts = self.table.split(self._width, availHeight - heading_height - self.GAP)
        if not parts:
            return []  # not even a first row fits beside the heading: the frame moves on
        return [Headed(self.title, parts[0], width=self._width), *parts[1:]]

    def draw(self) -> None:
        self._heading.drawOn(self.canv, 0, self.height - self._heading_height)
        self.table.drawOn(self.canv, 0, 0)


def table_style(
    *, header_rows: int = 1, right: Sequence[int] = (), center: Sequence[int] = (),
    zebra: bool = True, size: float = 9.5, header_size: float = 8.5, pad_y: float = 4.0,
    pad_x: float = 6.0,
) -> TableStyle:
    """Blue header with white bold text, zebra rows and a hairline between rows."""
    last = header_rows - 1
    commands: list[tuple] = [
        ("FONTNAME", (0, 0), (-1, -1), FONT),
        ("FONTSIZE", (0, 0), (-1, -1), size),
        ("TEXTCOLOR", (0, header_rows), (-1, -1), INK),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), pad_x), ("RIGHTPADDING", (0, 0), (-1, -1), pad_x),
        ("TOPPADDING", (0, 0), (-1, -1), pad_y), ("BOTTOMPADDING", (0, 0), (-1, -1), pad_y),
        ("BACKGROUND", (0, 0), (-1, last), BLUE),
        ("TEXTCOLOR", (0, 0), (-1, last), WHITE),
        ("FONTNAME", (0, 0), (-1, last), BOLD),
        ("FONTSIZE", (0, 0), (-1, last), header_size),
        ("LINEAFTER", (0, 0), (-2, last), 0.75, WHITE),
        ("LINEBELOW", (0, last), (-1, last), 1.6, BRIGHT_BLUE, 0),
        ("LINEBELOW", (0, header_rows), (-1, -1), 0.5, GRID),
    ]
    if zebra:
        commands.append(("ROWBACKGROUNDS", (0, header_rows), (-1, -1), [WHITE, ZEBRA]))
    commands += [("ALIGN", (col, 0), (col, -1), "RIGHT") for col in right]
    commands += [("ALIGN", (col, 0), (col, -1), "CENTER") for col in center]
    return TableStyle(commands)


def data_table(
    rows: list[list[Any]], col_widths: Sequence[float], *, right: Sequence[int] = (),
    center: Sequence[int] = (), extra: Sequence[tuple] = (), **style: Any,
) -> Table:
    """A branded table whose first row is the header; the header repeats when it splits."""
    table = Table(rows, colWidths=list(col_widths), repeatRows=1)
    table.setStyle(table_style(right=right, center=center, **style))
    if extra:
        table.setStyle(TableStyle(list(extra)))
    return table


def kpi_cards(
    items: Sequence[tuple[str, str] | tuple[str, str, colors.Color]], *, columns: int,
    width: float = CONTENT_W, gap: float = 6.0,
) -> Table:
    """Big-number cards: a value over its label, on a pale tint under a blue rule."""
    st = styles()
    rows_needed = math.ceil(len(items) / columns)
    card_w = (width - gap * (columns - 1)) / columns
    col_widths: list[float] = []
    for column in range(columns):
        col_widths.append(card_w)
        if column < columns - 1:
            col_widths.append(gap)
    data: list[list[Any]] = []
    heights: list[float | None] = []
    commands: list[tuple] = [
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    for row in range(rows_needed):
        cells: list[Any] = []
        for column in range(columns):
            index = row * columns + column
            if index < len(items):
                label, value, *tone = items[index]
                value_style = st["card-value"]
                if tone:
                    value_style = ParagraphStyle("brand-card-tone", parent=value_style, textColor=tone[0])
                cells.append([Paragraph(escape(value), value_style), Paragraph(escape(label), st["card-label"])])
                position = (column * 2, row * 2)
                commands += [
                    ("BACKGROUND", position, position, TINT),
                    ("LINEABOVE", position, position, 2.2, BLUE, 0),
                    ("TOPPADDING", position, position, 6), ("BOTTOMPADDING", position, position, 5),
                ]
            else:
                cells.append("")
            if column < columns - 1:
                cells.append("")
        data.append(cells)
        heights.append(None)
        if row < rows_needed - 1:
            data.append([""] * len(cells))
            heights.append(5)
    table = Table(data, colWidths=col_widths, rowHeights=heights)
    table.setStyle(TableStyle(commands))
    return table


def facts_strip(items: Sequence[tuple[str, str]], widths: Sequence[float]) -> Table:
    """Labelled facts in a row, between hairlines (trailer, temperature, states...).
    Values are Paragraph markup: escape any text that is not already markup."""
    st = styles()
    cells = [[Paragraph(escape(label), st["fact-label"]), Paragraph(value, st["fact-value"])]
             for label, value in items]
    table = Table([cells], colWidths=list(widths))
    table.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEABOVE", (0, 0), (-1, 0), 0.6, GRID), ("LINEBELOW", (0, 0), (-1, 0), 0.6, GRID),
        ("LINEAFTER", (0, 0), (-1, 0), 0.6, GRID),
        ("LINEBEFORE", (0, 0), (0, 0), 3, BLUE, 0),
    ]))
    return table


def callout(
    content: Flowable | Sequence[Flowable], *, tone: str = "info", width: float = CONTENT_W,
) -> Table:
    """A tinted box with a coloured bar on its left edge."""
    tint, bar = _TONES[tone]
    flowables = [content] if isinstance(content, Flowable) else list(content)
    table = Table([[flowables]], colWidths=[width])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), tint),
        ("LINEBEFORE", (0, 0), (0, 0), 3.2, bar, 0),
        ("LEFTPADDING", (0, 0), (-1, -1), 11), ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return table


_ROW_CHAR_LIMIT = 3000


def _message_chunks(message: str, limit: int = _ROW_CHAR_LIMIT) -> list[str]:
    """A table row cannot split across pages, so a message too long for one is
    carried over several rows, cut between words."""
    if len(message) <= limit:
        return [message]
    chunks: list[str] = []
    current = ""
    for word in message.split(" "):
        if current and len(current) + 1 + len(word) > limit:
            chunks.append(current)
            current = word
        else:
            current = f"{current} {word}" if current else word
    chunks.append(current)
    return chunks


def findings_table(findings: Sequence[Any], *, width: float = CONTENT_W) -> Table:
    """Validator findings, worst first: a severity chip, the code, then the message.
    Violations sit on a red tint and warnings on an amber one, so print keeps the
    order even without colour."""
    st = styles()
    ordered = sorted(findings, key=lambda finding: SEVERITY_RANK.get(finding.severity, len(SEVERITY_RANK)))
    chip_w = 78.0
    rows: list[list[Any]] = []
    commands: list[tuple] = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (0, -1), 10), ("RIGHTPADDING", (0, 0), (0, -1), 4),
        ("LEFTPADDING", (1, 0), (1, -1), 4), ("RIGHTPADDING", (1, 0), (1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, GRID),
    ]
    for finding in ordered:
        style = _SEVERITY.get(finding.severity, _SEVERITY["INFO"])
        for part, chunk in enumerate(_message_chunks(finding.message)):
            if part == 0:
                chip: Any = severity_chip(finding.severity, min_width=chip_w - 14)
                body = f"<b>{escape(finding.code)}</b><br/>{escape(chunk)}"
            else:
                chip, body = "", escape(chunk)
            index = len(rows)
            rows.append([chip, Paragraph(body, st["note"])])
            commands += [
                ("BACKGROUND", (0, index), (-1, index), style["tint"]),
                ("LINEBEFORE", (0, index), (0, index), 3.2, style["bar"], 0),
            ]
    table = Table(rows, colWidths=[chip_w, width - chip_w])
    table.setStyle(TableStyle(commands))
    return table


def arrow_chain(names: Sequence[str], *, bold: bool = False) -> str:
    """Paragraph markup that joins ``names`` (escaped here) with blue arrows."""
    arrow = f' <font color="{css(BRIGHT_BLUE)}"><b>&rarr;</b></font> '
    return arrow.join(f"<b>{escape(name)}</b>" if bold else escape(name) for name in names)


def leg_heading(number: str, title: str, *, width: float = CONTENT_W) -> Table:
    """A relay leg's title with its round number badge, over a hairline."""
    table = Table(
        [[Badge(number), Paragraph(escape(title), styles()["leg-title"])]],
        colWidths=[38, width - 38],
    )
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ("LINEBELOW", (0, 0), (-1, -1), 0.6, GRID),
    ]))
    return table
