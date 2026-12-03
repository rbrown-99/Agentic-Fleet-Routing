# Production Readiness & Architecture Guide

# 2. Reference Footprint Summary
The reference deployment runs FastAPI + OR-Tools + Microsoft Agent Framework on Azure Container Apps (4 vCPU / 8 GiB recommended for parallel multi-start Thorough search), paired with an Azure Static Web App frontend, Azure Maps Gen2, Azure OpenAI, and optional Redis / Cosmos DB / Blob Storage persistence.

# 4. Target Production Topology
For enterprise production Rollouts, deploy the Container Apps Environment into a spoke VNet peered with corporate ExpressRoute/VPN, place all state stores behind Private Link, front external ingress with Azure Front Door + WAF or Entra ID App Proxy, and replace the shared demo password gate with Microsoft Entra ID OIDC role-based access control.

# 5. Security and Identity Hardening
Use User-Assigned Managed Identities with least-privilege RBAC (`Cognitive Services OpenAI User`, `Cosmos DB Built-in Data Contributor`, `Storage Blob Data Contributor`) and disable local key authentication where supported by policy. Keep `INTERNAL_API_KEY` rotated in Key Vault when running R-MCP as a separate container.

# 9. High Availability and State Durability
Configure `REDIS_URL` (Azure Managed Redis with zone redundancy) so optimization sessions, async job status, undo stacks, and 7-day road matrices survive container restarts and scale across multiple backend replicas. Configure `COSMOS_ENDPOINT` for durable audit logs of plan events and onboarding rule responses.

# 11. Solver Scaling and Performance Tuning
`SEARCH_EFFORT=thorough` runs `SEARCH_STARTS` diverse OR-Tools Guided Local Search trajectories in a process pool and keeps the lowest-cost valid plan. Size container CPU cores to match `SEARCH_STARTS` (e.g., 4 vCPU for 4 starts) so trajectories execute concurrently without CPU throttling.

# 12. Inbound ERP / WMS Automation
Replace manual `.xlsx` uploads in unattended waves with an Azure Functions or Service Bus intake worker that transforms WMS wave snapshots into `/api/parse` + `/api/optimize/async` jobs and notifies dispatchers when draft plans are ready for review.

# 13. Outbound TMS / Telematics Publication
Subscribe downstream TMS, yard management (YMS), and driver telematics pipelines to approved `/api/runs/{sid}/manifest.json` payloads emitted upon dispatcher sign-off, preserving human-in-the-loop approval for any acknowledged warnings.

# 17. Cost Management and Guardrails
Deploy `infra/cost-guardrails.bicep` action-group budget alerts, keep the 7-day Redis route-matrix cache enabled, and pin `AZURE_OPENAI_APPROVED_DEPLOYMENTS` so chat endpoints only invoke evaluated model deployments.

# 18. Operational Runbooks and Rollback
Tag container images immutably by Git commit SHA (`backend:<sha>`, `mcp:<sha>`), verify `/healthz` dependency probes on rollout, and retain prior Container App revisions for single-command traffic rollback.

# 22. Production Acceptance Checklist
Before moving from pilot shadow runs to live dispatch: (1) validate store coordinates, curfews, and trailer length caps against fleet safety records; (2) verify DOT/FMCSA Hours-of-Service parameters with legal/compliance teams; (3) enable Entra ID SSO; and (4) complete parallel shadow-routing sign-off with dispatch leads.
