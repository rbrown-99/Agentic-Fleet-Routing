"""Build the 4-page portrait Solution Overview PDF for Agentic Fleet Routing.

Generates crisp, publication-grade HTML + inline SVG rendered to a 4-page US Letter
portrait PDF via headless Chrome or Edge. Zero customer-specific identifiers.

Usage:
    python scripts/build_solution_overview_pdf.py
    python scripts/build_solution_overview_pdf.py --preview /tmp/preview
"""
from __future__ import annotations

import argparse
import base64
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOGO_SVG = ROOT / "frontend" / "public" / "acme-logo.svg"
OUT = ROOT / "docs" / "Agentic-Fleet-Routing-Overview.pdf"

BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)

CSS = """
@page { size: 8.5in 11in; margin: 0; }
* { box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
html, body { margin: 0; padding: 0; background: #fff; font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Arial, sans-serif; color: #1E293B; }
.page {
  width: 816px;
  height: 1056px;
  position: relative;
  overflow: hidden;
  background: #F8FAFC;
  break-after: page;
  page-break-after: always;
}
.page:last-child { break-after: auto; page-break-after: auto; }
svg { max-width: 100%; height: auto; display: block; }

/* Top page band */
.hero {
  background: linear-gradient(120deg, #0B2545 0%, #0F3D6E 52%, #0078D4 100%);
  color: #fff;
  padding: 26px 36px 22px 36px;
  position: relative;
}
.hero::after {
  content: "";
  position: absolute;
  left: 0; right: 0; bottom: 0; height: 4px;
  background: linear-gradient(90deg, #38BDF8 0%, #10B981 55%, #F59E0B 100%);
}
.hero-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.kicker {
  font: 700 10.5px/1 "Bahnschrift", "Segoe UI", sans-serif;
  letter-spacing: 2.2px;
  text-transform: uppercase;
  color: #93C5FD;
  margin-bottom: 6px;
}
.hero h1 { margin: 0; font: 800 25px/1.12 "Segoe UI", sans-serif; letter-spacing: -0.3px; }
.hero .sub { margin: 7px 0 0; font-size: 12.5px; line-height: 1.42; color: #E0F2FE; max-width: 575px; }
.logo-pill {
  background: #fff;
  border-radius: 10px;
  padding: 7px 13px;
  box-shadow: 0 4px 12px rgba(0,0,0,0.18);
  flex: none;
}
.logo-pill img { height: 30px; display: block; }

.subhdr {
  background: linear-gradient(90deg, #0B2545 0%, #0F3D6E 70%, #0078D4 100%);
  color: #fff;
  padding: 15px 36px 14px 36px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  position: relative;
}
.subhdr::after {
  content: "";
  position: absolute;
  left: 0; right: 0; bottom: 0; height: 3px;
  background: linear-gradient(90deg, #38BDF8 0%, #10B981 60%, #F59E0B 100%);
}
.subhdr h2 { margin: 2px 0 0; font: 800 18.5px/1.15 "Segoe UI", sans-serif; letter-spacing: -0.2px; }
.subhdr .kicker { margin-bottom: 2px; font-size: 9.5px; }
.subhdr .badge {
  background: rgba(255,255,255,0.14);
  border: 1px solid rgba(255,255,255,0.28);
  border-radius: 999px;
  padding: 4px 11px;
  font: 700 10px/1 "Bahnschrift", "Segoe UI", sans-serif;
  letter-spacing: 1px;
  text-transform: uppercase;
  color: #E0F2FE;
  white-space: nowrap;
}

/* Body & footer */
.content { padding: 18px 36px 46px 36px; }
.footer {
  position: absolute;
  left: 0; right: 0; bottom: 0; height: 32px;
  background: #0F172A;
  color: #CBD5E1;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 36px;
  font-size: 9.5px;
  letter-spacing: 0.3px;
}
.footer strong { color: #F8FAFC; font-weight: 700; }

/* Cards & typography */
.sec-title {
  font: 800 11px/1 "Bahnschrift", "Segoe UI", sans-serif;
  letter-spacing: 1.6px;
  text-transform: uppercase;
  color: #0F3D6E;
  margin: 0 0 8px 0;
  display: flex;
  align-items: center;
  gap: 8px;
}
.sec-title::after { content: ""; flex: 1; height: 1px; background: #CBD5E1; }

.callout {
  background: #EFF6FF;
  border: 1px solid #BFDBFE;
  border-left: 4px solid #0078D4;
  border-radius: 10px;
  padding: 11px 14px;
  margin-bottom: 14px;
  font-size: 11.4px;
  line-height: 1.44;
  color: #1E3A5F;
}
.callout strong { color: #0B2545; }

.card {
  background: #fff;
  border: 1px solid #DCE4EE;
  border-radius: 11px;
  padding: 12px 14px;
  box-shadow: 0 2px 8px rgba(15, 37, 69, 0.05);
}
.card h3 {
  margin: 0 0 5px;
  font-size: 12.5px;
  font-weight: 800;
  color: #0B2545;
  display: flex;
  align-items: center;
  gap: 7px;
}
.card p { margin: 0; font-size: 10.9px; line-height: 1.42; color: #334155; }
.card ul { margin: 5px 0 0; padding-left: 15px; font-size: 10.7px; line-height: 1.42; color: #334155; }
.card li { margin-bottom: 3px; }
.card li:last-child { margin-bottom: 0; }

.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; flex: none; }
.tag {
  display: inline-block;
  font: 700 9px/1 "Bahnschrift", "Segoe UI", sans-serif;
  letter-spacing: 0.7px;
  text-transform: uppercase;
  padding: 3px 7px;
  border-radius: 5px;
  margin-left: auto;
  white-space: nowrap;
}
.t-blue { background: #E0F2FE; color: #0369A1; }
.t-green { background: #DCFCE7; color: #166534; }
.t-amber { background: #FEF3C7; color: #92400E; }
.t-purple { background: #F3E8FF; color: #6B21A8; }
.t-teal { background: #CCFBF1; color: #115E59; }
.t-red { background: #FEE2E2; color: #991B1B; }

.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 11px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.grid-4 { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }

.kpi {
  background: #fff;
  border: 1px solid #DCE4EE;
  border-top: 3px solid #0078D4;
  border-radius: 9px;
  padding: 10px 11px;
  text-align: left;
}
.kpi .k-num { font: 800 18px/1.1 "Bahnschrift", "Segoe UI", sans-serif; color: #0B2545; }
.kpi .k-lbl { font-size: 9.5px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.6px; color: #0078D4; margin-bottom: 3px; }
.kpi .k-cap { font-size: 9.8px; line-height: 1.32; color: #475569; margin-top: 3px; }

table.tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 10.4px;
  line-height: 1.36;
  background: #fff;
  border-radius: 9px;
  overflow: hidden;
  border: 1px solid #DCE4EE;
}
table.tbl th {
  background: #0F3D6E;
  color: #fff;
  text-align: left;
  padding: 7px 10px;
  font: 700 10px/1.1 "Bahnschrift", "Segoe UI", sans-serif;
  letter-spacing: 0.7px;
  text-transform: uppercase;
}
table.tbl td {
  padding: 6.5px 10px;
  border-top: 1px solid #E2E8F0;
  vertical-align: top;
  color: #334155;
}
table.tbl tr:nth-child(even) td { background: #F8FAFC; }
table.tbl td strong { color: #0F172A; }

.status-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
.st-box {
  border-radius: 8px;
  padding: 8px 9px;
  border: 1px solid #E2E8F0;
  background: #fff;
}
.st-code { font: 800 9.5px/1.2 Consolas, monospace; margin-bottom: 3px; }
.st-desc { font-size: 9.6px; line-height: 1.32; color: #475569; }

.code-chip {
  font: 600 9.5px/1.2 Consolas, monospace;
  background: #F1F5F9;
  color: #0F3D6E;
  padding: 1px 5px;
  border-radius: 4px;
  border: 1px solid #E2E8F0;
}

.mt-8 { margin-top: 8px; }
.mt-12 { margin-top: 12px; }
.mt-14 { margin-top: 14px; }
"""


