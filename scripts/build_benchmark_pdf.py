"""Build the externally shareable ACME Logistics Fleet Routing Performance Benchmark deck (13 landscape slides).

Customer-agnostic version of the executive comparison deck for external customer briefings:
* Zero customer names, competitor names, personal names, internal ticket IDs, store numbers, or calendar dates.
* Uses real, anonymized live Azure Maps road-matrix benchmarks across two production multi-temperature distribution centers:
  - DC West (Single-Trailer Urban & Mountain, 10 live boards + 3 unseen holdout days)
  - DC Mountain (Multi-State LCV Doubles & Relay, 4 live boards)
* Includes an upgraded studio-rendered ACME Logistics semi-truck cover and a dedicated Microsoft Foundry + Agents
  wrapping the Core Deterministic Solver architecture slide (Slide 3).

Usage:
    cd Agentic-Fleet-Routing
    python scripts/build_benchmark_pdf.py
    python scripts/build_benchmark_pdf.py --preview "%TEMP%\\acme_benchmark_preview"
"""
from __future__ import annotations

import argparse
import base64
import html
import io
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRUCK_PNG = ROOT / "docs" / "assets" / "truck-acme.png"
OUT = ROOT / "docs" / "ACME-Fleet-Routing-Benchmark.pdf"

MINUS = "\u2212"
LEGACY_COLOR = "#A9B6C6"
AZURE_BLUE = "#0078D4"
NAVY = "#0F2942"
AZURE_LIGHT = "#7CC4F8"
TEAL = "#00A3B4"
GOOD_COLOR = "#0B7A45"
WARN_COLOR = "#B45309"

BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
)

# Real anonymized live road-matrix benchmark figures (DC West: 10 sessions; DC Mountain: 4 boards)
DC_WEST_SINGLE = [
    {"label": "Day A · Grocery", "legacy": {"r": 31, "st": 72, "mi": 8600, "c": 39013, "max": 1905}, "ai": {"r": 33, "st": 59, "mi": 8579, "c": 38606, "max": 1850}, "matched_pct": -8.3},
    {"label": "Day A · Fresh (Mix)", "legacy": {"r": 38, "st": 91, "mi": 12381, "c": 55815, "max": 1887}, "ai": {"r": 40, "st": 78, "mi": 12542, "c": 56531, "max": 1850}, "matched_pct": -1.7},
    {"label": "Day A · Frozen", "legacy": {"r": 5, "st": 22, "mi": 880, "c": 6997, "max": 1905}, "ai": {"r": 6, "st": 22, "mi": 988, "c": 7473, "max": 1843}, "matched_pct": -1.0},
    {"label": "Day B · Grocery", "legacy": {"r": 25, "st": 67, "mi": 6069, "c": 33233, "max": 1959}, "ai": {"r": 27, "st": 57, "mi": 5713, "c": 31631, "max": 1850}, "matched_pct": -10.5},
    {"label": "Day B · Fresh (Mix)", "legacy": {"r": 32, "st": 88, "mi": 9068, "c": 43576, "max": 1848}, "ai": {"r": 34, "st": 76, "mi": 9188, "c": 43580, "max": 1818}, "matched_pct": -5.6},
    {"label": "Day B · Frozen", "legacy": {"r": 4, "st": 20, "mi": 429, "c": 5288, "max": 1877}, "ai": {"r": 5, "st": 20, "mi": 438, "c": 5526, "max": 1833}, "matched_pct": -0.8},
]
DC_WEST_COMBO = [
    {"label": "Day A · Grocery + Frozen", "legacy": {"r": 36, "st": 94, "mi": 9478, "c": 45828, "max": 1905}, "ai": {"r": 38, "st": 78, "mi": 9534, "c": 45418, "max": 1850}, "matched_pct": -8.1},
    {"label": "Day A · Fresh + Frozen", "legacy": {"r": 43, "st": 113, "mi": 13261, "c": 60993, "max": 1905}, "ai": {"r": 46, "st": 87, "mi": 13566, "c": 61533, "max": 1850}, "matched_pct": -5.9},
    {"label": "Day B · Grocery + Frozen", "legacy": {"r": 29, "st": 87, "mi": 6504, "c": 37803, "max": 1959}, "ai": {"r": 31, "st": 71, "mi": 6113, "c": 35809, "max": 1850}, "matched_pct": -12.8},
    {"label": "Day B · Fresh + Frozen", "legacy": {"r": 36, "st": 108, "mi": 9440, "c": 46998, "max": 1877}, "ai": {"r": 38, "st": 84, "mi": 9468, "c": 46141, "max": 1841}, "matched_pct": -10.5},
]
DC_WEST_PARTS = {
    "legacy": {"starts": 26903, "driving": 114978, "stops": 42040, "total": 183922, "splits": 56},
    "ai": {"starts": 28898, "driving": 114497, "stops": 39952, "total": 183347, "splits": 25},
}
DC_WEST_FILL = [
    {"band": "Under 70%", "legacy": 1, "ai": 8},
    {"band": "70–85%", "legacy": 6, "ai": 24},
    {"band": "85–95%", "legacy": 19, "ai": 46},
    {"band": "95–100%", "legacy": 72, "ai": 67},
    {"band": ">1,850 cap", "legacy": 36, "ai": 0},
]
DC_WEST_LIMITS = [
    {"label": "Legacy TMS", "sub": "as run (manual >1,850)", "routes": 135, "over": 36, "pct": None},
    {"label": "1,960 cube", "sub": "matched ceiling", "routes": 135, "over": 58, "pct": -5.5},
    {"label": "1,900 cube", "sub": "intermediate cap", "routes": 137, "over": 45, "pct": -3.9},
    {"label": "1,850 cube", "sub": "standard planning cap", "routes": 141, "over": 0, "pct": -2.7},
    {"label": "1,850 + 42k lb", "sub": "stricter weight cap", "routes": 141, "over": 0, "pct": -1.9},
]
DC_MOUNTAIN_BOARDS = [
    {"label": "Board 1 · Default", "short": ("Board 1", "Default"), "prior": "Baseline 19 rts", "ai_r": 17, "ai_s": 15, "ai_g": 2, "leg_r": 18, "leg_s": 12, "leg_g": 6, "ai_mi": 16654, "leg_mi": 16911, "ai_c": 56972, "leg_c": 58203},
    {"label": "Board 2 · Default", "short": ("Board 2", "Default"), "prior": "Baseline 21 rts", "ai_r": 19, "ai_s": 16, "ai_g": 3, "leg_r": 19, "leg_s": 14, "leg_g": 5, "ai_mi": 18615, "leg_mi": 18207, "ai_c": 63206, "leg_c": 62339},
    {"label": "Board 3 · Default", "short": ("Board 3", "Default"), "prior": "22 rts / 17,481 mi", "ai_r": 22, "ai_s": 13, "ai_g": 9, "leg_r": 22, "leg_s": 11, "leg_g": 11, "ai_mi": 17128, "leg_mi": 17172, "ai_c": 62986, "leg_c": 63231},
    {"label": "Board 4 · Default", "short": ("Board 4", "Default*"), "prior": "17 rts / 16,770 mi", "ai_r": 16, "ai_s": 11, "ai_g": 5, "leg_r": 16, "leg_s": 11, "leg_g": 5, "ai_mi": 15797, "leg_mi": 15026, "ai_c": 54799, "leg_c": 52517},
    {"label": "Board 5 · Default / Team", "short": ("Board 5", "Default"), "prior": "30 / 29 rts", "ai_r": 29, "ai_s": 18, "ai_g": 11, "leg_r": 25, "leg_s": 20, "leg_g": 5, "ai_mi": 25856, "leg_mi": 22515, "ai_c": 89317, "leg_c": 78282, "team_r": 28},
    {"label": "Board 5 · Full LCV", "short": ("Board 5", "Full LCV"), "prior": "27 rts / 25,786 mi", "ai_r": 26, "ai_s": 21, "ai_g": 5, "leg_r": 25, "leg_s": 20, "leg_g": 5, "ai_mi": 23227, "leg_mi": 22515, "ai_c": 80423, "leg_c": 78282},
    {"label": "Board 6 · Default", "short": ("Board 6", "Default"), "prior": "28 rts / 21,585 mi", "ai_r": 27, "ai_s": 17, "ai_g": 10, "leg_r": 27, "leg_s": 17, "leg_g": 10, "ai_mi": 21177, "leg_mi": 21070, "ai_c": 77003, "leg_c": 76963},
]
DC_MOUNTAIN_HEADLINE = [DC_MOUNTAIN_BOARDS[0], DC_MOUNTAIN_BOARDS[1], DC_MOUNTAIN_BOARDS[2], DC_MOUNTAIN_BOARDS[3], DC_MOUNTAIN_BOARDS[5], DC_MOUNTAIN_BOARDS[6]]

