"""Build the externally shareable, zero-leakage Agentic Fleet Routing 1-Page Executive Brief PDF.

Designed as the Nexus / public-repo companion sales one-pager for ``Agentic-Fleet-Routing``:
* Zero customer names, competitor names, personal names, internal IDs, or calendar dates.
* Single US Letter portrait page combining anonymized live Azure Maps benchmarks, embedded
  Microsoft Foundry + Google OR-Tools architecture diagram, Azure services, qualification guide,
  and repeatable 4-step pilot motion.

Usage:
    cd Agentic-Fleet-Routing
    python scripts/build_one_pager_pdf.py
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "Agentic-Fleet-Routing-One-Pager.pdf"
MINUS = "\u2212"

BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
)

CSS = """
@page { size: 8.5in 11in; margin: 0 }
* { box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
html, body { margin: 0; padding: 0; background: #FFFFFF; font-family: "Segoe UI", Arial, sans-serif; color: #1E293B; }
.sheet { width: 816px; height: 1056px; position: relative; overflow: hidden; background: #F7F9FC; display: flex; flex-direction: column; }
.banner {
  background: linear-gradient(100deg, #092038 0%, #0E3F73 58%, #0078D4 100%);
  color: #FFFFFF; padding: 13px 22px 12px 24px; position: relative; flex: none;
}
.banner:before { content: ""; position: absolute; left: 0; top: 0; bottom: 0; width: 9px; background: linear-gradient(180deg, #00B7C3 0%, #F2B705 100%); }
.banner-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px; gap: 8px; }
.bkicker { font: 700 8.8px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 1.6px; text-transform: uppercase; color: #9AD7FA; white-space: nowrap; }
.bpills { display: flex; gap: 4px; flex: none; }
.bpill {
  background: rgba(255,255,255,.14); border: 1px solid rgba(154,215,250,.45); white-space: nowrap;
  border-radius: 999px; padding: 1.5px 7px; font: 700 8.3px "Segoe UI", sans-serif; color: #EAF6FF;
}
.bpill.g { background: rgba(11,122,69,.88); border-color: #6EE7B7; }
.banner h1 { margin: 0 0 3px; font: 900 21.5px/1.1 "Segoe UI", sans-serif; letter-spacing: -.2px; }
.banner p { margin: 0; font: 400 11px/1.3 "Segoe UI", sans-serif; color: #DCEEFF; }

.kpi-strip {
  display: grid; grid-template-columns: repeat(5, 1fr); gap: 7px; flex: none;
  padding: 8px 20px 7px; background: #EDF3F9; border-bottom: 1px solid #D8E2EE;
}
.kbox { background: #FFFFFF; border: 1px solid #D8E2EE; border-top: 3px solid #0078D4; border-radius: 6px; padding: 6px 6px 5px; text-align: center; }
.kbox.green { border-top-color: #0B7A45; }
.kbox .kv { font: 800 16px/1.08 "Segoe UI", sans-serif; color: #0C2338; font-variant-numeric: tabular-nums; white-space: nowrap; }
.kbox.green .kv { color: #0B7A45; }
.kbox .kl { font: 700 8.4px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: .7px; text-transform: uppercase; color: #005A9E; margin-top: 2px; white-space: nowrap; }
.kbox .ks { font: 400 8.6px/1.2 "Segoe UI", sans-serif; color: #526273; margin-top: 2px; }

.main { flex: 1; padding: 8px 20px 7px; display: grid; grid-template-columns: minmax(0, 1.08fr) minmax(0, 0.92fr); gap: 10px; min-height: 0; overflow: hidden; }
.col { display: flex; flex-direction: column; gap: 6px; min-height: 0; min-width: 0; }
.box { background: #FFFFFF; border: 1px solid #DCE5F0; border-radius: 6px; padding: 7.5px 10px; box-shadow: 0 1px 3px rgba(15, 41, 66, .04); min-width: 0; overflow-wrap: break-word; }
.box a { overflow-wrap: anywhere; word-break: break-word; }
.box h2 {
  font: 800 9.8px "Bahnschrift", "Segoe UI", sans-serif; letter-spacing: 1.1px; text-transform: uppercase;
  color: #005A9E; margin: 0 0 4.5px; padding-bottom: 3px; border-bottom: 1.5px solid #E8EFF7;
  display: flex; justify-content: space-between; align-items: baseline; gap: 6px; white-space: nowrap;
}
.box h2 span { font: 600 8.4px "Segoe UI", sans-serif; letter-spacing: 0; text-transform: none; color: #64748B; white-space: nowrap; }
.box p { font: 400 9.4px/1.32 "Segoe UI", sans-serif; margin: 0 0 3.5px; color: #1E293B; }
.box p:last-child { margin-bottom: 0; }
.box ul, .box ol { margin: 0; padding-left: 14px; }
.box li { font: 400 9.2px/1.3 "Segoe UI", sans-serif; margin-bottom: 2.5px; color: #1E293B; }
.box li:last-child { margin-bottom: 0; }

table.bench { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: 8.3px; margin-top: 1px; }
table.bench th {
  background: #0F2942; color: #FFFFFF; font: 700 7.5px "Bahnschrift", "Segoe UI", sans-serif;
  letter-spacing: .45px; text-transform: uppercase; padding: 4px 3.5px; text-align: right; white-space: nowrap; overflow: hidden;
}
table.bench th:first-child { text-align: left; border-radius: 4px 0 0 0; }
table.bench th:last-child { border-radius: 0 4px 0 0; }
table.bench td { padding: 3.5px 3.5px; border-bottom: 1px solid #E6EDF5; text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; }
table.bench td:first-child { text-align: left; font-weight: 600; color: #0F2942; white-space: normal; line-height: 1.18; }
table.bench tr:last-child td { border-bottom: 0; }
.badge-g { display: inline-block; background: #DCFCE7; color: #0B6B3D; font-weight: 800; padding: 1px 4px; border-radius: 99px; font-size: 7.9px; }
.badge-b { display: inline-block; background: #E0F2FE; color: #0369A1; font-weight: 800; padding: 1px 4px; border-radius: 99px; font-size: 7.9px; }

.steps { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; margin-top: 2px; }
.step { background: #F4F8FC; border: 1px solid #DCE7F3; border-left: 3px solid #0078D4; border-radius: 5px; padding: 5px 7px; }
.step .st { font: 800 9.4px "Segoe UI", sans-serif; color: #0F2942; margin-bottom: 1.5px; }
.step .sd { font: 400 8.8px/1.26 "Segoe UI", sans-serif; color: #334155; }

.az-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; margin-top: 2px; }
.az-item { background: #F4F8FC; border: 1px solid #DCE7F3; border-radius: 5px; padding: 4.5px 7px; font: 400 8.9px/1.25 "Segoe UI", sans-serif; color: #1E293B; }
.az-item b { color: #004E8C; display: block; font-size: 9.2px; margin-bottom: 1px; }

.foot { flex: none; background: #0F2942; color: #DCEEFF; padding: 6px 22px; display: flex; justify-content: space-between; align-items: center; font: 400 8.9px "Segoe UI", sans-serif; }
.foot b { color: #FFFFFF; }
"""


def arch_svg() -> str:
    return """
<svg viewBox="0 0 340 156" width="100%" height="132" xmlns="http://www.w3.org/2000/svg" font-family="Segoe UI, sans-serif">
  <rect x="1" y="1" width="338" height="122" rx="8" fill="#0D2B4C" stroke="#0078D4" stroke-width="1.6"/>
  <text x="10" y="15" font-size="8.4" font-weight="800" fill="#9AD7FA" letter-spacing=".9">MICROSOFT FOUNDRY  ·  AZURE OPENAI  ·  TRACING &amp; RBAC</text>

  <rect x="8" y="21" width="324" height="42" rx="6" fill="#EAF5FF" stroke="#00B7C3" stroke-width="1.2"/>
  <rect x="14" y="26" width="152" height="32" rx="5" fill="#FFFFFF" stroke="#B6D7F2"/>
  <rect x="14" y="26" width="4" height="32" rx="2" fill="#0078D4"/>
  <text x="23" y="39" font-size="8.6" font-weight="800" fill="#0F2942">Routing Copilot Agent</text>
  <text x="23" y="51" font-size="7.5" fill="#475569">16 FastMCP tools · what-ifs &amp; edits</text>

  <rect x="174" y="26" width="152" height="32" rx="5" fill="#FFFFFF" stroke="#B6D7F2"/>
  <rect x="174" y="26" width="4" height="32" rx="2" fill="#0B7A45"/>
  <text x="183" y="39" font-size="8.6" font-weight="800" fill="#0F2942">Routing Solution Agent</text>
  <text x="183" y="51" font-size="7.5" fill="#475569">Grounded architecture &amp; solver Q&amp;A</text>

  <line x1="90" y1="63" x2="90" y2="75" stroke="#00B7C3" stroke-width="1.8"/>
  <line x1="250" y1="63" x2="250" y2="75" stroke="#00B7C3" stroke-width="1.8"/>
  <text x="170" y="72.5" text-anchor="middle" font-size="7.3" font-weight="700" fill="#6AE3EE">IN-PROCESS MCP TOOLS (AI NEVER GUESSES ROUTE MATH)</text>

  <rect x="8" y="77" width="324" height="40" rx="6" fill="#FFFFFF" stroke="#7CC4F8" stroke-width="1.2"/>
  <g transform="translate(13,81.5)">
    <rect width="74" height="31" rx="4" fill="#F1F6FC" stroke="#CBD5E1"/>
    <text x="37" y="13.5" text-anchor="middle" font-size="7.8" font-weight="800" fill="#0F2942">1. Ingest</text>
    <text x="37" y="24" text-anchor="middle" font-size="6.9" fill="#475569">Excel · Rules</text>

    <rect x="79" width="77" height="31" rx="4" fill="#EBF5FF" stroke="#0078D4"/>
    <text x="117.5" y="13.5" text-anchor="middle" font-size="7.8" font-weight="800" fill="#004E8C">2. Azure Maps</text>
    <text x="117.5" y="24" text-anchor="middle" font-size="6.9" fill="#334155">Truck Roads</text>

    <rect x="161" width="77" height="31" rx="4" fill="#F1F6FC" stroke="#0078D4"/>
    <text x="199.5" y="13.5" text-anchor="middle" font-size="7.8" font-weight="800" fill="#0F2942">3. Open-Source OR</text>
    <text x="199.5" y="24" text-anchor="middle" font-size="6.9" fill="#334155">Python Solver</text>

    <rect x="243" width="71" height="31" rx="4" fill="#ECFDF5" stroke="#0B7A45"/>
    <text x="278.5" y="13.5" text-anchor="middle" font-size="7.8" font-weight="800" fill="#065F46">4. Validate</text>
    <text x="278.5" y="24" text-anchor="middle" font-size="6.9" fill="#065F46">Safety · Rules</text>
  </g>

  <rect x="1" y="128" width="338" height="27" rx="6" fill="#F1F5F9" stroke="#CBD5E1"/>
  <text x="170" y="139.5" text-anchor="middle" font-size="7.6" font-weight="800" fill="#0F2942">AZURE CLOUD RUNTIME (PRIVATE LINK &amp; MANAGED IDENTITY)</text>
  <text x="170" y="149.5" text-anchor="middle" font-size="7.3" fill="#475569">Static Web Apps · Container Apps (4 vCPU) · Managed Redis · Cosmos DB · Key Vault</text>
</svg>"""


def build_html() -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Agentic Fleet Routing — Executive Solution Brief</title>
<style>{CSS}</style></head><body>
<div class="sheet">
  <div class="banner">
    <div class="banner-top">
      <div class="bkicker">MICROSOFT FOUNDRY &amp; AZURE &middot; SUPPLY CHAIN SOLUTION ACCELERATOR</div>
      <div class="bpills">
        <span class="bpill g">MICROSOFT FOUNDRY</span>
        <span class="bpill g">REAL TRUCK ROADS</span>
        <span class="bpill">OPEN STARTER REPO</span>
      </div>
    </div>
    <h1>Agentic Fleet Routing on Microsoft Foundry &amp; Azure</h1>
    <p>Microsoft's repeatable AI fleet-routing solution for Retail &amp; Consumer Goods — combining <b>Microsoft Foundry AI agents</b>, <b>Python + open-source operations research tools</b>, and <b>Azure Maps commercial truck routing</b> to cut operating cost, highway miles, and split deliveries while keeping dispatchers in full control.</p>
  </div>

  <div class="kpi-strip">
    <div class="kbox green">
      <div class="kv">5.6%&ndash;8.9%</div>
      <div class="kl">Lower Route Cost</div>
      <div class="ks">Equal trailer limits ({MINUS}8.3% test days)</div>
    </div>
    <div class="kbox green">
      <div class="kv">{MINUS}4.0% to {MINUS}7.6%</div>
      <div class="kl">Fewer Highway Miles</div>
      <div class="ks">Live truck roads &amp; separate test days</div>
    </div>
    <div class="kbox green">
      <div class="kv">{MINUS}13% to {MINUS}21%</div>
      <div class="kl">Fewer Store Stops</div>
      <div class="ks">Far fewer split drops &middot; zero late</div>
    </div>
    <div class="kbox">
      <div class="kv">2 AI Agents</div>
      <div class="kl">Foundry + MCP Tools</div>
      <div class="ks">Dispatcher Copilot &amp; Solution Q&amp;A</div>
    </div>
    <div class="kbox">
      <div class="kv">$0 Re-Plan</div>
      <div class="kl">7-Day Redis Cache</div>
      <div class="ks">Instant staffing &amp; load what-ifs</div>
    </div>
  </div>

  <div class="main">
    <div class="col">
      <div class="box">
        <h2>1. The Supply Chain Challenge <span>Why fleets outgrow legacy TMS</span></h2>
        <p>Grocery, beverage, food-service, and CPG distributors plan <b>100&ndash;150+ daily routes per DC</b> across refrigerated and dry fleets. Legacy routing tools struggle with multi-temperature zones, double trailers, long-haul driver relays, federal hours-of-service rules, store curfews, and daily rosters — pushing planners into hours of brittle spreadsheet overrides.</p>
      </div>

      <div class="box">
        <h2>2. Measured Live Azure Maps Benchmarks <span>Two multi-DC networks</span></h2>
        <table class="bench">
          <colgroup><col style="width:40%"><col style="width:14%"><col style="width:12%"><col style="width:10%"><col style="width:24%"></colgroup>
          <tr><th>Benchmark (Same Roads)</th><th>Routes</th><th>Miles</th><th>Stops</th><th>Cost vs. Legacy</th></tr>
          <tr><td>DC West &middot; 6 Single-Batch (equal)</td><td>135 = 135</td><td>{MINUS}4.0%</td><td>{MINUS}13%</td><td><span class="badge-g">{MINUS}5.6%</span></td></tr>
          <tr><td>DC West &middot; 4 Combined (equal)</td><td>143 vs 144</td><td>{MINUS}4.4%</td><td>{MINUS}21%</td><td><span class="badge-g">{MINUS}8.9%</span></td></tr>
          <tr><td>DC West &middot; Strict Cap (0 over)</td><td>145 vs 135*</td><td>Matched</td><td>{MINUS}13%</td><td><span class="badge-g">{MINUS}0.3% / {MINUS}1.4%</span></td></tr>
          <tr><td>DC West &middot; 3 Separate Test Days</td><td>89 = 89</td><td>{MINUS}7.6%</td><td>{MINUS}14%</td><td><span class="badge-g">{MINUS}8.3% ({MINUS}6% strict)</span></td></tr>
          <tr><td>DC Mountain &middot; 6 Relay Days</td><td>127 = 127</td><td>{MINUS}257 mi</td><td>0 viols</td><td><span class="badge-b">+0.98% ({MINUS}2.1% best)</span></td></tr>
        </table>
        <p style="font-size:8.6px;color:#526273;margin-top:3px">*Under strict standard trailer capacity, legacy plans manually overloaded dozens of trailers; cutting split deliveries still finishes cheaper. DC Mountain matches route count with zero compliance violations.</p>
      </div>

      <div class="box">
        <h2>3. Target Fit &amp; Dispatcher Ergonomics <span>Built for real shift teams</span></h2>
        <ul>
          <li><b>Ideal fleets:</b> Grocery, food-service, beverage/bottlers, bakery/dairy, and retail/CPG organizations that <b>own or directly dispatch private/dedicated fleets</b> (&ge;20 routes/day/DC).</li>
          <li><b>Operational fit:</b> Multi-temperature compartments, urban curfews, mountain weight limits, double trailers, hub-and-spoke driver relays, and daily staffing limits.</li>
          <li><b>Router in command:</b> Sub-second drag-and-drop stop moves, pallet/cube order splits, warehouse over-capacity sign-off (never bypassing legal axle weight), and 20-step Undo/Reset.</li>
        </ul>
      </div>

      <div class="box" style="flex:1">
        <h2>4. Rapid 4-Step Pilot Path <span>Demo &rarr; pilot build &rarr; multi-DC scale</span></h2>
        <div class="steps">
          <div class="step"><div class="st">1. Demo &amp; Discovery (15 min)</div><div class="sd">Confirm fleet ownership &amp; routing constraints; run the Guided Demo and share the public starter repo &amp; benchmark decks.</div></div>
          <div class="step"><div class="st">2. Build &amp; Configure Pilot (2&ndash;4 wks)</div><div class="sd">Deploy the starter accelerator in Azure, ingest sample Excel order boards, and encode the DC's trailer, hours, relay &amp; store rules.</div></div>
          <div class="step"><div class="st">3. Shadow Run &amp; Benchmark (2 wks)</div><div class="sd">Run live Azure Maps solves side-by-side against current routes with dispatchers testing Copilot what-ifs &amp; manual edits to prove ROI.</div></div>
          <div class="step"><div class="st">4. Multi-DC Production Scale</div><div class="sd">Deploy in customer-owned private landing zone with Entra ID SSO, live WMS/ERP/TMS feeds, and per-DC rule profiles.</div></div>
        </div>
        <div style="margin-top:8px;padding:7px 9px;background:#0F2942;color:#EAF4FF;border-radius:5px;font-size:8.9px;line-height:1.35">
          <div style="font:700 8.2px Bahnschrift,'Segoe UI',sans-serif;letter-spacing:1.2px;text-transform:uppercase;color:#6AE3EE;margin-bottom:2px">15-Minute Live Demo Flow (Built-In Synthetic Data)</div>
          <b>1.</b> Guided Demo &rarr; <b>2.</b> Solve 1 synthetic Excel board &rarr; <b>3.</b> Inspect map &amp; KPIs &rarr; <b>4.</b> Drag/split a stop with warehouse sign-off &rarr; <b>5.</b> Ask Routing Copilot a staffing what-if &rarr; <b>6.</b> Ask Routing Solution Agent how the solver &amp; Azure Maps work.
        </div>
        <div style="margin-top:6px;padding:6px 9px;background:#EAF5FF;border:1px solid #B6D7F2;border-radius:5px;font-size:8.8px;line-height:1.32;color:#0F2942">
          <b>Why &ldquo;Agents Wrapping Math&rdquo; Beats Legacy TMS:</b> Deterministic Python + open-source operations research tools enforce hard safety, hours, and axle compliance while Microsoft Foundry unlocks plain-English what-ifs, <b>5.6%&ndash;8.9%</b> lower cost, and <b>4.0%&ndash;7.6%</b> fewer miles.
        </div>
      </div>
    </div>

    <div class="col">
      <div class="box">
        <h2>5. Foundry Architecture <span>Zero-hallucination core</span></h2>
        {arch_svg()}
        <p style="margin-top:3px"><b>Auditable by design:</b> The AI <i>never</i> guesses miles, drive times, weights, or safety compliance. Deterministic Python + open-source operations research tools enforce every route limit (<code>VIOLATION</code> vs. <code>WARNING</code>); Microsoft Foundry agents orchestrate tools and explain tradeoffs in plain English.</p>
      </div>

      <div class="box">
        <h2>6. Core Azure Stack <span>Enterprise-ready cloud footprint</span></h2>
        <div class="az-grid">
          <div class="az-item"><b>Microsoft Foundry</b>Managed LLM deployment, agent tracing, evaluations, content safety &amp; Entra RBAC.</div>
          <div class="az-item"><b>Azure Maps Truck API</b>Commercial N&times;N truck matrices &amp; certified highway polylines (7-day Redis cache).</div>
          <div class="az-item"><b>Azure Container Apps</b>4-vCPU / 8 GiB parallel multi-start Python + OR solver + FastAPI + in-process FastMCP.</div>
          <div class="az-item"><b>Redis + Cosmos + Private Link</b>Hot session/matrix cache, optional run history, Key Vault, Blob &amp; Private Endpoints.</div>
        </div>
        <p style="margin-top:3.5px;font-size:8.6px;color:#475569"><b>Optional expansion:</b> Microsoft Fabric / OneLake for fleet KPI analytics, Service Bus / Logic Apps for WMS/TMS integration, Front Door WAF.</p>
      </div>

      <div class="box">
        <h2>7. Top 4 Discovery Questions <span>Fast qualification</span></h2>
        <ol>
          <li><b>Fleet ownership:</b> Do you own or directly dispatch your own trucks and drivers out of regional DCs (vs. fully outsourced 3PL)?</li>
          <li><b>Current routing &amp; pain:</b> What software or spreadsheets build daily routes today, and where do routers spend the most time fixing loads (refrigerated zones, curfews, store windows)?</li>
          <li><b>Long-haul &amp; rules:</b> Do you run double trailers, driver relays, layovers, or tight federal hours-of-service &amp; weight limits across states?</li>
          <li><b>Fast proof:</b> Could your team share one sample week of Excel order sheets and store rules for a side-by-side pilot benchmark?</li>
        </ol>
      </div>

      <div class="box" style="flex:1">
        <h2>8. Public Starter Repo &amp; Assets <span>100% synthetic &amp; shareable</span></h2>
        <ul>
          <li><b>Public GitHub Repo:</b> <a href="https://github.com/rbrown-99/Agentic-Fleet-Routing" style="color:#005A9E;font-weight:700;text-decoration:none">github.com/rbrown-99/Agentic-Fleet-Routing</a> (FastAPI + Python OR solver + React UI + MCP + Bicep IaC + 5 synthetic boards).</li>
          <li><b>Equal-Cap Benchmark Deck:</b> <code>docs/ACME-Equal-Cap-Fleet-Benchmark.pdf</code> (13 slides: <code>-5.5%</code> to <code>-8.9%</code>, test days &amp; capacity curve).</li>
          <li><b>Dual-DC Benchmark &amp; Overview:</b> <code>docs/ACME-Fleet-Routing-Benchmark.pdf</code> (13 slides) + <code>docs/Agentic-Fleet-Routing-Overview.pdf</code> (4-page brief).</li>
        </ul>
      </div>
    </div>
  </div>

  <div class="foot">
    <span><b>Agentic Fleet Routing</b> &middot; Microsoft Foundry + Open-Source Operations Research + Azure Maps &middot; 100% Synthetic Accelerator</span>
    <span><b>Externally Shareable Executive Brief</b></span>
  </div>
</div>
</body></html>"""


def browser() -> str:
    found = next((p for p in BROWSERS if Path(p).exists()), None) or shutil.which("chrome") or shutil.which("msedge")
    if not found:
        raise SystemExit("Chrome or Edge is needed to print the one-pager to PDF")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        html_path = Path(work) / "onepager.html"
        html_path.write_text(build_html(), encoding="utf-8")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [browser(), "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={args.out}", html_path.as_uri()],
            check=True, capture_output=True, timeout=120,
        )
    print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
