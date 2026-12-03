# Changelog

Release notes for **Agentic Fleet Routing**, newest first.

## v1.0 (2026-12-02)

**Theme:** Initial public reference release of Agentic Fleet Routing — combining OR-Tools multi-stop cold-chain vehicle routing, Azure Maps commercial truck matrices, deterministic manual route editing, and a Microsoft Agent Framework + FastMCP Copilot workspace.

### Highlights
- [Routing Rules] **Multi-profile cold-chain VRP optimization** with OR-Tools Guided Local Search, stop-count cube degradation charts, multi-temp bulkhead segregation, LCV doubles (`45+45`, `48+28`, `40+40`), hub-and-spoke relay turns, HOS validation, and post-solve trailer right-sizing.
- [Copilot] **In-process Microsoft Agent Framework + 16 FastMCP routing tools** (`optimize`, `reoptimize`, `validate`, `explain`, `move_stops`, `delay_impact`, `plan_relays`, `sensitivity_lcv`, `compare`, and more) backed by Azure OpenAI Responses API.
- [Manual Edits] **Sub-second deterministic manual route editor** supporting drag-and-drop stop moves, partial stop splits by pallet count or cube, `+ New route` spin-offs, whole-route merges, trailer equipment swaps, warehouse over-cube sign-off, and 20-step Undo / Reset.
- [Workspace] **Self-running Guided Demo + 5 built-in synthetic order boards** across Salt Lake City (`52-DC`) and Denver (`05-DC`) hubs so presenters and engineers can explore live solves, recorded walkthroughs, and downloadable `.xlsx` templates immediately.

### Changes
- [Reports] Added branded Excel Dispatch Manifests, Routed Order Summaries, Exceptions workbooks, Driver Sheet PDFs, and schema-versioned WMS/TMS JSON manifests.
- [Workspace] Added interactive Architecture reference page with Mermaid topology flows and grounded Architecture Copilot.

### Deployed
- 2026-12-02: Reference template v1.0 verified across backend pytest, frontend Vitest, Vite production bundle, and synthetic multi-DC order boards.