def logo_uri() -> str:
    raw = LOGO_SVG.read_bytes()
    return "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")


def pipeline_svg() -> str:
    """Crisp 7-step vertical/horizontal hybrid pipeline SVG fitting Page 1 cleanly."""
    steps = [
        ("1", "Typed Ingestion & Demand Shaping", "Python · Pandas · OpenPyXL · Pydantic",
         "Classifies Excel order boards, merges waves, applies store rules & staffing, splits oversized freight.", "#0078D4", "#EFF6FF"),
        ("2", "Azure Maps Commercial Truck Matrix", "Route Matrix API · 7-Day Redis Cache",
         "Computes N × N truck-legal road miles & travel minutes between DC and all stores (cached so re-solves cost $0).", "#0284C7", "#F0F9FF"),
        ("3", "Google OR-Tools CVRPTW Solver", "Multi-Start Guided Local Search (4–8x)",
         "Decides truck count, stop grouping, and exact sequence minimizing drive/service/start cost under HOS & capacity.", "#0B7A45", "#ECFDF5"),
        ("4", "Python Fleet Operating Post-Passes", "Deterministic Domain Optimization",
         "Builds LCV doubles (45+45 / 48+28), hub-and-spoke relays, cold-chain bulkheads, curfews & far-route top-offs.", "#0E7490", "#ECFEFF"),
        ("5", "Azure Maps Truck Directions", "Route Directions API · Edge Certification",
         "Certifies actual highway legs for motorway compliance and supplies road polylines for interactive maps.", "#2563EB", "#EFF6FF"),
        ("6", "Deterministic Validator & Manual Editor", "4-State Readiness Gate · <1s Edits",
         "Pure Python audits freight conservation, HOS & legal limits. Supports drag/drop moves, pallet/cube splits & 20-step Undo.", "#B45309", "#FFFBEB"),
        ("7", "Agentic Copilot & MCP Tool Layer", "Microsoft Agent Framework · Azure OpenAI · 16 FastMCP Tools",
         "Conversational what-ifs, explanations, and natural-language edits via typed MCP tools — never inventing routes.", "#7C3AED", "#F5F3FF"),
    ]
    row_h = 62
    gap = 10
    top_y = 32
    total_h = top_y + len(steps) * (row_h + gap) - gap + 6
    parts = [
        f'<svg viewBox="0 0 744 {total_h}" width="744" height="{total_h}" xmlns="http://www.w3.org/2000/svg">',
        '<defs><marker id="arr" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#64748B"/></marker></defs>',
        # Input bar
        '<rect x="142" y="2" width="460" height="22" rx="11" fill="#0F2942"/>',
        '<text x="372" y="16.5" text-anchor="middle" fill="#F8FAFC" font-family="Segoe UI,Arial" font-size="10.5" font-weight="700">'
        'INPUTS: Excel Order Boards  +  Store Restrictions &amp; Windows  +  Daily Driver Staffing</text>',
        '<line x1="372" y1="24" x2="372" y2="31" stroke="#64748B" stroke-width="1.8" marker-end="url(#arr)"/>',
    ]
    for i, (num, title, tech, desc, color, bg) in enumerate(steps):
        y = top_y + i * (row_h + gap)
        parts.append(f'<rect x="2" y="{y}" width="740" height="{row_h}" rx="9" fill="{bg}" stroke="{color}" stroke-width="1.35"/>')
        parts.append(f'<rect x="2" y="{y}" width="38" height="{row_h}" rx="9" fill="{color}"/>')
        parts.append(f'<rect x="30" y="{y}" width="10" height="{row_h}" fill="{color}"/>')
        parts.append(f'<text x="21" y="{y + 37}" text-anchor="middle" fill="#fff" font-family="Bahnschrift,Segoe UI" font-size="18" font-weight="700">{num}</text>')
        parts.append(f'<text x="52" y="{y + 21}" fill="#0B2545" font-family="Segoe UI,Arial" font-size="12.5" font-weight="800">{title}</text>')
        # Tech pill on right
        pill_w = min(315, max(165, int(len(tech) * 5.6) + 18))
        px = 732 - pill_w
        parts.append(f'<rect x="{px}" y="{y + 8}" width="{pill_w}" height="18" rx="9" fill="#fff" stroke="{color}" stroke-opacity="0.45" stroke-width="1"/>')
        parts.append(f'<text x="{px + pill_w / 2:.1f}" y="{y + 20}" text-anchor="middle" fill="{color}" font-family="Segoe UI,Arial" font-size="9.4" font-weight="700">{tech}</text>')
        parts.append(f'<text x="52" y="{y + 42}" fill="#334155" font-family="Segoe UI,Arial" font-size="10.4">{desc}</text>')
        if i < len(steps) - 1:
            cy1 = y + row_h
            cy2 = y + row_h + gap - 1
            parts.append(f'<line x1="372" y1="{cy1}" x2="372" y2="{cy2}" stroke="#64748B" stroke-width="1.7" marker-end="url(#arr)"/>')
    parts.append("</svg>")
    return "".join(parts)


