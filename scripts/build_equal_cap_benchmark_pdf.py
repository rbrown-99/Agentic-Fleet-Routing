"""Build the externally shareable ACME Logistics Equal-Capacity Fleet Benchmark deck (13 landscape slides).

Customer-agnostic remake of the equal-packing-density multi-batch benchmark deck for external customer briefings:
* Zero customer names, competitor names, personal names, internal ticket IDs, store numbers, or calendar dates.
* Shows apples-to-apples performance when both routers operate under the same trailer capacity ceiling (1,960 cube
  matched to actual legacy loads) alongside full transparency on stricter 1,900 and 1,850 cube caps:
  - Primary 6 single-batch boards: 135 = 135 routes, -5.5% cost (-5.6% live on real Azure Maps roads), -4.3% miles, -11% stops
  - Combined 4 two-batch plans: 143 vs 144 routes, -7.8% cost (-8.9% live on Azure Maps), -20% stops
  - 3 unseen holdout days (5 boards): 89 = 89 routes, -8.3% cost (-6.0% even at strict 1,850 cube)
* Includes the upgraded studio ACME Logistics semi-truck cover and dedicated Microsoft Foundry + Agents wrapping
  the Core Deterministic Solver architecture slide (Slide 3).

Usage:
    cd Agentic-Fleet-Routing
    python scripts/build_equal_cap_benchmark_pdf.py
    python scripts/build_equal_cap_benchmark_pdf.py --preview "%TEMP%\\acme_equal_cap_preview"
"""
from __future__ import annotations

import argparse
import html
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_benchmark_pdf as shared  # reuse CSS base, ACME badge, studio truck loader, Foundry diagram

TRUCK_PNG = ROOT / "docs" / "assets" / "truck-acme.png"
OUT = ROOT / "docs" / "ACME-Equal-Cap-Fleet-Benchmark.pdf"

MINUS = "\u2212"
LEGACY_COLOR = "#A9B6C6"
AZURE_BLUE = "#0078D4"
AZURE_LIGHT = "#7CC4F8"
NAVY = "#0F2942"
GOOD_COLOR = "#0B7A45"

