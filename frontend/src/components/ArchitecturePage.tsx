import { useLayoutEffect, useRef, useState } from 'react';
import { Sparkles } from 'lucide-react';
import ArchitectureAgent, { type ArchitectureAgentRequest } from './ArchitectureAgent';
import MermaidDiagram from './MermaidDiagram';
import { isAcmeMode, scrubBrandText, scrubContainerDom } from '../utils/brandMode';

const SYSTEM_DIAGRAM = `
flowchart LR
  classDef user fill:#ffffff,stroke:#1f2330,stroke-width:2px,color:#1f2330
  classDef edge fill:#fdf2f1,stroke:#d52b1e,stroke-width:2px,color:#1f2330
  classDef app fill:#fef9e6,stroke:#a86c00,stroke-width:2px,color:#1f2330
  classDef core fill:#e6f4ea,stroke:#2a8a2a,stroke-width:2px,color:#1f2330
  classDef agent fill:#fff4e6,stroke:#d97706,stroke-width:2.5px,color:#1f2330
  classDef mcp fill:#f0e6ff,stroke:#6c3fb5,stroke-width:2px,color:#1f2330
  classDef azure fill:#eef5fc,stroke:#4a90e2,stroke-width:2px,color:#1f2330
  classDef state fill:#e8f4f8,stroke:#0e7490,stroke-width:2px,color:#1f2330
  classDef note fill:#f8fafc,stroke:#64748b,stroke-width:1.5px,color:#334155

  U([Dispatcher]):::user
  SWA["Azure Static Web Apps<br/>React + TypeScript + Vite<br/>supported public entry"]:::edge

  subgraph ACA["VNet-injected Azure Container Apps environment"]
    direction TB
    ACCESS["Site access gate<br/>password hash + HttpOnly cookie<br/>8-hour revocable sessions"]:::app
    BE["FastAPI backend<br/>SWA linked backend + EasyAuth<br/>1-3 replicas, 4 vCPU + 8 GiB each"]:::app
    WORKER["Background job runner<br/>solve, re-solve, sweep, Copilot turn<br/>Redis job record + progress"]:::app
    AGENT["Microsoft Agent Framework<br/>in-process routing copilot<br/>GPT-6.1 Terra, 2 approved rollbacks"]:::agent
    ARCHAGENT["Architecture agent<br/>grounded Q&A, no tools<br/>same Foundry deployment"]:::agent
    MCP["R-MCP<br/>FastMCP streamable HTTP<br/>16 tools | 1 warm replica, max 2"]:::mcp
    DAPR["Dapr service invocation<br/>mTLS + shared internal key"]:::mcp
  end

  subgraph CORE["Deterministic routing and release core"]
    direction TB
    INGEST["Shape-sniffed workbook parsers<br/>Pandas + openpyxl + Pydantic"]:::core
    MATRIX["Truck cost matrix<br/>sync Azure Maps chunks<br/>strict in production"]:::core
    SOLVER["Google OR-Tools RoutingModel<br/>open or list-based mixing<br/>Thorough: 8 searches at SLC (4 at Denver), best kept"]:::core
    POST["Operating-rule passes<br/>equipment + corridors + bulkheads<br/>doubles + yards + cost math"]:::core
    CERT["Final-edge certification<br/>Azure Route Directions<br/>distance + motorway evidence"]:::core
    READY["Validator + readiness contract<br/>4 outcomes + export lock"]:::core
    SWEEP["What would save a route?<br/>read-only checks on a plan copy<br/>standard search, no new matrix"]:::core
  end

  subgraph PLATFORM["Private Azure data planes and operations"]
    direction TB
    MAPS["Azure Maps<br/>Route Matrix + Directions"]:::azure
    REDIS["Azure Managed Redis Balanced B0<br/>access + routing sessions + jobs<br/>cache + Maps counter + plan events"]:::state
    COSMOS["Cosmos DB<br/>run history + plan-event mirror<br/>Questions answers<br/>not executed-plan truth"]:::state
    BLOB["Blob Storage<br/>question attachments<br/>private container"]:::state
    FOUNDRY["Microsoft Foundry<br/>fleet-foundry-account<br/>gpt-6.1-terra (rollbacks gpt-6-luna, gpt-5.6-terra)"]:::azure
    OBS["Application Insights<br/>+ Log Analytics"]:::azure
    ACR["Azure Container Registry Premium<br/>Private Endpoint<br/>immutable SHA images"]:::azure
    KV["Key Vault private foundation<br/>not current Maps secret source"]:::note
  end
  TILES["OpenStreetMap basemap<br/>browser tiles + origin referrer<br/>separate from routing evidence"]:::note

  U -->|"upload + review + adjust + export"| SWA
  SWA -->|"same-origin /api via linked backend"| ACCESS
  ACCESS -->|"authenticated browser requests"| BE
  ACCESS -->|"separate access namespace; fail closed"| REDIS
  SWA -->|"viewport tiles only"| TILES
  BE --> INGEST
  BE -->|"202 + job id"| WORKER
  WORKER --> MATRIX
  WORKER -->|"sweep job"| SWEEP
  MATRIX --> MAPS
  MATRIX --> SOLVER
  SWEEP -->|"plan's own matrix"| SOLVER
  SOLVER --> POST
  POST --> CERT
  CERT --> MAPS
  CERT --> READY
  BE --> AGENT
  AGENT --> FOUNDRY
  AGENT --> MCP
  BE --> ARCHAGENT
  ARCHAGENT --> FOUNDRY
  MCP --> DAPR
  DAPR -->|"protected /internal operations; re-solve tools poll jobs"| BE
  BE --> REDIS
  BE --> COSMOS
  BE --> BLOB
  BE --> OBS
  MCP --> COSMOS
  MCP --> OBS
  ACR -->|"backend:#lt;sha#gt;"| BE
  ACR -->|"mcp:#lt;sha#gt;"| MCP

  linkStyle default stroke:#64748b,stroke-width:2px,stroke-dasharray:8 6

  click U archTooltip "The dispatcher uploads operating documents, reviews readiness, resolves findings, and remains the release authority."
  click SWA archTooltip "The supported browser entry. Static Web Apps serves the React bundle and reverse-proxies same-origin API requests to the linked backend. Its front door drops any request at about 45 seconds, so long work (a solve, a re-solve, the sweep, a Copilot turn) runs as a background job the page polls."
  click ACCESS archTooltip "Shared-password POC access is enforced by FastAPI, not a frontend comparison. Salted PBKDF2 hashes stay server-side. Secure HttpOnly SameSite cookies reference opaque eight-hour sessions. Logout and password rotation revoke access. Login is throttled; missing configuration or shared auth-store failure fails closed. Configure the backend password-hash secret before promotion."
  click BE archTooltip "FastAPI owns parsing, solve orchestration, validation, mutations, exports, and the in-process copilot. Each replica has 4 vCPU and 8 GiB because the Thorough search runs four searches at once, one core each; Salt Lake City's eight searches run as two waves of four. EasyAuth trusts the SWA linked-backend identity."
  click WORKER archTooltip "The first optimize, a re-optimize, a staffing re-plan, appended orders and the read-only sweep each start a daemon thread with its own asyncio loop (a POST or PUT to an /async route answers 202 and a job id). A Copilot turn runs as a task on the request's own event loop. All report to one job record in Redis (one hour; its stage, and the sweep's progress, while it runs; five-minute stale detection) that the page polls at GET /api/optimize/jobs/{job_id}. This is not an external queue: a stale job is reported failed and nothing resumes."
  click AGENT archTooltip "The Routing Copilot runs in-process inside FastAPI and calls the 16 R-MCP tools directly via in-process ASGI transport by default (R_MCP_INPROCESS=true), with HTTP fallback to the warm R-MCP container. A turn is a background job the page polls, and one runs at a time per plan. Files under agent/ are future migration material, not a separate live Foundry agent."
  click ARCHAGENT archTooltip "A second in-process agent on the Architecture page. It has no tools and answers only from the Architecture & Engineering Handbook, the production handoff and live runtime facts, labelling Today, Production plan and Open."
  click MCP archTooltip "R-MCP exposes exactly 16 tools and keeps one replica running (minReplicas 1 in private-cutover.bicep; the backend deploy workflow passes --min-replicas 1). When R_MCP_INPROCESS=true, FastAPI executes the same 16 registered FastMCP tools directly in-process without an internal HTTP hop. Its optimize, reoptimize and update_staffing tools start the backend's job routes and poll them for up to 105 seconds, so a what-if repeats the plan's own search. Direct external MCP use is not a supported production path."
  click DAPR archTooltip "MCP mutations call FastAPI directly in-process (when R_MCP_INPROCESS=true) or through Dapr localhost service invocation with mTLS and INTERNAL_API_KEY."
  click INGEST archTooltip "Uploads are identified by workbook sheet and column shape, not filename. Parsers merge same-day boards, deduplicate identities, and preserve warnings and provenance."
  click MATRIX archTooltip "The current implementation uses the synchronous matrix endpoint in chunks under its 100-cell limit. Missing credentials, cap exhaustion, or service failure fails a strict production job. A Thorough solve builds the matrix once for all of its searches."
  click SOLVER archTooltip "Open mode considers all commodities and stores in a shared search pool. List-based bulkhead mode retains per-day store eligibility and the approved pairs. At SLC, store mail and Grocery Distributor never share a single trailer with Frozen-board freight, while on a set of doubles they may ride in one trailer of the set with Frozen in the other. Original per-order temperatures remain in manifests. The language model is not involved in route construction. Thorough search is the pilot's deployed setting (SEARCH_EFFORT=thorough; local runs and tests default to Standard): the board is planned several times, eight at Salt Lake City and four at Denver (the standard search and seeded variations that nudge arc costs by up to 1%), each run through the same passes, certification and validation, and the best-rated plan is kept. The standard search is always a candidate. With fewer than two CPUs, or while another Thorough solve runs in the replica, the solve runs Standard and the plan says so."
  click SWEEP archTooltip "The Plan tools panel starts POST /api/sweep/{session_id}/async. It never writes the session, the plan, its matrix or the exports: it solves a copy of the plan's inputs once as they are (the control) and once per relaxed rule (one more direct-doubles driver or relay turn, areas sharing a set, store windows 60 minutes wider; at Denver only the windows), each as one standard search on the plan's own distance matrix, and streams the finished checks through the job poll. It is a list of questions to ask, not changes: confirm a saving with a re-optimize. A road edge nobody has certified yet may cost one Route Directions transaction, once. The Copilot cannot start it, and it is not an R-MCP tool."
  click POST archTooltip "Deterministic Python applies trailer sizing, valley and corridor repair, cross-store bulkheads, doubles consolidation, retail-access breaks, wave slots, and itemized costs. Per-minute mode disables mileage-only yard-pairing credits pending yard drive-time evidence; legacy mode retains that pass."
  click CERT archTooltip "Used route edges and interstate-only set edges are certified with Route Directions. Missing certification remains a blocking finding."
  click READY archTooltip "Backend code computes action_required, confirmation_required, relay_artifacts_required, or release_ready. The model cannot override this result."
  click MAPS archTooltip "Azure Maps supplies truck distance, travel time, and motorway geometry. Calls are cached and reserved against a Redis-backed monthly transaction limit."
  click REDIS archTooltip "Managed Redis uses a Private Endpoint. It holds routing sessions, one-hour jobs, seven-day routing caches, the Maps counter, each plan's event log (a list and a counter beside the session, newest 500 events, 24-hour life), and a separate access namespace. Browser access expires after eight hours and does not use the routing store's resilience fallback. Pilot HA is disabled."
  click TILES archTooltip "The browser requests the canonical OSM tile endpoint with an origin referrer and visible copyright attribution. Tile failures retain route overlays and offer manual retry. Tiles are best-effort, not a routing-distance or compliance source. Provider URL and attribution are configurable; enterprise basemap hosting remains a production decision."
  click COSMOS archTooltip "Cosmos optionally persists optimization history and supports two MCP history tools. It also stores Questions-tab answers and general feedback in question_responses (partition key /question_id), and each plan event is mirrored best-effort into optimization_runs (doc_type plan_event, no new container) so the log can be read after Redis has expired it. It is not the authoritative dispatched or executed routing feed."
  click BLOB archTooltip "Screenshots and documents attached to Questions-tab answers live in the private question-attachments container. The backend checks file content and size, removes JPEG metadata, and reads and writes with its managed identity."
  click FOUNDRY archTooltip "The backend system-assigned identity calls gpt-6.1-terra, live in production configuration, through the Responses API for both agents; gpt-6-luna and then gpt-5.6-terra stay approved as the rollbacks. The runtime refuses any deployment outside AZURE_OPENAI_APPROVED_DEPLOYMENTS, and a switch or rollback is an environment change, not an image build. All deployments run at 300K tokens per minute. Failures are explicit; no alternate responder takes over."
  click OBS archTooltip "Backend and MCP initialize Azure Monitor telemetry. Customer production still needs SLOs, dashboards, alerts, retention, and on-call routing."
  click ACR archTooltip "Premium ACR normally has public access Disabled and Deny. CI opens a serialized build window and closes it with a cleanup trap."
  click KV archTooltip "The pilot has a Key Vault Private Endpoint, but current runtime wiring does not read Maps, Cosmos, or Foundry credentials from Key Vault as the old page claimed."
`;

