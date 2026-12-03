# Azure Infrastructure (Bicep)

This folder contains parameterized Azure Bicep templates for deploying **Agentic Fleet Routing**:

- `main.bicep` — Standard Azure footprint: Log Analytics, Application Insights, Azure Container Registry, Azure Container Apps Environment (`backend` + `mcp`), Azure Static Web App, Azure Maps Gen2 (`G2`), Cosmos DB, Storage Account, and Key Vault.
- `private-cutover.bicep` — Private-network VNet-injected Container Apps + Private Endpoints + Private DNS topology with Azure Managed Redis.
- `cost-guardrails.bicep` — Subscription/resource-group budget alerts and Azure Maps rate limits.

See [`../docs/architecture-handbook.md`](../docs/architecture-handbook.md) and [`../docs/production-readiness.md`](../docs/production-readiness.md) for deployment sequences, RBAC role assignments, and environment variable configuration.

## Example Build & Rollout

```bash
# Build backend and MCP images from the repository root
az acr build --registry <yourAcrName> --image backend:v1.0 --file backend/Dockerfile .
az acr build --registry <yourAcrName> --image mcp:v1.0 --file mcp-server/Dockerfile .
```
