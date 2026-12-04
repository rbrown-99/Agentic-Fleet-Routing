# Agentic Fleet Routing

**AI-assisted multi-stop cold-chain fleet routing, deterministic OR-Tools vehicle optimization, commercial truck road matrices, and interactive dispatcher Copilot on Microsoft Azure.**

> **100% Synthetic Reference Accelerator:** All distribution centers, store names (*Acme Market*, *Acme Fresh*, *Acme Express*), addresses, order boards, and driver schedules in this repository are synthetic demonstration datasets.
>
> **Executive Handouts:**
> - **1-Page Executive & Seller Brief (US Letter PDF):** [`docs/Agentic-Fleet-Routing-One-Pager.pdf`](docs/Agentic-Fleet-Routing-One-Pager.pdf) (`python scripts/build_one_pager_pdf.py`)
> - **Architecture Overview (4-page portrait brief):** [`docs/Agentic-Fleet-Routing-Overview.pdf`](docs/Agentic-Fleet-Routing-Overview.pdf) (`python scripts/build_solution_overview_pdf.py`)
> - **Equal-Capacity Benchmark Deck (13-slide landscape deck, −5.5% to −8.9%):** [`docs/ACME-Equal-Cap-Fleet-Benchmark.pdf`](docs/ACME-Equal-Cap-Fleet-Benchmark.pdf) (`python scripts/build_equal_cap_benchmark_pdf.py`)
> - **Multi-DC Performance Benchmark Deck (13-slide landscape deck with Microsoft Foundry Architecture):** [`docs/ACME-Fleet-Routing-Benchmark.pdf`](docs/ACME-Fleet-Routing-Benchmark.pdf) (`python scripts/build_benchmark_pdf.py`)

---

## How the Solution Works

Agentic Fleet Routing separates **commercial truck road physics**, **combinatorial vehicle routing math**, and **deterministic safety validation** from **conversational AI orchestration**. Azure Maps provides the commercial truck road distances and turn-by-turn geometry, **Google OR-Tools** + **deterministic Python domain passes** build and sequence the routes, and **AI Agents (via MCP)** sit on top to explain, run what-ifs, and orchestrate edits without ever hallucinating a route or bypassing safety rules:

```text
Excel Order Boards + Store Rules + Staffing
                    │
                    ▼
   1. Typed Ingestion & Demand Shaping (Python / Pandas / OpenPyXL / Pydantic)
                    │
                    ▼
   2. Azure Maps Commercial Truck API  ──► N × N Truck Travel-Time & Mileage Matrix (7-day Redis cache)
                    │
                    ▼
   3. Google OR-Tools (CVRPTW Solver)  ──► Multi-start Guided Local Search builds optimal truck tours
                    │
                    ▼
   4. Python Fleet Post-Passes         ──► LCV doubles (45+45 / 48+28), Relay hubs, Cold-chain bulkheads
                    │
                    ▼
   5. Azure Maps Truck Directions      ──► Certifies final highway legs + draws real road polylines
                    │
                    ▼
   6. Deterministic Validator & Editor ──► Hard compliance check, Readiness gate, Sub-second drag/split edits
                    │
                    ▼
   7. Agentic Layer (Agent Framework + Azure OpenAI + 16-tool FastMCP Server)
```

### Role of Each Major Tool & Component

1. **Azure Maps Commercial Truck API (`Route Matrix` + `Route Directions`) — *The Road Physics***
   - **Before solving (`Route Matrix`, `backend/src/solver/cost_matrix.py`):** Given $N$ unique locations (1 DC + stores), Azure Maps does **not** decide which truck goes where. Instead, we call its commercial truck `Route Matrix` API (chunked with retry/backoff) to compute the **$N \times N$ truck travel-time and road-mileage table** between every pair of locations, accounting for truck-legal roads, commercial speeds, and traffic. That matrix is cached in **Azure Managed Redis** for 7 days so re-solves and what-if sweeps cost `$0`. When offline (`REQUIRE_AZURE_MAPS=false`), it falls back to straight-line road-factor distances at `$0`.
   - **After solving (`Route Directions`):** Certifies the final driven legs (verifying interstate/motorway compliance for long combination vehicles) and returns the actual highway polylines rendered on the map.