const DC_PROFILE_FLOW = `
flowchart LR
  classDef ui fill:#fdf2f1,stroke:#d52b1e,stroke-width:2px,color:#1f2330
  classDef app fill:#fef9e6,stroke:#a86c00,stroke-width:2px,color:#1f2330
  classDef core fill:#e6f4ea,stroke:#2a8a2a,stroke-width:2px,color:#1f2330
  classDef state fill:#e8f4f8,stroke:#0e7490,stroke-width:2px,color:#1f2330
  classDef fail fill:#fdecec,stroke:#a4262c,stroke-width:2.5px,color:#5f1519

  PICK["DC picker in Plan setup<br/>Salt Lake City or Denver"]:::ui
  PROFILES["GET /api/dc-profiles<br/>profile registry<br/>features, sessions, rates, assumptions"]:::app
  PARSE["POST /api/parse<br/>dc_profile form field"]:::app
  GUARD["Wrong-DC guard<br/>boards carry Source and Site"]:::fail

  subgraph SLCP["SLC 52-DC pilot"]
    direction TB
    SLC1["Order board + restrictions + schedule<br/>Store Groups and combo list"]:::core
    SLC2["Relays, doubles, yards<br/>and corridor lanes"]:::core
  end

  subgraph DENP["Denver 05-DC proof of concept"]
    direction TB
    D1["Board normalization<br/>Frozen, GRO, GR50, Milk, Mix<br/>Denver commodity codes"]:::core
    D2["Session planner<br/>one routing session per run<br/>dates from order groups"]:::core
    D3["Denver reference package<br/>store list, Legacy Router windows,<br/>dispatch sequence (9/23)"]:::state
    D4["53' singles, 1,850 cube / up to 44,000 lb<br/>dispatch slots, 5 dry vans a day,<br/>25 multi-temp a night"]:::core
  end

  SOLVE["Shared OR-Tools pipeline<br/>profile-gated operating passes"]:::core
  READY["Validator + readiness<br/>dc_context on the result and manifest"]:::core

  PICK --> PROFILES
  PICK --> PARSE
  PARSE -->|"52-DC boards"| SLC1
  SLC1 --> SLC2
  SLC2 --> SOLVE
  PARSE -->|"05-DC boards"| D1
  D1 --> D2
  D3 --> D2
  D2 --> D4
  D4 --> SOLVE
  PARSE -.->|"board from another DC"| GUARD
  SOLVE --> READY

  linkStyle default stroke:#64748b,stroke-width:2px,stroke-dasharray:8 6

  click PROFILES archTooltip "dc_profiles.py is the single registry. SLC is the default everywhere, so older sessions still load as SLC. Denver's eleven assumptions, provisional or customer-confirmed, travel with every Denver plan."
  click D1 archTooltip "Board-scoped order ids, Denver commodity mappings (VAR, PON, SAL and LUS dry; MLK and EGG refrigerated), GR50 marked cross-dock, and the pull date from the file name."
  click D2 archTooltip "Detects Grocery, Grocery + Frozen, Frozen, Fresh or Fresh + Frozen from the uploaded boards. 0922 is read as month-day and 265/266 as Julian days; undated boards (Milk, the complete Mix board) ride with the Fresh dispatch. Grocery and Fresh boards are not mixed; Frozen may ride with either (Acme 10/1) and keeps its dispatch-day date on a Fresh + Frozen run."
  click D3 archTooltip "Committed derived reference: stores with coordinates but no street addresses, Legacy Router delivery windows by commodity and weekday, and the DC 05 dispatch sequence, with source file hashes."
  click D4 archTooltip "Delivery windows and the dispatch window come from the reference package. Planned departures use the sequence's slots, longest routes first. The day wave's five dry vans go to the Grocery-only routes, heaviest and longest first (weight times miles, Acme 10/22); night routes take none. A plan needing more than the 25 multi-temp trailers a night is flagged (Acme 10/7). A load carries up to 44,000 lb (43,000 lb when its first stop is outside Colorado, 40,000 lb when its last stop is on the DEN-R10 list), with at most 5 stops, or 10 when every stop takes only Frozen."
  click SOLVE archTooltip "Both DCs share the pipeline and the pilot's Thorough search, and each profile's features gate the passes. Denver has no direct-doubles areas or relay turns, so the What would save a route? sweep checks only store windows there."
  click GUARD archTooltip "An SLC board uploaded as Denver, or a Denver board uploaded as SLC, is rejected before any Azure Maps cost is incurred."
`;

const QUESTIONS_AGENT_FLOW = `
flowchart LR
  classDef user fill:#ffffff,stroke:#1f2330,stroke-width:2px,color:#1f2330
  classDef edge fill:#fdf2f1,stroke:#d52b1e,stroke-width:2px,color:#1f2330
  classDef app fill:#fef9e6,stroke:#a86c00,stroke-width:2px,color:#1f2330
  classDef core fill:#e6f4ea,stroke:#2a8a2a,stroke-width:2px,color:#1f2330
  classDef agent fill:#fff4e6,stroke:#d97706,stroke-width:2.5px,color:#1f2330
  classDef azure fill:#eef5fc,stroke:#4a90e2,stroke-width:2px,color:#1f2330
  classDef state fill:#e8f4f8,stroke:#0e7490,stroke-width:2px,color:#1f2330
  classDef note fill:#f8fafc,stroke:#64748b,stroke-width:1.5px,color:#334155

  PEOPLE([Acme and Microsoft users]):::user

  subgraph QPATH["Questions tab path, behind site access"]
    direction LR
    QTAB["Questions tab<br/>27-question catalog + general feedback"]:::edge
    OQ["/api/open-questions<br/>versioned catalog + illustrations"]:::app
    CHECK["Attachment checks<br/>content type sniffing, 5 files x 10 MB<br/>JPEG metadata removed"]:::core
  end

  subgraph APATH["Architecture page path, behind site access"]
    direction LR
    ARCH["Architecture page<br/>architecture agent chat"]:::edge
    AA["/api/architecture-agent<br/>Agent Framework agent, no tools<br/>streamed answers"]:::agent
    RECORD["Grounding record<br/>Handbook sections 1-12 + production handoff<br/>live runtime facts + page map"]:::note
  end

  ANSWERS["Cosmos DB question_responses<br/>partition key /question_id"]:::state
  FILES["Blob Storage question-attachments<br/>private, managed identity"]:::state
  REVIEW["CSV and JSON export<br/>Microsoft team review"]:::note
  MODEL["Microsoft Foundry<br/>same deployment as the copilot"]:::azure

  PEOPLE --> QTAB
  QTAB --> OQ
  OQ --> CHECK
  CHECK --> FILES
  OQ --> ANSWERS
  OQ --> REVIEW
  PEOPLE --> ARCH
  ARCH --> AA
  RECORD --> AA
  AA -->|"managed identity, private endpoint"| MODEL

  linkStyle default stroke:#64748b,stroke-width:2px,stroke-dasharray:8 6

  click OQ archTooltip "The catalog ships with the backend, so question content and illustrations stay behind site access. in production configuration it holds 27 questions; an earlier number still opens its combined question, and an answer given under it is kept under that number in the CSV and JSON exports. Anyone can post any number of answers per question; general feedback carries an optional topic. A question opens with its context and examples first and the answer controls last."
  click CHECK archTooltip "Images (PNG, JPEG, GIF, WebP) and documents (PDF, Word, Excel, PowerPoint, CSV, text) are accepted only when their bytes match the type. Macro-enabled Office files and SVG are refused. Files are served back with fixed content types and nosniff."
  click ANSWERS archTooltip "Answers are appended, never edited in place. A configured but unreachable Cosmos fails loudly instead of writing to container disk."
  click AA archTooltip "The agent reads only its grounding record, separates Today, Production plan and Open, and cites the section it used. It is rate-limited per visitor and cannot change the system."
  click RECORD archTooltip "Built at request time from the handbook, the production handoff and the running backend's own settings and routes. Subscription ids, keys and tokens are redacted, and known individuals' names become their organization. The record is capped at 300,000 characters and anything past the cap is cut, so the two documents are kept inside it."
`;