def agent_mcp_svg() -> str:
    """Compact horizontal architecture SVG showing the Agent Framework + 16-tool FastMCP boundary."""
    return """
<svg viewBox="0 0 744 150" width="744" height="150" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <marker id="ar2" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/>
    </marker>
    <marker id="ar2b" viewBox="0 0 10 10" refX="3" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 10 1 L 0 5 L 10 9 z" fill="#475569"/>
    </marker>
  </defs>

  <!-- Dispatcher UI -->
  <rect x="2" y="24" width="136" height="102" rx="10" fill="#EFF6FF" stroke="#0078D4" stroke-width="1.5"/>
  <text x="70" y="47" text-anchor="middle" fill="#0B2545" font-family="Segoe UI,Arial" font-size="11.5" font-weight="800">Dispatcher UI</text>
  <text x="70" y="65" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="9.5">Copilot Chat Drawer</text>
  <text x="70" y="80" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="9.5">Architecture Q&amp;A</text>
  <text x="70" y="95" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="9.5">Manual Route Editor</text>
  <text x="70" y="114" text-anchor="middle" fill="#0369A1" font-family="Consolas,monospace" font-size="8.6">Async Poll Jobs</text>

  <line x1="138" y1="75" x2="174" y2="75" stroke="#475569" stroke-width="1.6" marker-end="url(#ar2)" marker-start="url(#ar2b)"/>

  <!-- Agent Framework -->
  <rect x="176" y="10" width="198" height="130" rx="10" fill="#F5F3FF" stroke="#7C3AED" stroke-width="1.6"/>
  <text x="275" y="30" text-anchor="middle" fill="#4C1D95" font-family="Segoe UI,Arial" font-size="11.5" font-weight="800">Microsoft Agent Framework</text>
  <text x="275" y="45" text-anchor="middle" fill="#6D28D9" font-family="Segoe UI,Arial" font-size="9.2" font-weight="700">Azure OpenAI (Responses API)</text>
  <rect x="188" y="55" width="174" height="35" rx="6" fill="#fff" stroke="#C4B5FD"/>
  <text x="275" y="70" text-anchor="middle" fill="#1E293B" font-family="Segoe UI,Arial" font-size="10" font-weight="700">Routing Copilot Agent</text>
  <text x="275" y="83" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.8">What-ifs, edits, explanations</text>
  <rect x="188" y="96" width="174" height="35" rx="6" fill="#fff" stroke="#C4B5FD"/>
  <text x="275" y="111" text-anchor="middle" fill="#1E293B" font-family="Segoe UI,Arial" font-size="10" font-weight="700">Architecture Agent</text>
  <text x="275" y="124" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.8">Handbook-grounded Q&amp;A (no tools)</text>

  <line x1="374" y1="72" x2="412" y2="72" stroke="#475569" stroke-width="1.6" marker-end="url(#ar2)" marker-start="url(#ar2b)"/>
  <text x="393" y="64" text-anchor="middle" fill="#6D28D9" font-family="Segoe UI,Arial" font-size="8.2" font-weight="700">ASGI</text>

  <!-- FastMCP -->
  <rect x="414" y="10" width="160" height="130" rx="10" fill="#ECFEFF" stroke="#0E7490" stroke-width="1.6"/>
  <text x="494" y="30" text-anchor="middle" fill="#164E63" font-family="Segoe UI,Arial" font-size="11.5" font-weight="800">FastMCP (R-MCP)</text>
  <text x="494" y="45" text-anchor="middle" fill="#0E7490" font-family="Segoe UI,Arial" font-size="9.2" font-weight="700">16 Typed MCP Tools</text>
  <text x="424" y="64" fill="#334155" font-family="Consolas,monospace" font-size="8.5">• optimize / reoptimize</text>
  <text x="424" y="78" fill="#334155" font-family="Consolas,monospace" font-size="8.5">• validate / explain</text>
  <text x="424" y="92" fill="#334155" font-family="Consolas,monospace" font-size="8.5">• move_stops / compare</text>
  <text x="424" y="106" fill="#334155" font-family="Consolas,monospace" font-size="8.5">• plan_relays / staffing</text>
  <text x="424" y="120" fill="#334155" font-family="Consolas,monospace" font-size="8.5">• delay / lcv / history</text>

  <line x1="574" y1="75" x2="606" y2="75" stroke="#475569" stroke-width="1.6" marker-end="url(#ar2)" marker-start="url(#ar2b)"/>

  <!-- Deterministic Core -->
  <rect x="608" y="16" width="134" height="118" rx="10" fill="#ECFDF5" stroke="#0B7A45" stroke-width="1.6"/>
  <text x="675" y="38" text-anchor="middle" fill="#065F46" font-family="Segoe UI,Arial" font-size="11.2" font-weight="800">Deterministic Core</text>
  <text x="675" y="57" text-anchor="middle" fill="#1E293B" font-family="Segoe UI,Arial" font-size="9.4">OR-Tools Solver</text>
  <text x="675" y="73" text-anchor="middle" fill="#1E293B" font-family="Segoe UI,Arial" font-size="9.4">Python Validators</text>
  <text x="675" y="89" text-anchor="middle" fill="#1E293B" font-family="Segoe UI,Arial" font-size="9.4">Plan Editor Engine</text>
  <rect x="618" y="101" width="114" height="22" rx="5" fill="#0B7A45"/>
  <text x="675" y="115.5" text-anchor="middle" fill="#fff" font-family="Segoe UI,Arial" font-size="8.8" font-weight="700">Owns Safety &amp; Release</text>
</svg>
"""