CSS = """
@page { size: 1280px 720px; margin: 0 }
* { box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
html, body { margin: 0; padding: 0; background: #fff; }
body { font-family: "Segoe UI", Arial, sans-serif; color: #1E293B; }
.slide { width: 1280px; height: 720px; position: relative; overflow: hidden; background: #F4F7FB; break-after: page; page-break-after: always; }
.slide:last-child { break-after: auto; page-break-after: auto; }
.hdr { position: absolute; left: 0; top: 0; width: 1280px; height: 84px; background: linear-gradient(90deg, #0B1F36 0%, #0F3A68 58%, #0078D4 100%); color: #fff; display: flex; align-items: center; padding: 0 42px 0 64px; box-shadow: 0 3px 12px rgba(11, 31, 54, .2); }
.hdr:before { content: ""; position: absolute; left: 0; top: 0; width: 24px; height: 84px; background: repeating-linear-gradient(135deg, #00B7C3 0 12px, #0F2942 12px 24px); }
.hdr .kicker { font: 700 12px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 2.6px; text-transform: uppercase; color: #9AD7FA; margin-bottom: 3px; }
.hdr h1 { margin: 0; font: 900 29px/1.08 "Segoe UI Black", "Segoe UI", sans-serif; letter-spacing: .1px; }
.hdr .logo { margin-left: auto; background: #fff; border-radius: 11px; padding: 7px 14px; height: 52px; display: flex; align-items: center; gap: 10px; box-shadow: 0 3px 10px rgba(0, 0, 0, .14); }
.road { position: absolute; left: 0; bottom: 0; width: 1280px; height: 36px; background: #1E293B; color: #E2E8F0; display: flex; align-items: center; justify-content: space-between; padding: 0 44px 5px 64px; font: 600 12px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: .8px; }
.road:before { content: ""; position: absolute; left: 0; right: 0; top: 0; height: 3px; background: #00B7C3; }
.road:after { content: ""; position: absolute; left: 0; right: 0; bottom: 5px; height: 3px; background: repeating-linear-gradient(90deg, #F2B705 0 26px, transparent 26px 50px); }
.body { position: absolute; left: 60px; right: 52px; top: 102px; bottom: 50px; }
.card { background: #fff; border: 1px solid #D5DEE8; border-radius: 14px; box-shadow: 0 6px 18px rgba(15, 41, 66, .07); padding: 15px 20px; }
.sign { background: linear-gradient(180deg, #0E874D 0%, #0A6E3E 100%); color: #fff; border-radius: 15px; border: 4px solid #fff; box-shadow: 0 0 0 2.5px #0A6E3E, 0 8px 18px rgba(0, 0, 0, .18); padding: 12px 14px 13px; text-align: center; }
.sign.blue { background: linear-gradient(180deg, #0078D4 0%, #0F3A68 100%); box-shadow: 0 0 0 2.5px #0F3A68, 0 8px 18px rgba(0, 0, 0, .18); }
.sign .lab { font: 700 13px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 2.5px; text-transform: uppercase; opacity: .94; }
.sign .num { font: 700 49px/1.02 "Bahnschrift", "Segoe UI", sans-serif; margin: 6px 0 5px; letter-spacing: -.4px; font-variant-numeric: tabular-nums; white-space: nowrap; }
.sign .cap { font: 600 13.5px/1.25 "Segoe UI", sans-serif; opacity: .96; }
.signs { display: grid; grid-template-columns: repeat(4, 1fr); gap: 18px; }
.band { font: 700 13.5px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 2.1px; text-transform: uppercase; color: #0F2942; margin: 0 0 9px; display: flex; align-items: baseline; gap: 10px; }
.band small { font: 600 13px "Segoe UI", sans-serif; letter-spacing: 0; text-transform: none; color: #52606D; }
.stat { background: #fff; border: 1px solid #D5DEE8; border-radius: 14px; box-shadow: 0 5px 15px rgba(15, 41, 66, .06); padding: 12px 17px 11px; }
.stat .k { font: 700 12px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 2px; text-transform: uppercase; color: #0F2942; }
.stat .v { font: 800 32px/1.12 "Segoe UI", sans-serif; color: #0B7A45; font-variant-numeric: tabular-nums; margin-top: 2px; }
.stat .v.plain { color: #0F2942; }
.stat .v.amber { color: #B45309; }
.stat .d { font-size: 13.5px; line-height: 1.32; color: #52606D; margin-top: 2px; }
.foot { font-size: 12.5px; line-height: 1.38; color: #52606D; margin-top: 9px; }
.muted { color: #52606D; }
h2 { font: 800 19px/1.2 "Segoe UI", sans-serif; margin: 0 0 6px; color: #0F2942; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th { background: #0F2942; color: #fff; font: 700 12px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 1.1px; text-transform: uppercase; padding: 8px 10px; text-align: right; }
th:first-child { text-align: left; border-radius: 8px 0 0 0; }
th:last-child { border-radius: 0 8px 0 0; }
td { padding: 6.5px 10px; text-align: right; border-bottom: 1px solid #E3EAF2; font-variant-numeric: tabular-nums; }
td:first-child { text-align: left; font-weight: 600; }
tr.total td { background: #E9F3FC; font-weight: 800; border-bottom: 0; }
tr.sub td { background: #F4F7FB; color: #0F2942; font: 700 11.5px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 1.3px; text-transform: uppercase; text-align: left; padding: 5px 10px; }
.pill { display: inline-block; min-width: 60px; text-align: center; padding: 2px 9px; border-radius: 999px; font-weight: 800; font-size: 13px; }
.pill.g { background: #DDF3E7; color: #0B6B3D; }
.pill.r { background: #FBE1DE; color: #A8201A; }
.pill.a { background: #FDEFD2; color: #8A4B00; }
.pill.b { background: #E0EFFB; color: #004A87; }
.tagline { font: 700 13.5px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 1.6px; text-transform: uppercase; color: #0078D4; }
"""


# ----------------------------------------------------------------------------- helpers

def esc(text: object) -> str:
    return html.escape(str(text))


def money(value: float) -> str:
    return f"${value:,.0f}"


def signed(value: float, digits: int = 1) -> str:
    text = f"{abs(value):.{digits}f}%"
    if float(text[:-1]) == 0:
        return "0.0%" if digits == 1 else "0%"
    return f"{MINUS}{text}" if value < 0 else f"+{text}"


def signed_dollars(value: float) -> str:
    if abs(value) < 0.5:
        return "$0"
    return f"{MINUS}${abs(value):,.0f}" if value < 0 else f"+${abs(value):,.0f}"


def gap(plan: float, baseline: float) -> float:
    return (plan / baseline - 1.0) * 100.0


def pill_class(delta_pct: float) -> str:
    if delta_pct <= -0.05:
        return "g"
    if delta_pct <= 2.0:
        return "a"
    return "r"


def img_uri(path: Path, max_dim: int | None = None) -> str:
    from PIL import Image

    im = Image.open(path).convert("RGBA")
    if max_dim:
        im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def nice_axis(peak: float, ticks: int = 4) -> tuple[float, float]:
    raw = max(peak, 1e-9) / ticks
    mag = 10 ** math.floor(math.log10(raw))
    step = next(f * mag for f in (1, 2, 2.5, 5, 10) if f * mag * ticks >= peak - 1e-9)
    return step, math.ceil(peak / step - 1e-9) * step


def dollars_k(value: float) -> str:
    return "$0" if value == 0 else f"${value / 1000:.0f}k" if value >= 10_000 else f"${value / 1000:.1f}k"


def acme_badge_svg(large: bool = False) -> str:
    h = 44 if large else 34
    fs = 20 if large else 16
    sub = 9.5 if large else 8.2
    return (
        f'<svg viewBox="0 0 156 44" height="{h}" xmlns="http://www.w3.org/2000/svg" style="display:block">'
        '<rect x="2" y="4" width="36" height="36" rx="9" fill="#0F2942"/>'
        '<path d="M10 31 L20 11 L30 31 H24.8 L20 20.8 L15.2 31 Z" fill="#00B7C3"/>'
        '<rect x="14" y="26" width="12" height="3.2" rx="1.5" fill="#fff"/>'
        f'<text x="46" y="23" font-family="Segoe UI Black, Segoe UI, sans-serif" font-weight="900" font-size="{fs}" fill="#0F2942" letter-spacing="1.2">ACME</text>'
        f'<text x="47" y="36" font-family="Bahnschrift, Segoe UI, sans-serif" font-weight="700" font-size="{sub}" fill="#0078D4" letter-spacing="2.0">LOGISTICS AI</text>'
        '</svg>'
    )


# ----------------------------------------------------------------------------- art & charts

def mountains_svg() -> str:
    return """
<svg viewBox="0 0 1280 265" width="1280" height="265" xmlns="http://www.w3.org/2000/svg" style="display:block">
  <defs>
    <linearGradient id="mFarA" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#1E88C9" stop-opacity=".70"/>
      <stop offset="100%" stop-color="#0E4A7B" stop-opacity=".92"/>
    </linearGradient>
    <linearGradient id="mNearA" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#0F3A68"/>
      <stop offset="100%" stop-color="#071B30"/>
    </linearGradient>
  </defs>
  <path d="M0 265 V160 L95 108 L185 152 L295 76 L410 158 L515 102 L635 166 L765 82 L890 156 L1025 58 L1145 138 L1280 86 V265Z" fill="url(#mFarA)"/>
  <path d="M295 76 L268 103 L288 98 L302 114 L320 96 L334 106Z" fill="#E0F4FF" fill-opacity=".75"/>
  <path d="M765 82 L738 110 L758 105 L772 120 L790 103 L804 112Z" fill="#E0F4FF" fill-opacity=".80"/>
  <path d="M1025 58 L992 92 L1016 86 L1032 104 L1054 84 L1068 95Z" fill="#E0F4FF" fill-opacity=".86"/>
  <path d="M0 265 V195 L135 142 L255 192 L390 124 L530 202 L675 145 L805 208 L950 118 L1100 194 L1280 132 V265Z" fill="url(#mNearA)"/>
  <path d="M390 124 L362 154 L382 148 L396 164 L414 146 L426 156Z" fill="#E0F4FF" fill-opacity=".78"/>
  <path d="M950 118 L920 150 L942 144 L956 162 L976 142 L990 154Z" fill="#E0F4FF" fill-opacity=".86"/>
</svg>"""