# Exact anonymized equal-capacity benchmark figures (10 primary sessions + 7 unseen holdout sessions + 6 live Azure Maps boards)
PRIMARY_SINGLE = [
    {"label": "Day A · Grocery", "day": "Day A", "batch": "Grocery", "leg": {"r": 31, "st": 72, "mi": 9145, "c": 45814}, "std": {"c": 43441}, "tho": {"r": 31, "st": 64, "mi": 8752, "c": 43441}},
    {"label": "Day A · Fresh (Mix)", "day": "Day A", "batch": "Fresh", "leg": {"r": 38, "st": 91, "mi": 11752, "c": 58301}, "std": {"c": 55480}, "tho": {"r": 38, "st": 81, "mi": 11305, "c": 55480}},
    {"label": "Day A · Frozen", "day": "Day A", "batch": "Frozen", "leg": {"r": 5, "st": 22, "mi": 887, "c": 6886}, "std": {"c": 6839}, "tho": {"r": 5, "st": 22, "mi": 873, "c": 6839}},
    {"label": "Day B · Grocery", "day": "Day B", "batch": "Grocery", "leg": {"r": 25, "st": 67, "mi": 5582, "c": 32317}, "std": {"c": 29550}, "tho": {"r": 25, "st": 58, "mi": 5010, "c": 29224}},
    {"label": "Day B · Fresh (Mix)", "day": "Day B", "batch": "Fresh", "leg": {"r": 32, "st": 88, "mi": 9315, "c": 48747}, "std": {"c": 47606}, "tho": {"r": 32, "st": 74, "mi": 9180, "c": 46400}},
    {"label": "Day B · Frozen", "day": "Day B", "batch": "Frozen", "leg": {"r": 4, "st": 20, "mi": 438, "c": 4950}, "std": {"c": 4885}, "tho": {"r": 4, "st": 20, "mi": 418, "c": 4885}},
]
PRIMARY_COMBO = [
    {"label": "Day A · Grocery + Frozen", "leg": {"r": 36, "st": 94, "mi": 10032, "c": 52700}, "std": {"c": 49717}, "tho": {"r": 36, "st": 82, "mi": 9619, "c": 49717}},
    {"label": "Day A · Fresh + Frozen", "leg": {"r": 43, "st": 113, "mi": 12639, "c": 65186}, "std": {"c": 60751}, "tho": {"r": 43, "st": 91, "mi": 12198, "c": 60751}},
    {"label": "Day B · Grocery + Frozen", "leg": {"r": 29, "st": 87, "mi": 6021, "c": 37267}, "std": {"c": 32568}, "tho": {"r": 29, "st": 67, "mi": 5412, "c": 32556}},
    {"label": "Day B · Fresh + Frozen", "leg": {"r": 36, "st": 108, "mi": 9753, "c": 53697}, "std": {"c": 50021}, "tho": {"r": 35, "st": 80, "mi": 9741, "c": 49643}},
]
HOLDOUT_SINGLE = [
    {"label": "Holdout 1 · Fresh (Mix)", "leg": {"r": 30, "st": 86, "mi": 8823, "c": 46471}, "std": {"c": 43038}, "tho": {"r": 30, "st": 71, "mi": 8366, "c": 42936}},
    {"label": "Holdout 2 · Grocery", "leg": {"r": 26, "st": 70, "mi": 5717, "c": 33365}, "std": {"c": 29649}, "tho": {"r": 26, "st": 56, "mi": 5139, "c": 29571}},
    {"label": "Holdout 2 · Frozen", "leg": {"r": 3, "st": 18, "mi": 362, "c": 4230}, "std": {"c": 4252}, "tho": {"r": 3, "st": 18, "mi": 362, "c": 4230}},
    {"label": "Holdout 3 · Grocery", "leg": {"r": 26, "st": 71, "mi": 8538, "c": 42700}, "std": {"c": 39126}, "tho": {"r": 26, "st": 63, "mi": 7776, "c": 39126}},
    {"label": "Holdout 3 · Frozen", "leg": {"r": 4, "st": 21, "mi": 747, "c": 6093}, "std": {"c": 5963}, "tho": {"r": 4, "st": 21, "mi": 707, "c": 5963}},
]
HOLDOUT_COMBO = [
    {"label": "Holdout 2 · Grocery + Frozen", "leg": {"r": 29, "st": 88, "mi": 6079, "c": 37594}, "std": {"c": 33338}, "tho": {"r": 29, "st": 66, "mi": 5613, "c": 33078}},
    {"label": "Holdout 3 · Grocery + Frozen", "leg": {"r": 30, "st": 92, "mi": 9285, "c": 48794}, "std": {"c": 45534}, "tho": {"r": 29, "st": 87, "mi": 8266, "c": 44590}},
]
LIVE_SINGLE = [
    {"label": ["Day A", "Grocery"], "leg": {"r": 31, "st": 72, "mi": 8581, "c": 40735}, "ai": {"r": 30, "st": 61, "mi": 8067, "c": 37336}},
    {"label": ["Day A", "Fresh"], "leg": {"r": 38, "st": 91, "mi": 12491, "c": 57527}, "ai": {"r": 39, "st": 78, "mi": 12331, "c": 56544}},
    {"label": ["Day A", "Frozen"], "leg": {"r": 5, "st": 22, "mi": 876, "c": 7151}, "ai": {"r": 5, "st": 22, "mi": 851, "c": 7078}},
    {"label": ["Day B", "Grocery"], "leg": {"r": 25, "st": 67, "mi": 6148, "c": 34467}, "ai": {"r": 25, "st": 57, "mi": 5615, "c": 30844}},
    {"label": ["Day B", "Fresh"], "leg": {"r": 32, "st": 88, "mi": 8984, "c": 44319}, "ai": {"r": 32, "st": 76, "mi": 8737, "c": 41828}},
    {"label": ["Day B", "Frozen"], "leg": {"r": 4, "st": 20, "mi": 430, "c": 5200}, "ai": {"r": 4, "st": 20, "mi": 415, "c": 5156}},
]
PARTS = {
    "legacy": {"starts": 26903, "driving": 121079, "stops": 49031, "total": 197015},
    "ai": {"starts": 26903, "driving": 115917, "stops": 43448, "total": 186269},
}
FILL_BANDS = [
    {"band": "Under 70%", "legacy": 1, "ai": 1},
    {"band": "70–85%", "legacy": 9, "ai": 27},
    {"band": "85–95%", "legacy": 102, "ai": 55},
    {"band": "95–100%", "legacy": 22, "ai": 52},
]
LIMITS = [
    {"label": "Legacy TMS", "sub": "as run across the six boards", "routes": 135, "over": 36, "pct": None},
    {"label": "1,960 cube", "sub": "equal capacity ceiling", "routes": 135, "over": 58, "pct": -5.5},
    {"label": "1,900 cube", "sub": "intermediate cap", "routes": 137, "over": 45, "pct": -3.9},
    {"label": "1,850 cube", "sub": "strict policy cap", "routes": 141, "over": 0, "pct": -2.7},
    {"label": "1,850 + 42k lb", "sub": "strict cube & tighter weight cap", "routes": 141, "over": 0, "pct": -1.9},
]
PROGRESS = [
    {"when": "ITERATION 1", "label": ["Initial baseline", "before top-off"], "routes": 152, "std": 11.1, "tho": 10.6},
    {"when": "ITERATION 2", "label": ["Far trucks filled", "with nearby stops"], "routes": 139, "std": 2.0, "tho": 1.5},
    {"when": "ITERATION 3", "label": ["Equal cap, best kept,", "cross-dock policy"], "routes": 133, "std": -3.4, "tho": -4.7},
    {"when": "ITERATION 4", "label": ["Lean VRP search", "pipeline"], "routes": 133, "std": -4.1, "tho": -4.9},
    {"when": "ITERATION 5", "label": ["Second-look", "top-off pass"], "routes": 131, "std": -4.8, "tho": -5.6},
]

esc = shared.esc
money = shared.money
signed = shared.signed
signed_dollars = shared.signed_dollars
gap = shared.gap


def thousands(v: float) -> str:
    return f"{v / 1000:.1f}k".replace(".0k", "k") if v >= 1000 else f"{v:,.0f}"


def below_text(pct_below: float) -> str:
    if abs(pct_below) < 0.05:
        return "level"
    return f"{MINUS}{pct_below:.1f}%" if pct_below > 0 else f"+{abs(pct_below):.1f}%"