const ORDER_BOARD_FLOW = `
flowchart TD
  classDef input fill:#fdf2f1,stroke:#d52b1e,stroke-width:2px,color:#1f2330
  classDef process fill:#e6f4ea,stroke:#2a8a2a,stroke-width:2px,color:#1f2330
  classDef service fill:#eef5fc,stroke:#4a90e2,stroke-width:2px,color:#1f2330
  classDef decision fill:#fff4e6,stroke:#d97706,stroke-width:2.5px,color:#1f2330
  classDef state fill:#e8f4f8,stroke:#0e7490,stroke-width:2px,color:#1f2330
  classDef human fill:#ffffff,stroke:#1f2330,stroke-width:2px,color:#1f2330
  classDef fail fill:#fdecec,stroke:#a4262c,stroke-width:2.5px,color:#5f1519
  classDef release fill:#e8f7ee,stroke:#18794e,stroke-width:2.5px,color:#123d2b

  DOCS["Operating documents<br/>1..N Routable Order Boards<br/>reference + restrictions + schedule"]:::input
  CLASSIFY["Classify workbooks by shape<br/>merge + deduplicate order lines"]:::process
  PARSE["Parse typed models<br/>record source provenance + warnings"]:::process
  SCENARIO["Routing scenario contract<br/>order scope + delivery day(s)<br/>mixing policy + cost card + provenance"]:::process
  INPUT{"Usable scenario?"}:::decision
  PARSEFAIL["Stop before solve<br/>return actionable parse error"]:::fail
  SESSION["Redis session<br/>scenario + locations + rules + audit<br/>24-hour TTL"]:::state
  SUBMIT["Start a background job<br/>/api/optimize/async or a re-solve route<br/>return 202 + job_id"]:::process
  JOB["Redis job record<br/>queued / running / done / failed<br/>5-minute stale detection"]:::state
  PIPELINE["Canonical run_routing_scenario<br/>optimize + re-solves + append<br/>fleet sensitivity + sweep checks"]:::process
  ROUTING{"Matrix cache and<br/>transaction reservation"}:::decision
  MAPS["Azure Maps sync Route Matrix<br/>truck profile + chunked calls"]:::service
  MATRIX["Truck distance/time matrix<br/>7-day cache"]:::state
  JOBFAIL["Job failed<br/>no releaseable plan<br/>strict Maps error is explicit"]:::fail
  POLICY{"Commodity mixing policy"}:::decision
  OPEN["Open co-mingling - pilot default<br/>all commodities and stores<br/>combo list retained, not applied"]:::process
  LIST["Store-specific combo list<br/>active-day eligibility<br/>Fresh/Grocery or Frozen/Grocery"]:::process
  SHAPE["Demand shaping<br/>preserve source temperatures<br/>split oversized store demand<br/>keep Frozen apart from mail + Distributor"]:::process
  RATES["Selected DC cost card<br/>drive minutes + non-drive minutes<br/>fixed overhead per vehicle trip"]:::process
  ORTOOLS["OR-Tools solve<br/>cost-minimized routes per group"]:::process
  OPERATE["Operating passes<br/>trailers + corridors + bulkheads<br/>doubles + yards + waves + costs"]:::process
  DIRECTIONS["Route Directions certification<br/>used edges + LCV motorway evidence<br/>bounded re-solve if values change"]:::service
  VALIDATE["Safety and operating checks<br/>freight + HOS + windows + capacity<br/>road + state + staffing"]:::process
  BEST["Thorough search (deployed default)<br/>8 searches (SLC) or 4 (Denver) run the steps above on one matrix<br/>the best-rated plan is kept"]:::decision
  READINESS{"Backend readiness outcome"}:::decision
  ACTION["action_required<br/>unresolved violations<br/>dispatch exports locked"]:::fail
  CONFIRM["confirmation_required<br/>provisional relay capacity<br/>dispatch exports locked"]:::decision
  RELAY["relay_artifacts_required<br/>driver legs still missing<br/>dispatch exports locked"]:::decision
  RELEASE["release_ready<br/>no unresolved release blockers"]:::release
  REVIEW["Dispatcher review<br/>routes + costs + maps + findings<br/>eligible acceptances require a reason"]:::human
  ADJUST["Approved actions<br/>staffing + relay + stop move + team<br/>acknowledgement + re-solve"]:::human
  EXPORT["Governed outputs<br/>manifest + route workbooks<br/>driver schedules + exception audit"]:::release
  DOWNSTREAM["WMS / TMS handoff<br/>consumer acceptance still required"]:::release
  SWEEP["What would save a route?<br/>read-only job on a copy of the plan<br/>one rule relaxed per check"]:::process
  EVENTS["Plan-event log, shown in Plan history<br/>first solve, re-solves, edits, approvals,<br/>acceptances, exports; Redis + Cosmos mirror"]:::state

  DOCS --> CLASSIFY
  CLASSIFY --> PARSE
  PARSE --> SCENARIO
  SCENARIO --> INPUT
  INPUT -->|"fatal schema or identity error"| PARSEFAIL
  INPUT -->|"valid, possibly with visible warnings"| SESSION
  SESSION --> SUBMIT
  SUBMIT --> JOB
  JOB --> PIPELINE
  PIPELINE --> ROUTING
  ROUTING -->|"cache hit"| MATRIX
  ROUTING -->|"cold cache + reservation allowed"| MAPS
  ROUTING -->|"missing key + cap + service failure"| JOBFAIL
  MAPS -->|"all chunks succeed"| MATRIX
  MAPS -->|"strict failure"| JOBFAIL
  MATRIX --> POLICY
  POLICY -->|"open"| OPEN
  POLICY -->|"bulkhead"| LIST
  OPEN --> SHAPE
  LIST --> SHAPE
  SHAPE --> RATES
  RATES --> ORTOOLS
  ORTOOLS --> OPERATE
  OPERATE --> DIRECTIONS
  DIRECTIONS --> VALIDATE
  VALIDATE --> BEST
  BEST --> READINESS
  READINESS -->|"violations"| ACTION
  READINESS -->|"provisional relay turns"| CONFIRM
  READINESS -->|"driver artifacts missing"| RELAY
  READINESS -->|"all release checks satisfied"| RELEASE
  ACTION --> REVIEW
  CONFIRM --> REVIEW
  RELAY --> REVIEW
  RELEASE --> REVIEW
  REVIEW --> ADJUST
  REVIEW --> SWEEP
  SWEEP -.->|"questions to confirm, plan unchanged"| ADJUST
  SESSION -.->|"kept beside, not inside"| EVENTS
  ADJUST -->|"re-optimize + staffing re-plan + appended orders"| SUBMIT
  ADJUST -->|"stop moves + acknowledgement + relay materialization"| VALIDATE
  REVIEW -->|"authorized release"| EXPORT
  EXPORT --> DOWNSTREAM

  linkStyle default stroke:#64748b,stroke-width:2.25px,stroke-dasharray:9 6

  click DOCS archTooltip "Production input is one delivery day. Boards may be merged only when delivery dates and operational meaning match. Uploaded workbooks override labeled pilot defaults."
  click CLASSIFY archTooltip "src/uploads.py identifies workbook classes from sheet and column structure. Order identities are deduplicated before routing."
  click PARSE archTooltip "Parsers detect unknown commodities, phantom destinations, mixed dates, and default-versus-upload provenance. Unknown temperature is never guessed silently."
  click SCENARIO archTooltip "The saved bundle, input context, and result identify mixing and cost models. The customer rate card and overrides are recorded at parse time. The scenario also records order scope, delivery dates, Driver Schedule provenance, and rejected freight."
  click INPUT archTooltip "Fatal parser or identity failures stop here. Rejected destinations remain auditable and later create a release-blocking UNROUTABLE_INPUT_DESTINATION finding."
  click SESSION archTooltip "The Redis session holds selected orders, rejected orders, scenario context, locations, constraints, results, acknowledgements, staffing, and relay state."
  click SUBMIT archTooltip "The browser receives a job id and polls GET /api/optimize/jobs/{job_id} (first poll after half a second, then every two). A re-optimize, a staffing re-plan and appended orders use their own /async routes and the same poll, so no request is long. The loading view follows real parsing and job states with elapsed time; the moving truck is activity, not an invented completion percentage."
  click JOB archTooltip "Terminal states are done and failed, with completed output under response. A stale running heartbeat is converted to failed on read. A job may also carry progress while it runs; the sweep reports its finished checks that way."
  click PIPELINE archTooltip "Normal optimize, reoptimize, staffing re-plans, append, fleet sensitivity and every check of the read-only sweep use the same wrapper for distance evidence, solve order, certification, validation, relay handling, and final scenario invariants."
  click ROUTING archTooltip "The cache key includes coordinates, traffic mode, and a 15-minute departure bucket. Cold calls reserve transactions atomically before Azure Maps is called."
  click MAPS archTooltip "The synchronous matrix endpoint uses dynamic origin and destination chunks with retry and backoff. Strict production mode refuses a dispatch fallback."
  click MATRIX archTooltip "Matrix and Directions evidence is cached on disk and in Redis for seven days so replicas and new revisions can reuse it."
  click JOBFAIL archTooltip "A failed job reports its error. It does not return a plausible approximate plan for dispatch."
  click POLICY archTooltip "The dispatcher chooses the policy before parsing. Open is the current pilot default; the store-specific list and legacy bulkhead rules remain selectable. Switching requires a new run, preventing a silent policy change to an existing result."
  click OPEN archTooltip "Customer feedback in fleet operating policy permits open co-mingling during optimizer tuning. No list or schedule is required for mixing. At SLC, store mail and Grocery Distributor never share a single trailer with Frozen, while on a set of doubles they may ride in one trailer with Frozen in the other. This is planning permission, not certification of thermal layout, setpoints, or new equipment. All independent release checks remain active."
  click LIST archTooltip "The retained mode uses the active routing day's combo-eligible stores. Fresh with Grocery and Frozen with Grocery are allowed; Fresh with Frozen stays separated in one trailer. A store's store mail and Grocery Distributor stay out of a single-trailer Frozen combo, while on a set of doubles they may occupy one trailer with Frozen in the other. Uploaded lists are preserved in both modes."
  click SHAPE archTooltip "Original commodity labels and quantities remain in the stop manifest, while planning buckets follow the selected policy. Oversized demand is split against the store's legal equipment capacity. At SLC, a store's Frozen-board lines become a separate delivery from its store mail and Grocery Distributor: single trailers keep them apart, while sets of doubles can carry them on separate trailers of the same set and coalesce same-store lines into one stop."
  click RATES archTooltip "New dispatcher runs default to the confirmed SLC rate card. Driving and non-driving are disjoint categories: 3.20/drive minute, 1.84/non-drive minute, 477/trip. A relay carries one fixed charge for the whole route number. Legacy mileage/hourly mode remains selectable. Denver and 14 other rate rows are retained without activating those DCs."
  click ORTOOLS archTooltip "Google OR-Tools RoutingModel constructs the route and vehicle assignment. The language model is not in the solve path."
  click OPERATE archTooltip "Customer rules refine the plan in deterministic Python and each transformation remains subject to final validation."
  click DIRECTIONS archTooltip "Directions replaces uncertain used-edge estimates with exact truck distance, time, and motorway evidence. A final pass covers the exact returned plan."
  click VALIDATE archTooltip "Validation checks final routes and the scenario contract. UNROUTABLE_INPUT_DESTINATION, UNROUTED_FREIGHT, PLAN_FREIGHT_RECONCILIATION_FAILED, and MIXED_DELIVERY_DATES prevent partial or cross-day plans from appearing complete."
  click READINESS archTooltip "assess_plan_readiness in backend/src/models/route.py computes all four outcomes. Acknowledged findings remain visible and auditable."
  click ACTION archTooltip "At least one unacknowledged violation remains. The plan is a draft and dispatch artifacts stay locked."
  click CONFIRM archTooltip "Relay coverage assumes ample turns until dispatch enters actual Daily Staffing capacity. Confirmation is required."
  click RELAY archTooltip "Actual relay turns exist, but per-driver leg artifacts have not been materialized. The route remains a draft."
  click RELEASE archTooltip "Only backend release_ready unlocks dispatch artifacts. A human still authorizes release under the operating process."
  click REVIEW archTooltip "The dispatcher inspects source assumptions, route details, exact cost math, maps, findings, and readiness."
  click ADJUST archTooltip "Some actions re-solve as background jobs (re-optimize, a staffing change that re-plans, appended orders) and others revalidate in place (stop moves, relay planning, acknowledgements, a staffing change that only revalidates). A re-solve repeats the plan's own search. Stop moves can be cross-route or same-route reorder when the route is not yard-paired or consolidated; a reordered relay route keeps the router's order for its delivery driver. Eligible operational findings require a reason and timestamp and stay in the export audit. Freight, delivery-day, rejected-destination, and partner-reference integrity findings cannot be waived."
  click EXPORT archTooltip "Review manifests and exceptions remain available for drafts. Driver schedules and the full dispatch package require release_ready."
  click DOWNSTREAM archTooltip "The manifest is versioned, but production still needs an accepted consumer contract, idempotency, reconciliation, and executed-plan feedback."
  click BEST archTooltip "The pilot sets SEARCH_EFFORT=thorough (local runs and tests default to Standard). The board is planned several times (eight at Salt Lake City, four at Denver): the standard search and seeded variations that nudge arc costs by up to 1%. Each runs the same steps on one distance matrix, so the extra searches add no matrix transactions. Each finished plan is rated with its relay legs priced and each rule violation counted as about one route, and the best is kept; the standard search is always a candidate and a plan that delivers less freight is never kept. The plan's band says what was tried. A re-solve from the page repeats the plan's own search; the quick blocking routes run Standard."
  click SWEEP archTooltip "Plan tools, both DCs. POST /api/sweep/{session_id}/async runs as a background job on the shared poll and never writes the plan, its matrix, the exports or the session. It solves a copy of the plan's inputs once as they are (the control) and once per relaxed rule, as one standard search, and ranks what helps. A saving is a question to ask Acme or a change to confirm with a re-optimize, not an applied change; manual route edits are not carried into the checks."
  click EVENTS archTooltip "Each step that shapes a plan appends one small event: a sentence, the plan's routes, miles, cost, violations and release status afterwards, and ids, counts and option values only (no order line, typed text or credential). GET /api/sessions/{session_id}/events reads it oldest first. It is a Redis list beside the session, newest 500, mirrored best-effort to the Cosmos optimization_runs container. Recording never raises into an action and changes no response. The read-only Plan history panel in Plan tools reads it, newest step first, and reads it again whenever the plan changes. The Activity tab counts the same events by DC and week."
`;