def foundry_architecture_svg() -> str:
    """High-level Microsoft Foundry + Agents wrapping Core Deterministic Solver architecture diagram."""
    return """
<svg viewBox="0 0 1168 548" width="1168" height="548" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">
  <defs>
    <linearGradient id="foundryBg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0B2340"/>
      <stop offset="100%" stop-color="#103E72"/>
    </linearGradient>
    <linearGradient id="agentBg" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#EAF5FF"/>
      <stop offset="100%" stop-color="#E6FAF9"/>
    </linearGradient>
    <linearGradient id="coreBg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#FFFFFF"/>
      <stop offset="100%" stop-color="#F6FAFF"/>
    </linearGradient>
    <marker id="arrBlue" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
      <path d="M0 1 L9 5 L0 9 Z" fill="#0078D4"/>
    </marker>
    <marker id="arrTeal" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
      <path d="M0 1 L9 5 L0 9 Z" fill="#00A3B4"/>
    </marker>
  </defs>

  <!-- OUTER SHELL: MICROSOFT FOUNDRY -->
  <rect x="2" y="2" width="1164" height="456" rx="18" fill="url(#foundryBg)" stroke="#0078D4" stroke-width="2.5"/>
  <!-- Foundry Top Header Bar -->
  <rect x="20" y="16" width="1128" height="44" rx="10" fill="rgba(255,255,255,.09)" stroke="rgba(154,215,250,.32)" stroke-width="1"/>
  <!-- Microsoft 4-square emblem -->
  <g transform="translate(34,27)">
    <rect x="0" y="0" width="9" height="9" fill="#F25022"/>
    <rect x="11" y="0" width="9" height="9" fill="#7FBA00"/>
    <rect x="0" y="11" width="9" height="9" fill="#00A4EF"/>
    <rect x="11" y="11" width="9" height="9" fill="#FFB900"/>
  </g>
  <text x="64" y="43" font-size="16.5" font-weight="800" fill="#FFFFFF" letter-spacing=".4">MICROSOFT FOUNDRY</text>
  <text x="276" y="42" font-size="12.5" fill="#BFE4FF">|  Enterprise AI Control Plane · Agents Wrapping Deterministic Math</text>
  <!-- Foundry capability pills -->
  <g transform="translate(716,25)">
    <rect width="132" height="25" rx="12" fill="#0078D4"/><text x="66" y="16.5" text-anchor="middle" font-size="11" font-weight="700" fill="#fff">Azure OpenAI Models</text>
    <rect x="140" width="124" height="25" rx="12" fill="#0096A6"/><text x="202" y="16.5" text-anchor="middle" font-size="11" font-weight="700" fill="#fff">Tracing &amp; Evals</text>
    <rect x="272" width="144" height="25" rx="12" fill="#0B7A45"/><text x="344" y="16.5" text-anchor="middle" font-size="11" font-weight="700" fill="#fff">Entra RBAC &amp; Safety</text>
  </g>

  <!-- MIDDLE LAYER: AGENTIC COPILOT LAYER -->
  <rect x="20" y="72" width="1128" height="162" rx="14" fill="url(#agentBg)" stroke="#00B7C3" stroke-width="2"/>
  <text x="38" y="96" font-family="Bahnschrift, Segoe UI" font-size="12.5" font-weight="700" letter-spacing="2" fill="#0F2942">AGENTIC LAYER  ·  MICROSOFT AGENT FRAMEWORK  +  FOUNDRY AGENT SERVICE</text>
  <text x="1130" y="96" text-anchor="end" font-size="12" font-weight="700" fill="#0078D4">Natural-language dispatch, rule reasoning &amp; what-if orchestration</text>

  <!-- 3 Agent Cards -->
  <g transform="translate(38,108)">
    <rect width="346" height="74" rx="10" fill="#fff" stroke="#B6D7F2" stroke-width="1.5"/>
    <rect x="0" y="0" width="7" height="74" rx="3" fill="#0078D4"/>
    <text x="18" y="23" font-size="14.5" font-weight="800" fill="#0F2942">Dispatch Copilot Agent</text>
    <text x="18" y="42" font-size="12" fill="#475569">Runs what-if cube/staffing scenarios, swaps stops,</text>
    <text x="18" y="59" font-size="12" fill="#475569">and explains route &amp; driver tradeoffs in plain English.</text>
  </g>
  <g transform="translate(411,108)">
    <rect width="346" height="74" rx="10" fill="#fff" stroke="#B6D7F2" stroke-width="1.5"/>
    <rect x="0" y="0" width="7" height="74" rx="3" fill="#00A3B4"/>
    <text x="18" y="23" font-size="14.5" font-weight="800" fill="#0F2942">Compliance &amp; Rule Analyst Agent</text>
    <text x="18" y="42" font-size="12" fill="#475569">Cites HOS limits, LCV trailer permits, cold-chain</text>
    <text x="18" y="59" font-size="12" fill="#475569">bulkheads, curfews &amp; store-pair rules on every route.</text>
  </g>
  <g transform="translate(784,108)">
    <rect width="346" height="74" rx="10" fill="#fff" stroke="#B6D7F2" stroke-width="1.5"/>
    <rect x="0" y="0" width="7" height="74" rx="3" fill="#0B7A45"/>
    <text x="18" y="23" font-size="14.5" font-weight="800" fill="#0F2942">Benchmark &amp; Readiness Agent</text>
    <text x="18" y="42" font-size="12" fill="#475569">Compares AI routes vs. legacy TMS on one road matrix</text>
    <text x="18" y="59" font-size="12" fill="#475569">and surfaces exact rule/staffing drivers of any gap.</text>
  </g>

  <!-- MCP Tool Boundary Strip -->
  <rect x="38" y="193" width="1092" height="30" rx="8" fill="#0F2942"/>
  <text x="584" y="212.5" text-anchor="middle" font-size="12.5" font-weight="700" fill="#FFFFFF">
    <tspan fill="#6AE3EE">MODEL CONTEXT PROTOCOL (FastMCP · 16 Typed Tools)</tspan>  —  Agents orchestrate &amp; explain; deterministic engines compute every mile, minute &amp; HOS check
  </text>

  <!-- Bidirectional arrows connecting Agentic Layer to Core Solver -->
  <line x1="260" y1="224" x2="260" y2="253" stroke="#00B7C3" stroke-width="2.5" marker-end="url(#arrTeal)" marker-start="url(#arrTeal)"/>
  <line x1="584" y1="224" x2="584" y2="253" stroke="#00B7C3" stroke-width="2.5" marker-end="url(#arrTeal)" marker-start="url(#arrTeal)"/>
  <line x1="908" y1="224" x2="908" y2="253" stroke="#00B7C3" stroke-width="2.5" marker-end="url(#arrTeal)" marker-start="url(#arrTeal)"/>

  <!-- INNER CORE: DETERMINISTIC OPTIMIZATION ENGINE -->
  <rect x="20" y="256" width="1128" height="186" rx="14" fill="url(#coreBg)" stroke="#7CC4F8" stroke-width="2"/>
  <text x="38" y="280" font-family="Bahnschrift, Segoe UI" font-size="12.5" font-weight="700" letter-spacing="2" fill="#0F2942">CORE DETERMINISTIC SOLVER &amp; VALIDATION ENGINE  (PYTHON / FASTAPI)</text>
  <text x="1130" y="280" text-anchor="end" font-size="12" font-weight="700" fill="#0B7A45">100% auditable math · zero LLM hallucination on routes or compliance</text>

  <!-- Step 1 -->
  <g transform="translate(38,294)">
    <rect width="246" height="130" rx="11" fill="#F4F8FC" stroke="#CBD5E1" stroke-width="1.5"/>
    <rect x="12" y="10" width="24" height="24" rx="6" fill="#0F2942"/><text x="24" y="26.5" text-anchor="middle" font-size="13" font-weight="800" fill="#fff">1</text>
    <text x="44" y="27" font-size="14" font-weight="800" fill="#0F2942">Typed Ingestion</text>
    <text x="14" y="52" font-size="12" fill="#334155">Excel / ERP order boards,</text>
    <text x="14" y="69" font-size="12" fill="#334155">store windows, curfews,</text>
    <text x="14" y="86" font-size="12" fill="#334155">staffing &amp; trailer specs.</text>
    <rect x="14" y="99" width="218" height="21" rx="5" fill="#E2ECF7"/><text x="123" y="113.5" text-anchor="middle" font-size="11" font-weight="700" fill="#0F3A68">Pandas · OpenPyXL · Pydantic</text>
  </g>
  <line x1="286" y1="359" x2="314" y2="359" stroke="#0078D4" stroke-width="2.6" marker-end="url(#arrBlue)"/>

  <!-- Step 2 -->
  <g transform="translate(320,294)">
    <rect width="246" height="130" rx="11" fill="#EFF7FF" stroke="#0078D4" stroke-width="1.8"/>
    <rect x="12" y="10" width="24" height="24" rx="6" fill="#0078D4"/><text x="24" y="26.5" text-anchor="middle" font-size="13" font-weight="800" fill="#fff">2</text>
    <text x="44" y="27" font-size="14" font-weight="800" fill="#004E8C">Azure Maps Truck API</text>
    <text x="14" y="52" font-size="12" fill="#334155">N × N commercial truck</text>
    <text x="14" y="69" font-size="12" fill="#334155">time &amp; mileage matrix +</text>
    <text x="14" y="86" font-size="12" fill="#334155">certified highway polylines.</text>
    <rect x="14" y="99" width="218" height="21" rx="5" fill="#D4EBFF"/><text x="123" y="113.5" text-anchor="middle" font-size="11" font-weight="700" fill="#004E8C">7-Day Shared Redis Cache</text>
  </g>
  <line x1="568" y1="359" x2="596" y2="359" stroke="#0078D4" stroke-width="2.6" marker-end="url(#arrBlue)"/>

  <!-- Step 3 -->
  <g transform="translate(602,294)">
    <rect width="246" height="130" rx="11" fill="#F4F8FC" stroke="#CBD5E1" stroke-width="1.5"/>
    <rect x="12" y="10" width="24" height="24" rx="6" fill="#0078D4"/><text x="24" y="26.5" text-anchor="middle" font-size="13" font-weight="800" fill="#fff">3</text>
    <text x="44" y="27" font-size="14" font-weight="800" fill="#0F2942">OR-Tools CVRPTW</text>
    <text x="14" y="52" font-size="12" fill="#334155">Multi-start Guided Local</text>
    <text x="14" y="69" font-size="12" fill="#334155">Search across cube, weight,</text>
    <text x="14" y="86" font-size="12" fill="#334155">time windows &amp; fleet mix.</text>
    <rect x="14" y="99" width="218" height="21" rx="5" fill="#E2ECF7"/><text x="123" y="113.5" text-anchor="middle" font-size="11" font-weight="700" fill="#0F3A68">4–8 Starts · Cheapest Kept</text>
  </g>
  <line x1="850" y1="359" x2="878" y2="359" stroke="#0078D4" stroke-width="2.6" marker-end="url(#arrBlue)"/>

  <!-- Step 4 -->
  <g transform="translate(884,294)">
    <rect width="246" height="130" rx="11" fill="#ECFDF5" stroke="#0B7A45" stroke-width="1.8"/>
    <rect x="12" y="10" width="24" height="24" rx="6" fill="#0B7A45"/><text x="24" y="26.5" text-anchor="middle" font-size="13" font-weight="800" fill="#fff">4</text>
    <text x="44" y="27" font-size="14" font-weight="800" fill="#065F46">Fleet Passes &amp; Gate</text>
    <text x="14" y="52" font-size="12" fill="#334155">LCV doubles, relay hubs,</text>
    <text x="14" y="69" font-size="12" fill="#334155">cold-chain bulkheads &amp;</text>
    <text x="14" y="86" font-size="12" fill="#334155">hard compliance validator.</text>
    <rect x="14" y="99" width="218" height="21" rx="5" fill="#D1FAE5"/><text x="123" y="113.5" text-anchor="middle" font-size="11" font-weight="700" fill="#065F46">Sub-Second Manual Drag/Split</text>
  </g>

  <!-- BOTTOM AZURE RUNTIME & DATA PLATFORM BAR -->
  <rect x="2" y="472" width="1164" height="72" rx="14" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.5"/>
  <text x="22" y="495" font-family="Bahnschrift, Segoe UI" font-size="11.5" font-weight="700" letter-spacing="1.8" fill="#0F2942">AZURE CLOUD RUNTIME, HUMAN-IN-THE-LOOP UI &amp; DATA PLATFORM</text>
  <g transform="translate(22,504)">
    <rect width="216" height="28" rx="7" fill="#EBF5FF" stroke="#B6D7F2"/><text x="108" y="18" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0F3A68">Azure Static Web Apps (React UI)</text>
    <rect x="228" width="226" height="28" rx="7" fill="#EBF5FF" stroke="#B6D7F2"/><text x="341" y="18" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0F3A68">Azure Container Apps (API + MCP)</text>
    <rect x="466" width="216" height="28" rx="7" fill="#EBF5FF" stroke="#B6D7F2"/><text x="574" y="18" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0F3A68">Azure Cache for Redis (Matrix)</text>
    <rect x="694" width="216" height="28" rx="7" fill="#EBF5FF" stroke="#B6D7F2"/><text x="802" y="18" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0F3A68">Azure Cosmos DB (Run History)</text>
    <rect x="922" width="202" height="28" rx="7" fill="#E6FAF9" stroke="#99E2E8"/><text x="1023" y="18" text-anchor="middle" font-size="11.5" font-weight="700" fill="#0F4C5C">Azure Monitor &amp; Key Vault</text>
  </g>
</svg>"""


