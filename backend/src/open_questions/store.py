"""Where customer answers to open questions are kept.

With ``COSMOS_ENDPOINT`` configured, answers go to the Cosmos DB container
``question_responses`` (partition key ``/question_id``) through the backend's
managed identity. Without it (local development) they go to a JSON-lines file.
A configured Cosmos that cannot be reached raises
:class:`ResponseStoreUnavailable` rather than writing to container disk, which
would be lost on the next revision and is not shared across replicas.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Protocol

from ..config import settings
from .models import QuestionResponse

log = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parents[2]


class ResponseStoreUnavailable(RuntimeError):
    """The configured answer store cannot be read or written right now."""


class ResponseStore(Protocol):
    def add(self, response: QuestionResponse) -> QuestionResponse: ...

    def list(self, question_id: str | None = None) -> list[QuestionResponse]: ...


class FileResponseStore:
    """Append-only JSON lines; one answer per line. For local development."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def add(self, response: QuestionResponse) -> QuestionResponse:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(response.model_dump_json() + "\n")
        return response

    def list(self, question_id: str | None = None) -> list[QuestionResponse]:
        if not self.path.is_file():
            return []
        answers: list[QuestionResponse] = []
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                answer = QuestionResponse.model_validate_json(line)
            except ValueError:
                log.warning("open questions: skipped unreadable answer on line %s of %s", number, self.path)
                continue
            if question_id is None or answer.question_id == question_id:
                answers.append(answer)
        return sorted(answers, key=lambda answer: answer.created_at)


class CosmosResponseStore:
    def __init__(self, endpoint: str, database: str, container: str, *, client_container: Any = None):
        self.endpoint = endpoint
        self.database = database
        self.container_name = container
        self._container = client_container
        self._lock = threading.Lock()

    def _client_container(self):
        if self._container is not None:
            return self._container
        with self._lock:
            if self._container is None:
                try:
                    from azure.cosmos import CosmosClient  # type: ignore
                    from azure.identity import DefaultAzureCredential  # type: ignore

                    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
                    client = CosmosClient(self.endpoint, credential=credential)
                    self._container = client.get_database_client(self.database).get_container_client(
                        self.container_name
                    )
                except Exception as exc:
                    raise ResponseStoreUnavailable("The answer store is not reachable.") from exc
        return self._container

    def add(self, response: QuestionResponse) -> QuestionResponse:
        try:
            self._client_container().create_item(response.model_dump(mode="json"))
        except ResponseStoreUnavailable:
            raise
        except Exception as exc:
            log.warning("open questions: Cosmos write failed: %s", exc)
            raise ResponseStoreUnavailable("The answer could not be saved.") from exc
        return response

    def list(self, question_id: str | None = None) -> list[QuestionResponse]:
        try:
            container = self._client_container()
            if question_id is None:
                items = container.query_items(
                    query="SELECT * FROM c", enable_cross_partition_query=True,
                )
            else:
                items = container.query_items(
                    query="SELECT * FROM c WHERE c.question_id = @question_id",
                    parameters=[{"name": "@question_id", "value": question_id}],
                    partition_key=question_id,
                )
            answers = [QuestionResponse.model_validate(item) for item in items]
        except ResponseStoreUnavailable:
            raise
        except Exception as exc:
            log.warning("open questions: Cosmos read failed: %s", exc)
            raise ResponseStoreUnavailable("Answers could not be loaded.") from exc
        return sorted(answers, key=lambda answer: answer.created_at)


_store: ResponseStore | None = None
_store_lock = threading.Lock()


def get_response_store() -> ResponseStore:
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                if settings.cosmos_endpoint:
                    _store = CosmosResponseStore(
                        settings.cosmos_endpoint,
                        settings.cosmos_database,
                        settings.cosmos_question_responses_container,
                    )
                else:
                    path = Path(settings.open_question_responses_path)
                    _store = FileResponseStore(path if path.is_absolute() else BACKEND_DIR / path)
    return _store
