"""Open Questions tab: the question catalog, general feedback and the answers.

GET  /api/open-questions                          catalog, feedback channel and answers
POST /api/open-questions/{question_id}/responses  add an answer (JSON, or multipart with files)
GET  /api/open-questions/media/{name}             illustration referenced by the catalog
GET  /api/open-questions/attachments/{id}         screenshot or document attached to an answer
GET  /api/open-questions/export.csv               every answer, for review
GET  /api/open-questions/export.json

Everything sits behind the site-access gate like the rest of /api.
"""
from __future__ import annotations

import csv
import io
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from ..open_questions import (
    QuestionResponse,
    QuestionResponseIn,
    ResponseStoreUnavailable,
    get_response_store,
    load_catalog,
    media_path,
)
from ..open_questions import attachments as attachment_files
from ..open_questions.models import AttachmentMeta

router = APIRouter(prefix="/api/open-questions", tags=["open-questions"])

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_MAX_REQUEST_BYTES = attachment_files.MAX_TOTAL_BYTES + 256 * 1024
_TEXT_FIELDS = ("author_name", "author_org", "answer", "topic", "stance")


def _answers() -> list[QuestionResponse]:
    try:
        return get_response_store().list()
    except ResponseStoreUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


def _dump(answers: list[QuestionResponse]) -> list[dict]:
    return [answer.model_dump(mode="json") for answer in answers]


def _lead_id(catalog, question_id: str) -> str:
    """The question an answer belongs to now: an earlier question's answers sit with the question it was merged into."""
    question = catalog.resolve(question_id)
    return question.id if question else question_id


@router.get("")
def open_questions() -> dict:
    catalog = load_catalog()
    by_question: dict[str, list[QuestionResponse]] = defaultdict(list)
    answers = _answers()
    for answer in answers:
        by_question[_lead_id(catalog, answer.question_id)].append(answer)
    feedback = catalog.feedback
    return {
        **catalog.model_dump(mode="json", exclude={"questions", "feedback"}),
        "questions": [
            {
                **question.model_dump(mode="json"),
                "responses": _dump(by_question.get(question.id, [])),
                "user_answered": (
                    question.status != "answered"
                    and any(
                        r.completes_question and r.catalog_version >= catalog.updated
                        for r in by_question.get(question.id, [])
                    )
                ),
            }
            for question in catalog.questions
        ],
        "feedback": (
            {**feedback.model_dump(mode="json"), "responses": _dump(by_question.get(feedback.id, []))}
            if feedback else None
        ),
        "response_count": len(answers),
        "attachment_policy": attachment_files.policy(attachment_files.get_attachment_store() is not None),
    }


async def _read_submission(request: Request) -> tuple[dict, list[UploadFile]]:
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("application/json"):
        payload = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(422, "Send the answer as a JSON object.")
        return payload, []
    if not content_type.startswith(("multipart/form-data", "application/x-www-form-urlencoded")):
        raise HTTPException(415, "Send the answer as JSON or as a form with files.")
    length = request.headers.get("content-length")
    if not length or not length.isdigit():
        raise HTTPException(411, "The upload size is required.")
    if int(length) > _MAX_REQUEST_BYTES:
        raise HTTPException(413, f"Attachments are limited to {attachment_files.MAX_TOTAL_BYTES // (1024 * 1024)} MB in total.")
    form = await request.form(max_files=attachment_files.MAX_FILES, max_fields=len(_TEXT_FIELDS) + 2,
                              max_part_size=64 * 1024)
    payload = {key: form.get(key) for key in _TEXT_FIELDS if isinstance(form.get(key), str)}
    if not payload.get("stance"):
        payload.pop("stance", None)
    uploads = [item for item in form.getlist("files") if isinstance(item, UploadFile)]
    return payload, uploads


async def _prepare_uploads(uploads: list[UploadFile]) -> list[tuple[AttachmentMeta, bytes]]:
    prepared: list[tuple[AttachmentMeta, bytes]] = []
    total = 0
    for upload in uploads:
        data = await upload.read(attachment_files.MAX_FILE_BYTES + 1)
        try:
            meta, stored = await run_in_threadpool(attachment_files.prepare_attachment, upload.filename, data)
        except attachment_files.AttachmentRejected as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        total += meta.size
        if total > attachment_files.MAX_TOTAL_BYTES:
            raise HTTPException(413, f"Attachments are limited to {attachment_files.MAX_TOTAL_BYTES // (1024 * 1024)} MB in total.")
        prepared.append((meta, stored))
    return prepared