def columns_svg(
    groups: list[dict],
    width: int,
    height: int,
    fmt=lambda v: f"{v:,.0f}",
    names: tuple[str, str] = ("Legacy TMS", "ACME AI Router"),
) -> str:
    left, right, top, bottom = 58, 12, 34, 68
    plot_w, plot_h = width - left - right, height - top - bottom
    peak = max(max(g["legacy"], g["ai"]) for g in groups)
    step, ceiling = nice_axis(peak)
    ys = lambda v: top + plot_h - v / ceiling * plot_h  # noqa: E731
    cluster = plot_w / len(groups)
    bar = min(44.0, cluster * 0.39)
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    tick = 0.0
    while tick <= ceiling + 1e-9:
        y = ys(tick)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="{"#1E293B" if tick == 0 else "#DCE4EE"}" stroke-width="{2 if tick == 0 else 1}"/>')
        parts.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="11.5" fill="#52606D">{esc(fmt(tick))}</text>')
        tick += step
    for i, g in enumerate(groups):
        cx = left + cluster * (i + 0.5)
        for j, (key, color) in enumerate((("legacy", LEGACY_COLOR), ("ai", AZURE_BLUE))):
            x = cx - bar - 2 if j == 0 else cx + 2
            y = ys(g[key])
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar:.1f}" height="{max(ys(0) - y, 0):.1f}" rx="3.5" fill="{color}"/>')
            parts.append(f'<text x="{x + bar / 2:.1f}" y="{y - 6:.1f}" text-anchor="middle" font-size="11.5" font-weight="{800 if j else 600}" fill="{"#0F2942" if j else "#52606D"}">{esc(fmt(g[key]))}</text>')
        base = ys(0)
        for k, line in enumerate(g["label"]):
            parts.append(f'<text x="{cx:.1f}" y="{base + 19 + k * 15:.1f}" text-anchor="middle" font-size="{12.5 if k == 0 else 11.5}" font-weight="{700 if k == 0 else 500}" fill="{"#1E293B" if k == 0 else "#52606D"}">{esc(line)}</text>')
        if g.get("note"):
            parts.append(f'<text x="{cx:.1f}" y="{base + 19 + len(g["label"]) * 15 + 2:.1f}" text-anchor="middle" font-size="12.5" font-weight="800" fill="{g.get("note_color", GOOD_COLOR)}">{esc(g["note"])}</text>')
    lx2 = 24 + len(names[0]) * 7.2
    parts.append(
        f'<g transform="translate({left},12)">'
        f'<rect width="13" height="10" rx="2" fill="{LEGACY_COLOR}"/><text x="18" y="9" font-size="12" fill="#1E293B">{esc(names[0])}</text>'
        f'<rect x="{lx2:.0f}" width="13" height="10" rx="2" fill="{AZURE_BLUE}"/><text x="{lx2 + 18:.0f}" y="9" font-size="12" fill="#1E293B">{esc(names[1])}</text></g>'
    )
    parts.append("</svg>")
    return "".join(parts)


def dc_west_diverging_svg(width: int = 1106) -> str:
    label_w, right_pad, top = 236, 78, 38
    row_h, bar_h = 37, 13
    layout = [("ONE BATCH PER PLAN (6 SESSIONS)", DC_WEST_SINGLE), ("TWO BATCHES PLANNED TOGETHER (4 SESSIONS)", DC_WEST_COMBO)]
    min_v, max_v = -8.0, 14.0
    plot_w = width - label_w - right_pad
    xs = lambda sav: label_w + (sav - min_v) / (max_v - min_v) * plot_w  # noqa: E731
    zx = xs(0.0)
    height = top + sum(24 + len(grp) * row_h for _, grp in layout) + 56
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    parts.append(f'<text x="{zx:.1f}" y="14" text-anchor="middle" font-size="12" font-weight="700" fill="#1E293B">LEGACY TMS = 0%</text>')
    parts.append(f'<text x="{xs(-4):.1f}" y="14" text-anchor="middle" font-size="11.5" font-weight="600" fill="#8A4B00">&larr; Above Legacy</text>')
    parts.append(f'<text x="{xs(7):.1f}" y="14" text-anchor="middle" font-size="11.5" font-weight="600" fill="#0B7A45">Below Legacy (Savings) &rarr;</text>')
    for tick in (-8, -4, 0, 4, 8, 12):
        x = xs(tick)
        parts.append(f'<line x1="{x:.1f}" y1="{top - 6}" x2="{x:.1f}" y2="{height - 50}" stroke="{"#1E293B" if tick == 0 else "#DCE4EE"}" stroke-width="{2 if tick == 0 else 1}"/>')
        lbl = "0%" if tick == 0 else (f"{MINUS}{tick}%" if tick > 0 else f"+{-tick}%")
        parts.append(f'<text x="{x:.1f}" y="{top - 11}" text-anchor="middle" font-size="11.5" fill="#52606D">{lbl}</text>')
    y = top
    for title, grp in layout:
        parts.append(f'<text x="0" y="{y + 13}" font-family="Bahnschrift, Segoe UI" font-size="12" font-weight="700" letter-spacing="1.5" fill="#0F2942">{title}</text>')
        y += 24
        for row in grp:
            sav_m = -row["matched_pct"]
            sav_s = -gap(row["ai"]["c"], row["legacy"]["c"])
            y1 = y + (row_h - (2 * bar_h + 3)) / 2
            y2 = y1 + bar_h + 3
            parts.append(f'<text x="{label_w - 12}" y="{y + row_h / 2 + 5:.1f}" text-anchor="end" font-size="14" font-weight="600" fill="#1E293B">{esc(row["label"])}</text>')
            x0, x1 = min(zx, xs(sav_m)), max(zx, xs(sav_m))
            parts.append(f'<rect x="{x0:.1f}" y="{y1:.1f}" width="{max(x1 - x0, 2):.1f}" height="{bar_h}" rx="3" fill="{AZURE_LIGHT}"/>')
            parts.append(f'<text x="{x1 + 6:.1f}" y="{y1 + bar_h - 2:.1f}" font-size="11.5" fill="#3B6E9C">{signed(-sav_m)}</text>')
            bx0, bx1 = min(zx, xs(sav_s)), max(zx, xs(sav_s))
            bcol = AZURE_BLUE if sav_s >= -0.05 else "#D97706"
            parts.append(f'<rect x="{bx0:.1f}" y="{y2:.1f}" width="{max(bx1 - bx0, 2):.1f}" height="{bar_h}" rx="3" fill="{bcol}"/>')
            if sav_s >= -0.05:
                parts.append(f'<text x="{bx1 + 6:.1f}" y="{y2 + bar_h - 1:.1f}" font-size="12" font-weight="800" fill="#0F2942">{signed(-sav_s)}</text>')
            else:
                parts.append(f'<text x="{bx0 - 6:.1f}" y="{y2 + bar_h - 1:.1f}" text-anchor="end" font-size="12" font-weight="800" fill="#92400E">{signed(-sav_s)}</text>')
            y += row_h
    parts.append(
        f'<g transform="translate(0,{height - 34})">'
        f'<rect width="14" height="10" rx="2" fill="{AZURE_LIGHT}"/><text x="20" y="9" font-size="12" fill="#1E293B"><tspan font-weight="700">Matched cube ceiling (1,960):</tspan> {MINUS}5.6% single-batch · {MINUS}8.9% two-batch (same max load Legacy TMS reaches)</text>'
        f'<rect y="19" width="14" height="10" rx="2" fill="{AZURE_BLUE}"/><rect x="17" y="19" width="14" height="10" rx="2" fill="#D97706"/>'
        f'<text x="37" y="28" font-size="12" fill="#1E293B"><tspan font-weight="700">Strict 1,850 cube policy (live Azure Maps):</tspan> {MINUS}0.3% single-batch · {MINUS}1.4% two-batch · zero trucks over cap</text></g>'
    )
    parts.append("</svg>")
    return "".join(parts)


