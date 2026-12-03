# Agentic Fleet Routing

**AI-assisted multi-stop cold-chain fleet routing, deterministic OR-Tools vehicle optimization, commercial truck road matrices, and interactive dispatcher Copilot on Microsoft Azure.**

> **100% Synthetic Reference Accelerator:** All distribution centers, store names (*Acme Market*, *Acme Fresh*, *Acme Express*), addresses, order boards, and driver schedules in this repository are synthetic demonstration datasets.

---

## How the Solution Works

Agentic Fleet Routing separates **hard combinatorial math and safety compliance** from **conversational AI orchestration**:

```mermaid
flowchart LR
    U([Dispatcher / Presenter]) --> FE[React + TypeScript SPA<br/>Map · Manual Editor · Demo]
    FE -->|Upload or pick synthetic .xlsx| PARSE[/FastAPI Parser &<br/>DC Profile Engine/]
    PARSE -->|Ordered store coordinates| MAPS[Azure Maps Truck API<br/>Commercial Route Matrix + 7-day Redis Cache]
    MAPS -->|NxN Truck Miles & Drive Minutes| ORT[Google OR-Tools VRP Solver<br/>Multi-Start Guided Local Search]
    ORT -->|Post-solve passes &DOT/HOS checks| VAL[Deterministic Validator &<br/>Manual Route Editor]
    VAL -->|Excel · PDF · WMS JSON| EXP[Dispatch Exports]
    FE <-->|Natural-language what-ifs & edits| AGENT{{"Microsoft Agent Framework<br/>+ 16 FastMCP Tools<br/>(Azure OpenAI Responses API)"}}
    AGENT <-->|In-process ASGI tool calls| VAL
```

1. **Azure Maps Commercial Truck Route Matrix (`backend/src/solver/cost_matrix.py`)**:
   - Azure Maps does **not** decide which stops share a truck. Instead, given $N$ unique locations (depot + stores), it computes the **$N \times N$ commercial truck travel-time and road-mileage matrix** (accounting for truck road classes and speeds) and caches that matrix in Redis for 7 days. When offline (`REQUIRE_AZURE_MAPS=false`), the solver falls back to straight-line road-factor distances at `$0` cost.
2. **Google OR-Tools CP/VRP Solver (`backend/src/solver/vrp_solver.py`)**:
   - Consumes the $N \times N$ road matrix and solves the **Capacitated Vehicle Routing Problem with Time Windows (CVRPTW)** via **Guided Local Search** across parallel multi-start trajectories (`Thorough` mode).
   - Enforces trailer weight & stop-degraded cube caps, cold-chain temperature segregation (ambient / cooler / freezer bulkheads), store trailer-length limits, delivery windows & curfews, and DOT Hours-of-Service (`11h` driving / `14h` on-duty).
   - Runs domain post-optimization passes: LCV doubles consolidation (`45+45`, `48+28`, `40+40`), hub-and-spoke relay decomposition, trailer right-sizing, far-route top-off splits, and layover pair consolidation.
3. **Deterministic Validator & Sub-Second Manual Route Editor (`backend/src/api/plan_editor.py`)**:
   - Every route is audited by Python validators (`route_validator.py`, `rules/jurisdiction.py`) — **never** by the LLM — to determine release readiness.
   - Dispatchers can drag stops between routes, split partial stops by **pallet count** or **cube**, spin stops onto `+ New route`, swap trailer equipment, record warehouse over-cube approvals, and **Undo / Reset** in sub-second round-trips.
4. **Microsoft Agent Framework + 16 FastMCP Tools (`mcp-server/src/server.py`, `backend/src/api/agent.py`)**:
   - Two specialized agents powered by **Azure OpenAI** (`Responses` API):
     - **Routing Copilot**: Calls 16 typed FastMCP tools in-process (`optimize`, `reoptimize`, `validate`, `explain`, `move_stops`, `delay_impact`, `plan_relays`, `sensitivity_lcv`, `mark_paired_routes`, `compare`, `get_staffing`, `update_staffing`, etc.) to run natural-language what-ifs and explain route trade-offs.
     - **Architecture Copilot**: Grounded Q&A assistant on the **Architecture** tab explaining topology, security, and extensibility.

