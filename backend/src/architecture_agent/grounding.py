"""What the Architecture page agent is allowed to know.

The agent answers only from this record:

* the Architecture & Engineering Handbook (``docs/architecture-handbook.md``, sections 1-12),
* selected sections of the production handoff
  (``docs/production-readiness.md``): current footprint,
  target production architecture, security, reliability, integrations,
  productionization plan and acceptance gates,
* live facts produced by the backend that answers the request (HTTP surface,
  DC profiles, storage, model and safety settings), and
* a map of the Architecture page sections.

Docs are read from ``settings.architecture_docs_dir`` (the container image copies
them to ``/docs``). Anything that looks like an Azure id, key or token is
redacted, and known individuals' names become their organization, before the
text reaches the model.
"""
from __future__ import annotations

import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import settings
from ..privacy import neutralize_names

BACKEND_DIR = Path(__file__).resolve().parents[2]

HANDBOOK = "architecture-handbook.md"
PRODUCTION = "production-readiness.md"
HANDBOOK_SECTIONS = frozenset(range(1, 13))
PRODUCTION_SECTIONS = frozenset({2, 4, 5, 9, 11, 12, 13, 17, 18, 22})
# A guardrail, not the model's limit: the whole record rides in the agent's instructions on every question,
# and past the cap the END is cut (the live runtime facts and the page map).
MAX_RECORD_CHARS = 300_000

# Titles must match the <h2> headings in frontend/src/components/ArchitecturePage.tsx.
PAGE_SECTIONS: tuple[tuple[str, str], ...] = (
    ("Executive overview", "What the pilot is, who uses it, and the end-to-end request path in one view."),
    ("Current system topology", "The Azure components that run today and how requests, data and identities flow between them."),
    ("DC profiles and routing sessions", "How SLC and Denver DC 05 differ: profile registry, Denver reference package, one routing session per run, the DC picker."),
    ("Animated order-board decision flow", "How an uploaded Routable Order Board becomes a validated, costed plan."),
    ("Animated copilot and tool flow", "How the Routing Copilot uses the Foundry model and the R-MCP tools."),
    ("Questions, feedback and the architecture agent", "Where Questions-tab answers, attachments and this agent's grounding live."),
    ("Current CI/CD and verification", "How code is built, tested, deployed and verified."),
    ("Current component inventory", "Every runtime component and its responsibility."),
    ("Readiness outcomes", "What release-ready, action-required and blocked plans mean."),
    ("Current caveats and production boundaries", "What is pilot-only and what must change before production."),
)

_SECTION = re.compile(r"^(#{1,2}) (\d+)\. (.+)$", re.MULTILINE)
_REDACTIONS = (
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "[id redacted]"),
    (re.compile(r"(?i)\b(AccountKey|SharedAccessKey|sig|password|api[_-]?key|client[_-]?secret)=([^\s;&'\"`]+)"),
     r"\1=[redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[token redacted]"),
    (re.compile(r"-----BEGIN [A-Z ]+-----.*?-----END [A-Z ]+-----", re.DOTALL), "[key redacted]"),
)


class GroundingUnavailable(RuntimeError):
    """The architecture documents could not be read on this server."""


@dataclass(frozen=True)
class GroundingSource:
    id: str
    title: str
    sections: list[str]
    chars: int


@dataclass(frozen=True)
class GroundingPack:
    text: str
    sources: list[GroundingSource] = field(default_factory=list)
    built_at: str = ""


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return neutralize_names(text)


def numbered_sections(text: str, level: str, wanted: frozenset[int]) -> list[tuple[int, str, str]]:
    """Top-level numbered sections (``## 5. Title`` for level '##') whose number is wanted."""
    heads = [match for match in _SECTION.finditer(text) if match.group(1) == level]
    sections = []
    for index, head in enumerate(heads):
        number = int(head.group(2))
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        if number in wanted:
            sections.append((number, head.group(3).strip(), text[head.start():end].strip()))
    return sections


def docs_dir() -> Path:
    folder = Path(settings.architecture_docs_dir)
    return (folder if folder.is_absolute() else BACKEND_DIR / folder).resolve()


def _read(folder: Path, name: str) -> str:
    try:
        return (folder / name).read_text(encoding="utf-8")
    except OSError as exc:
        raise GroundingUnavailable(f"Architecture document {name} is not available on this server.") from exc


def _profile_line(profile: Any) -> str:
    features = [name for name, enabled in asdict(profile.features).items() if enabled]
    sessions = ", ".join(session.label for session in profile.sessions) or "one plan per run"
    return (
        f"- {profile.label} ({profile.dc_code}, {profile.program}): sessions {sessions}; "
        f"features {', '.join(features) or 'none'}; equipment {profile.equipment_summary or 'SLC cube chart'}."
    )