def stacked_svg(width: int = 695, height: int = 250) -> str:
    rows = [
        {"label": "Legacy TMS", **DC_WEST_PARTS["legacy"]},
        {"label": "AI (1,850 cap)", **DC_WEST_PARTS["ai"]},
    ]
    left, right, top, bar_h = 112, 98, 48, 72
    kinds = (("starts", "Truck starts", "#0F2942", "#fff"), ("driving", "Driving", "#0078D4", "#fff"), ("stops", "Stops", "#7CC4F8", "#0F2942"))
    peak = max(r["total"] for r in rows)
    scale = (width - left - right) / peak
    gap_h = 34
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    cursor = left
    for _, name, color, _ in kinds:
        parts.append(f'<rect x="{cursor}" y="12" width="14" height="11" rx="2" fill="{color}"/><text x="{cursor + 20}" y="22" font-size="13" fill="#1E293B">{name}</text>')
        cursor += 34 + len(name) * 8
    for i, row in enumerate(rows):
        y = top + i * (bar_h + gap_h)
        parts.append(f'<text x="{left - 14}" y="{y + bar_h / 2 + 5:.1f}" text-anchor="end" font-size="15" font-weight="700" fill="#1E293B">{esc(row["label"])}</text>')
        x = float(left)
        for key, _, color, ink in kinds:
            w = row[key] * scale
            parts.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="{bar_h}" fill="{color}"/>')
            parts.append(f'<text x="{x + w / 2:.1f}" y="{y + bar_h / 2 + 5:.1f}" text-anchor="middle" font-size="14" font-weight="700" fill="{ink}">{money(row[key])}</text>')
            x += w
        parts.append(f'<text x="{x + 10:.1f}" y="{y + bar_h / 2 + 6:.1f}" font-size="16.5" font-weight="800" fill="#0F2942">{money(row["total"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def limits_svg(width: int = 626) -> str:
    label_w, col_w, top, row_h = 228, 88, 38, 66
    bars_w = width - label_w - 2 * col_w - 16
    peak = max(abs(r["pct"]) for r in DC_WEST_LIMITS if r["pct"] is not None)
    height = top + row_h * len(DC_WEST_LIMITS) + 4
    xs = lambda v: label_w + abs(v) / peak * (bars_w - 66)  # noqa: E731
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    parts.append(f'<text x="{label_w}" y="20" font-family="Bahnschrift, Segoe UI" font-size="12" font-weight="700" letter-spacing="1.4" fill="#0F2942">COST VS LEGACY</text>')
    for k, title in enumerate(("ROUTES", ">1,850")):
        parts.append(f'<text x="{width - col_w * (2 - k) + col_w / 2:.0f}" y="20" text-anchor="middle" font-family="Bahnschrift, Segoe UI" font-size="12" font-weight="700" letter-spacing="1.4" fill="#0F2942">{title}</text>')
    for i in range(len(DC_WEST_LIMITS)):
        y = top + i * row_h
        if i % 2 == 0:
            parts.append(f'<rect x="0" y="{y}" width="{width}" height="{row_h}" fill="#F4F7FB"/>')
    parts.append(f'<line x1="{label_w}" y1="{top - 6}" x2="{label_w}" y2="{height - 2}" stroke="#1E293B" stroke-width="2"/>')
    for i, r in enumerate(DC_WEST_LIMITS):
        y = top + i * row_h
        mid = y + row_h / 2
        parts.append(f'<text x="10" y="{mid - 2:.1f}" font-size="15.5" font-weight="700" fill="#1E293B">{esc(r["label"])}</text>')
        parts.append(f'<text x="10" y="{mid + 16:.1f}" font-size="12" fill="#52606D">{esc(r["sub"])}</text>')
        if r["pct"] is None:
            parts.append(f'<text x="{label_w + 12}" y="{mid + 4:.1f}" font-size="13.5" fill="#52606D">baseline as run</text>')
        else:
            parts.append(f'<rect x="{label_w}" y="{mid - 14:.1f}" width="{xs(r["pct"]) - label_w:.1f}" height="28" rx="4" fill="{AZURE_BLUE}"/>')
            parts.append(f'<text x="{xs(r["pct"]) + 8:.1f}" y="{mid + 6:.1f}" font-size="16" font-weight="800" fill="#0F2942">{signed(r["pct"])}</text>')
        for k, key in enumerate(("routes", "over")):
            cc = GOOD_COLOR if (key == "over" and r[key] == 0) else ("#A8201A" if key == "over" and r[key] > 0 else "#1E293B")
            parts.append(f'<text x="{width - col_w * (2 - k) + col_w / 2:.0f}" y="{mid + 7:.1f}" text-anchor="middle" font-size="19" font-weight="800" fill="{cc}">{r[key]}</text>')
    parts.append("</svg>")
    return "".join(parts)


def progress_svg(width: int = 580, height: int = 396) -> str:
    pts = [
        {"when": "PHASE 1", "label": ["Initial baseline", "before top-off"], "routes": 152, "std": 10.6, "tho": 10.6},
        {"when": "PHASE 2", "label": ["Far-truck", "top-off pass"], "routes": 139, "std": 1.8, "tho": 1.5},
        {"when": "PHASE 3", "label": ["Matched cube +", "cheapest kept"], "routes": 133, "std": -3.4, "tho": -4.7},
        {"when": "PHASE 4", "label": ["Second look", "(matched cap)"], "routes": 131, "std": -4.8, "tho": -5.6},
        {"when": "CURRENT", "label": ["Live 1,850 cap", "(strict policy)"], "routes": 145, "std": None, "tho": -0.3},
    ]
    left, right, top, bottom = 76, 26, 36, 126
    ymin, ymax = -8.0, 13.0
    plot_h = height - top - bottom
    ys = lambda v: top + (ymax - v) / (ymax - ymin) * plot_h  # noqa: E731
    pad = 44
    step = (width - left - right - 2 * pad) / (len(pts) - 1)
    xs = lambda i: left + pad + i * step  # noqa: E731
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    for tick in range(-8, 14, 4):
        parts.append(f'<line x1="{left}" y1="{ys(tick):.1f}" x2="{width - right}" y2="{ys(tick):.1f}" stroke="#DCE4EE"/>')
        parts.append(f'<text x="{left - 10}" y="{ys(tick) + 4:.1f}" text-anchor="end" font-size="11.5" fill="#52606D">{signed(tick, 0) if tick else "0%"}</text>')
    parts.append(f'<line x1="{left}" y1="{ys(0):.1f}" x2="{width - right}" y2="{ys(0):.1f}" stroke="#1E293B" stroke-width="2"/>')
    parts.append(f'<text x="{width - right}" y="{ys(0) - 7:.1f}" text-anchor="end" font-family="Bahnschrift, Segoe UI" font-size="11.5" font-weight="700" letter-spacing="1.2" fill="#1E293B">LEGACY TMS = 0%</text>')
    parts.append(f'<text x="4" y="{top - 14}" font-size="11.5" font-weight="600" fill="#52606D">Cost vs Legacy</text>')
    parts.append(f'<rect x="{left}" y="{ys(0):.1f}" width="{width - left - right}" height="{ys(ymin) - ys(0):.1f}" fill="#0B7A45" fill-opacity=".07"/>')
    for key, color in (("std", AZURE_LIGHT), ("tho", AZURE_BLUE)):
        coords = [(xs(i), ys(p[key])) for i, p in enumerate(pts) if p[key] is not None]
        parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in coords)}" fill="none" stroke="{color}" stroke-width="{3.6 if key == "tho" else 2.5}" stroke-linejoin="round" stroke-linecap="round"/>')
        for i, p in enumerate(pts):
            if p[key] is None:
                continue
            x, y, val = xs(i), ys(p[key]), p[key]
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{6.2 if key == "tho" else 4.5}" fill="#fff" stroke="{color}" stroke-width="3"/>')
            if key == "tho":
                dy = -15 if (val >= 0 or i <= 1) else 22
                dx = 14 if i == 1 else 0
                parts.append(f'<text x="{x + dx:.1f}" y="{y + dy:.1f}" text-anchor="middle" font-size="12.5" font-weight="800" fill="#0F2942">{signed(val)}</text>')
    for i, p in enumerate(pts):
        x = xs(i)
        parts.append(f'<line x1="{x:.1f}" y1="{ys(ymin):.1f}" x2="{x:.1f}" y2="{ys(ymin) + 7:.1f}" stroke="#52606D"/>')
        parts.append(f'<text x="{x:.1f}" y="{ys(ymin) + 23:.1f}" text-anchor="middle" font-family="Bahnschrift, Segoe UI" font-size="11.5" font-weight="700" fill="#0F2942">{p["when"]}</text>')
        for j, line in enumerate(p["label"]):
            parts.append(f'<text x="{x:.1f}" y="{ys(ymin) + 39 + j * 14:.1f}" text-anchor="middle" font-size="11" fill="#1E293B">{esc(line)}</text>')
        parts.append(f'<text x="{x:.1f}" y="{ys(ymin) + 72:.1f}" text-anchor="middle" font-family="Bahnschrift, Segoe UI" font-size="11.5" font-weight="700" fill="{GOOD_COLOR if p["routes"] <= 135 else "#52606D"}">{p["routes"]} rts</text>')
    parts.append(
        f'<g transform="translate({left},{height - 26})">'
        f'<circle cx="5" cy="-4" r="4.5" fill="#fff" stroke="{AZURE_LIGHT}" stroke-width="2.6"/><text x="15" y="0" font-size="11.5" fill="#1E293B">Standard (1 pass)</text>'
        f'<circle cx="140" cy="-4" r="5.2" fill="#fff" stroke="{AZURE_BLUE}" stroke-width="2.8"/><text x="151" y="0" font-size="11.5" fill="#1E293B"><tspan font-weight="700">Thorough</tspan> (multi-start, cheapest kept)</text></g>'
    )
    parts.append("</svg>")
    return "".join(parts)


def mountain_delta_svg(width: int = 514, height: int = 396) -> str:
    rows = [
        ("Board 3", "Default", 308, -44),
        ("Board 6", "Default", 514, 107),
        ("Board 5", "Default", 4793, 3341),
        ("Board 5", "Full LCV", 3257, 712),
    ]
    left, right, top = 96, 152, 42
    row_h, bar_h = 68, 16
    min_v, max_v = -300.0, 5000.0
    plot_w = width - left - right
    xs = lambda v: left + (v - min_v) / (max_v - min_v) * plot_w  # noqa: E731
    zx = xs(0.0)
    parts = [f'<svg viewBox="0 0 {width} {height}" width="{width}" height="{height}" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">']
    parts.append('<text x="0" y="15" font-size="11.5" font-weight="600" fill="#52606D">Same-basis miles vs Legacy TMS (lower is better)</text>')
    for tick in (0, 1500, 3000, 4500):
        x = xs(tick)
        parts.append(f'<line x1="{x:.1f}" y1="{top - 8}" x2="{x:.1f}" y2="{height - 54}" stroke="{"#1E293B" if tick == 0 else "#DCE4EE"}" stroke-width="{2 if tick == 0 else 1}"/>')
        parts.append(f'<text x="{x:.1f}" y="{top - 13}" text-anchor="middle" font-size="10.8" fill="#52606D">{("0" if tick == 0 else f"+{tick:,}")}</text>')
    y = top + 4
    for board, sub, before, after in rows:
        parts.append(f'<text x="{left - 10}" y="{y + 16}" text-anchor="end" font-size="13.5" font-weight="700" fill="#1E293B">{board}</text>')
        parts.append(f'<text x="{left - 10}" y="{y + 32}" text-anchor="end" font-size="11" fill="#52606D">{sub}</text>')
        bx0, bx1 = min(zx, xs(before)), max(zx, xs(before))
        parts.append(f'<rect x="{bx0:.1f}" y="{y}" width="{max(bx1 - bx0, 3):.1f}" height="{bar_h}" rx="3.5" fill="{LEGACY_COLOR}"/>')
        parts.append(f'<text x="{bx1 + 6:.1f}" y="{y + 12}" font-size="11" font-weight="600" fill="#52606D">Prior: {before:+,} mi</text>')
        ax0, ax1 = min(zx, xs(after)), max(zx, xs(after))
        acol = GOOD_COLOR if after <= 120 else AZURE_BLUE
        parts.append(f'<rect x="{ax0:.1f}" y="{y + bar_h + 5}" width="{max(ax1 - ax0, 5):.1f}" height="{bar_h}" rx="3.5" fill="{acol}"/>')
        albl = f"Tuned: {MINUS}{abs(after):,} mi" if after < 0 else f"Tuned: +{after:,} mi"
        parts.append(f'<text x="{ax1 + 6:.1f}" y="{y + bar_h + 17}" font-size="11.5" font-weight="800" fill="{acol}">{albl} ({after - before:+,})</text>')
        y += row_h
    parts.append(
        f'<g transform="translate(0,{height - 28})">'
        f'<rect width="13" height="10" rx="2" fill="{LEGACY_COLOR}"/><text x="18" y="9" font-size="11.5" fill="#1E293B">Initial rule pass</text>'
        f'<rect x="136" width="13" height="10" rx="2" fill="{GOOD_COLOR}"/><rect x="152" width="13" height="10" rx="2" fill="{AZURE_BLUE}"/>'
        f'<text x="170" y="9" font-size="11.5" fill="#1E293B"><tspan font-weight="700">Current tuned release</tspan> · green beats/matches</text></g>'
    )
    parts.append("</svg>")
    return "".join(parts)