const MCP_TOOL_FLOW = `
flowchart LR
  classDef user fill:#ffffff,stroke:#1f2330,stroke-width:2px,color:#1f2330
  classDef agent fill:#fff4e6,stroke:#d97706,stroke-width:2.5px,color:#1f2330
  classDef mcp fill:#f0e6ff,stroke:#6c3fb5,stroke-width:2px,color:#1f2330
  classDef core fill:#e6f4ea,stroke:#2a8a2a,stroke-width:2px,color:#1f2330
  classDef data fill:#e8f4f8,stroke:#0e7490,stroke-width:2px,color:#1f2330
  classDef note fill:#f8fafc,stroke:#64748b,stroke-width:1.5px,color:#334155

  Q([Dispatcher question]):::user
  CHAT["POST /api/mcp/chat/async<br/>202 + job id, the page polls<br/>session_id + active result"]:::agent
  AF["Agent Framework<br/>prompt + grounding<br/>per-request MCP lifecycle"]:::agent
  TERRA["GPT-6.1 Terra<br/>selects an allowed tool<br/>or drafts a grounded answer"]:::agent
  CATALOG["R-MCP tools/list<br/>exactly 16 tools"]:::mcp

  subgraph TOOLS["Approved R-MCP catalog"]
    direction TB
    T1["Solve and release<br/>optimize + reoptimize + validate<br/>plan_relays"]:::mcp
    T2["Explain and analyze<br/>explain + compare + delay_impact<br/>sensitivity_lcv"]:::mcp
    T3["Edit, staff, and export<br/>mark_paired_routes + move_stops<br/>get_manifest_json + get_staffing<br/>update_staffing + get_combo_eligible_stores"]:::mcp
    T4["Optional Cosmos history<br/>list_purchase_orders<br/>get_optimization_run"]:::mcp
  end

  DAPR["Dapr service invocation<br/>mTLS + INTERNAL_API_KEY"]:::mcp
  API["Protected FastAPI internal operations<br/>same deterministic code as the UI"]:::core
  HISTORY["Cosmos history<br/>optional and non-authoritative"]:::data
  RESULT["Typed tool result<br/>limited before next model turn"]:::core
  ANSWER["Grounded explanation + tool trace<br/>new result returned after mutation"]:::agent
  BOUNDARY["Boundary: the model explains and selects tools.<br/>OR-Tools, validators, and readiness decide outcomes."]:::note

  Q --> CHAT
  CHAT --> AF
  AF --> TERRA
  AF --> CATALOG
  TERRA -->|"tool request"| AF
  AF --> T1
  AF --> T2
  AF --> T3
  AF --> T4
  T1 --> DAPR
  T2 --> DAPR
  T3 --> DAPR
  DAPR -->|"re-solve tools poll a job, up to 105 s"| API
  T4 --> HISTORY
  API --> RESULT
  HISTORY --> RESULT
  RESULT --> AF
  AF --> TERRA
  TERRA --> ANSWER
  ANSWER --> Q
  API -.-> BOUNDARY

  linkStyle default stroke:#64748b,stroke-width:2.2px,stroke-dasharray:8 6

  click Q archTooltip "The browser sends the active session and a compact result snapshot, so common explanations do not need a state-recovery tool call."
  click CHAT archTooltip "The page submits a turn as a background job and polls it, because the front door drops any request at about 45 seconds. The typing row shows what the Copilot is doing (thinking, the tool it runs, answering). A second question about a plan still being worked on is refused with a 409, and a failed turn is shown once and never repeated, so a tool is not run twice. The blocking and streaming endpoints use the same strict approved-model path. Model, identity, DNS, or MCP failures are explicit."
  click AF archTooltip "Middleware injects session_id, records tool name, arguments, status, and duration, captures mutated results, and limits oversized tool output: the model is sent the first 12,000 characters of a result with its small values first, so the plan's totals are not the part cut."
  click TERRA archTooltip "The model (GPT-6.1 Terra, live in production configuration; rollbacks gpt-6-luna, then gpt-5.6-terra) interprets the question and chooses from registered MCP schemas. It cannot invent an unregistered mutation or change backend readiness."
  click CATALOG archTooltip "The 16-tool count is current. There is no parse MCP tool; parsing remains a browser and API upload operation. The What would save a route? sweep is not a tool either: the Copilot points to the panel, and it cannot read the plan-event log."
  click T1 archTooltip "Four solve and release tools call protected backend operations. optimize and reoptimize start the backend's job routes and poll them, so a what-if repeats the plan's own search (Thorough on the pilot). plan_relays materializes driver legs; validate returns raw checks."
  click T2 archTooltip "Four analysis tools explain the plan or compute controlled comparisons without granting release authority."
  click T3 archTooltip "Six stateful tools inspect or mutate parsed sessions and depend on shared Redis state across replicas. update_staffing also starts a job route and polls it."
  click T4 archTooltip "Two optional history tools read Cosmos when configured. They do not replace a production executed-plan integration."
  click DAPR archTooltip "R-MCP reaches FastAPI through Dapr localhost service invocation, not the SWA public route."
  click API archTooltip "Tools delegate to the same typed, deterministic backend operations used by direct API and UI workflows."
  click HISTORY archTooltip "Current Cosmos data is optional optimization history and may be empty. It is not an authoritative TMS feed."
  click RESULT archTooltip "The typed result contains facts the model may summarize. A mutation may also return a new OptimizationResult for the UI."
  click ANSWER archTooltip "The user sees explanatory text and a tool trace. Backend findings and readiness remain the source of truth."
  click BOUNDARY archTooltip "Probabilistic language understanding stays outside deterministic routing and release decisions."
`;