def savings_bars_svg(single: list[dict], combo: list[dict], width: int, row_h: int = 36, bar_h: int = 13) -> str:
    label_w, right_pad, top = 236, 78, 36
    layout = [(f"ONE BATCH PER PLAN ({len(single)} SESSIONS)", single), (f"TWO BATCHES PLANNED TOGETHER ({len(combo)} SESSIONS)", combo)]
    vals = [-gap(r["tho"]["c"], r["leg"]["c"]) for r in single + combo] + [-gap(r["std"]["c"], r["leg"]["c"]) for r in single + combo]
    scale_max = max(14, int(math.ceil(max(vals) / 2.0)) * 2)
    plot_w = width - label_w - right_pad
    xs = lambda v: label_w + max(v, 0.0) / scale_max * plot_w  # noqa: E731
    height = top + sum(24 + len(g) * row_h for _, g in layout) + 56
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    for tick in range(0, scale_max + 1, 2):
        x = xs(tick)
        parts.append(f'<line x1="{x:.1f}" y1="{top - 8}" x2="{x:.1f}" y2="{height - 54}" stroke="#DCE4EE" stroke-width="1"/>')
        parts.append(f'<text x="{x:.1f}" y="{top - 14}" text-anchor="middle" font-size="11.5" fill="#52606D">{tick}%</text>')
    parts.append(f'<line x1="{label_w}" y1="{top - 8}" x2="{label_w}" y2="{height - 54}" stroke="#1E293B" stroke-width="2"/>')
    y = top
    for title, grp in layout:
        parts.append(f'<rect x="0" y="{y}" width="{label_w + 135}" height="17" fill="#fff"/>')
        parts.append(f'<text x="0" y="{y + 12}" font-family="Bahnschrift, Segoe UI" font-size="12" font-weight="700" letter-spacing="1.5" fill="{NAVY}">{title}</text>')
        y += 24
        for row in grp:
            std = -gap(row["std"]["c"], row["leg"]["c"])
            tho = -gap(row["tho"]["c"], row["leg"]["c"])
            y1 = y + (row_h - (2 * bar_h + 3)) / 2
            y2 = y1 + bar_h + 3
            parts.append(f'<text x="{label_w - 12}" y="{y + row_h / 2 + 5:.1f}" text-anchor="end" font-size="14" font-weight="600" fill="#1E293B">{esc(row["label"])}</text>')
            parts.append(f'<rect x="{label_w}" y="{y1:.1f}" width="{max(xs(std) - label_w, 2):.1f}" height="{bar_h}" rx="3" fill="{AZURE_LIGHT}"/>')
            parts.append(f'<text x="{xs(std) + 6:.1f}" y="{y1 + bar_h - 1:.1f}" font-size="11.5" fill="#52606D">{below_text(std)}</text>')
            parts.append(f'<rect x="{label_w}" y="{y2:.1f}" width="{max(xs(tho) - label_w, 2):.1f}" height="{bar_h}" rx="3" fill="{AZURE_BLUE}"/>')
            parts.append(f'<text x="{xs(tho) + 6:.1f}" y="{y2 + bar_h - 0.5:.1f}" font-size="12" font-weight="800" fill="{NAVY}">{below_text(tho)}</text>')
            y += row_h
    parts.append(
        f'<g transform="translate(0,{height - 40})">'
        f'<rect width="14" height="10" rx="2" fill="{AZURE_LIGHT}"/><text x="20" y="9" font-size="12" fill="#1E293B"><tspan font-weight="700">Standard search:</tspan> solves the board once</text>'
        f'<rect y="20" width="14" height="10" rx="2" fill="{AZURE_BLUE}"/><text x="20" y="29" font-size="12" fill="#1E293B"><tspan font-weight="700">Thorough search:</tspan> solves four nudged runs from the DC and keeps the cheapest compliant plan</text></g>'
    )
    parts.append("</svg>")
    return "".join(parts)