def azure_topology_svg() -> str:
    """Clean Azure cloud deployment diagram for Page 4."""
    return """
<svg viewBox="0 0 744 212" width="744" height="212" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <marker id="ar3" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"/>
    </marker>
  </defs>

  <!-- Edge / Browser -->
  <rect x="2" y="18" width="122" height="176" rx="10" fill="#F8FAFC" stroke="#94A3B8" stroke-width="1.4"/>
  <text x="63" y="38" text-anchor="middle" fill="#0F172A" font-family="Segoe UI,Arial" font-size="10.5" font-weight="800">Edge &amp; Entry</text>
  <rect x="12" y="48" width="102" height="52" rx="7" fill="#fff" stroke="#0078D4" stroke-width="1.3"/>
  <text x="63" y="67" text-anchor="middle" fill="#0B2545" font-family="Segoe UI,Arial" font-size="10" font-weight="700">Azure Static</text>
  <text x="63" y="80" text-anchor="middle" fill="#0B2545" font-family="Segoe UI,Arial" font-size="10" font-weight="700">Web Apps</text>
  <text x="63" y="93" text-anchor="middle" fill="#64748B" font-family="Segoe UI,Arial" font-size="8.5">React · Leaflet · Demo</text>
  <rect x="12" y="112" width="102" height="68" rx="7" fill="#EFF6FF" stroke="#3B82F6" stroke-width="1.2"/>
  <text x="63" y="130" text-anchor="middle" fill="#1E3A8A" font-family="Segoe UI,Arial" font-size="9.5" font-weight="700">Azure Maps API</text>
  <text x="63" y="144" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="8.5">Truck Route Matrix</text>
  <text x="63" y="157" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="8.5">Truck Directions</text>
  <text x="63" y="170" text-anchor="middle" fill="#0369A1" font-family="Segoe UI,Arial" font-size="8.2" font-weight="700">Budget Cap Guard</text>

  <!-- VNet Container -->
  <rect x="148" y="6" width="594" height="200" rx="12" fill="#F0F9FF" stroke="#0284C7" stroke-width="1.5" stroke-dasharray="6 4"/>
  <text x="162" y="23" fill="#0369A1" font-family="Bahnschrift,Segoe UI" font-size="10" font-weight="700" letter-spacing="1.2">VNET-INJECTED AZURE CONTAINER APPS ENVIRONMENT  +  PRIVATE ENDPOINTS</text>

  <!-- Compute Column -->
  <rect x="162" y="34" width="246" height="158" rx="9" fill="#fff" stroke="#0078D4" stroke-width="1.5"/>
  <text x="285" y="53" text-anchor="middle" fill="#0B2545" font-family="Segoe UI,Arial" font-size="11.2" font-weight="800">FastAPI Routing Backend (4 vCPU / 8 GiB)</text>
  <text x="285" y="67" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="9">1–3 Replicas · EasyAuth Linked Backend · Managed Identity</text>

  <rect x="174" y="76" width="108" height="46" rx="6" fill="#ECFDF5" stroke="#10B981"/>
  <text x="228" y="94" text-anchor="middle" fill="#065F46" font-family="Segoe UI,Arial" font-size="9.5" font-weight="700">OR-Tools Engine</text>
  <text x="228" y="108" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="8.4">Parallel Multi-Start</text>

  <rect x="290" y="76" width="106" height="46" rx="6" fill="#F5F3FF" stroke="#8B5CF6"/>
  <text x="343" y="94" text-anchor="middle" fill="#5B21B6" font-family="Segoe UI,Arial" font-size="9.5" font-weight="700">Agent Framework</text>
  <text x="343" y="108" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="8.4">Routing + Arch AI</text>

  <rect x="174" y="130" width="222" height="50" rx="6" fill="#ECFEFF" stroke="#06B6D4"/>
  <text x="285" y="148" text-anchor="middle" fill="#155E75" font-family="Segoe UI,Arial" font-size="9.6" font-weight="700">In-Process FastMCP (16 Tools) + Async Worker</text>
  <text x="285" y="162" text-anchor="middle" fill="#334155" font-family="Segoe UI,Arial" font-size="8.4">Zero network hop (standalone R-MCP container optional)</text>
  <text x="285" y="174" text-anchor="middle" fill="#0E7490" font-family="Segoe UI,Arial" font-size="8.2" font-weight="700">OpenPyXL · ReportLab · Pillow Export Pipeline</text>

  <!-- Arrows -->
  <line x1="114" y1="74" x2="160" y2="74" stroke="#475569" stroke-width="1.6" marker-end="url(#ar3)"/>
  <line x1="162" y1="146" x2="116" y2="146" stroke="#475569" stroke-width="1.5" marker-end="url(#ar3)"/>
  <line x1="408" y1="68" x2="438" y2="68" stroke="#475569" stroke-width="1.5" marker-end="url(#ar3)"/>
  <line x1="408" y1="116" x2="438" y2="116" stroke="#475569" stroke-width="1.5" marker-end="url(#ar3)"/>
  <line x1="408" y1="164" x2="438" y2="164" stroke="#475569" stroke-width="1.5" marker-end="url(#ar3)"/>

  <!-- Private Data Planes (6 boxes, 2x3) -->
  <rect x="440" y="34" width="140" height="46" rx="7" fill="#fff" stroke="#0E7490" stroke-width="1.3"/>
  <text x="510" y="52" text-anchor="middle" fill="#0E7490" font-family="Segoe UI,Arial" font-size="9.8" font-weight="800">Azure Managed Redis</text>
  <text x="510" y="66" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.4">Sessions · Jobs · 7d Matrix</text>

  <rect x="590" y="34" width="140" height="46" rx="7" fill="#fff" stroke="#7C3AED" stroke-width="1.3"/>
  <text x="660" y="52" text-anchor="middle" fill="#6D28D9" font-family="Segoe UI,Arial" font-size="9.8" font-weight="800">Azure OpenAI / Foundry</text>
  <text x="660" y="66" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.4">Responses API · RBAC</text>

  <rect x="440" y="90" width="140" height="46" rx="7" fill="#fff" stroke="#0284C7" stroke-width="1.3"/>
  <text x="510" y="108" text-anchor="middle" fill="#0369A1" font-family="Segoe UI,Arial" font-size="9.8" font-weight="800">Azure Cosmos DB</text>
  <text x="510" y="122" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.4">Optional Run &amp; PO History</text>

  <rect x="590" y="90" width="140" height="46" rx="7" fill="#fff" stroke="#0B7A45" stroke-width="1.3"/>
  <text x="660" y="108" text-anchor="middle" fill="#065F46" font-family="Segoe UI,Arial" font-size="9.8" font-weight="800">Blob Storage &amp; Key Vault</text>
  <text x="660" y="122" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.4">Attachments · Secrets</text>

  <rect x="440" y="146" width="140" height="46" rx="7" fill="#fff" stroke="#475569" stroke-width="1.3"/>
  <text x="510" y="164" text-anchor="middle" fill="#1E293B" font-family="Segoe UI,Arial" font-size="9.8" font-weight="800">Azure Container Registry</text>
  <text x="510" y="178" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.4">Immutable SHA Images</text>

  <rect x="590" y="146" width="140" height="46" rx="7" fill="#fff" stroke="#B45309" stroke-width="1.3"/>
  <text x="660" y="164" text-anchor="middle" fill="#92400E" font-family="Segoe UI,Arial" font-size="9.8" font-weight="800">App Insights &amp; Monitor</text>
  <text x="660" y="178" text-anchor="middle" fill="#475569" font-family="Segoe UI,Arial" font-size="8.4">OpenTelemetry · Audit Logs</text>
</svg>
"""