# ----------------------------------------------------------------------------- layout helpers

def page(n: int, kicker: str, title: str, body: str, total: int) -> str:
    return f"""
<section class="slide" id="s{n}">
  <div class="hdr"><div><div class="kicker">{esc(kicker)}</div><h1>{esc(title)}</h1></div><div class="logo">{acme_badge_svg(False)}</div></div>
  <div class="body">{body}</div>
  <div class="road"><span>ACME LOGISTICS  ·  AGENTIC FLEET ROUTING ON MICROSOFT FOUNDRY &amp; AZURE</span><span>EXECUTIVE BENCHMARK  ·  {n} / {total}</span></div>
</section>"""


def sign(label: str, number: str, caption: str, blue: bool = False) -> str:
    return f'<div class="sign{" blue" if blue else ""}"><div class="lab">{esc(label)}</div><div class="num">{number}</div><div class="cap">{caption}</div></div>'


def stat(kind: str, value: str, detail: str, style: str = "") -> str:
    cls = f" {style}" if style else ""
    return f'<div class="stat"><div class="k">{esc(kind)}</div><div class="v{cls}">{value}</div><div class="d">{detail}</div></div>'


# ----------------------------------------------------------------------------- slides (13)

def slide_cover(truck_uri: str) -> str:
    return f"""
<section class="slide" id="s1" style="background:linear-gradient(180deg,#081A2E 0%,#0E3D6E 48%,#2B8BC8 100%)">
  <div style="position:absolute;left:0;top:315px">{mountains_svg()}</div>
  <div style="position:absolute;left:0;top:562px;width:1280px;height:158px;background:linear-gradient(180deg,#24303F 0%,#18212C 100%)"></div>
  <div style="position:absolute;left:0;top:562px;width:1280px;height:4px;background:#E2E8F0"></div>
  <div style="position:absolute;left:0;top:636px;width:1280px;height:7px;background:repeating-linear-gradient(90deg,#F2B705 0 70px,transparent 70px 130px)"></div>
  <div style="position:absolute;left:0;top:703px;width:1280px;height:4px;background:#E2E8F0"></div>
  <!-- Upgraded studio ACME semi-truck -->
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
  <div style="position:absolute;left:74px;top:42px;background:#fff;border-radius:14px;padding:10px 18px;height:62px;display:flex;align-items:center;box-shadow:0 6px 18px rgba(0,0,0,.24)">{acme_badge_svg(True)}</div>
  <div style="position:absolute;left:74px;top:124px;width:760px;color:#fff;z-index:4">
    <div style="font:700 14.5px Bahnschrift,'Segoe UI';letter-spacing:3.4px;text-transform:uppercase;color:#9AD7FA">Agentic Fleet Routing  ·  Multi-DC Benchmark</div>
    <div style="font:900 56px/1.05 'Segoe UI Black','Segoe UI';margin:10px 0 12px;text-shadow:0 3px 14px rgba(8,26,46,.35)">Legacy TMS vs.<br>Agentic Fleet Routing</div>
    <div style="font:400 19.5px/1.34 'Segoe UI';color:#E2F2FE;max-width:640px;text-shadow:0 2px 8px rgba(8,26,46,.35)">Measured live commercial-truck road-matrix performance across two cold-chain distribution networks — orchestrated by <b>Microsoft Foundry</b> agents and deterministic optimization.</div>
    <div style="margin-top:16px;display:flex;align-items:center;gap:12px;flex-wrap:nowrap">
      <span style="display:inline-block;white-space:nowrap;background:#0078D4;padding:8px 16px;border-radius:8px;font:700 14px Bahnschrift,'Segoe UI';letter-spacing:1.8px;text-transform:uppercase;box-shadow:0 4px 12px rgba(0,0,0,.24)">Executive Benchmark</span>
      <span style="display:inline-block;white-space:nowrap;background:rgba(8,26,46,.78);border:1.5px solid rgba(154,215,250,.55);padding:7px 14px;border-radius:8px;font:700 13.5px Bahnschrift,'Segoe UI';letter-spacing:1.3px;box-shadow:0 4px 12px rgba(0,0,0,.22)">MICROSOFT FOUNDRY · AZURE MAPS · OR-TOOLS</span>
    </div>
  </div>
</section>"""


def slide_scoreboard(total: int) -> str:
    body = f"""
<div class="band">Section 1 · DC West — Single-trailer urban &amp; mountain network <small>10 live boards on real roads · strict 1,850 cube policy · 0 late stops</small></div>
<div class="signs">
  {sign("Single-batch cost", f"{MINUS}0.3%", "$183,347 vs $183,922 · 0 >1,850")}
  {sign("Two-batch cost", f"{MINUS}1.4%", "$188,901 vs $191,622 · " + MINUS + "20% stops")}
  {sign("Store stops", f"{MINUS}13%", "312 vs 360 · 36 Legacy >1,850")}
  {sign("Matched 1,960 cap", f"{MINUS}5.6%", "135 = 135 routes · " + MINUS + "4.0% miles", blue=True)}
</div>
<div class="band" style="margin-top:20px">Section 2 · DC Mountain — Multi-state LCV doubles &amp; relay network <small>6 live multi-state boards on real roads · 0 violations across all 6 boards</small></div>
<div class="signs">
  {sign("6-Board routes", "127 = 127", "5 std boards: 101 vs 102 · +0.98% total $")}
  {sign("Board 1 win", f"{MINUS}2.1%", f"17 vs 18 rts · {MINUS}257 mi · {MINUS}$1,231")}
  {sign("Board 5 (Full LCV)", "26 vs 25", f"{MINUS}2,559 mi &amp; {MINUS}$7,675 vs initial pass", blue=True)}
  {sign("Unseen holdout", f"{MINUS}8.3%", f"89 = 89 routes ({MINUS}6.0% at strict 1,850)", blue=True)}
</div>
<div class="card" style="margin-top:16px;padding:11px 18px;display:grid;grid-template-columns:1.15fr 1fr;gap:22px;font-size:13px;line-height:1.42">
  <div><div class="tagline" style="margin-bottom:3px">Apples-to-apples live road benchmark</div>Every board is solved on live <b>Azure Maps Commercial Truck road matrices</b> (traffic off) using multi-start Thorough search and scored against actual legacy TMS routes on the exact same road matrix and fleet rate card.</div>
  <div><div class="tagline" style="margin-bottom:3px">Why strict policy compliance matters</div>Legacy TMS plans often rely on manual overrides above capacity limits (36 single-batch loads over 1,850 cube at DC West; 5 over-cap loads on Board 5 at DC Mountain). Enforcing hard limits automatically still achieves lower cost and exact route parity.</div>
</div>"""
    return page(2, "Executive scoreboard", "Lower cost at strict caps; 5.6%–8.9% cheaper at matched limits", body, total)


def slide_architecture(total: int) -> str:
    body = f"""
<div style="margin-top:-2px">{foundry_architecture_svg()}</div>"""
    return page(3, "Reference architecture · Microsoft Foundry", "Microsoft Foundry & Agents wrapping the optimization core", body, total)


def slide_west_cost(total: int) -> str:
    body = f"""
<div class="card" style="padding:14px 18px 8px">{dc_west_diverging_svg(1106)}</div>
<div class="foot">Live Azure Maps road-matrix results across 10 multi-temperature planning sessions (6 single-batch + 4 combined two-batch). Grocery and combined batches beat legacy TMS even under strict 1,850 cube enforcement; small Frozen batches add 1 truck where legacy manually pushed 5 of 9 loads past 1,850 cube.</div>"""
    return page(4, "Section 1 · DC West · Cost vs Legacy TMS", "Strict 1,850 cap beats legacy overall; matched ceiling saves 5.6% to 8.9%", body, total)


def slide_west_table(total: int) -> str:
    def row_html(r: dict) -> str:
        p, a = r["legacy"], r["ai"]
        g = gap(a["c"], p["c"])
        return (
            f'<tr><td>{esc(r["label"])}</td>'
            f'<td>{p["r"]} &rarr; <b>{a["r"]}</b></td>'
            f'<td>{p["st"]} &rarr; <b>{a["st"]}</b></td>'
            f'<td>{p["mi"]:,} &rarr; <b>{a["mi"]:,}</b></td>'
            f'<td>{p["max"]:,} / <b>{a["max"]:,}</b></td>'
            f'<td>{money(p["c"])}</td><td><b>{money(a["c"])}</b></td>'
            f'<td style="text-align:center"><span class="pill {pill_class(g)}">{signed(g)}</span></td></tr>'
        )

    def tot_html(label: str, rows: list[dict]) -> str:
        pr, ar = sum(r["legacy"]["r"] for r in rows), sum(r["ai"]["r"] for r in rows)
        ps, as_ = sum(r["legacy"]["st"] for r in rows), sum(r["ai"]["st"] for r in rows)
        pm, am = sum(r["legacy"]["mi"] for r in rows), sum(r["ai"]["mi"] for r in rows)
        pc, ac = sum(r["legacy"]["c"] for r in rows), sum(r["ai"]["c"] for r in rows)
        pmax, amax = max(r["legacy"]["max"] for r in rows), max(r["ai"]["max"] for r in rows)
        g = gap(ac, pc)
        return (
            f'<tr class="total"><td>{label}</td><td>{pr} &rarr; {ar}</td><td>{ps} &rarr; {as_}</td>'
            f'<td>{pm:,} &rarr; {am:,}</td><td>{pmax:,} / {amax:,}</td>'
            f'<td>{money(pc)}</td><td>{money(ac)}</td>'
            f'<td style="text-align:center"><span class="pill {pill_class(g)}">{signed(g)}</span></td></tr>'
        )

    body = f"""
<div class="card" style="padding:11px 16px 8px">
  <table>
    <tr><th>DC West session (Live Azure Maps · 1,850 cap)</th><th>Routes</th><th>Stops</th><th>Miles</th><th>Max cube (Leg / AI)</th><th>Legacy TMS</th><th>AI Router</th><th style="text-align:center">vs Legacy</th></tr>
    {''.join(row_html(r) for r in DC_WEST_SINGLE)}{tot_html("Six single-batch sessions", DC_WEST_SINGLE)}
    <tr class="sub"><td colspan="8">Two temperature batches co-planned together vs. legacy sum of separate runs</td></tr>
    {''.join(row_html(r) for r in DC_WEST_COMBO)}{tot_html("Four two-batch sessions", DC_WEST_COMBO)}
  </table>
</div>
<div class="foot">Anonymized production grocery distribution benchmark on live Azure Maps truck road matrices. Zero late deliveries across all 10 sessions and zero trailers exceeding the 1,850 cube limit.</div>"""
    return page(5, "Section 1 · DC West · Session by session", "Routes, stops, miles, cube compliance and cost across 10 live sessions", body, total)