@router.post("/{question_id}/responses", status_code=201)
async def add_response(question_id: str, request: Request) -> dict:
    catalog = load_catalog()
    is_feedback = catalog.is_feedback(question_id)
    question = catalog.resolve(question_id)
    if question is None and not is_feedback:
        raise HTTPException(404, f"Unknown question {question_id}")

    payload, uploads = await _read_submission(request)
    try:
        body = QuestionResponseIn.model_validate(payload)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False, include_context=False)) from exc
    if is_feedback:
        if body.topic and body.topic not in catalog.feedback.topics:
            raise HTTPException(422, f"Unknown feedback topic {body.topic}")
    else:
        body.topic = None

    store = attachment_files.get_attachment_store()
    if uploads and store is None:
        raise HTTPException(503, "Attachments are not available on this site yet. Please send the answer without files.")
    prepared = await _prepare_uploads(uploads)
    if body.stance is not None and question is None:
        raise HTTPException(422, "Confirm or reject applies to a question's working assumption, not to general feedback.")
    if not body.answer and not prepared:
        if body.stance == "confirm":
            body.answer = "Confirmed: this is how it should work."
        elif body.stance == "reject":
            raise HTTPException(422, "Tell us what is different, so the pilot can change it.")
        else:
            raise HTTPException(422, "Add an answer or attach a file.")

    try:
        for meta, data in prepared:
            await run_in_threadpool(store.put, meta.id, data, meta.content_type)
    except attachment_files.AttachmentStoreUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    answer = QuestionResponse(
        **body.model_dump(),
        id=uuid.uuid4().hex,
        question_id=question.id if question else question_id,
        catalog_version=catalog.updated,
        created_at=datetime.now(timezone.utc),
        attachments=[meta for meta, _ in prepared],
        completes_question=question is not None,
    )
    try:
        await run_in_threadpool(get_response_store().add, answer)
    except ResponseStoreUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return answer.model_dump(mode="json")


@router.get("/media/{name}")
def open_question_media(name: str):
    path = media_path(name)
    if path is None:
        raise HTTPException(404, "Unknown illustration")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})


def _content_disposition(kind: str, name: str) -> str:
    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\;' else "_" for ch in name)
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


@router.get("/attachments/{attachment_id}")
def open_question_attachment(attachment_id: str) -> Response:
    if not attachment_files.ATTACHMENT_ID.fullmatch(attachment_id):
        raise HTTPException(404, "Unknown attachment")
    meta = next(
        (item for answer in _answers() for item in answer.attachments if item.id == attachment_id), None,
    )
    store = attachment_files.get_attachment_store()
    if meta is None or store is None:
        raise HTTPException(404, "Unknown attachment")
    try:
        data = store.get(attachment_id)
    except attachment_files.AttachmentStoreUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    if data is None:
        raise HTTPException(404, "Unknown attachment")
    return Response(
        content=data,
        media_type=meta.content_type,
        headers={
            "Content-Disposition": _content_disposition("inline" if meta.kind == "image" else "attachment", meta.name),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; img-src 'self'; sandbox",
            "Cache-Control": "private, max-age=3600",
        },
    )


def _export_rows():
    catalog = load_catalog()
    for answer in _answers():
        question = catalog.resolve(answer.question_id)
        if question is not None:
            # An answer given to a question that was later merged keeps the number it was given against.
            short_id, dc = answer.question_id.split("-", 1)[-1], question.dc
            title = question.title
            if question.id != answer.question_id:
                title = f"{title} (earlier {short_id}, now {question.short_id})"
        elif catalog.is_feedback(answer.question_id):
            short_id, dc, title = "Feedback", "all", catalog.feedback.title
        else:
            short_id, dc, title = "", "", "(question no longer in catalog)"
        yield {
            "question_id": answer.question_id,
            "short_id": short_id,
            "dc": dc,
            "title": title,
            "topic": answer.topic or "",
            "author_name": answer.author_name,
            "author_org": answer.author_org or "",
            "answer": answer.answer,
            "attachments": "; ".join(
                f"{item.name} (/api/open-questions/attachments/{item.id})" for item in answer.attachments
            ),
            "created_at": answer.created_at.isoformat(),
            "catalog_version": answer.catalog_version,
            "response_id": answer.id,
            "stance": answer.stance or "",
        }


def _cell(value: str) -> str:
    # Spreadsheet apps execute cells that start with a formula character.
    return f"'{value}" if value.startswith(_FORMULA_PREFIXES) else value


@router.get("/export.csv")
def export_csv() -> Response:
    rows = list(_export_rows())
    buffer = io.StringIO()
    fields = ["question_id", "short_id", "dc", "title", "topic", "author_name", "author_org",
              "answer", "attachments", "created_at", "catalog_version", "response_id", "stance"]
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _cell(str(value)) for key, value in row.items()})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(
        content="\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="open-question-answers-{stamp}.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/export.json")
def export_json() -> dict:
    return {
        "catalog_version": load_catalog().updated,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "answers": list(_export_rows()),
    }