---

## Try It Immediately (Demo Mode + 5 Built-in Synthetic Order Boards)

You do **not** need external order tables or cloud keys to run a full demo:

1. **Self-Running Guided Demo (`Demo` tab)**:
   - Click **Demo** in the top navigation bar.
   - Choose **Recorded results** (instant, zero external API keys needed) or **Live run** to watch an automated narrated walkthrough across setup, optimization, route inspection, manual stop moves, readiness checks, and Copilot Q&A.
2. **Five Ready-to-Run Synthetic Order Boards (`Optimizer` tab)**:
   - Under Step 2 (**Routable Order Board**), click any chip under **Or try a synthetic board** (or click `↓ .xlsx` to download it as a template for your own customer data):
     - **Salt Lake City Hub (`52-DC`)**:
       - *Mountain West Fresh* (`slc-fresh-dispatch.xlsx` — 25 stores, 5 states, 172 order lines)
       - *Full Regional Network* (`slc-regional-network.xlsx` — 52 stores, 7 states, relays & LCV doubles)
       - *Holiday Peak Surge* (`slc-holiday-surge.xlsx` — 38 stores, high cube/weight & splits)
     - **Denver Hub (`05-DC`)**:
       - *Night Fresh + 08:00 Express* (`denver-fresh-express_12.2.26.xlsx` — 34 retail stores + 4 morning `26'` Acme Express stops)
       - *Grocery + Frozen Wave* (`denver-grocery_12.2.26.xlsx` + `denver-frozen_12.2.26.xlsx` — 2-board nose-load cold-chain session)

---

## Local Quickstart

### 1. Start the FastAPI + OR-Tools + In-Process MCP Backend

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# Offline local dev (no Azure Maps or password gate required):
export SITE_AUTH_ENABLED=false
export REQUIRE_AZURE_MAPS=false
uvicorn src.main:app --reload --port 8000
```

*(Optional: set `AZURE_MAPS_KEY`, `AZURE_OPENAI_ENDPOINT`, and `AZURE_OPENAI_DEPLOYMENT` in `backend/.env` to enable live commercial truck road matrices and live Copilot chat.)*

### 2. Start the React + Vite Frontend

```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173** in your browser.

---

## Repository Layout

```text
Agentic-Fleet-Routing/
├── backend/            FastAPI + Google OR-Tools VRP solver + Microsoft Agent Framework + ReportLab/OpenPyXL exports
├── frontend/           React 18 + TypeScript + Vite + Leaflet map workspace + Guided Demo
├── mcp-server/         FastMCP server defining the 16 structured fleet-routing tools
├── agent/              Routing Copilot system prompt, cold-chain/HOS grounding docs, and tool schemas
├── sample_data/        100% synthetic DC reference packages, 5 synthetic .xlsx order boards, and recorded demo snapshot
├── scripts/            Synthetic network & order-board generators and demo snapshot recorder
├── docs/               Architecture & Engineering Handbook, Production Readiness Guide, and DOT/state jurisdiction rules
└── infra/              Azure Bicep templates (Container Apps, Static Web Apps, Redis, Cosmos DB, Private Link, guardrails)
```

---

## Adapting for Another Customer

1. **Download an `.xlsx` template** directly from Step 2 in the UI (`↓ .xlsx`) and populate `Destination`, `Commodity`, `Weight`, `Cubes`, `Pal`, and `Cases` with your customer's stores.
2. **Add or customize a `DcProfile`** in `backend/src/dc_profiles.py` with the customer's depot coordinates, trailer fleet (`53'`, `48'`, `26'`, or doubles), and rate card.
3. **Deploy to Azure** using the parameterized Bicep templates in [`infra/`](infra/README.md) and the architecture guide in [`docs/architecture-handbook.md`](docs/architecture-handbook.md).