def footer(page_num: int, total: int = 4) -> str:
    return (
        f'<div class="footer">'
        f'<span><strong>Agentic Fleet Routing</strong> · Solution Architecture &amp; Operations Overview</span>'
        f'<span>github.com/rbrown-99/Agentic-Fleet-Routing · <strong>Page {page_num} of {total}</strong></span>'
        f'</div>'
    )


def page_1(logo: str) -> str:
    return f"""
<section class="page">
  <header class="hero">
    <div class="hero-row">
      <div>
        <div class="kicker">Microsoft Azure · Reference Solution Architecture</div>
        <h1>Agentic Fleet Routing</h1>
        <p class="sub">How commercial truck road physics, Google OR-Tools combinatorial optimization, deterministic cold-chain validation, and Agentic AI work together to plan multi-stop distribution fleets.</p>
      </div>
      <div class="logo-pill"><img src="{logo}" alt="Acme Logistics"/></div>
    </div>
  </header>

  <div class="content">
    <div class="callout">
      <strong>Key Architecture Principle — Math Plans the Trucks, AI Orchestrates the Experience:</strong>
      Azure Maps does <em>not</em> build multi-stop truck routes first. Instead, Azure Maps computes the <strong>commercial truck road physics</strong> (an N × N travel-time and mileage matrix). <strong>Google OR-Tools</strong> and deterministic <strong>Python fleet passes</strong> solve the vehicle routing problem and enforce hard safety rules, while <strong>AI Agents (via MCP)</strong> sit on top to explain trade-offs, run what-if scenarios, and apply router edits without ever hallucinating a route or bypassing compliance checks.
    </div>

    <div class="sec-title">End-to-End Decision Pipeline (7 Stages)</div>
    <div class="card" style="padding:10px 14px 8px;">
      {pipeline_svg()}
    </div>

    <div class="sec-title mt-14">Why This Architecture Works for Enterprise Supply Chains</div>
    <div class="grid-4">
      <div class="kpi" style="border-top-color:#0078D4;">
        <div class="k-lbl" style="color:#0078D4;">Road Physics</div>
        <div class="k-num">N × N</div>
        <div class="k-cap">Truck-legal travel times &amp; distances via Azure Maps, cached 7 days in Redis ($0 re-solves).</div>
      </div>
      <div class="kpi" style="border-top-color:#0B7A45;">
        <div class="k-lbl" style="color:#0B7A45;">Solver Engine</div>
        <div class="k-num">4–8×</div>
        <div class="k-cap">Parallel multi-start OR-Tools CVRPTW search minimizing real driver-minute &amp; trip cost.</div>
      </div>
      <div class="kpi" style="border-top-color:#B45309;">
        <div class="k-lbl" style="color:#B45309;">Safety Gate</div>
        <div class="k-num">100%</div>
        <div class="k-cap">Deterministic Python compliance checks for weight, cube, HOS, curfews &amp; freight balance.</div>
      </div>
      <div class="kpi" style="border-top-color:#7C3AED;">
        <div class="k-lbl" style="color:#7C3AED;">Agentic Layer</div>
        <div class="k-num">16 Tools</div>
        <div class="k-cap">FastMCP tools let Azure OpenAI agents run live what-ifs, move stops &amp; explain plans safely.</div>
      </div>
    </div>
  </div>
  {footer(1)}
</section>
"""