def runtime_facts(app: Any = None) -> str:
    """Facts about the backend answering this request, generated at run time."""
    from ..dc_profiles import list_profiles
    from ..open_questions.attachments import get_attachment_store

    if settings.question_attachments_account_url:
        attachment_mode = f"Azure Blob Storage container `{settings.question_attachments_container}` (managed identity)"
    elif get_attachment_store() is not None:
        attachment_mode = "local folder (development only)"
    else:
        attachment_mode = "switched off (Cosmos configured without a blob account)"
    answers = (
        f"Cosmos DB database `{settings.cosmos_database}`, container `{settings.cosmos_question_responses_container}`"
        if settings.cosmos_endpoint else "a local file (development only)"
    )
    lines = [
        "Live runtime facts (generated by the running backend; trust these for what is deployed now):",
        f"- Generated at {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}.",
        f"- Language model: Microsoft Foundry deployment `{settings.azure_openai_deployment}` "
        f"({'endpoint configured' if settings.azure_openai_endpoint else 'endpoint not configured'}); "
        "the same deployment serves the Routing Copilot and this Architecture agent.",
        f"- Routing Copilot chat mode `{settings.mcp_chat_mode}`; R-MCP tool server "
        f"{'configured' if settings.r_mcp_url else 'not configured on this instance'}.",
        "- Agents: Routing Copilot (`acme-routing-agent`, calls R-MCP tools) and Architecture agent "
        "(`acme-architecture-agent`, no tools, answers from this record).",
        f"- Site access gate {'on' if settings.site_auth_enabled else 'off (local development)'}; "
        f"strict Azure Maps road distances {'required' if settings.require_azure_maps else 'not required (offline or development)'}.",
        f"- Session store: {'Redis' if settings.redis_url else 'in-process memory (single replica or development)'}.",
        f"- Questions-tab answers are stored in {answers}; attachments in {attachment_mode}.",
        "- DC profiles registered:",
        *[_profile_line(profile) for profile in list_profiles()],
    ]
    routes: dict[str, set[str]] = {}
    for route in getattr(app, "routes", None) or []:
        path = getattr(route, "path", "")
        if not path.startswith("/api/") or path.startswith("/api/auth"):
            continue
        group = "/".join(path.split("/")[:3])
        methods = getattr(route, "methods", None) or set()
        routes.setdefault(group, set()).update(method for method in methods if method not in {"HEAD", "OPTIONS"})
    if routes:
        lines.append("- HTTP API groups served now: " + "; ".join(
            f"`{group}` ({'/'.join(sorted(methods))})" for group, methods in sorted(routes.items())
        ) + ".")
    return "\n".join(lines)


def page_map() -> str:
    lines = ["Architecture page sections (what the visitor can see beside this chat):"]
    lines += [f"- {title}: {summary}" for title, summary in PAGE_SECTIONS]
    return "\n".join(lines)


_cache: dict[str, Any] = {}
_cache_lock = threading.Lock()


def _documents(folder: Path) -> tuple[str, list[GroundingSource]]:
    try:
        key = f"{folder}:{(folder / HANDBOOK).stat().st_mtime_ns}:{(folder / PRODUCTION).stat().st_mtime_ns}"
    except OSError as exc:
        raise GroundingUnavailable("The architecture documents are not available on this server.") from exc
    with _cache_lock:
        if _cache.get("key") == key:
            return _cache["text"], _cache["sources"]
    handbook = numbered_sections(_read(folder, HANDBOOK), "##", HANDBOOK_SECTIONS)
    production = numbered_sections(_read(folder, PRODUCTION), "#", PRODUCTION_SECTIONS)
    if len(handbook) < 10 or len(production) < 6:
        raise GroundingUnavailable("The architecture documents are incomplete on this server.")
    blocks = [
        "=== SOURCE: Architecture & Engineering Handbook (docs/architecture-handbook.md). Cite as Handbook §N. ===",
        *[body for _, _, body in handbook],
        "=== SOURCE: Production Readiness Guide (docs/production-readiness.md). "
        "Recommendations and plans unless it says otherwise. Cite as Production Readiness Guide §N. ===",
        *[body for _, _, body in production],
    ]
    text = redact("\n\n".join(blocks))
    sources = [
        GroundingSource("handbook", "Architecture & Engineering Handbook",
                        [f"§{number} {title}" for number, title, _ in handbook],
                        sum(len(body) for _, _, body in handbook)),
        GroundingSource("production", "Production Readiness Guide",
                        [f"§{number} {title}" for number, title, _ in production],
                        sum(len(body) for _, _, body in production)),
    ]
    with _cache_lock:
        _cache.update(key=key, text=text, sources=sources)
    return text, sources


def build_grounding(app: Any = None) -> GroundingPack:
    documents, sources = _documents(docs_dir())
    facts = redact(runtime_facts(app))
    text = "\n\n".join([
        documents,
        "=== SOURCE: Live runtime. Cite as (Live runtime). ===",
        facts,
        "=== SOURCE: Architecture page map. ===",
        page_map(),
    ])
    if len(text) > MAX_RECORD_CHARS:
        text = text[:MAX_RECORD_CHARS] + "\n[record truncated]"
    runtime = GroundingSource("runtime", "Live runtime facts", ["backend settings, DC profiles, HTTP API"], len(facts))
    return GroundingPack(text=text, sources=[*sources, runtime],
                         built_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