def stacked_equal_svg(width: int = 700, height: int = 290) -> str:
    rows = [{"label": "Legacy TMS", **PARTS["legacy"]}, {"label": "ACME AI Router", **PARTS["ai"]}]
    left, right, top, bar_h = 128, 98, 48, 76
    kinds = (("starts", "Truck starts", NAVY, "#fff"), ("driving", "Driving", AZURE_BLUE, "#fff"), ("stops", "Stops", AZURE_LIGHT, NAVY))
    peak = max(r["total"] for r in rows)
    scale = (width - left - right) / peak
    gap_h = 38
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    cursor = left
    for _, name, color, _ in kinds:
        parts.append(f'<rect x="{cursor}" y="12" width="14" height="11" rx="2" fill="{color}"/><text x="{cursor + 20}" y="22" font-size="13" fill="#1E293B">{name}</text>')
        cursor += 34 + len(name) * 8
    for i, row in enumerate(rows):
        y = top + i * (bar_h + gap_h)
        parts.append(f'<text x="{left - 14}" y="{y + bar_h / 2 + 5:.1f}" text-anchor="end" font-size="15.5" font-weight="700" fill="#1E293B">{esc(row["label"])}</text>')
        x = float(left)
        for key, _, color, ink in kinds:
            w = row[key] * scale
            parts.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="{bar_h}" fill="{color}"/>')
            parts.append(f'<text x="{x + w / 2:.1f}" y="{y + bar_h / 2 + 5:.1f}" text-anchor="middle" font-size="14" font-weight="700" fill="{ink}">{money(row[key])}</text>')
            x += w
        parts.append(f'<text x="{x + 10:.1f}" y="{y + bar_h / 2 + 6:.1f}" font-size="16.5" font-weight="800" fill="{NAVY}">{money(row["total"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def limits_wide_svg(width: int = 1086) -> str:
    label_w, col_w, top, row_h = 320, 128, 42, 76
    bars_w = width - label_w - 2 * col_w - 20
    peak = max(abs(r["pct"]) for r in LIMITS if r["pct"] is not None)
    height = top + row_h * len(LIMITS) + 6
    xs = lambda v: label_w + abs(v) / peak * (bars_w - 76)  # noqa: E731
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    parts.append(f'<text x="{label_w}" y="22" font-family="Bahnschrift, Segoe UI" font-size="12.5" font-weight="700" letter-spacing="1.5" fill="{NAVY}">COST VS LEGACY TMS</text>')
    for k, title in enumerate(("ROUTES", "OVER 1,850 CUBE")):
        parts.append(f'<text x="{width - col_w * (2 - k) + col_w / 2:.0f}" y="22" text-anchor="middle" font-family="Bahnschrift, Segoe UI" font-size="12.5" font-weight="700" letter-spacing="1.5" fill="{NAVY}">{title}</text>')
    for i in range(len(LIMITS)):
        y = top + i * row_h
        if i % 2 == 0:
            parts.append(f'<rect x="0" y="{y}" width="{width}" height="{row_h}" fill="#F4F7FB"/>')
    parts.append(f'<line x1="{label_w}" y1="{top - 8}" x2="{label_w}" y2="{height - 2}" stroke="#1E293B" stroke-width="2"/>')
    for i, r in enumerate(LIMITS):
        y = top + i * row_h
        mid = y + row_h / 2
        parts.append(f'<text x="14" y="{mid - 3:.1f}" font-size="18" font-weight="700" fill="#1E293B">{esc(r["label"])}</text>')
        parts.append(f'<text x="14" y="{mid + 17:.1f}" font-size="13" fill="#52606D">{esc(r["sub"])}</text>')
        if r["pct"] is None:
            parts.append(f'<text x="{label_w + 14}" y="{mid + 5:.1f}" font-size="14.5" fill="#52606D">legacy TMS routes as run (baseline)</text>')
        else:
            parts.append(f'<rect x="{label_w}" y="{mid - 16:.1f}" width="{xs(r["pct"]) - label_w:.1f}" height="32" rx="4" fill="{AZURE_BLUE}"/>')
            parts.append(f'<text x="{xs(r["pct"]) + 10:.1f}" y="{mid + 7:.1f}" font-size="19" font-weight="800" fill="{NAVY}">{signed(r["pct"])}</text>')
        for k, key in enumerate(("routes", "over")):
            cc = GOOD_COLOR if (key == "over" and r[key] == 0) else ("#A8201A" if key == "over" and r[key] > 0 else "#1E293B")
            parts.append(f'<text x="{width - col_w * (2 - k) + col_w / 2:.0f}" y="{mid + 8:.1f}" text-anchor="middle" font-size="21" font-weight="800" fill="{cc}">{r[key]}</text>')
    parts.append("</svg>")
    return "".join(parts)


def progress_wide_svg(width: int = 1100, height: int = 440) -> str:
    left, right, top, bottom = 74, 40, 34, 130
    ymin, ymax = -8.0, 13.0
    plot_h = height - top - bottom
    ys = lambda v: top + (ymax - v) / (ymax - ymin) * plot_h  # noqa: E731
    pad = 86
    step = (width - left - right - 2 * pad) / (len(PROGRESS) - 1)
    xs = lambda i: left + pad + i * step  # noqa: E731
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    for tick in range(-8, 14, 4):
        parts.append(f'<line x1="{left}" y1="{ys(tick):.1f}" x2="{width - right}" y2="{ys(tick):.1f}" stroke="#DCE4EE"/>')
        parts.append(f'<text x="{left - 10}" y="{ys(tick) + 4:.1f}" text-anchor="end" font-size="12.5" fill="#52606D">{signed(tick, 0) if tick else "0"}</text>')
    parts.append(f'<line x1="{left}" y1="{ys(0):.1f}" x2="{width - right}" y2="{ys(0):.1f}" stroke="#1E293B" stroke-width="2.2"/>')
    parts.append(f'<text x="{width - right}" y="{ys(0) - 8:.1f}" text-anchor="end" font-family="Bahnschrift, Segoe UI" font-size="12.5" font-weight="700" letter-spacing="1.4" fill="#1E293B">LEGACY TMS = 0%</text>')
    parts.append(f'<text x="{left - 8}" y="{top - 14}" text-anchor="end" font-size="12" fill="#52606D">cost vs Legacy</text>')
    parts.append(f'<rect x="{left}" y="{ys(0):.1f}" width="{width - left - right}" height="{ys(ymin) - ys(0):.1f}" fill="#0B7A45" fill-opacity=".07"/>')
    for key, color in (("std", AZURE_LIGHT), ("tho", AZURE_BLUE)):
        pts = [(xs(i), ys(p[key])) for i, p in enumerate(PROGRESS)]
        parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}" fill="none" stroke="{color}" stroke-width="{4 if key == "tho" else 3}" stroke-linejoin="round" stroke-linecap="round"/>')
        for i, p in enumerate(PROGRESS):
            x, y, val = xs(i), ys(p[key]), p[key]
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{7 if key == "tho" else 5.5}" fill="#fff" stroke="{color}" stroke-width="3.2"/>')
            if key == "tho":
                dy = -14 if (val >= 0 or i <= 1) else 26
            elif i >= 2:
                dy = -14
            else:
                continue
            parts.append(f'<text x="{x:.1f}" y="{y + dy:.1f}" text-anchor="middle" font-size="{14.5 if key == "tho" else 12.5}" font-weight="{800 if key == "tho" else 600}" fill="{NAVY if key == "tho" else "#3B6E9C"}">{signed(val)}</text>')
    for i, p in enumerate(PROGRESS):
        x = xs(i)
        parts.append(f'<line x1="{x:.1f}" y1="{ys(ymin):.1f}" x2="{x:.1f}" y2="{ys(ymin) + 8:.1f}" stroke="#52606D"/>')
        parts.append(f'<text x="{x:.1f}" y="{ys(ymin) + 27:.1f}" text-anchor="middle" font-family="Bahnschrift, Segoe UI" font-size="12.5" font-weight="700" letter-spacing="1" fill="{NAVY}">{esc(p["when"])}</text>')
        for j, line in enumerate(p["label"]):
            parts.append(f'<text x="{x:.1f}" y="{ys(ymin) + 45 + j * 15:.1f}" text-anchor="middle" font-size="12.5" fill="#1E293B">{esc(line)}</text>')
        parts.append(f'<text x="{x:.1f}" y="{ys(ymin) + 82:.1f}" text-anchor="middle" font-family="Bahnschrift, Segoe UI" font-size="13" font-weight="700" fill="{GOOD_COLOR if p["routes"] <= 131 else "#52606D"}">{p["routes"]} routes</text>')
    parts.append(
        f'<g transform="translate({left},{height - 30})"><circle cx="6" cy="-4" r="5" fill="#fff" stroke="{AZURE_LIGHT}" stroke-width="3"/>'
        f'<text x="18" y="0" font-size="12.5" fill="#1E293B"><tspan font-weight="700">Standard search:</tspan> solves the board once</text>'
        f'<circle cx="6" cy="16" r="6" fill="#fff" stroke="{AZURE_BLUE}" stroke-width="3"/><text x="18" y="20" font-size="12.5" fill="#1E293B">'
        f'<tspan font-weight="700">Thorough search:</tspan> solves four nudged runs from the DC and keeps the cheapest compliant plan</text></g>'
    )
    parts.append("</svg>")
    return "".join(parts)