def page_2() -> str:
    return f"""
<section class="page">
  <header class="subhdr">
    <div>
      <div class="kicker">Section 2 · Routing Engine &amp; Domain Optimization</div>
      <h2>Azure Maps Road Physics vs. Google OR-Tools Optimization</h2>
    </div>
    <span class="badge">Core Solver Pipeline</span>
  </header>

  <div class="content">
    <div class="sec-title">Division of Responsibilities: Maps API vs. OR-Tools</div>
    <table class="tbl">
      <thead>
        <tr>
          <th style="width:22%;">Dimension</th>
          <th style="width:39%;">Azure Maps Commercial Truck API</th>
          <th style="width:39%;">Google OR-Tools (CVRPTW RoutingModel)</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td><strong>Primary Job</strong></td>
          <td>Provides <strong>road physics</strong>: truck-legal road distances, drive times, motorway flags, and map geometry.</td>
          <td>Provides <strong>mathematical optimization</strong>: decides truck count, store grouping, trailer sizing, and stop order.</td>
        </tr>
        <tr>
          <td><strong>Before / During Solve</strong></td>
          <td><strong>Route Matrix API</strong> computes an <strong>N × N</strong> table (1 DC + stores) in chunked async/sync batches with retry &amp; backoff.</td>
          <td>Runs <strong>Guided Local Search</strong> over native C++ transit matrices across <strong>4–8 parallel worker starts</strong> (Thorough mode).</td>
        </tr>
        <tr>
          <td><strong>Objective &amp; Constraints</strong></td>
          <td>Respects commercial truck road classes, highway speeds, and optional live traffic; never picks which stops ride together.</td>
          <td>Minimizes real operating cost (<em>drive min × rate + service min × rate + fixed start</em>) under weight, cube, windows, curfews &amp; DOT 11h/14h HOS.</td>
        </tr>
        <tr>
          <td><strong>After Solve &amp; Cost Control</strong></td>
          <td><strong>Route Directions API</strong> certifies final highway legs &amp; draws map polylines. <strong>7-day Redis cache</strong> makes repeat runs &amp; what-if sweeps <strong>$0</strong>.</td>
          <td>Passes base tours to deterministic Python post-passes; offline dev mode runs straight-line distances with zero Maps spend.</td>
        </tr>
      </tbody>
    </table>

    <div class="sec-title mt-14">Real-World Retail &amp; Cold-Chain Post-Passes (Deterministic Python)</div>
    <p style="margin:0 0 9px;font-size:10.9px;line-height:1.42;color:#475569;">
      Generic VRP solvers do not natively understand Western Long Combination Vehicles (LCVs), multi-zone reefers, or hub-and-spoke relay shifts. After OR-Tools finds optimal base tours, deterministic Python passes refine the plan while re-checking every limit:
    </p>
    <div class="grid-2">
      <div class="card">
        <h3><span class="dot" style="background:#0078D4;"></span>LCV Doubles &amp; Lead/Pup Loading <span class="tag t-blue">Equipment</span></h3>
        <ul>
          <li>Pairs compatible single routes into <strong>40+40, 45+45, 48+28, or 53+28</strong> sets of doubles subject to state-by-state highway length laws.</li>
          <li>Assigns separate WMS lead and pup route numbers, keeping the heavier trailer in front through every delivery stop.</li>
          <li>Separates incompatible freight (e.g., store mail/distributor vs. Frozen) across the two trailers of a set.</li>
        </ul>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#0B7A45;"></span>Hub-and-Spoke Relays &amp; Staffing <span class="tag t-green">Drivers</span></h3>
        <ul>
          <li>Decomposes long out-of-state runs into shuttle-driver + local-delivery-driver relay turns at satellite yards, capped by daily staffing.</li>
          <li>Differentiates day-cab doubles (up to 80' 40+40) vs. sleeper-cab carrier doubles (76' 48+28) and prices return miles to pup-drop staging points.</li>
          <li>Enforces DOT <strong>11h driving / 14h on-duty</strong> and only allows layovers after all store product is delivered.</li>
        </ul>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#0E7490;"></span>Cold-Chain Bulkheads &amp; Waves <span class="tag t-teal">Thermal</span></h3>
        <ul>
          <li>Supports both open co-mingling and store-specific combo-eligibility policies across Ambient, Cooler (34–38°F), and Freezer (0°F).</li>
          <li>Enforces bulkhead pallet caps (e.g., ≤ 22 Frozen pallets on shared loads), Frozen-last stop ordering, and Frozen-nose return-stop checks.</li>
          <li>Carves out dedicated morning <strong>26' straight-reefer Express</strong> routes and enforces store 22:00–06:00 delivery curfews.</li>
        </ul>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#D97706;"></span>Far-Route Top-Off &amp; Consolidation <span class="tag t-amber">Efficiency</span></h3>
        <ul>
          <li><strong>Two-Pass Top-Off:</strong> Tests dropping under-filled routes by placing their freight (whole or split across ≤ 2 routes) onto nearby spare cube, keeping a change only when total cost drops with zero added violations.</li>
          <li><strong>Layover-Pair &amp; Corridor Repack:</strong> Consolidates natural long-haul pairs and tucks local stops onto outbound singles to eliminate extra trucks.</li>
        </ul>
      </div>
    </div>

    <div class="sec-title mt-14">Built-In Multi-DC Profile Architecture (Configurable Per Site)</div>
    <div class="grid-2">
      <div class="card" style="border-left:4px solid #0078D4;">
        <h3>Regional Hub Archetype A — Intermountain (52-DC)</h3>
        <p><strong>LCV &amp; Relay Model:</strong> Multi-state network using singles and doubles (40+40, 45+45, 48+28, 53+28), stop-degraded cube charts, satellite relay hubs, driver-schedule uploads, and store-length restrictions.</p>
      </div>
      <div class="card" style="border-left:4px solid #0B7A45;">
        <h3>Regional Hub Archetype B — Rocky Mountain (05-DC)</h3>
        <p><strong>Multi-Batch Wave Model:</strong> Five session types (Grocery, Fresh, Frozen, and combos), 53' singles (1,850-cube cap, dry/reefer/multi-temp pools), dock-slot waves, curfews, and dedicated 08:00 26' Express trucks.</p>
      </div>
    </div>
  </div>
  {footer(2)}
</section>
"""