2. **Google OR-Tools (`RoutingModel` / CP-SAT & Guided Local Search) — *The Mathematical Optimization Brain***
   - Consumes the $N \times N$ truck travel-time/mileage matrix + shaped store orders and solves the **Capacitated Vehicle Routing Problem with Time Windows (CVRPTW)** (`backend/src/solver/vrp_solver.py`).
   - Decides **how many trucks to dispatch, which stores ride together, and the exact stop sequence** to minimize real operating cost (`drive minutes × rate + non-drive service minutes × rate + fixed cost per dispatch`).
   - Simultaneously enforces hard constraints inside the search: trailer weight caps, stop-degraded cube caps, store delivery windows, curfews, max stops per truck, and DOT Hours of Service (`11h` drive / `14h` on-duty).
   - In **Thorough mode**, spins up **4 to 8 parallel worker processes** with slightly perturbed arc-cost seeds on the same distance matrix and keeps the lowest-cost zero-violation plan.

3. **Custom Python Domain Post-Passes & Deterministic Validator — *Real-World Retail Fleet Rules***
   - Generic VRP solvers do not natively know retail cold-chain or Western LCV fleet operations, so deterministic Python passes refine OR-Tools' base tours:
     - **LCV Doubles & Lead/Pup Loading:** Pairs compatible single routes into `40+40`, `45+45`, `48+28`, or `53+28` sets of doubles, assigns separate WMS lead/pup route numbers, keeps the heavier trailer in front, and separates incompatible freight across trailers.
     - **Hub-and-Spoke Relays:** Decomposes long out-of-state hauls into shuttle-driver + local-delivery-driver relay turns at satellite yards, capped by daily driver staffing.
     - **Cold-Chain Bulkheads & Nose-Loading:** Enforces pallet bulkhead limits (e.g., max 22 Frozen pallets on a combo trailer), Frozen-last stop ordering, dedicated morning `26'` Express trucks, and far-route top-off splits.
   - **Deterministic Readiness Gate & Manual Route Editor (`backend/src/api/plan_editor.py`):** Pure Python validates 100% freight conservation, legal state trailer lengths, HOS, and windows to set release status (`release_ready` vs. `action_required`). Dispatchers get sub-second manual drag-and-drop stop moves, partial pallet/cube splits, `+ New route` spin-offs, trailer swaps, and a 20-step Undo/Reset stack without waiting for a full VRP re-solve.

4. **Microsoft Agent Framework + Azure OpenAI (`Responses` API) + FastMCP (`R-MCP`) — *The Agentic Layer***
   - **Microsoft Agent Framework (`agent-framework-core` / `agent-framework-openai`):** Runs two specialized agents in FastAPI:
     - **Routing Copilot:** Lets dispatchers ask natural-language questions (*"Why is R04 flagged?"*, *"Move store 155 onto R02"*, *"What happens if I add 2 Montana relay turns?"*).
     - **Architecture Copilot:** Grounded Q&A assistant on the **Architecture** tab that answers engineering, security, and deployment questions from the handbook.
   - **FastMCP Server (`R-MCP` — 16 typed MCP tools, `mcp-server/src/server.py`):** Exposes `optimize`, `reoptimize`, `validate`, `explain`, `move_stops`, `plan_relays`, `update_staffing`, `delay_impact`, `sensitivity_lcv`, `mark_paired_routes`, `compare`, etc. **The LLM never invents routes, costs, or compliance states** — every answer or what-if calls the deterministic solver/validator through MCP.

5. **Supporting UI, State, Persistence & Export Tooling**
   - **React 18 + TypeScript + Vite + React-Leaflet + Mermaid:** Interactive dispatcher workspace, live route/stop map, animated progress scene, self-driving **Guided Demo** engine, and interactive architecture diagrams.
   - **Pandas + OpenPyXL + Pillow + ReportLab:** Shape-sniffing Excel order/schedule parsers on input, and formatted **Excel Dispatch Manifests** + printable **Driver Sheet PDFs** on output.
   - **Azure Managed Redis (Hot Operational State) & Azure Cosmos DB (Optional Durable History):**
     - **Redis** holds active routing sessions, async background job progress, and the 7-day Azure Maps truck matrix cache (falling back to in-memory locally when `REDIS_URL` is unset).
     - **Cosmos DB** (`backend/src/persistence.py`, completely optional — automatic no-op when `COSMOS_ENDPOINT` is unset) provides durable NoSQL audit/history storage across restarts (`optimization_runs` + `plan_event` history mirror, `purchase_orders`, `sessions`, and `question_responses`) and backs two read-only MCP history tools (`list_purchase_orders`, `get_optimization_run`).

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