def page(n: int, kicker: str, title: str, body: str, total: int) -> str:
    return f"""
<section class="slide" id="s{n}">
  <div class="hdr"><div><div class="kicker">{esc(kicker)}</div><h1>{esc(title)}</h1></div><div class="logo">{shared.acme_badge_svg(False)}</div></div>
  <div class="body">{body}</div>
  <div class="road"><span>ACME LOGISTICS  ·  AGENTIC FLEET ROUTING ON MICROSOFT FOUNDRY &amp; AZURE</span><span>EQUAL-CAPACITY BENCHMARK  ·  {n} / {total}</span></div>
</section>"""


def slide_cover(truck_uri: str) -> str:
    return f"""
<section class="slide" id="s1" style="background:linear-gradient(180deg,#081A2E 0%,#0E3D6E 48%,#2B8BC8 100%)">
  <div style="position:absolute;left:0;top:315px">{shared.mountains_svg()}</div>
  <div style="position:absolute;left:0;top:562px;width:1280px;height:158px;background:linear-gradient(180deg,#24303F 0%,#18212C 100%)"></div>
  <div style="position:absolute;left:0;top:562px;width:1280px;height:4px;background:#E2E8F0"></div>
  <div style="position:absolute;left:0;top:636px;width:1280px;height:7px;background:repeating-linear-gradient(90deg,#F2B705 0 70px,transparent 70px 130px)"></div>
  <div style="position:absolute;left:0;top:703px;width:1280px;height:4px;background:#E2E8F0"></div>
  <div style="position:absolute;left:500px;top:430px;width:736px;height:190px">
    <div style="position:absolute;left:14px;top:174px;width:708px;height:20px;border-radius:50%;background:radial-gradient(ellipse at center,rgba(0,0,0,.6) 0%,rgba(0,0,0,.22) 55%,rgba(0,0,0,0) 80%)"></div>
    <div style="position:absolute;left:715px;top:122px;width:90px;height:52px;background:radial-gradient(ellipse at left center,rgba(255,232,140,.45) 0%,rgba(255,232,140,0) 75%);pointer-events:none"></div>
    <img src="{truck_uri}" alt="ACME Logistics refrigerated semi-truck" style="width:736px;height:auto;display:block;position:relative;z-index:2;filter:drop-shadow(0 6px 10px rgba(0,0,0,.3))"/>
    <div style="position:absolute;left:12px;top:34px;width:468px;z-index:3;text-align:center;pointer-events:none">
      <div style="font:900 22px/1.05 'Segoe UI Black','Segoe UI',sans-serif;color:#0F2942;letter-spacing:1.4px">ACME LOGISTICS  ·  FLEET AI</div>
      <div style="font:700 11.5px/1.2 Bahnschrift,'Segoe UI',sans-serif;color:#0078D4;letter-spacing:3.2px;margin-top:5px">POWERED BY MICROSOFT FOUNDRY &amp; AZURE MAPS</div>
    </div>
  </div>
  <div style="position:absolute;left:0;top:0;width:24px;height:562px;background:repeating-linear-gradient(135deg,#00B7C3 0 12px,#0F2942 12px 24px)"></div>
  <div style="position:absolute;left:74px;top:42px;background:#fff;border-radius:14px;padding:10px 18px;height:62px;display:flex;align-items:center;box-shadow:0 6px 18px rgba(0,0,0,.24)">{shared.acme_badge_svg(True)}</div>
  <div style="position:absolute;left:74px;top:124px;width:760px;color:#fff;z-index:4">
    <div style="font:700 14.5px Bahnschrift,'Segoe UI';letter-spacing:3.4px;text-transform:uppercase;color:#9AD7FA">Agentic Fleet Routing  ·  Equal-Capacity Benchmark</div>
    <div style="font:900 56px/1.05 'Segoe UI Black','Segoe UI';margin:10px 0 12px;text-shadow:0 3px 14px rgba(8,26,46,.35)">Legacy TMS vs.<br>Agentic Fleet Routing</div>
    <div style="font:400 19.5px/1.34 'Segoe UI';color:#E2F2FE;max-width:650px;text-shadow:0 2px 8px rgba(8,26,46,.35)">Routes, cost, miles and stops across five real multi-temperature operating days — measured on an equal trailer capacity ceiling, plus live Azure Maps truck-road validation.</div>
    <div style="margin-top:16px;display:flex;align-items:center;gap:12px;flex-wrap:nowrap">
      <span style="display:inline-block;white-space:nowrap;background:#0078D4;padding:8px 16px;border-radius:8px;font:700 14px Bahnschrift,'Segoe UI';letter-spacing:1.8px;text-transform:uppercase;box-shadow:0 4px 12px rgba(0,0,0,.24)">5.5%–8.9% Lower Cost</span>
      <span style="display:inline-block;white-space:nowrap;background:rgba(8,26,46,.78);border:1.5px solid rgba(154,215,250,.55);padding:7px 14px;border-radius:8px;font:700 13.5px Bahnschrift,'Segoe UI';letter-spacing:1.3px;box-shadow:0 4px 12px rgba(0,0,0,.22)">MICROSOFT FOUNDRY · AZURE MAPS · OR-TOOLS</span>
    </div>
  </div>
</section>"""