def slide_west_where(total: int) -> str:
    leg, ai = DC_WEST_PARTS["legacy"], DC_WEST_PARTS["ai"]
    body = f"""
<div style="display:grid;grid-template-columns:1.85fr 1fr;gap:20px">
  <div class="card" style="padding:14px 20px">
    <div class="tagline" style="margin-bottom:6px">Six single-batch sessions · Live Azure Maps road matrix</div>
    {stacked_svg(695, 250)}
    <div style="margin-top:12px;padding:12px 15px;background:#F4F7FB;border-radius:10px;font-size:13.5px;line-height:1.44">
      <b>Why AI stays cheaper even with +10 compliant trucks:</b> Strictly enforcing the 1,850 cube cap adds {signed_dollars(ai['starts'] - leg['starts'])} in truck starts (where legacy manually overloaded 36 trucks). Cutting <b>48 redundant store drops</b> (reducing split stores from <b>{leg['splits']} to {ai['splits']}</b>) and tighter tour sequencing save <b>{signed_dollars((ai['driving'] - leg['driving']) + (ai['stops'] - leg['stops']))}</b> in driving and service time.
    </div>
  </div>
  <div style="display:grid;gap:13px;align-content:start">
    {stat("Truck starts", signed_dollars(ai["starts"] - leg["starts"]), "145 vs 135 trucks (+10 to stay strictly <=1,850 cube)", style="amber")}
    {stat("Driving cost", signed_dollars(ai["driving"] - leg["driving"]), f"{signed(gap(ai['driving'], leg['driving']))} · 37,448 vs 37,427 road miles")}
    {stat("Stop service", signed_dollars(ai["stops"] - leg["stops"]), f"{signed(gap(ai['stops'], leg['stops']))} · 312 vs 360 drops ({ai['splits']} vs {leg['splits']} split stores)")}
  </div>
</div>
<div class="card" style="margin-top:14px;padding:11px 20px;display:flex;gap:28px;align-items:baseline;justify-content:space-between">
  <div style="display:flex;gap:22px;align-items:baseline"><div class="tagline">Net live result (6 sessions)</div><div style="font-size:18px"><b>{signed_dollars(ai['total'] - leg['total'])}</b> on {money(leg['total'])} (<b>{signed(gap(ai['total'], leg['total']))}</b>)</div></div>
  <div style="font-size:14.5px;color:#0B7A45;font-weight:700">Two-batch combined (4 sessions): {MINUS}$2,721 ({MINUS}1.4%)</div>
</div>"""
    return page(6, "Section 1 · DC West · Cost breakdown", "Eliminating redundant store splits offsets +10 trucks from strict cube caps", body, total)


def slide_west_stops_fill(total: int) -> str:
    stop_groups = [{
        "label": r["label"].split(" · "),
        "legacy": r["legacy"]["st"],
        "ai": r["ai"]["st"],
        "note": signed(gap(r["ai"]["st"], r["legacy"]["st"]), 0),
    } for r in DC_WEST_SINGLE]
    fill_groups = [{
        "label": [b["band"]],
        "legacy": b["legacy"],
        "ai": b["ai"],
        "note": ("0 over!" if ">" in b["band"] else ""),
    } for b in DC_WEST_FILL]
    body = f"""
<div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">
  <div class="card" style="padding:12px 14px 6px">
    <h2>Store deliveries <span class="muted" style="font-size:14px;font-weight:600">312 vs 360 ({MINUS}13%)</span></h2>
    {columns_svg(stop_groups, 526, 424, names=("Legacy TMS", "AI Router (1,850)"))}
  </div>
  <div class="card" style="padding:12px 14px 6px">
    <h2>Trailer cube fill vs 1,850 cap <span class="muted" style="font-size:14px;font-weight:600">0 vs 36 over cap</span></h2>
    {columns_svg(fill_groups, 526, 424, names=("Legacy TMS", "AI Router (1,850)"))}
  </div>
</div>
<div class="foot">Left: fewer or equal deliveries on every session (saving up to 18% of store drops). Right: zero AI routes exceed 1,850 cube automatically, while routers retain a sub-second drag/split manual editor for warehouse-approved top-offs before dispatch release.</div>"""
    return page(7, "Section 1 · DC West · Stops & trailer loading", "13% fewer store deliveries and zero trucks automatically over capacity", body, total)


def slide_west_cube_holdout(total: int) -> str:
    body = f"""
<div style="display:grid;grid-template-columns:1.38fr 1fr;gap:20px">
  <div class="card" style="padding:12px 16px 8px">
    <div class="tagline" style="margin-bottom:4px">Cube-cap sensitivity ladder (6 sessions)</div>
    {limits_svg(626)}
  </div>
  <div style="display:grid;gap:12px;align-content:start">
    <div class="card" style="padding:14px 18px;background:linear-gradient(180deg,#FFFFFF 0%,#EEF6FD 100%)">
      <div class="tagline" style="margin-bottom:5px">Three unseen holdout days</div>
      <div style="font-size:13.5px;line-height:1.42;color:#334155">Five single-batch boards across three completely unseen days — never used during rule tuning, built from scratch with zero visibility into legacy routes.</div>
    </div>
    {stat("Holdout · Matched 1,960", f"{MINUS}8.3%", f"89 = 89 routes · {MINUS}7.6% miles · {MINUS}14% stops")}
    {stat("Holdout · Strict 1,850", f"{MINUS}6.0%", f"91 vs 89 routes · {MINUS}4.8% miles · {MINUS}13% stops")}
    <div class="stat" style="padding:10px 16px"><div class="d" style="margin:0"><b>Generalization proof:</b> Performance holds — and widens — on unseen operational days under both matched and strict cube ceilings.</div></div>
  </div>
</div>
<div class="foot">Left: sensitivity across four trailer cube/weight ceilings while preserving all stop and service-time rules. Right: unseen three-day holdout benchmark priced identically on both sides.</div>"""
    return page(8, "Section 1 · DC West · Capacity sensitivity & unseen days", "Savings persist across every capacity cap and three unseen holdout days", body, total)


def slide_mountain_live(total: int) -> str:
    groups = []
    for b in DC_MOUNTAIN_HEADLINE:
        g = gap(b["ai_c"], b["leg_c"])
        groups.append({
            "label": list(b["short"]),
            "legacy": b["leg_c"],
            "ai": b["ai_c"],
            "note": signed(g),
            "note_color": GOOD_COLOR if g <= 0.15 else (WARN_COLOR if g <= 4.5 else "#A8201A"),
        })
    body = f"""
<div style="display:grid;grid-template-columns:1.72fr 1fr;gap:20px">
  <div class="card" style="padding:12px 16px 6px">
    <div class="tagline" style="margin-bottom:2px">Same-basis cost on real roads · 6 Multi-state LCV &amp; relay boards</div>
    {columns_svg(groups, 666, 408, dollars_k, names=("Legacy TMS", "ACME AI Router"))}
  </div>
  <div style="display:grid;gap:12px;align-content:start">
    {stat("6-Board total parity", "127 = 127 rts", "$395,389 vs $391,535 (+0.98%) · 5 std boards: 101 vs 102 rts")}
    {stat("Board 1 & Board 3 wins", f"{MINUS}2.1% / {MINUS}0.4%", f"Board 1: 17 vs 18 rts ({MINUS}257 mi) · Board 3: 22 = 22 ({MINUS}44 mi)")}
    {stat("Board 4 & Board 5 LCV", "16 = 16 / 26 vs 25", f"Board 4 hits 15 LCV ({MINUS}1 rt) · Board 5 cut {MINUS}2,559 mi vs initial", style="plain")}
    <div class="stat" style="text-align:center;padding:10px 14px"><span class="pill g" style="font-size:14px;padding:4px 14px">0 compliance violations across all 6 live boards</span></div>
  </div>
</div>
<div class="foot">Multi-state long-combination-vehicle (45+45, 48+28, 40+40 doubles) and relay-hub network solved live on Azure Maps truck matrices (8-start Thorough search). *Board 4 matches 16 = 16 default (15 vs 16 full LCV) while enforcing store-separation policy; on Board 5 Legacy TMS broke capacity limits on 5 of 25 loads.</div>"""
    return page(9, "Section 2 · DC Mountain · Multi-state LCV & relay benchmark", "Matches legacy TMS's 127 routes across 6 boards (0 violations)", body, total)