const CICD_DIAGRAM = `
flowchart LR
  classDef dev fill:#ffffff,stroke:#1f2330,stroke-width:2px,color:#1f2330
  classDef git fill:#f6f8fa,stroke:#24292f,stroke-width:2.5px,color:#1f2330
  classDef gha fill:#eef9ed,stroke:#2da44e,stroke-width:2.5px,color:#1f2330
  classDef azure fill:#eef5fc,stroke:#4a90e2,stroke-width:2px,color:#1f2330
  classDef target fill:#f0e6ff,stroke:#6c3fb5,stroke-width:2px,color:#1f2330
  classDef guard fill:#fff4e6,stroke:#d97706,stroke-width:2px,color:#1f2330
  classDef gap fill:#fdecec,stroke:#a4262c,stroke-width:2px,color:#5f1519

  DEV([Developer]):::dev
  GH["GitHub main<br/>path-filtered workflows"]:::git
  OIDC["GitHub OIDC<br/>Azure federated identity"]:::guard
  PYTEST["Python 3.12<br/>backend pytest gate"]:::gha
  BBUILD["Guarded ACR build<br/>temporary public window<br/>cleanup trap"]:::gha
  BROLL["Update private backend<br/>immutable backend:#lt;sha#gt;"]:::gha
  BSMOKE["Container reachability smoke<br/>200 or EasyAuth 401/403"]:::gha
  MBUILD["MCP guarded ACR build<br/>immutable mcp:#lt;sha#gt;<br/>roll keeps min 1 replica"]:::gha
  MGAP["Current gap<br/>no independent MCP test job"]:::gap
  FBUILD["Node 20<br/>npm ci + Vitest gate<br/>TypeScript + production build"]:::gha
  FDEPLOY["Static Web Apps deploy<br/>deployment token"]:::gha
  FGAP["Remaining CI gate<br/>automated browser smoke<br/>and accessibility checks"]:::gap
  HCHECK["Customer Handoff Check<br/>check_customer_handoff.py<br/>handbook vs tools, routes, links"]:::gha
  subgraph SAFE["Dev-time safeguards: not deployed, not runtime"]
    direction TB
    PREFIX["Copilot prompt-prefix test<br/>persona + grounding stay first<br/>so prompt caching keeps hitting"]:::guard
    SYNTH["Synthetic board & zero-leakage gate<br/>SLC + Denver solve + export checks<br/>and repo-wide sanitization check"]:::guard
  end
  VERIFY["Nightly private-path verifier<br/>PNA + Private Endpoints + revisions<br/>SWA + private Redis probe"]:::guard
  APPROVAL["Current gap<br/>no documented protected<br/>production approval environment"]:::gap
  ACR["Premium ACR<br/>normally Disabled/Deny"]:::azure
  BE["private backend"]:::target
  MCP["private R-MCP"]:::target
  SWA["Static Web Apps"]:::target
  PRIVATE["Six private data planes<br/>ACR + Cosmos + Key Vault + Blob<br/>Foundry + Managed Redis"]:::azure

  DEV -->|"push"| GH
  GH -->|"backend change"| PYTEST
  PYTEST --> BBUILD
  BBUILD --> ACR
  ACR --> BROLL
  BROLL --> BE
  BE --> BSMOKE
  GH -->|"MCP change"| MBUILD
  MBUILD --> ACR
  ACR --> MCP
  MBUILD -.-> MGAP
  GH -->|"frontend change"| FBUILD
  FBUILD --> FDEPLOY
  FDEPLOY --> SWA
  FBUILD -.-> FGAP
  GH -->|"every push + pull request"| HCHECK
  PYTEST -.->|"includes"| SYNTH
  PYTEST -.->|"includes"| PREFIX
  GH --> OIDC
  OIDC --> BBUILD
  OIDC --> MBUILD
  OIDC --> VERIFY
  VERIFY --> PRIVATE
  VERIFY --> BE
  VERIFY --> MCP
  VERIFY --> SWA
  GH -.-> APPROVAL

  linkStyle default stroke:#64748b,stroke-width:2.1px,stroke-dasharray:8 6

  click GH archTooltip "Backend, MCP, and frontend deploy independently by changed path. The backend also rebuilds when the agent prompts or the two architecture-agent documents change, so both agents answer from current copies. A manual backend workflow dispatch can run both container paths. A separate Customer Handoff Check workflow runs on every push and pull request."
  click OIDC archTooltip "Backend, MCP, and verifier workflows share one federated Azure identity: Contributor on the pilot resource group, AcrPush on the registry, and Reader on the Foundry account so the verifier can read its public-access setting. The frontend still uses a Static Web Apps deployment token."
  click PYTEST archTooltip "A clean checkout runs backend tests with billable Maps calls disabled, verifying SLC and Denver synthetic boards, manual splits, exports, and Architecture Copilot grounding."
  click BBUILD archTooltip "The hosted ACR task needs a public registry window today. A trap restores public access Disabled and default action Deny."
  click BROLL archTooltip "The app deploys the full Git SHA image. CI also writes latest, but production identification and rollback should use immutable SHA or digest."
  click BSMOKE archTooltip "This proves reachability, not full function. Acceptance must also test the SWA path, a real board, readiness, exports, and copilot tools."
  click MBUILD archTooltip "MCP uses the same serialized ACR guard but does not currently wait on an MCP unit or integration test job. Its roll step passes --min-replicas 1, because a scaled-to-zero R-MCP made the first Copilot question after an idle spell wait for a cold start."
  click MGAP archTooltip "Add tool-schema, Dapr callback, and catalog contract tests as a required MCP deployment gate."
  click FBUILD archTooltip "The frontend workflow runs npm ci, npm test, then the TypeScript and Vite production build before deployment. A failing regression test stops the release."
  click HCHECK archTooltip "scripts/check_customer_handoff.py checks documented HTTP contract markers, local links, JSON examples, and the Architecture Copilot's grounding sections."
  click SYNTH archTooltip "test_core_and_sanitization.py verifies synthetic SLC and Denver order boards parse, solve, split stops, export Excel manifests, and pass repository sanitization checks."
  click PREFIX archTooltip "Keeps the Copilot's persona, grounding documents and output rules the same at the front of every turn, with the session id, the plan snapshot and the screen focus after them, so the model's prompt caching can reuse the start of each request."
  click FGAP archTooltip "Local browser checks cover password access, actual loading states, map requests, and diagrams. Automated browser and accessibility checks still need a CI gate."
  click VERIFY archTooltip "restore-pna.yml runs daily at 07:15 UTC, after the pilot subscription's overnight public-access policy, and on demand. It checks public access on the six data planes, Private Endpoint approval, backend and MCP revisions, and an anonymous session probe through SWA that reaches private Redis. It reports drift and never reopens a resource."
  click APPROVAL archTooltip "The repository does not document a protected GitHub production environment, named approver, CODEOWNERS rule, or branch-protection contract."
  click ACR archTooltip "Verify ACR public access Disabled and Deny after every build interruption or failed deployment."
  click PRIVATE archTooltip "All six Private Endpoint connections should remain Approved and public network access should remain Disabled outside controlled exceptions."
`;