def slide_scoreboard(total: int) -> str:
    body = f"""
<div class="band">Primary benchmark boards <small>Two operating days · six single-batch sessions on an equal 1,960 cube ceiling</small></div>
<div class="signs">
  {shared.sign("Routes", "135 = 135", "Legacy 135 · AI Router 135")}
  {shared.sign("Cost", f"{MINUS}5.5%", "$186,269 vs $197,015")}
  {shared.sign("Miles", f"{MINUS}4.3%", "35,538 vs 37,119 miles")}
  {shared.sign("Stops", f"{MINUS}11%", "319 vs 360 store deliveries")}
</div>
<div class="band" style="margin-top:18px">Three unseen holdout days <small>Never used during tuning · five single-batch boards built from scratch</small></div>
<div class="signs">
  {shared.sign("Routes", "89 = 89", "Legacy 89 · AI Router 89", blue=True)}
  {shared.sign("Cost", f"{MINUS}8.3%", "$121,826 vs $132,859", blue=True)}
  {shared.sign("Miles", f"{MINUS}7.6%", "22,350 vs 24,187 miles", blue=True)}
  {shared.sign("Stops", f"{MINUS}14%", "229 vs 266 store deliveries", blue=True)}
</div>
<div class="foot" style="margin-top:12px;font-size:13px"><b>Full transparency on strict limits:</b> Even when held strictly to 1,850 cube (0 loads over cap vs. 36 legacy loads over cap), the AI router remains <b>2.7% cheaper</b> on the primary boards and <b>6.0% cheaper</b> on the three unseen holdout days (Slides 9 &amp; 10). Live on Azure Maps roads, matched-cap savings widen to <b>{MINUS}5.6%</b> single-batch and <b>{MINUS}8.9%</b> two-batch (Slide 12).</div>
<div class="card" style="margin-top:10px;padding:11px 18px;display:grid;grid-template-columns:1fr 3.6fr;gap:20px;font-size:13px;line-height:1.42">
  <div><div class="tagline" style="margin-bottom:2px">Standard search</div>Solves the order board once with deterministic OR-Tools CVRPTW.</div>
  <div><div class="tagline" style="margin-bottom:2px">Thorough search (production default)</div>Runs four independent solves from the DC with up to 1% leg-cost perturbations, prices every candidate plan on the exact fleet rate card, and keeps the cheapest compliant plan.</div>
</div>"""
    return page(2, "The scoreboard", "Level on routes, 5.5% to 8.3% lower on cost, miles and stops", body, total)


def slide_architecture(total: int) -> str:
    return page(3, "Reference architecture · Microsoft Foundry", "Microsoft Foundry & Agents wrapping the optimization core", f'<div style="margin-top:-2px">{shared.foundry_architecture_svg()}</div>', total)


def slide_cost(total: int) -> str:
    body = f'<div class="card" style="padding:14px 18px 8px">{savings_bars_svg(PRIMARY_SINGLE, PRIMARY_COMBO, 1088)}</div>'
    return page(4, "Cost vs Legacy TMS", "Every one of ten sessions costs less: 0.7% to 12.6% below Legacy TMS", body, total)


def slide_boards(total: int) -> str:
    def row_html(r: dict) -> str:
        p, t = r["leg"], r["tho"]
        g = gap(t["c"], p["c"])
        bar_w = min(100, abs(g) / 13 * 100) * 0.55
        return (
            f'<tr><td>{esc(r["label"])}</td>'
            f'<td>{p["r"]} &rarr; <b>{t["r"]}</b></td>'
            f'<td>{p["st"]} &rarr; <b>{t["st"]}</b></td>'
            f'<td>{p["mi"]:,} &rarr; <b>{t["mi"]:,}</b></td>'
            f'<td>{money(p["c"])}</td><td><b>{money(t["c"])}</b></td>'
            f'<td style="text-align:left;width:168px"><span class="pill g">{signed(g)}</span>'
            f'<span style="display:inline-block;vertical-align:middle;margin-left:8px;height:10px;width:{bar_w:.0f}px;background:{GOOD_COLOR};border-radius:3px"></span></td></tr>'
        )

    def tot_html(label: str, rows: list[dict]) -> str:
        pr, ar = sum(r["leg"]["r"] for r in rows), sum(r["tho"]["r"] for r in rows)
        ps, as_ = sum(r["leg"]["st"] for r in rows), sum(r["tho"]["st"] for r in rows)
        pm, am = sum(r["leg"]["mi"] for r in rows), sum(r["tho"]["mi"] for r in rows)
        pc, ac = sum(r["leg"]["c"] for r in rows), sum(r["tho"]["c"] for r in rows)
        g = gap(ac, pc)
        return (
            f'<tr class="total"><td>{label}</td><td>{pr} &rarr; {ar}</td><td>{ps} &rarr; {as_}</td>'
            f'<td>{pm:,} &rarr; {am:,}</td><td>{money(pc)}</td><td>{money(ac)}</td>'
            f'<td style="text-align:left"><span class="pill g">{signed(g)}</span></td></tr>'
        )

    body = f"""
<div class="card" style="padding:11px 16px 8px">
  <table style="font-size:13.8px">
    <tr><th>Session (Thorough search · equal cap)</th><th>Routes</th><th>Stops</th><th>Miles</th><th>Legacy cost</th><th>AI cost</th><th style="text-align:left">AI vs Legacy</th></tr>
    {''.join(row_html(r) for r in PRIMARY_SINGLE)}{tot_html("Six single-batch boards", PRIMARY_SINGLE)}
    <tr class="sub"><td colspan="7">Two temperature batches co-planned together vs. sum of Legacy TMS separate runs</td></tr>
    {''.join(row_html(r) for r in PRIMARY_COMBO)}{tot_html("Four two-batch plans", PRIMARY_COMBO)}
  </table>
</div>
<div class="foot">Thorough search keeps the cheapest compliant plan across four nudged runs from the DC. Both sides carry the exact same store orders and are priced identically on the fleet per-minute rate card.</div>"""
    return page(5, "Board by board", "Routes, stops, miles and cost across all ten sessions", body, total)