def slide_mountain_table(total: int) -> str:
    trs = []
    for b in DC_MOUNTAIN_BOARDS:
        g = gap(b["ai_c"], b["leg_c"])
        rt_cell = f'<b>{b["ai_r"]}</b> / <b>{b["team_r"]}</b> team' if "team_r" in b else f'<b>{b["ai_r"]}</b> ({b["ai_s"]}s/{b["ai_g"]}g)'
        trs.append(
            f'<tr><td>{esc(b["label"])}</td><td class="muted">{b["prior"]}</td>'
            f'<td>{rt_cell}</td>'
            f'<td>{b["leg_r"]} ({b["leg_s"]}s/{b["leg_g"]}g)</td>'
            f'<td><b>{b["ai_mi"]:,}</b> / {b["leg_mi"]:,}</td>'
            f'<td><b>{money(b["ai_c"])}</b> / {money(b["leg_c"])}</td>'
            f'<td style="text-align:center"><span class="pill {pill_class(g)}">{signed(g)}</span></td></tr>'
        )
    tot_ai_r = sum(b["ai_r"] for b in DC_MOUNTAIN_HEADLINE)
    tot_lg_r = sum(b["leg_r"] for b in DC_MOUNTAIN_HEADLINE)
    tot_ai_m = sum(b["ai_mi"] for b in DC_MOUNTAIN_HEADLINE)
    tot_lg_m = sum(b["leg_mi"] for b in DC_MOUNTAIN_HEADLINE)
    tot_ai_c = sum(b["ai_c"] for b in DC_MOUNTAIN_HEADLINE)
    tot_lg_c = sum(b["leg_c"] for b in DC_MOUNTAIN_HEADLINE)
    tot_g = gap(tot_ai_c, tot_lg_c)
    trs.append(
        f'<tr class="total"><td>Six-board total (matched Board 5 LCV)</td><td>{MINUS}8 corpus routes</td>'
        f'<td>{tot_ai_r} routes</td><td>{tot_lg_r} loads</td>'
        f'<td>{tot_ai_m:,} / {tot_lg_m:,}</td><td>{money(tot_ai_c)} / {money(tot_lg_c)}</td>'
        f'<td style="text-align:center"><span class="pill {pill_class(tot_g)}">{signed(tot_g)}</span></td></tr>'
    )
    levers = [
        ("LCV DOUBLES", "Cross-area en-route sets", "Primary-DC corridor geometry allows destination-area doubles drivers to serve en-route stops cleanly without duplicating crews."),
        ("STAFFING GUARD", "Protect full doubles first", "Scarce relay turns and non-relay drivers prioritize full sets exceeding single-trailer capacity ahead of layover-eligible singles."),
        ("CORRIDOR POOL", "Pooled single-trailer fallback", "Unstaffed doubles sets in the same corridor re-solve together into fuller 53' singles instead of splitting in isolation (−8 corpus routes)."),
        ("WHAT-IF AI", "Staffing bottleneck discovery", "Foundry Copilot immediately distinguishes driver-roster limits and legacy over-cap loads from solver routing efficiency."),
    ]
    cards = "".join(
        f'<div class="card" style="padding:9px 13px"><div style="margin-bottom:4px">'
        f'<span style="display:inline-block;white-space:nowrap;font:700 10.5px Bahnschrift,Segoe UI;color:#fff;background:#0078D4;border-radius:6px;padding:2px 7px;margin-bottom:3px">{tag}</span>'
        f'<div style="font:800 13px/1.18 Segoe UI;color:#0F2942">{t}</div></div>'
        f'<div style="font-size:12px;line-height:1.32;color:#334155">{desc}</div></div>'
        for tag, t, desc in levers
    )
    body = f"""
<div class="card" style="padding:8px 14px 6px">
  <table style="font-size:13px">
    <tr><th>DC Mountain board (Live Azure Maps)</th><th>Initial pass</th><th>Tuned AI routes</th><th>Legacy loads</th><th>One-basis mi (AI / Leg)</th><th>One-basis $ (AI / Leg)</th><th style="text-align:center">vs Legacy</th></tr>
    {''.join(trs)}
  </table>
</div>
<div class="band" style="margin-top:11px">Domain-tuned optimization passes <small>Deterministic solver rules configured via policy JSON — no hard-coded customer hacks</small></div>
<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:13px">{cards}</div>"""
    return page(10, "Section 2 · DC Mountain · Board details & optimization levers", "How LCV allocation and corridor pooling closed the 6-board route gap", body, total)


def slide_trajectory(total: int) -> str:
    body = f"""
<div style="display:grid;grid-template-columns:1.12fr 1fr;gap:20px">
  <div class="card" style="padding:12px 16px 8px">
    <div class="tagline" style="margin-bottom:2px">DC West · Rapid rule-calibration curve</div>
    {progress_svg(580, 396)}
  </div>
  <div class="card" style="padding:12px 16px 8px">
    <div class="tagline" style="margin-bottom:2px">DC Mountain · Live road-mile compression</div>
    {mountain_delta_svg(514, 396)}
  </div>
</div>
<div class="foot">Iterative policy calibration delivered rapid, verifiable convergence across both distribution networks: DC West swung from +10.6% to {MINUS}5.6% (matched ceiling) and {MINUS}0.3% live under strict 1,850 cube; DC Mountain cut 352 to 2,545 live road miles off the legacy gap across every board ({MINUS}2,559 raw one-basis miles on Board 5).</div>"""
    return page(11, "Calibration trajectory", "Rapid convergence from first shadow run to parity & savings", body, total)


def slide_capabilities(total: int) -> str:
    pillars = [
        ("MICROSOFT FOUNDRY", "Governed Enterprise AI", "Centralized model deployment, agent evaluation, OpenTelemetry tracing, content safety, and Entra ID RBAC — zero customer data used for model training.", "#0F2942"),
        ("AZURE MAPS + REDIS", "Real Commercial Truck Roads", "True truck-legal highway travel times, bridge/weight routing, and certified GeoJSON polylines cached for 7 days in Redis so re-plans cost $0.", "#0078D4"),
        ("OR-TOOLS + VALIDATOR", "Auditable Deterministic Math", "Multi-start CVRPTW optimization paired with hard compliance gating (HOS, cube, weight, multi-temp bulkheads, LCV permits) — AI never guesses math.", "#0B7A45"),
        ("DISPATCHER STUDIO", "Human-in-the-Loop Control", "Sub-second drag-and-drop stop swaps, order splits, interactive Leaflet route maps, and one-click TMS/dispatch exports keep routers in command.", "#00A3B4"),
    ]
    cards = "".join(
        f'<div class="card" style="padding:18px 20px;border-top:5px solid {col}">'
        f'<div style="font:700 12px Bahnschrift,Segoe UI;letter-spacing:2px;color:{col};margin-bottom:5px">{tag}</div>'
        f'<div style="font:800 19px Segoe UI;color:#0F2942;margin-bottom:8px">{title}</div>'
        f'<div style="font-size:14.5px;line-height:1.45;color:#334155">{desc}</div></div>'
        for tag, title, desc, col in pillars
    )
    body = f"""
<div style="display:grid;grid-template-columns:1fr 1fr;gap:20px;height:440px">{cards}</div>
<div class="card" style="margin-top:16px;padding:12px 20px;background:#0F2942;color:#fff;display:flex;justify-content:space-between;align-items:center">
  <div style="font:700 15px Segoe UI">Deployable as an open starter accelerator on Azure Container Apps + Static Web Apps with built-in Guided Demo mode.</div>
  <div style="font:700 13px Bahnschrift,Segoe UI;letter-spacing:1.6px;color:#6AE3EE">ENTERPRISE READY</div>
</div>"""
    return page(12, "Why Microsoft Foundry + Deterministic Routing", "Four architectural pillars built for production supply-chain teams", body, total)


def slide_playbook(total: int) -> str:
    steps = [
        ("WEEK 1–2", "Shadow-Run & Policy Capture", "Ingest sample Excel/ERP order boards and store master data; capture DC cube, weight, curfew, temperature and staffing policies as transparent JSON rules.", "#0F2942"),
        ("WEEK 3–4", "Live Azure Maps Benchmarking", "Run apples-to-apples comparisons against incumbent TMS routes on the same commercial truck road matrix — separating true routing gains from manual overrides.", "#0078D4"),
        ("WEEK 5–6", "Dispatcher Copilot & Manual Polish", "Put planners hands-on with the Microsoft Foundry Copilot and interactive drag/split route editor so daily dispatchers trust and refine plans in minutes.", "#00A3B4"),
        ("PRODUCTION", "ERP / WMS / TMS Cutover", "Connect live order streams, Entra ID SSO, Cosmos DB audit history, and automated manifest export into warehouse picking and carrier dispatch systems.", "#0B7A45"),
    ]
    cards = "".join(
        f'<div class="card" style="padding:20px 22px;border-left:6px solid {col}">'
        f'<div style="display:flex;align-items:center;gap:11px;margin-bottom:10px">'
        f'<span style="flex:none;font:700 13px Bahnschrift,Segoe UI;color:#fff;background:{col};border-radius:7px;padding:4px 10px;letter-spacing:1px">{phase}</span>'
        f'<span style="font:800 18.5px Segoe UI;color:#0F2942">{title}</span></div>'
        f'<div style="font-size:14.5px;line-height:1.48;color:#334155">{desc}</div></div>'
        for phase, title, desc, col in steps
    )
    body = f"""
<div style="display:grid;grid-template-columns:1fr 1fr;gap:20px;height:444px">{cards}</div>
<div class="card" style="margin-top:16px;padding:12px 20px;background:linear-gradient(90deg,#0F2942 0%,#0078D4 100%);color:#fff;display:flex;justify-content:space-between;align-items:center">
  <div style="font:700 15.5px Segoe UI">Ready to benchmark your own distribution center boards on Microsoft Foundry &amp; Azure Maps?</div>
  <div style="font:700 13px Bahnschrift,Segoe UI;letter-spacing:1.6px;color:#E0F4FF">ACME LOGISTICS · REFERENCE ACCELERATOR</div>
</div>"""
    return page(13, "Pilot-to-production playbook", "From sample order boards to live agentic dispatch in six weeks", body, total)


def build_slides() -> list[str]:
    truck = img_uri(TRUCK_PNG, 1500)
    makers = [
        slide_scoreboard,
        slide_architecture,
        slide_west_cost,
        slide_west_table,
        slide_west_where,
        slide_west_stops_fill,
        slide_west_cube_holdout,
        slide_mountain_live,
        slide_mountain_table,
        slide_trajectory,
        slide_capabilities,
        slide_playbook,
    ]
    total = len(makers) + 1
    return [slide_cover(truck)] + [m(total) for m in makers]


def render_html(slides: list[str]) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<title>ACME Logistics: Agentic Fleet Routing Benchmark</title>'
        f'<style>{CSS}</style></head><body>{"".join(slides)}</body></html>'
    )


def browser() -> str:
    found = next((p for p in BROWSERS if Path(p).exists()), None) or shutil.which("chrome") or shutil.which("msedge")
    if not found:
        raise SystemExit("Chrome or Edge is needed to print the deck to PDF")
    return found


def print_pdf(html_path: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [browser(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={out}", html_path.as_uri()]
    done = subprocess.run(cmd, check=True, capture_output=True, timeout=180)
    if not out.exists() or out.stat().st_size < 10_000:
        raise SystemExit("PDF print failed: " + (done.stderr or done.stdout).decode(errors="replace")[-400:])


def screenshot(html_path: Path, png: Path) -> None:
    cmd = [
        browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--force-device-scale-factor=1", "--window-size=1280,720",
        f"--screenshot={png}", html_path.as_uri(),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--preview", type=Path, help="optional directory to save slide-N.png previews")
    args = parser.parse_args(argv)

    slides = build_slides()
    with tempfile.TemporaryDirectory() as work:
        deck = Path(work) / "deck.html"
        deck.write_text(render_html(slides), encoding="utf-8")
        print_pdf(deck, args.out)
        if args.preview:
            args.preview.mkdir(parents=True, exist_ok=True)
            for i, slide in enumerate(slides, 1):
                single = args.preview / f"slide-{i:02d}.html"
                single.write_text(render_html([slide]), encoding="utf-8")
                screenshot(single, args.preview / f"slide-{i:02d}.png")
    print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes, {len(slides)} slides)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