const COMPONENTS: {
  layer: string;
  color: string;
  items: [string, string][];
}[] = [
  {
    layer: 'Dispatcher and orchestration',
    color: '#d52b1e',
    items: [
      ['React + TypeScript + Vite', 'Desktop dispatcher workspace with one glass look, hosted by Static Web Apps. It uploads current documents, sets SLC routing-day options, polls jobs, reviews route numbers and readiness, collapses the setup rail when needed, supports same-route stop reordering, records approved actions, and requests exports. Plan tools also hold the read-only "What would save a route?" check, the read-only Plan history, the read-only "Compare with Legacy Router" upload and "Take a store out", which leaves stores off a plan and re-solves the rest as a background job (POST /api/reoptimize/{session_id}/async). The Activity tab shows how many runs each DC made, week by week.'],
      ['Shared-password access', 'Server-held salted password hash, opaque revocable eight-hour sessions, HttpOnly cookies, login throttling, origin checks, and protected data/export endpoints. Static assets are still public; this is POC access, not enterprise SSO or user-level authorization.'],
      ['FastAPI', 'Owns parse, optimize, validate, relay, staffing, route mutations, acknowledgements, oversize approvals, explanations, comparisons, sensitivity, the read-only sweep, the plan-event log, the read-only activity counts, and exports.'],
      ['Background jobs', 'The first optimize, a re-optimize, a staffing re-plan, appended orders and the sweep each run on a dedicated thread and event loop that outlive the submit request (202 and a job id, polled at GET /api/optimize/jobs/{id}); a Copilot turn is a task on the request\'s event loop. Stop moves, validation, relay planning and acknowledgements answer in the request. Redis stores status, stage, heartbeat, progress, errors, and the completed response for an hour. It is not a durable queue: a job orphaned by a restart is reported failed and nothing resumes.'],
      ['Guided demo', 'The Demo tab drives the same controls a router uses on a 25-store demo board (GET /api/demo/board) without live traffic, so the cached truck matrix serves repeat runs. It falls back to a recorded plan (GET /api/demo/recorded, recorded offline on straight-line distances with the Thorough search) when a live run cannot finish, and it restores the user\'s plan on exit. It never accepts findings or posts answers.'],
      ['Changelog', 'The Changelog tab renders CHANGELOG.md, bundled into the site at build time: one version per release day or feature push, newest first. The header pill shows the top version, the footer its build, and neither calls the backend.'],
      ['Readiness and export lock', 'Backend code computes four outcomes. Driver schedules and the full dispatch package stay locked until release_ready.'],
    ],
  },
  {
    layer: 'Optimization and decision core',
    color: '#2a8a2a',
    items: [
      ['Typed workbook ingestion', 'Pandas, openpyxl, and Pydantic classify shapes, merge same-day boards, apply restrictions and schedules, preserve provenance, and surface unknown data.'],
      ['DC profile registry', 'dc_profiles.py defines SLC (52-DC, pilot) and Denver (05-DC, proof of concept): features, routing sessions, commodity overrides, equipment, rate card and assumptions. Parse rejects boards from another DC. Denver\'s profile also holds the rules Acme Denver answered in November: stores it does not deliver (held out of the plan with their freight counted in the notes), the far-route fill-split rule, the store pairs that never share a route, the departure policy and the 22-pallet bulkhead limit. It also holds the rule Acme Denver confirmed in fleet operating policy that GR50 cross-dock lines at a store with no other Grocery freight wait for the store\'s next Grocery delivery, so a run holds them out of the plan unless Plan setup plans them (crossdock_only.py; DEN-R25), a store on two routes at most and a second delivery of 20 minutes, and KEH and UTZ as Fresh. Salt Lake City\'s profile stops a run on a commodity code it does not know until a router names the group (commodity_groups.py; SLC-R58) and keeps a trailer\'s Frozen store as its last stop (frozen_last.py; SLC-R15). Denver\'s 53\' plans to 1,850 cube, which Acme Denver confirmed in fleet operating policy (the reference package holds it); a run may also plan it to another cube or weight in Plan setup, and a plan above 1,850 says how many of its routes pass it (truck_limits.py; DEN-R10).'],
      ['Denver reference package', 'A committed, derived reference from the regional DC reference package: store list with coordinates (no street addresses), Legacy Router delivery windows and the DC 05 dispatch sequence, with source file hashes.'],
      ['Azure Maps routing evidence', 'Sync Route Matrix supplies truck distance/time. Route Directions certifies final edges and interstate access. Production fails instead of releasing haversine estimates.'],
      ['Google OR-Tools', 'RoutingModel uses a shared pool for open co-mingling or compatible groups for store-list mode. Capacity, stop, window, equipment, and road constraints remain independent.'],
      ['Thorough search', 'The pilot backend sets SEARCH_EFFORT=thorough. A board is planned several times (eight at Salt Lake City, four at Denver: the standard search and seeded variations that nudge arc costs by up to 1%, in worker processes; the settings and the code call each of these a start), each run through the same passes, certification and validation on one distance matrix; each finished plan is rated with its relay legs priced and a violation counted as about one route, and the best is kept. The standard search is always a candidate, so the result cannot rate worse than Standard. As many searches run at once as there are CPUs (4 vCPU and 8 GiB), so the eight searches at Salt Lake City run as two waves. Local runs and tests default to Standard; fewer than two CPUs, or a second Thorough solve in a replica, runs Standard and says so on the plan; re-solves from the page repeat the plan\'s own search. The solver hands OR-Tools its time, cost, hours and load tables as matrices rather than Python callbacks (vrp_solver.py, _matrix_by_index), which takes a good part off every search\'s time and changes no plan.'],
      ['What would save a route?', 'A read-only Plan tools check, started by POST /api/sweep/{id}/async as a background job. It solves a copy of the plan\'s inputs on its own distance matrix once as they are and once per relaxed rule, each as one standard search, and ranks what helps. At SLC it tries one more direct-doubles driver or relay turn, areas sharing a set and store windows 60 minutes wider; at Denver, only the windows. It writes nothing: a saving is a question to ask Acme or a change to confirm with a re-optimize.'],
      ['Compare with Legacy Router', 'A read-only Plan tools panel for both DCs, started by POST /api/legacy-compare/{id} with the routing Legacy Router produced for the board, read in memory and not kept (5 MB a file): at SLC one Routed Order Summary (.xlsx), at Denver one file for each batch of the session (a routed CSV or a Routed Order Detail workbook, at most three; two files for one batch are refused). It returns routes and trailers by area, the loads that break a limit the pilot enforces (the audit that scripts/audit_legacy_router_limits.py also runs; a trailer written as a type and not lengths, such as R53, is shown as written), the stores each side splits, the loads that match a plan route store for store, a freight check, and both plans\' miles on one basis: each load priced as a shortest round trip from the DC on the plan\'s own road matrix. For Denver it adds how full each side\'s trucks are, both sides\' cost on one basis (tour_pricing.py: each route a shortest round trip at Denver\'s rate card, and a second figure in the order the file lists the stops), the same cost again on the stores both sides serve when one side has stores the other does not (such as stores with only GR50 cross-dock freight), the routes by round-trip length and a layover count. At SLC it also names the drivers the plan was made with (relay turns and direct-doubles drivers, each with its source) and, for a count that is still the best case, says to enter that day\'s drivers and re-plan, because Acme asked for a past day to be judged against the drivers it actually had. It never writes the plan, its matrix or the session, and is not an R-MCP tool.'],
      ['Retained mixing policies', 'Open pilot mode permits all commodities without list eligibility. Store-list mode preserves active-day eligibility and legacy bulkhead pairs. Run metadata records which policy was used.'],
      ['Deterministic operating passes', 'Python applies demand splitting, trailer sizing, corridor repair, cross-store bulkheads, doubles, retail breaks, wave slots, and cost math. A store may split across two single-trailer routes when that drops a load, and the split pass runs again once the doubles drivers are counted. At Denver each temperature group is planned twice, with large stores whole and with each offered in two pieces of whole order lines, and the plan with fewer stops that miss a window, then the lower cost, is kept; the Thorough search then keeps the cheapest plan, as Acme Denver said in fleet operating policy; a top-off step then tries each route as one to drop, placing its stores, whole or in pieces cut at any size, on the room other routes have left, on two routes at most a store, and keeping the change only when the solver re-plans every route that gained freight and the plan costs less with no more late stops, layover routes or violations; a second, wider look then starts again from the plan as it was before the first, offering a dropped route\'s freight to up to 80 nearby routes and letting it go to up to eight, with the proposals tried in seven seeded orders, and its cheapest plan replaces the first look\'s only when it costs more than a dollar less, so it never makes a plan dearer; a route carrying more than 22 Frozen pallets with other freight is re-planned as a Frozen-only trailer and the rest; after the solve a Denver route\'s second delivery to a store another route also serves is re-timed at 20 minutes and the plan re-priced (repeat_delivery.py; DEN-R12), and a Salt Lake City route whose Frozen store is not its trailer\'s last stop is reordered where the windows and hours allow (frozen_last_repair.py; SLC-R15). Mileage-only yard-pairing credits remain legacy-only.'],
      ['Manual route editing and warehouse over-cube sign-off', 'plan_editor.py centralizes deterministic manual plan edits across POST /api/move-stops/{id}, POST /api/plan-edits/{id}/trailer, POST /api/plan-edits/{id}/undo and POST /api/plan-edits/{id}/reset: moving whole stops, partial pallet or cube slices, or an entire route onto an existing truck or "__new__" spin-off route, coalescing split-store halves that land on the same truck, changing trailer configurations, recording warehouse-approved over-cube notes in the app\'s plan review history only (excluded from exported spreadsheets per ALL-R3) without overriding axle weight limits, and maintaining a 20-step session undo stack and engine-solve baseline snapshot.'],
      ['Lead and pup loads', 'trailer_loading.py gives every set of doubles a lead and a pup load under their own route numbers for WMS: whole stores first, keeping the lead heavier through every delivery, then one store on both trailers by whole commodity orders or part of a line, while never mixing store mail or Grocery Distributor on the same trailer as Frozen. Each set holds Acme\' weight split: at most 34,000 lb on the lead of a 40/40 or 40/28, 40,000 on a 45/45 and 41,000 on a 48/40, 48/28 or 53/28, with the rest on the pup; other sets keep a provisional share by length. A Sundries relay uses its two delivery tours.'],
      ['Customer per-minute costing', 'Drive minutes, non-drive minutes, and fixed overhead are itemized with saved rate-card provenance. SLC uses the confirmed Acme 2026-09-24 card: $3.20 driving, $1.84 non-driving, and $477 per trip. Each relay leg pays its own fixed charge and a pup route number adds none; the naive baseline reuses the session matrix and selected card. The Savings card measures against that baseline, a simple no-planning version of the same day (one round-trip truck per store at the same rates), not Legacy Router\'s plan or the previous plan; its "What is the naive baseline?" link explains it.'],
      ['Validator and freight contract', 'Checks freight reconciliation, delivery dates, capacity, windows, HOS, relays, equipment, roads, states, staffing, and finding audit. Open mixing is disclosed, not presented as thermal validation. Corridor repacking cannot add release-blocking check counts.'],
    ],
  },
  {
    layer: 'AI and tool boundary',
    color: '#d97706',
    items: [
      ['In-process Agent Framework', 'Both supported agents, the Routing Copilot and the Architecture agent, run inside FastAPI. A Copilot turn is a background job the page polls (POST /api/mcp/chat/async, one at a time per plan), so a what-if can outlast the front door\'s 45-second limit. The standalone agent definition is future migration material.'],
      ['GPT-6.1 Terra', 'The approved model, live behind both agents in production configuration, interprets questions and selects approved tools. GPT-6 Luna, then GPT-5.6 Terra, are the approved rollbacks, and a switch or rollback is an environment change, not an image build. It does not create routes, change finding severity, or grant release readiness.'],
      ['Architecture agent', 'A tool-less agent on this page. It answers from the Architecture & Engineering Handbook, the production handoff and live runtime facts, labels Today, Production plan and Open, and is rate-limited per visitor.'],
      ['R-MCP with 16 tools', 'Four solve/release, four analysis, six state/export, and two optional Cosmos history tools. By default (R_MCP_INPROCESS=true), FastAPI invokes the registered FastMCP ASGI app directly in-process with zero network hairpin, while R-MCP also keeps one warm container replica (at most two) as the standalone fallback. Optimize, reoptimize and update_staffing start the backend\'s job routes and poll them for up to 105 seconds.'],
      ['Dapr-protected callbacks', 'When R-MCP runs out-of-process, mutations reach FastAPI through Dapr mTLS and INTERNAL_API_KEY over the internal Container Apps path; in-process mode dispatches directly to the FastAPI ASGI app with the same internal key.'],
    ],
  },
  {
    layer: 'State, data, and telemetry',
    color: '#0e7490',
    items: [
      ['Azure Managed Redis Balanced B0', 'Private Endpoint and TLS, with no pilot HA. Holds access and routing sessions, jobs, routing caches, the Maps transaction counter, and each plan\'s event log in separate namespaces.'],
      ['In-memory resilience fallback', 'Routing state can degrade to replica-local state and recover. Access sessions do not use that fallback when Redis is configured; unavailable authentication storage fails closed. The plan-event log falls back the same way for any call where Redis fails, and those events stay in that replica and are not merged back.'],
      ['Cosmos DB', 'Optional optimization history, a best-effort mirror of the plan-event log (the optimization_runs container, doc_type plan_event) and two MCP reads. It is not an authoritative dispatched or executed routing feed.'],
      ['Plan-event log and Plan history', 'Each step that shapes a plan (the first solve, a re-solve or what-if, a router edit, a staffing save, appended orders, an over-rating approval, an accepted finding, an export) appends an event: a sentence, the plan\'s routes, miles, cost, violations and release status afterwards, and ids, counts and option values only, with no order line, typed text or credential. It is a Redis list beside the session (newest 500, 24-hour life), mirrored best-effort to Cosmos, and recording never changes a response. GET /api/sessions/{id}/events reads it oldest first; the read-only Plan history panel in Plan tools shows it newest first and reads it again whenever the plan changes. R-MCP has no tool for it, so the Copilot cannot read it.'],
      ['Activity tab and run origin', 'GET /api/activity counts, for Salt Lake City and Denver, the runs each team started, week by week (Monday to Sunday, Mountain Time), from the plan-event log (the Redis lists and the Cosmos optimization_runs mirror, up to 20,000 events) and the count of answers on the Questions tab. A run is a plan\'s first solve; exports, boards (delivery days) and re-solves are counted too. It is read-only, spends no Azure Maps transaction and sits behind the site gate. Every session is stamped team, engineering or demo when it is created (by /api/parse, /api/optimize and /api/optimize-from-samples) and each event carries the DC, the origin and the delivery dates; only team runs count unless include_hidden is set. The Demo tab\'s board is recognised by its checksum, and a browser opened with ?origin=engineering and scripts that send the X-Run-Origin header are engineering. The header is a courtesy, not access control: the site has one shared password and no per-user identity. Counting starts November 3, the first full day after the stamp went live in fleet operating policy; earlier runs carry no mark, so earlier weeks show answers only and the week of November 2 is partial. A history that cannot be read answers 503 and is never shown as a quiet week, and a read that came back full is flagged events_complete: false.'],
      ['Questions answers and feedback', 'Cosmos container question_responses, partitioned by question id; a local JSON-lines file in development. Answers are appended, exported as CSV or JSON, and reviewed by the Microsoft team.'],
      ['Question attachments', 'Screenshots and documents are checked by content, stored in the private question-attachments blob container with the backend managed identity, and served back with fixed content types.'],
      ['Application Insights + Log Analytics', 'Telemetry is initialized, but customer production still needs agreed correlation, SLOs, dashboards, alerts, retention, and on-call ownership.'],
    ],
  },
  {
    layer: 'Azure platform and delivery',
    color: '#4a90e2',
    items: [
      ['Private Container Apps', 'Backend and R-MCP share a VNet-injected environment. The app uses SWA linked-backend ingress, internal MCP DNS, EasyAuth, and Dapr callbacks. The backend runs 1 to 3 replicas of 4 vCPU and 8 GiB, because the Thorough search needs the cores; R-MCP runs 1 to 2 replicas of 0.5 vCPU and 1 GiB, one always warm.'],
      ['Six private data planes', 'ACR, Cosmos, Key Vault, Blob, Foundry, and Managed Redis have Private Endpoints and public network access Disabled. The pilot subscription\'s overnight policy disables public access anyway, so every new data resource must be private from creation.'],
      ['Identity and runtime secrets', 'Foundry and Cosmos use managed identity. The live Maps key is a Container App secret reference; private-cutover.bicep still needs reconciliation.'],
      ['Current IaC boundary', 'private-cutover.bicep is the additive live-pilot template. main.bicep is the legacy public footprint. Neither is turnkey customer production IaC.'],
      ['GitHub Actions', 'Backend pytest and frontend Vitest gate their respective builds. ACR uses OIDC and a guarded public window, and a nightly read-only verifier checks the private posture. A Customer Handoff Check workflow runs on every push and pull request, and the MCP roll step keeps one replica (--min-replicas 1). Independent MCP tests, automated browser checks, and production approval remain gaps.'],
      ['Dev-time safeguards, not runtime', 'Synthetic SLC and Denver board tests, prompt-prefix stability checks, and architecture-grounding validation guard planner and prompt changes in CI without running in the deployed request path.'],
    ],
  },
];