def slide_where(total: int) -> str:
    leg, ai = PARTS["legacy"], PARTS["ai"]
    body = f"""
<div style="display:grid;grid-template-columns:1.88fr 1fr;gap:20px">
  <div class="card" style="padding:13px 20px">
    <div class="tagline" style="margin-bottom:4px">Six single-batch boards · Thorough search</div>
    {stacked_equal_svg(695, 278)}
    <div class="foot" style="margin-top:8px">
      Truck starts ($199.29), driving ($2.99/min), and store stop service ($2.27/min = $136.20 per 60-min stop) are priced identically on both sides. Of Legacy TMS's <b>77</b> second deliveries to a store, <b>69</b> split orders that fit a single truck (median split piece 268 cube); the AI router reduces second deliveries to <b>31</b>.
    </div>
  </div>
  <div style="display:grid;gap:14px;align-content:start">
    {shared.stat("Truck starts", "No change", "135 trucks on each side ($26,903)", style="plain")}
    {shared.stat("Driving cost", signed_dollars(ai["driving"] - leg["driving"]), f"{signed(gap(ai['driving'], leg['driving']))} · 35,538 vs 37,119 miles")}
    {shared.stat("Stop service", signed_dollars(ai["stops"] - leg["stops"]), f"{signed(gap(ai['stops'], leg['stops']))} · 319 vs 360 stops (31 vs 77 2nd drops)")}
  </div>
</div>
<div class="card" style="margin-top:14px;padding:11px 20px;display:flex;gap:28px;align-items:baseline;justify-content:space-between">
  <div style="display:flex;gap:22px;align-items:baseline"><div class="tagline">Net total (6 boards)</div><div style="font-size:18.5px"><b>{signed_dollars(ai['total'] - leg['total'])}</b> on {money(leg['total'])} (<b>{signed(gap(ai['total'], leg['total']))}</b>)</div></div>
  <div style="font-size:14.5px;color:{GOOD_COLOR};font-weight:700">Two-batch combined (4 plans): {MINUS}$16,183 ({MINUS}7.8%)</div>
</div>"""
    return page(6, "Where the savings come from", "The same 135 trucks, less driving, and 60% fewer split deliveries", body, total)


def slide_miles_stops(total: int) -> str:
    mi_groups = [{"label": [r["day"], r["batch"]], "legacy": r["leg"]["mi"], "ai": r["tho"]["mi"], "note": signed(gap(r["tho"]["mi"], r["leg"]["mi"]), 0)} for r in PRIMARY_SINGLE]
    st_groups = [{"label": [r["day"], r["batch"]], "legacy": r["leg"]["st"], "ai": r["tho"]["st"], "note": signed(gap(r["tho"]["st"], r["leg"]["st"]), 0)} for r in PRIMARY_SINGLE]
    body = f"""
<div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">
  <div class="card" style="padding:12px 14px 6px">
    <h2>Miles <span class="muted" style="font-size:14.5px;font-weight:600">35,538 vs 37,119 ({MINUS}4.3%)</span></h2>
    {shared.columns_svg(mi_groups, 524, 424, thousands)}
  </div>
  <div class="card" style="padding:12px 14px 6px">
    <h2>Store deliveries <span class="muted" style="font-size:14.5px;font-weight:600">319 vs 360 ({MINUS}11%)</span></h2>
    {shared.columns_svg(st_groups, 524, 424)}
  </div>
</div>
<div class="foot">Fewer highway miles on every single board and fewer or equal store deliveries on all six boards — cutting up to 16% of redundant stops on high-density days.</div>"""
    return page(7, "Miles and stops", "Fewer miles on every board and fewer stops on all grocery & fresh runs", body, total)


def slide_loading(total: int) -> str:
    groups = [{"label": [b["band"]], "legacy": b["legacy"], "ai": b["ai"]} for b in FILL_BANDS]
    body = f"""
<div style="display:grid;grid-template-columns:1.75fr 1fr;gap:22px">
  <div class="card" style="padding:12px 18px 6px">
    <div class="tagline" style="margin-bottom:2px">Routes by trailer cube utilization (share of 1,960 cap)</div>
    {shared.columns_svg(groups, 690, 412)}
    <div class="foot" style="margin:0 0 6px">Both routers move the exact same store freight on the exact same 135 trucks — proving savings come from cleaner sequencing and stop consolidation, not over-packing.</div>
  </div>
  <div style="display:grid;gap:14px;align-content:start">
    {shared.stat("Average load", "1,789", "cube per truck · Legacy TMS 1,789 (identical)", style="plain")}
    {shared.stat("Heaviest route", "1,960", "cube · Legacy TMS 1,959 (equal ceiling)", style="plain")}
    {shared.stat("Routes >=95% full", "52", "of 135 trucks · Legacy TMS 22 of 135", style="plain")}
    {shared.stat("Weight violations", "0", "0 trucks >44k lb (Legacy TMS had 1)", style="")}
  </div>
</div>"""
    return page(8, "Trailer loading & packing density", "Identical 1,789 average load on the same 135 trucks", body, total)


def slide_cube(total: int) -> str:
    body = f"""
<div class="card" style="padding:12px 20px 10px">{limits_wide_svg(1086)}</div>
<div class="foot" style="margin-top:12px">Six single-batch boards, Thorough search, holding all regional weight limits (44k / 43k / 40k lb) and stop caps constant. Tightening the cap from 1,960 to strict 1,850 removes all 36 over-cap loads (0 over 1,850) while still finishing <b>2.7% below Legacy TMS</b>.</div>"""
    return page(9, "Capacity sensitivity", "Held strictly to 1,850 cube: 0 trucks over cap and still 2.7% cheaper", body, total)