def page_3() -> str:
    return f"""
<section class="page">
  <header class="subhdr">
    <div>
      <div class="kicker">Section 3 · Human Control, Agentic AI &amp; Interactive Demo</div>
      <h2>Deterministic Safety Gate, Manual Editor &amp; 16-Tool MCP Copilot</h2>
    </div>
    <span class="badge">Human-in-the-Loop AI</span>
  </header>

  <div class="content">
    <div class="sec-title">Deterministic Readiness Contract &amp; Sub-Second Manual Route Editing</div>
    <div class="status-grid">
      <div class="st-box" style="border-top:3px solid #0B7A45;">
        <div class="st-code" style="color:#0B7A45;">release_ready</div>
        <div class="st-desc">Zero unacknowledged blockers. Dispatch exports unlock for human sign-off.</div>
      </div>
      <div class="st-box" style="border-top:3px solid #D97706;">
        <div class="st-code" style="color:#B45309;">confirmation_required</div>
        <div class="st-desc">Provisional relay staffing used; dispatcher confirms actual shift turns.</div>
      </div>
      <div class="st-box" style="border-top:3px solid #0284C7;">
        <div class="st-code" style="color:#0369A1;">relay_artifacts_required</div>
        <div class="st-desc">Turns confirmed, awaiting per-driver shuttle &amp; delivery leg generation.</div>
      </div>
      <div class="st-box" style="border-top:3px solid #DC2626;">
        <div class="st-code" style="color:#991B1B;">action_required</div>
        <div class="st-desc">Hard violation open. Plan stays a draft; dispatch exports stay locked.</div>
      </div>
    </div>

    <div class="card mt-12">
      <h3><span class="dot" style="background:#B45309;"></span>Sub-Second Manual Route Editor (<span class="code-chip">plan_editor.py</span>) <span class="tag t-amber">&lt; 1 sec round-trip</span></h3>
      <p>
        Routers regularly refine solver output with warehouse floor context (stackability, dock timing, product mix). Rather than re-running the entire VRP solver on every tweak, the deterministic editor re-sequences, re-costs, and re-validates affected trucks in under a second:
      </p>
      <div class="grid-2 mt-8" style="gap:8px;">
        <ul style="margin:0;">
          <li><strong>Drag-and-Drop &amp; Reorder:</strong> Move whole stops or full routes onto another truck or spin off a <span class="code-chip">+ New route</span>; split halves landing on the same truck automatically coalesce.</li>
          <li><strong>Partial Pallet or Cube Splits:</strong> Carve an exact pallet count or cube slice off a stop onto another trailer without touching the rest of the plan.</li>
        </ul>
        <ul style="margin:0;">
          <li><strong>Equipment Swaps &amp; Over-Cube Sign-Off:</strong> Change trailer types inline and record warehouse-approved over-cube notes in in-app Plan History (excluded from exported spreadsheets; axle weight stays enforced).</li>
          <li><strong>20-Step Undo &amp; Reset:</strong> Instant undo stack plus one-click reset back to the original engine solve.</li>
        </ul>
      </div>
    </div>

    <div class="sec-title mt-14">Agentic AI Boundary: Microsoft Agent Framework + 16 FastMCP Tools</div>
    <div class="card" style="padding:10px 14px;">
      {agent_mcp_svg()}
      <p style="margin-top:8px;font-size:10.5px;color:#475569;">
        <strong>Strict Guardrail:</strong> The language model (Azure OpenAI Responses API) translates dispatcher intent into structured MCP tool calls and explains exact solver outputs — it <strong>never</strong> invents routes, fabricates costs, or overrides release readiness. Running FastMCP in-process over ASGI eliminates container-to-container network hops while keeping the standalone MCP container ready for multi-agent or external IDE clients.
      </p>
    </div>

    <div class="sec-title mt-14">Self-Driving Guided Demo &amp; Downstream Dispatch Outputs</div>
    <div class="grid-2">
      <div class="card">
        <h3><span class="dot" style="background:#7C3AED;"></span>Built-In Guided Demo Architecture <span class="tag t-purple">Zero Setup</span></h3>
        <ul>
          <li><strong>Real App, Not a Video:</strong> A declarative script (<span class="code-chip">script.ts</span>) drives live React components through a decoupled <span class="code-chip">DemoBridge</span> action/event bus with an animated spotlight, virtual cursor, and dynamic live narration.</li>
          <li><strong>Live + Instant Fallback:</strong> Runs the real solver on a 25-store synthetic board, or switches seamlessly to a pre-recorded JSON snapshot (<span class="code-chip">GET /api/demo/recorded</span>) with zero API keys or Maps spend.</li>
          <li><strong>Presenter Controls:</strong> Space to pause, arrows to step, <strong>Take Over</strong> to explore live, and <span class="code-chip">#demo/autostart</span> for one-click presentations.</li>
        </ul>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#0B7A45;"></span>Decision Tools &amp; Dispatch Exports <span class="tag t-green">WMS / TMS</span></h3>
        <ul>
          <li><strong>"What Would Save a Route?" Sweep:</strong> Read-only background sensitivity check relaxing one rule at a time to rank which policy or staffing change drops a truck.</li>
          <li><strong>Audit-Ready Exports:</strong> Branded multi-tab <strong>Excel Dispatch Manifests</strong> (OpenPyXL), <strong>Routed Trips Summary</strong>, printable <strong>Driver Sheet PDFs</strong> (ReportLab) with route map thumbnails, and versioned <strong>WMS JSON</strong> (<span class="code-chip">schema_version</span>).</li>
          <li><strong>Plan History Timeline:</strong> Tracks every solve, manual edit, staffing change, and export step for full traceability.</li>
        </ul>
      </div>
    </div>
  </div>
  {footer(3)}
</section>
"""


