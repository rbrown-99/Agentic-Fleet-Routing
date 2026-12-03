# Wiring the MCP server into the Foundry agent

The agent lives in Foundry resource `fleet-foundry-account`, project `AgenticFleetRouting`, agent `AgenticFleetRoutingCopilot`.

The MCP server is deployed at:

```
https://fleetrouting-mcp.purplecliff-a99ba37e.westus2.azurecontainerapps.io/mcp
```

It exposes 16 tools wrapping the routing backend, live-plan editors, staffing,
relays, exports, and optional Cosmos read helpers. New plans require a
`session_id` created from current operating documents uploaded through the UI.

## Option 1 — Portal (recommended, no auth juggling)

1. Open https://ai.azure.com/nextgen/r/gnCTC0lmRL2vAZ7x0RgaUQ,RBE-Foundry-RG,,fleet-foundry-account,AgenticFleetRouting/home
2. Open the `AgenticFleetRoutingCopilot` agent.
3. In **Tools / Actions**, add **MCP server**:
   - **Server label**: `agentic-fleet-routing-mcp`
   - **Server URL**: `https://fleetrouting-mcp.purplecliff-a99ba37e.westus2.azurecontainerapps.io/mcp`
   - **Authentication**: None (the container app currently has no auth — see hardening below)
   - **Approval**: Never (it's a read/optimization tool)
4. Save the agent.

## Option 2 — CLI

Use the Foundry MCP tooling once you're signed in as `admin@MngEnvMCAP999871.onmicrosoft.com` in the Azure extension auth context:

1. Run `python agent/sync_definition.py --check`. If it reports drift, run `python agent/sync_definition.py`, review the definition diff, then repeat `--check`.
2. Run `azure_auth-set_auth_context` → `wizard` and pick the `admin@MngEnvMCAP999871.onmicrosoft.com` account / `MCAPS-Ryan-Brown-External` subscription.
3. Then run `mcp_foundry_mcp_agent_update` with the `agentDefinition` from `agent/agent_definition.json`.

## Hardening (later)

The MCP container app is currently unauthenticated. To lock it down:
- Add API key auth via Container Apps ingress restrictions or an APIM front door, then put the key in Key Vault and reference it in the Foundry connection.
- Or front it with an Entra ID-protected Container App (`enableSystemAssigned`, app role check in middleware).
