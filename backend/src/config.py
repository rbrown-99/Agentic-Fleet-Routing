"""Runtime config from environment."""
from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", ".env.local"), extra="ignore")

    site_auth_enabled: bool = True
    site_password_hash: SecretStr = SecretStr("")
    site_cookie_secure: bool = True

    azure_maps_key: str | None = None
    # When True (default), the routing pipeline REQUIRES real Azure Maps
    # truck-routed distances and fails loudly (HTTP 503) rather than silently
    # falling back to the haversine approximation. Set REQUIRE_AZURE_MAPS=false
    # to allow the offline fallback (e.g. local dev with no key).
    require_azure_maps: bool = True
    solver_seconds: int = 15
    # Thorough search (the board planned several times, each a little differently, the best plan kept) is the deployed default and
    # needs about one CPU per extra start; local runs and tests default to Standard.
    # A request may override it with the search_effort form field. The blocking re-solve routes (re-optimize, a
    # staffing re-plan, appended orders) run Standard unless they send one; their /async job routes repeat the plan's.
    search_effort: str = "standard"
    search_starts: int = 4
    # The Denver far-route top-off pass (solver/far_route_topoff.py) drops a truck by splitting stores
    # between nearby routes. FAR_ROUTE_TOP_OFF=false leaves every plan as the passes before it made it.
    far_route_top_off: bool = True
    cors_origins: str = "http://localhost:5173,http://localhost:4173"
    sample_data_dir: str = "../sample_data"

    # Cosmos DB (optional — backend works without it for local dev)
    cosmos_endpoint: str | None = None
    cosmos_database: str = "routing"
    # Open Questions answers. With Cosmos configured they are stored in this
    # container (partition key /question_id); otherwise in a local JSON-lines
    # file for development. A configured-but-unreachable Cosmos fails loudly.
    cosmos_question_responses_container: str = "question_responses"
    open_question_responses_path: str = ".data/open-question-responses.jsonl"
    # Screenshots and documents attached to those answers. Blob Storage (managed
    # identity) when the account URL is set; a local folder when neither Cosmos
    # nor this is set. Cosmos without a blob account disables attachments
    # rather than writing them to ephemeral container disk.
    question_attachments_account_url: str = ""
    question_attachments_container: str = "question-attachments"
    open_question_attachments_dir: str = ".data/open-question-attachments"
    # Architecture agent grounding: repository docs resolved relative to the
    # backend working directory (the image copies them to /docs).
    architecture_docs_dir: str = "../docs"

    # Session store. When set, sessions live in Redis (shared across Container
    # Apps replicas + survive restarts) instead of in-process memory. Format:
    # rediss://:<password>@<host>:6380/0 (Azure Cache for Redis uses TLS/6380).
    # Unset → in-memory single-process store (fine for local dev / 1 replica).
    redis_url: str | None = None

    # Azure OpenAI / Foundry — the LLM-backed agent path for /api/mcp/chat.
    # Endpoint is the AI Services account's OpenAI surface, e.g.
    # https://fleet-foundry-account.cognitiveservices.azure.com (no trailing slash).
    # Deployment is the alias inside that account (e.g. gpt-6.1-terra).
    # If api_key is unset the client falls back to DefaultAzureCredential
    # (Container App managed identity → Cognitive Services OpenAI User role).
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: str | None = None
    azure_openai_deployment: str = "gpt-6.1-terra"
    # Deployments the chat agents may run on (comma-separated). Anything else
    # fails loudly rather than silently using an unevaluated model; add a model
    # only after its persona evaluation passes. GPT-6.1 Terra matched GPT-6 Luna
    # on the 2026-10-27 comparison and answered about a quarter faster; GPT-6
    # Luna stays approved as the first rollback, then GPT-5.6 Terra.
    azure_openai_approved_deployments: str = "gpt-6.1-terra,gpt-6-luna,gpt-5.6-terra"
    # The fleet-foundry-account AIServices account rejects dated api-version
    # pins like 2025-04-01-preview or 2026-03-01-preview with
    # "API version not supported", but accepts the rolling alias "preview".
    # The agent_framework SDK uses the /responses endpoint which requires
    # whatever this Foundry account internally exposes for it. Verified
    # against gpt-5.6-terra, gpt-6-luna and gpt-6.1-terra.
    azure_openai_api_version: str = "preview"

    # Chat is intentionally strict: an approved deployment or an explicit failure.
    # Kept as a setting for deployment compatibility, but the chat endpoints
    # no longer route to the legacy regex responder.
    mcp_chat_mode: str = "agent"

    # Locations of the agent's persona + grounding corpus. Resolved relative
    # to the repo root (the backend's working dir is `backend/`, so we step
    # up one level to find `agent/`).
    agent_system_prompt_path: str = "../agent/prompts/system_prompt.md"
    agent_grounding_dir: str = "../agent/grounding"

    # Optional per-MCP-server auth. Used when the upstream MCP server enforces
    # application-level auth. Leave unset for unauthenticated servers.
    # By default ``r_mcp_inprocess=True`` executes the 16 R-MCP tools directly
    # inside the backend process via ASGITransport, avoiding the Backend ->
    # R-MCP -> Backend HTTP hairpin and per-turn MCP tools/list handshake. Set
    # ``R_MCP_INPROCESS=false`` to route over Streamable HTTP to ``r_mcp_url``.
    r_mcp_inprocess: bool = True
    mcp_server_dir: str = "../mcp-server/src"
    r_mcp_url: str | None = None
    r_mcp_auth_header: str | None = None
    r_mcp_auth_header_name: str | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()
