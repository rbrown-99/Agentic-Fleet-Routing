# Agentic Fleet Routing — Architecture & Engineering Handbook

## 1. Purpose and Scope
Agentic Fleet Routing is an end-to-end reference accelerator built on Azure that pairs deterministic combinatorial optimization (**Google OR-Tools**) and commercial truck road networks (**Azure Maps**) with an explainable AI dispatcher copilot (**Microsoft Agent Framework** + **FastMCP** + **Azure OpenAI**). Hard physical, legal, and cold-chain constraints are enforced deterministically in Python, while the LLM agent orchestrates what-if exploration, explains trade-offs in plain dispatcher language, and executes structured tool calls.

## 2. Solution Architecture Overview
The runtime consists of four cooperating layers:
- **Dispatcher SPA (`frontend/`)**: React 18 + TypeScript + Vite + Leaflet single-page workspace hosted on Azure Static Web Apps, featuring multi-DC setup, interactive route maps, manual stop/load editing, guided demo playback, and docked Routing & Architecture Copilots.
- **Optimization & API Service (`backend/`)**: Python 3.12 FastAPI service hosting workbook parsers, Azure Maps route-matrix caching, multi-start OR-Tools VRP optimization, jurisdiction/readiness validators, Excel/PDF/JSON exporters, and the in-process Agent Framework runtime.
- **Routing MCP Server (`mcp-server/`)**: FastMCP tool server registering 16 typed fleet-routing tools invoked in-process via ASGI transport by default (or over Streamable HTTP in distributed deployments).
- **Azure Data & AI Services (`infra/`)**: Microsoft Foundry / Azure OpenAI (`Responses` API), Azure Maps Gen2 (`Route Matrix` and truck `Directions`), Azure Managed Redis (session & 7-day road-matrix cache), Azure Cosmos DB, and Azure Blob Storage.

## 3. Infrastructure and Deployment Topology
Infrastructure-as-Code templates under `infra/` (`main.bicep`, `private-cutover.bicep`, and `cost-guardrails.bicep`) provision Azure Container Apps, Azure Container Registry, Azure Static Web Apps (linked backend at `/api/*`), Managed Redis, Cosmos DB, Storage, Key Vault, and Application Insights. For local evaluation or demos without cloud keys, setting `SITE_AUTH_ENABLED=false` and `REQUIRE_AZURE_MAPS=false` runs the entire stack locally with Haversine road-factor fallback distances.

## 4. Distribution Center Profiles and Operating Rules
Operating rules live in declarative `DcProfile` definitions (`backend/src/dc_profiles.py`) rather than scattered conditionals:
- **Salt Lake City Hub (`slc`, `52-DC`)**: Multi-state Mountain West hub supporting single trailers (`28'`–`53'`) and LCV doubles (`40+28` through `45+45`), stop-count cube degradation, Butte & Boise Valley relay turns, pup-drop staging detours, and daily driver-schedule staffing.
- **Denver Hub (`denver`, `05-DC`)**: Session-based wave hub (`Grocery`, `Frozen`, `Fresh`, `Grocery + Frozen`, `Fresh + Frozen`) featuring `53'` dry/reefer/multi-temp trailers, Frozen nose-load return-stop checks, night dock departure slotting, delivery curfews, layover pair consolidation, and dedicated `08:00` `26'` Acme Express urban routes.

## 5. Networking, Private Link, and DNS
In private cloud deployments (`infra/private-cutover.bicep`), Container Apps run inside a dedicated VNet subnet while ACR, Redis, Cosmos DB, Storage, Key Vault, and AI Foundry expose Private Endpoints over Private DNS zones. Browser traffic enters exclusively through Azure Static Web Apps and proxies same-origin `/api/*` requests to the backend Container App.

## 6. Identity, Access Control, and Secrets
Application access is protected by revocable server-side HttpOnly cookie sessions (`SiteAccessMiddleware` in `backend/src/site_access.py`) backed by PBKDF2-HMAC-SHA256 password hashes (`SITE_PASSWORD_HASH`). Service-to-service authentication uses User-Assigned Managed Identities (`DefaultAzureCredential`) for Azure OpenAI, Cosmos DB, and Blob Storage.

## 7. Agents and the 16-Tool FastMCP Inventory
Two specialized agents share the configured Foundry deployment:
1. **Routing Copilot (`acme-routing-agent`)**: Connects to the 16 FastMCP tools (`health`, `list_sample_scenarios`, `parse`, `get_staffing`, `update_staffing`, `get_combo_eligible_stores`, `optimize`, `reoptimize`, `validate`, `explain`, `delay_impact`, `sensitivity_lcv`, `mark_paired_routes`, `plan_relays`, `move_stops`, `get_manifest_json`) plus read-only session context (`get_optimization_run`).
2. **Architecture Copilot (`acme-architecture-agent`)**: Tool-free grounded Q&A assistant answering strictly from this handbook, the production readiness guide, and live FastAPI runtime introspection.

## 8. Onboarding a New Distribution Center or Customer
To adapt the accelerator for a new retail or CPG fleet:
1. Define a `DcProfile` entry in `backend/src/dc_profiles.py` with depot coordinates, trailer fleet, rate card, and feature switches.
2. Supply store locations, delivery windows, and trailer restrictions via Excel workbooks or a JSON reference package under `sample_data/`.
3. Upload order tables matching the standard Routable Order Board `.xlsx` columns (or export a template directly from the workspace).

## 9. Upstream and Downstream WMS / TMS Integration
Inbound orders arrive via `.xlsx` / `.csv` uploads or multipart `/api/parse` calls, with mid-day rush orders merged through `/api/append-orders/{session_id}`. Outbound release-ready plans export as schema-versioned JSON manifests (`/api/runs/{sid}/manifest.json`), Excel Dispatch Manifests, Routed Trip workbooks, and printable Driver Sheet PDFs.

## 10. Manual Route Editing and Readiness Governance
Dispatchers remain in control after the solver finishes. `backend/src/api/plan_editor.py` provides deterministic sub-second stop moves, pallet/cube partial splits, `+ New route` spin-offs, whole-route merges, trailer swaps, warehouse over-cube sign-offs, and 20-step Undo/Reset. Readiness checks (`release_ready`, `action_required`, `confirmation_required`) are computed strictly by Python validators, never by the LLM.

## 11. Observability, Caching, and Cost Guardrails
OpenTelemetry traces and request metrics export to Application Insights when `APPLICATIONINSIGHTS_CONNECTION_STRING` is configured. Azure Maps truck route matrices are keyed by ordered coordinate list and cached for 7 days in Redis so repeated what-ifs and re-optimizations on the same store set consume zero additional Maps transactions.

## 12. Verification, Testing, and Synthetic Benchmarks
Automated pytest and Vitest suites verify order parsing, cold-chain encoding, multi-temp trailer loading, HOS/relay rules, manual stop slicing, export generation, UI interactions, and repository sanitization. Five synthetic multi-state order boards ship under `sample_data/synthetic_boards/` alongside a recorded Guided Demo snapshot.