const READINESS = [
  ['action_required', 'Unacknowledged violations remain. The plan is a draft and dispatch exports stay locked.'],
  ['confirmation_required', 'The plan uses provisional relay capacity. Dispatch must enter or confirm actual turns.'],
  ['relay_artifacts_required', 'Actual turns exist, but per-driver relay legs have not been materialized.'],
  ['release_ready', 'No unresolved release blockers remain. Backend dispatch exports unlock, subject to human authorization.'],
] as const;

const CURRENT_CAVEATS: [string, string][] = [
  ['Release boundary', 'This page describes the v1.0 reference architecture for Agentic Fleet Routing: multi-stop cold-chain optimization across two regional distribution centers (Intermountain SLC 52-DC with LCV doubles and relay hubs, and Rocky Mountain Denver 05-DC with multi-batch sessions, nose-load bulkheads, curfews, and dedicated morning 26\' Express routes), deterministic validation, sub-second manual route editing, in-process 16-tool FastMCP integration, and Azure OpenAI Agent Framework copilots. Frontend, backend, and R-MCP deploy independently, and model selection is controlled via environment configuration.'],
  ['Two regional DC profiles', 'Salt Lake City (52-DC) models an Intermountain regional hub with LCV doubles (40+40, 45+45, 48+28, 53+28), Boise Valley and Montana relay hubs, Frozen-last stop ordering, and optional store-list co-mingling. Denver (05-DC) models a Rocky Mountain hub with five wave-based sessions (Grocery, Grocery + Frozen, Frozen, Fresh, Fresh + Frozen), 53\' singles (1,850-cube cap, dry/reefer/multi-temp fleet pools), 22:00–06:00 store curfews, and dedicated 08:00 26\' Acme Express routes.'],
  ['Synthetic sample boards and Guided Demo', 'Out of the box, the repository ships five synthetic Excel order boards across SLC and Denver plus a pre-recorded Guided Demo snapshot so teams can explore solving, manual pallet/cube splitting, staffing what-ifs, and Copilot interactions immediately without proprietary customer data.'],
  ['Cost assumptions', 'Driving and non-driving minutes do not overlap. The model uses truck drive time and the configured store-service allowance (30 minutes per SLC stop, 60 minutes per Denver delivery, 20 minutes for a repeat delivery); it does not invent warehouse loading or detention time.'],
  ['Reference implementation, not unattended production', 'Customer-specific SSO/Entra RBAC, WMS/TMS consumer contracts, live telematics feeds, and formal UAT acceptance criteria must be wired for each enterprise deployment.'],
  ['Thorough search runs one at a time per replica', 'The four searches of a wave run side by side across worker processes on 4 vCPU / 8 GiB replicas (eight starts in two waves at Salt Lake City, four starts at Denver), and one Thorough solve runs at a time per replica; concurrent solves on the same replica fall back to Standard search and disclose that on the plan.'],
  ['The sweep is a list of sensitivity checks, not applied changes', 'Each check of "What would save a route?" is a read-only Standard solve of a copy of the plan\'s inputs with one constraint relaxed at a time (POST /api/sweep/{id}/async). Manual route edits are not carried into the checks, and nothing in the active plan changes unless the router chooses to re-optimize.'],
  ['The plan-event log is a session history, not an enterprise audit ledger', 'GET /api/sessions/{id}/events records each step that shaped a plan (routes, miles, cost, violations, readiness) in Redis with optional best-effort mirroring to Cosmos DB so Plan history can display how the plan evolved.'],
  ['Best-case staffing is a baseline template', 'Without an uploaded Driver Schedule, SLC starts from a configurable regional driver-resource template (relay turns and area doubles drivers by weekday and commodity) so routers can test capacity before entering actual daily shift counts in Daily Staffing.'],
  ['Areas sharing a set are an opt-in router choice', 'By default, a set of doubles draws stores and a driver from a single operating area. A router can explicitly pool two or more areas in Daily Staffing (PUT /api/staffing/{id} with direct_doubles_shared_areas) to evaluate cross-area consolidation.'],
  ['Layover after final delivery', 'Direct routes whose return leg exceeds 11h driving / 14h duty may lay over after completing all store deliveries (LAYOVER_AFTER_DELIVERY_ALLOWED). A post-solve check weighs an estimated $200 layover allowance and re-plans a route to return same-day when cheaper, while preserving configured always-layover mountain/long-haul stores at Denver.'],
  ['Customer production IaC', 'The infra/ Bicep templates demonstrate VNet-injected Container Apps, Static Web Apps, Managed Redis, Cosmos DB, Key Vault, and Foundry private endpoints; enterprise rollouts should adapt naming, regions, and CI/CD approval gates to their landing zone.'],
];