def page_4() -> str:
    return f"""
<section class="page">
  <header class="subhdr">
    <div>
      <div class="kicker">Section 4 · Azure Cloud Platform, Storage &amp; Quickstart</div>
      <h2>Azure Reference Topology, Data Planes &amp; Adopting for Any Fleet</h2>
    </div>
    <span class="badge">Cloud &amp; Extensibility</span>
  </header>

  <div class="content">
    <div class="sec-title">Azure Cloud Deployment Topology (Private-by-Default Bicep IaC)</div>
    <div class="card" style="padding:10px 14px 8px;">
      {azure_topology_svg()}
    </div>

    <div class="sec-title mt-12">Data Plane &amp; Supporting Tool Roles</div>
    <table class="tbl">
      <thead>
        <tr>
          <th style="width:23%;">Service / Library</th>
          <th style="width:17%;">Required?</th>
          <th style="width:60%;">Exact Runtime Role in This Build</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td><strong>Azure Managed Redis</strong></td>
          <td><span class="tag t-blue" style="margin:0;">Production</span></td>
          <td>Hot runtime state shared across replicas: active 24h routing sessions, async background job progress, plan-event lists, and the <strong>7-day Azure Maps matrix cache</strong>. Auto-falls back to in-memory locally.</td>
        </tr>
        <tr>
          <td><strong>Azure Cosmos DB</strong></td>
          <td><span class="tag t-teal" style="margin:0;">Optional</span></td>
          <td>Best-effort durable history across restarts: <span class="code-chip">optimization_runs</span> (run snapshots + <span class="code-chip">plan_event</span> mirror), <span class="code-chip">purchase_orders</span>, <span class="code-chip">sessions</span>, and <span class="code-chip">question_responses</span>. Backs 2 read-only MCP history tools; automatic no-op when unconfigured.</td>
        </tr>
        <tr>
          <td><strong>Azure Maps &amp; OpenAI</strong></td>
          <td><span class="tag t-amber" style="margin:0;">Live Features</span></td>
          <td>Azure Maps provides commercial truck Route Matrix &amp; Directions (strict mode + transaction cap guard). Azure OpenAI / Foundry powers the Routing &amp; Architecture Copilots via Managed Identity.</td>
        </tr>
        <tr>
          <td><strong>React · Leaflet · Mermaid</strong></td>
          <td><span class="tag t-purple" style="margin:0;">Frontend SPA</span></td>
          <td>Interactive route map, route/order drawers, staffing controls, Guided Demo engine, and interactive architecture diagrams hosted on Azure Static Web Apps.</td>
        </tr>
        <tr>
          <td><strong>OpenPyXL · ReportLab</strong></td>
          <td><span class="tag t-green" style="margin:0;">Data &amp; Export</span></td>
          <td>Shape-sniffing Excel order/schedule parsers on input; formatted multi-sheet Excel workbooks, Pillow map thumbnails, and printable Driver Sheet PDFs on output.</td>
        </tr>
      </tbody>
    </table>

    <div class="sec-title mt-12">Ready-to-Run Synthetic Order Boards &amp; Adapting to Your Customer</div>
    <div class="grid-2">
      <div class="card">
        <h3><span class="dot" style="background:#0078D4;"></span>5 Built-In Synthetic Boards (One-Click in UI)</h3>
        <ul>
          <li><strong>SLC — Mountain West Fresh:</strong> 25 stores across 5 states (172 lines; also powers the Guided Demo).</li>
          <li><strong>SLC — Regional Network:</strong> 52 stores across 7 states demonstrating LCV doubles &amp; relay hubs.</li>
          <li><strong>SLC — Holiday Surge:</strong> 38 stores with heavy cube/weight volume triggering multi-route splits.</li>
          <li><strong>Denver — Fresh + Express:</strong> 34 retail stores + 4 dedicated morning 26' Express accounts.</li>
          <li><strong>Denver — Grocery + Frozen:</strong> 2-board cold-chain nose-load &amp; bulkhead combo wave.</li>
        </ul>
      </div>
      <div class="card">
        <h3><span class="dot" style="background:#0B7A45;"></span>3 Steps to Tailor for Any Fleet</h3>
        <ul>
          <li><strong>1. Download an <span class="code-chip">.xlsx</span> Template:</strong> Click <span class="code-chip">↓ .xlsx</span> under Step 2 in the Optimizer and swap in customer store IDs, weights, cubes, pallets, and commodities.</li>
          <li><strong>2. Configure a <span class="code-chip">DcProfile</span>:</strong> Set depot lat/lon, trailer types, stop-degraded cube caps, delivery windows, and per-minute cost rates in <span class="code-chip">backend/src/dc_profiles.py</span>.</li>
          <li><strong>3. Run Locally or Deploy via Bicep:</strong> Starts locally in 2 commands (no cloud keys needed for offline/demo mode) or deploys privately to Azure using <span class="code-chip">infra/</span> templates.</li>
        </ul>
      </div>
    </div>
  </div>
  {footer(4)}
</section>
"""


def build_html() -> str:
    logo = logo_uri()
    pages = [page_1(logo), page_2(), page_3(), page_4()]
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<title>Agentic Fleet Routing — Solution Overview</title>'
        f'<style>{CSS}</style></head><body>{"".join(pages)}</body></html>'
    )


def browser() -> str:
    found = next((p for p in BROWSERS if Path(p).exists()), None) or shutil.which("chrome") or shutil.which("msedge")
    if not found:
        raise SystemExit("Chrome or Edge is required to render the PDF.")
    return found


def print_pdf(html_path: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [browser(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={out}", html_path.as_uri()]
    done = subprocess.run(cmd, check=True, capture_output=True, timeout=180)
    if not out.exists() or out.stat().st_size < 10_000:
        raise SystemExit("Browser did not write PDF: " + (done.stderr or done.stdout).decode(errors="replace")[-400:])


def screenshot(html_path: Path, png: Path) -> None:
    cmd = [
        browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--force-device-scale-factor=2", "--window-size=816,1056",
        f"--screenshot={png}", html_path.as_uri(),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build 4-page Agentic Fleet Routing Solution Overview PDF.")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--preview", type=Path, help="Optional folder to save per-page PNG previews")
    args = parser.parse_args(argv)

    logo = logo_uri()
    pages = [page_1(logo), page_2(), page_3(), page_4()]
    with tempfile.TemporaryDirectory() as work:
        doc_path = Path(work) / "overview.html"
        doc_path.write_text(build_html(), encoding="utf-8")
        print_pdf(doc_path, args.out)
        if args.preview:
            args.preview.mkdir(parents=True, exist_ok=True)
            for idx, pg in enumerate(pages, 1):
                single = args.preview / f"page-{idx}.html"
                single.write_text(
                    f'<!doctype html><html lang="en"><head><meta charset="utf-8"><style>{CSS}</style></head><body>{pg}</body></html>',
                    encoding="utf-8",
                )
                screenshot(single, args.preview / f"page-{idx}.png")
    print(f"Wrote {args.out} ({args.out.stat().st_size:,} bytes, {len(pages)} pages)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