def slide_holdout(total: int) -> str:
    how = (
        "<b>Zero-leakage holdout test:</b> Three completely unseen operating days never used during solver tuning. "
        "The AI router receives only each store's order quantities (cube, weight, pallets) and builds every route from scratch "
        "with zero visibility into legacy trucks, stop sequences, or splits."
    )
    body = f"""
<div style="display:grid;grid-template-columns:1.88fr 1fr;gap:20px">
  <div class="card" style="padding:11px 16px 8px">
    {savings_bars_svg(HOLDOUT_SINGLE, HOLDOUT_COMBO, 705, row_h=33, bar_h=12)}
    <div style="margin:6px 2px 2px;padding:9px 13px;background:#F4F7FB;border-radius:10px;font-size:13px;line-height:1.4">{how}</div>
  </div>
  <div style="display:grid;gap:12px;align-content:start">
    {shared.stat("Routes", "89 = 89", "on the five unseen single-batch boards", style="plain")}
    {shared.stat("Cost (equal cap)", f"{MINUS}8.3%", "$121,826 vs $132,859")}
    {shared.stat("Miles & stops", f"{MINUS}7.6% · {MINUS}14%", "22,350 vs 24,187 mi · 229 vs 266 stops")}
    {shared.stat("Strict 1,850 cap", f"{MINUS}6.0%", "91 vs 89 routes · still 6.0% cheaper")}
  </div>
</div>
<div class="foot">Even after adjusting for the 0.7-point reconstruction margin checked against primary order boards, unseen holdout days maintain a 7.6% matched-cap advantage and 5.3%+ strict-cap advantage.</div>"""
    return page(10, "Unseen holdout validation", "Three unseen days: 89 = 89 routes and 8.3% cheaper", body, total)


def slide_progress(total: int) -> str:
    body = f"""
<div class="card" style="padding:12px 18px 6px">{progress_wide_svg(1100, 444)}</div>
<div class="foot" style="margin-top:10px">Same five core boards (131 legacy trucks) priced identically across all five calibration milestones — moving from +10.6% to {MINUS}5.6% in rapid iterative tuning.</div>"""
    return page(11, "Calibration trajectory", "From +11% to −6% against Legacy TMS in five rapid iterations", body, total)


def slide_live(total: int) -> str:
    p_r = sum(r["leg"]["r"] for r in LIVE_SINGLE)
    a_r = sum(r["ai"]["r"] for r in LIVE_SINGLE)
    p_st = sum(r["leg"]["st"] for r in LIVE_SINGLE)
    a_st = sum(r["ai"]["st"] for r in LIVE_SINGLE)
    p_mi = sum(r["leg"]["mi"] for r in LIVE_SINGLE)
    a_mi = sum(r["ai"]["mi"] for r in LIVE_SINGLE)
    p_c = sum(r["leg"]["c"] for r in LIVE_SINGLE)
    a_c = sum(r["ai"]["c"] for r in LIVE_SINGLE)
    groups = [{"label": r["label"], "legacy": r["leg"]["c"], "ai": r["ai"]["c"], "note": signed(gap(r["ai"]["c"], r["leg"]["c"]))} for r in LIVE_SINGLE]
    body = f"""
<div style="display:grid;grid-template-columns:1.78fr 1fr;gap:22px">
  <div class="card" style="padding:12px 16px 6px">
    <div class="tagline" style="margin-bottom:2px">Live Azure Maps truck road matrix · Six single-batch boards</div>
    {shared.columns_svg(groups, 682, 392, shared.dollars_k)}
  </div>
  <div style="display:grid;gap:12px;align-content:start">
    {shared.stat("Routes", f"{a_r} = {p_r}", f"Legacy {p_r} · AI Router {a_r} (matched)", style="plain")}
    {shared.stat("Live cost", signed(gap(a_c, p_c)), f"{money(a_c)} vs {money(p_c)} (two-batch: {MINUS}8.9%)")}
    {shared.stat("Live miles & stops", f"{signed(gap(a_mi, p_mi))} · {signed(gap(a_st, p_st), 0)}", f"{a_mi:,} vs {p_mi:,} mi · {a_st} vs {p_st} stops")}
    <div class="stat" style="text-align:center;padding:10px 14px"><span class="pill g" style="font-size:14.5px;padding:4px 14px">0 late stops across all 10 live road plans</span></div>
  </div>
</div>
<div class="foot" style="margin-top:10px">Solved live on Azure Maps Commercial Truck route matrices (traffic off, 7-day shared Redis cache) using Thorough multi-start search. Both routers are scored on the exact same road matrix and fleet rate card.</div>"""
    return page(12, "Live on real truck roads", f"Real Azure Maps roads confirm {signed(gap(a_c, p_c))} single-batch & {MINUS}8.9% two-batch", body, total)


def slide_playbook(total: int) -> str:
    return shared.slide_playbook(total)


def build_slides() -> list[str]:
    truck = shared.img_uri(TRUCK_PNG, 1500)
    makers = [
        slide_scoreboard,
        slide_architecture,
        slide_cost,
        slide_boards,
        slide_where,
        slide_miles_stops,
        slide_loading,
        slide_cube,
        slide_holdout,
        slide_progress,
        slide_live,
        slide_playbook,
    ]
    total = len(makers) + 1
    return [slide_cover(truck)] + [m(total) for m in makers]


def render_html(slides: list[str]) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<title>ACME Logistics: Equal-Capacity Agentic Fleet Routing Benchmark</title>'
        f'<style>{shared.CSS}</style></head><body>{"".join(slides)}</body></html>'
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--preview", type=Path, help="optional directory to save slide-N.png previews")
    args = parser.parse_args(argv)

    slides = build_slides()
    with tempfile.TemporaryDirectory() as work:
        deck = Path(work) / "deck.html"
        deck.write_text(render_html(slides), encoding="utf-8")
        shared.print_pdf(deck, args.out)
        if args.preview:
            args.preview.mkdir(parents=True, exist_ok=True)
            for i, slide in enumerate(slides, 1):
                single = args.preview / f"slide-{i:02d}.html"
                single.write_text(render_html([slide]), encoding="utf-8")
                shared.screenshot(single, args.preview / f"slide-{i:02d}.png")
    print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes, {len(slides)} slides)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