function AskAbout({ title, onAsk }: { title: string; onAsk: (title: string) => void }) {
  return (
    <button type="button" className="arch-ask" onClick={() => onAsk(title)}
      aria-label={`Ask the architecture agent about ${title}`}>
      <Sparkles size={13} aria-hidden /> Ask about this
    </button>
  );
}

export default function ArchitecturePage() {
  const [agentRequest, setAgentRequest] = useState<ArchitectureAgentRequest | null>(null);
  const ask = (title: string) => setAgentRequest(current => ({
    id: (current?.id ?? 0) + 1,
    question: `Explain the "${title}" section: what it shows today, and what changes in production.`,
    focus: title,
  }));

  const pageRef = useRef<HTMLDivElement>(null);
  const acme = isAcmeMode();
  useLayoutEffect(() => {
    scrubContainerDom(pageRef.current, acme);
  });

  return (
    <div ref={pageRef} className="page arch-page">
      <header className="page-hero">
        <h1>How it works</h1>
        <p>
          Current source architecture for the Salt Lake City routing pilot and the Denver DC 05
          proof of concept: password-protected operations, DC profiles, explicit commodity-mixing
          policy, customer minute rates, truck-routing evidence, and dispatcher-controlled release.
          Use <strong>Ask about this</strong> on any section, or open the architecture agent, to ask
          how it works today and what changes in production.
        </p>
      </header>

      <section className="diagram-card exec-overview">
        <div className="section-head">
          <h2>Executive overview</h2>
          <AskAbout title="Executive overview" onAsk={ask} />
        </div>
        <p className="diagram-sub">
          A deterministic pipeline turns one delivery day's operating documents
          into an explicit routing scenario and reviewed plan. Azure Maps measures
          truck travel, OR-Tools builds routes (the pilot plans each board several times, each a little differently, eight at Salt Lake City and four at Denver, and keeps the
          best), Python applies operating policy, and backend code decides
          readiness. GPT-6.1 Terra explains results and selects approved tools;
          it does not decide the route or release.
        </p>
        <div className="exec-stats">
          <div className="exec-stat"><span className="exec-stat__num">4</span><span className="exec-stat__lbl">document classes<br/><em>orders | reference | restrictions | schedule</em></span></div>
          <div className="exec-stat"><span className="exec-stat__num">16</span><span className="exec-stat__lbl">R-MCP tools<br/><em>solve | analyze | edit | history</em></span></div>
          <div className="exec-stat"><span className="exec-stat__num">4</span><span className="exec-stat__lbl">readiness outcomes<br/><em>draft states to release ready</em></span></div>
        </div>
        <ol className="exec-steps">
          <li><strong>Ingest.</strong> Classify workbook shapes, merge and deduplicate same-day boards, then record order scope, delivery dates, schedule source, rejected freight, assumptions, and warnings in one scenario contract.</li>
          <li><strong>Route.</strong> Reserve Maps usage, reuse valid cache or build a strict truck matrix, apply the saved mixing policy, shape demand, and solve with OR-Tools several times, each a little differently (the Thorough search: eight at Salt Lake City, four at Denver), keeping the best plan.</li>
          <li><strong>Operationalize.</strong> Apply equipment, corridor, doubles, yard, wave, and cost rules, then certify final truck edges. Open mixing never substitutes for physical loading review.</li>
          <li><strong>Decide readiness.</strong> Reconcile the complete scenario, run safety and operating checks, and compute one of four backend outcomes.</li>
          <li><strong>Review and release.</strong> Dispatch resolves findings and confirms real staffing and relay artifacts. Only <code>release_ready</code> unlocks dispatch output. Plan tools add a read-only check, &ldquo;What would save a route?&rdquo;, and a Plan history of how the plan came to be; neither changes the plan.</li>
        </ol>
        <p><strong>Human-in-the-loop boundary.</strong> A router may adjust the plan or accept a specific finding with a required reason and timestamp. The finding remains visible, and the model cannot bypass readiness or export locks.</p>
      </section>

      <section className="diagram-card">
        <div className="section-head">
          <h2>Current system topology</h2>
          <AskAbout title="Current system topology" onAsk={ask} />
        </div>
        <p className="diagram-sub">The supported browser path enters through Static Web Apps. Hover each node for the current implementation and pilot boundary.</p>
        <MermaidDiagram id="current-system-diagram" chart={acme ? scrubBrandText(SYSTEM_DIAGRAM, true) : SYSTEM_DIAGRAM} wrapperClass="mermaid-host-animated" />
        <div className="legend">
          <span><i style={{ background: '#fdf2f1', borderColor: '#d52b1e' }} />Public edge</span>
          <span><i style={{ background: '#fef9e6', borderColor: '#a86c00' }} />Application runtime</span>
          <span><i style={{ background: '#e6f4ea', borderColor: '#2a8a2a' }} />Deterministic core</span>
          <span><i style={{ background: '#fff4e6', borderColor: '#d97706' }} />AI orchestration</span>
          <span><i style={{ background: '#f0e6ff', borderColor: '#6c3fb5' }} />MCP and Dapr</span>
          <span><i style={{ background: '#eef5fc', borderColor: '#4a90e2' }} />Azure service</span>
          <span><i style={{ background: '#e8f4f8', borderColor: '#0e7490' }} />State and data</span>
        </div>
      </section>

      <section className="diagram-card">
        <div className="section-head">
          <h2>DC profiles and routing sessions</h2>
          <AskAbout title="DC profiles and routing sessions" onAsk={ask} />
        </div>
        <p className="diagram-sub">One registry drives both DCs. The DC picker sends the profile with the upload; Denver boards pass through board normalization and the session planner, then share the same solver, validator and readiness contract as SLC.</p>
        <MermaidDiagram id="dc-profile-flow" chart={acme ? scrubBrandText(DC_PROFILE_FLOW, true) : DC_PROFILE_FLOW} wrapperClass="mermaid-host-animated" initialZoom={0.85} />
      </section>

      <section className="diagram-card">
        <div className="section-head">
          <h2>Animated order-board decision flow</h2>
          <AskAbout title="Animated order-board decision flow" onAsk={ask} />
        </div>
        <p className="diagram-sub">Follow a board from upload through scenario preflight, the shared optimization pipeline, Azure Maps, OR-Tools, operating passes, certification, validation, the Thorough search&apos;s choice of the best plan, human review, the read-only sweep, and release outcomes.</p>
        <MermaidDiagram id="order-board-flow" chart={acme ? scrubBrandText(ORDER_BOARD_FLOW, true) : ORDER_BOARD_FLOW} wrapperClass="mermaid-host-animated" initialZoom={0.6} />
      </section>

      <section className="diagram-card">
        <div className="section-head">
          <h2>Animated copilot and tool flow</h2>
          <AskAbout title="Animated copilot and tool flow" onAsk={ask} />
        </div>
        <p className="diagram-sub">The model selects a registered tool; R-MCP and Dapr call deterministic backend code; the model then explains the typed result. Route and release decisions never move into the model.</p>
        <MermaidDiagram id="mcp-tool-flow" chart={acme ? scrubBrandText(MCP_TOOL_FLOW, true) : MCP_TOOL_FLOW} wrapperClass="mermaid-host-animated" />
      </section>

      <section className="diagram-card">
        <div className="section-head">
          <h2>Questions, feedback and the architecture agent</h2>
          <AskAbout title="Questions, feedback and the architecture agent" onAsk={ask} />
        </div>
        <p className="diagram-sub">Customer answers, general feedback and attachments are stored behind site access; the architecture agent answers from a grounding record built from the handbook, the production handoff and the running backend.</p>
        <MermaidDiagram id="questions-agent-flow" chart={acme ? scrubBrandText(QUESTIONS_AGENT_FLOW, true) : QUESTIONS_AGENT_FLOW} wrapperClass="mermaid-host-animated" />
      </section>

      <section className="diagram-card">
        <div className="section-head">
          <h2>Current CI/CD and verification</h2>
          <AskAbout title="Current CI/CD and verification" onAsk={ask} />
        </div>
        <p className="diagram-sub">The actual workflows are shown with their guarded ACR window, the nightly private-path verifier, the handbook check, and the test and approval gaps that remain before customer production. Dev-time safeguards that never run in the deployed system are grouped apart.</p>
        <MermaidDiagram id="current-cicd-diagram" chart={acme ? scrubBrandText(CICD_DIAGRAM, true) : CICD_DIAGRAM} wrapperClass="mermaid-host-animated" />
      </section>

      <section className="components">
        <div className="section-head">
          <h2>Current component inventory</h2>
          <AskAbout title="Current component inventory" onAsk={ask} />
        </div>
        {COMPONENTS.map((group) => (
          <div key={group.layer} className="component-group">
            <h3 style={{ borderColor: group.color, color: `color-mix(in srgb, ${group.color} 66%, #0f172a)` }}>{group.layer}</h3>
            <div className="component-grid">
              {group.items.map(([name, description]) => (
                <div key={name} className="component-card"><div className="component-name">{name}</div><div className="component-desc">{description}</div></div>
              ))}
            </div>
          </div>
        ))}
      </section>

      <section className="components">
        <div className="section-head">
          <h2>Readiness outcomes</h2>
          <AskAbout title="Readiness outcomes" onAsk={ask} />
        </div>
        <p className="diagram-sub">These statuses come from <code>assess_plan_readiness</code> in the backend route model, not from the copilot.</p>
        <div className="component-grid">
          {READINESS.map(([status, description]) => (
            <div key={status} className="component-card"><div className="component-name"><code>{status}</code></div><div className="component-desc">{description}</div></div>
          ))}
        </div>
      </section>

      <section className="components">
        <div className="section-head">
          <h2>Current caveats and production boundaries</h2>
          <AskAbout title="Current caveats and production boundaries" onAsk={ask} />
        </div>
        <p className="diagram-sub">Pilot assumptions are included here so they cannot be mistaken for customer production capability.</p>
        <div className="component-grid">
          {CURRENT_CAVEATS.map(([name, description]) => (
            <div key={name} className="component-card"><div className="component-name">{name}</div><div className="component-desc">{description}</div></div>
          ))}
        </div>
      </section>
      <ArchitectureAgent request={agentRequest} />
    </div>
  );
}