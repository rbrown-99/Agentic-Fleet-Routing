"""Schema for the open-questions catalog and collected answers."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

SCHEMA_VERSION = "acme.open-questions/v1"


class GlossaryEntry(BaseModel):
    term: str
    definition: str


class ExampleTable(BaseModel):
    columns: list[str] = Field(min_length=1)
    rows: list[list[str]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _rectangular(self):
        width = len(self.columns)
        for row in self.rows:
            if len(row) != width:
                raise ValueError(f"table row has {len(row)} cells, expected {width}")
        return self


class QuestionExample(BaseModel):
    caption: str
    table: ExampleTable | None = None
    image: str | None = None
    alt: str | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _one_kind(self):
        if (self.table is None) == (self.image is None):
            raise ValueError("an example needs exactly one of 'table' or 'image'")
        if self.image is not None:
            if "/" in self.image or "\\" in self.image or self.image.startswith("."):
                raise ValueError(f"image must be a plain file name: {self.image}")
            if not self.alt:
                raise ValueError(f"image {self.image} needs alt text")
        return self


class RecordedAnswer(BaseModel):
    """An answer received outside the app (email or call) and how the pilot now applies it."""

    answered_by: str = Field(min_length=1)
    answered_on: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    answer: str = Field(min_length=1)
    applied: str = Field(min_length=1)


class QuestionAssumption(BaseModel):
    """What the pilot assumes while a question is open, and what that is worth.

    ``working``: the pilot applies a less cautious reading than the confirmed
    rules, flags every route it touches, and a Plan setup switch turns it off.
    ``unconfirmed_default``: a default the pilot already plans with that may
    flatter the plans if the real rule is stricter; nothing to switch off.
    """

    kind: Literal["working", "unconfirmed_default"]
    since: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    effect: str = Field(min_length=1)
    if_wrong: str = Field(min_length=1)
    switch: str | None = Field(default=None, pattern=r"^[A-Z0-9-]+$")

    @model_validator(mode="after")
    def _switch_only_for_working(self):
        if (self.kind == "working") != (self.switch is not None):
            raise ValueError("a working assumption names its switch; an unconfirmed default has none")
        return self


class RemainingPart(BaseModel):
    """One thing still open on a question, with the kind of answer it needs.

    ``text`` is a free-text answer, ``yes_no`` a Yes or No with room for detail, ``choice`` one of a few
    possible answers (the page always adds "Something else" with room to explain).
    """

    ask: str = Field(min_length=12, max_length=480)
    kind: Literal["text", "yes_no", "choice"] = "text"
    options: list[str] = Field(default_factory=list)
    hint: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _options_match_kind(self):
        if self.kind == "choice":
            cleaned = [option.strip() for option in self.options]
            if not 2 <= len(cleaned) <= 6:
                raise ValueError(f"a choice offers 2 to 6 options, not {len(cleaned)}: {self.ask[:50]}")
            if any(not option or len(option) > 240 for option in cleaned):
                raise ValueError(f"every option needs 1 to 240 characters: {self.ask[:50]}")
            if len({option.lower() for option in cleaned}) != len(cleaned):
                raise ValueError(f"options must differ: {self.ask[:50]}")
        elif self.options:
            raise ValueError(f"only a choice has options: {self.ask[:50]}")
        return self


class OpenQuestion(BaseModel):
    id: str = Field(pattern=r"^(SLC-[QR]\d{2}|DEN-[DR]\d{1,2}|ALL-[AR]\d{1,2})$")
    short_id: str
    dc: Literal["slc", "denver", "all"]
    topic: str
    title: str
    priority: Literal["blocking", "important", "helpful"]
    status: Literal["open", "partially_answered", "answered"]
    question: str
    context: list[str] = Field(default_factory=list)
    current_assumption: str
    impact: str
    assumption: QuestionAssumption | None = None
    # What is still open on a question, one entry per thing, so a reader answers only what is left.
    # A partly answered question always lists it; an open one may, when it asks for several separate things.
    remaining: list[RemainingPart] = Field(default_factory=list, max_length=6)
    examples: list[QuestionExample] = Field(default_factory=list)
    quick_answers: list[str] = Field(default_factory=list)
    related: list[str] = Field(default_factory=list)
    # Ids of earlier questions folded into this one; their answers still show here and new answers to them land here.
    merged: list[str] = Field(default_factory=list)
    source: str
    legacy_ref: str | None = None
    recorded_answer: RecordedAnswer | None = None

    @field_validator("merged")
    @classmethod
    def _merged_ids(cls, value: list[str]) -> list[str]:
        for old_id in value:
            if not re.fullmatch(r"(SLC-[QR]\d{2}|DEN-[DR]\d{1,2}|ALL-[AR]\d{1,2})", old_id):
                raise ValueError(f"merged id {old_id!r} is not a question id")
        if len(set(value)) != len(value):
            raise ValueError("merged ids must be unique")
        return value

    @model_validator(mode="after")
    def _answered_is_recorded(self):
        if self.status == "answered" and self.recorded_answer is None:
            raise ValueError(f"{self.id} is answered but has no recorded answer")
        if self.status == "open" and self.recorded_answer is not None:
            raise ValueError(f"{self.id} has a recorded answer but is still marked open")
        if self.id in self.merged:
            raise ValueError(f"{self.id} cannot be merged into itself")
        return self

    @model_validator(mode="after")
    def _partial_lists_what_is_left(self):
        if self.status == "partially_answered" and not self.remaining:
            raise ValueError(f"{self.id} is partly answered but lists nothing still open")
        if self.status == "answered" and self.remaining:
            raise ValueError(f"{self.id} lists things still open but is marked answered")
        return self


class OpenQuestionCatalog(BaseModel):
    schema_version: Literal["acme.open-questions/v1"] = SCHEMA_VERSION
    updated: str
    intro: str
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    feedback: "FeedbackChannel | None" = None
    # Question ids, most important first. The page lists questions by priority and then in this order; a question
    # left out follows the listed ones in catalog order, and answered questions keep a place for when one is reopened.
    importance_order: list[str] = Field(default_factory=list)
    questions: list[OpenQuestion]

    @model_validator(mode="after")
    def _consistent(self):
        ids = [question.id for question in self.questions]
        duplicates = sorted({qid for qid in ids if ids.count(qid) > 1})
        if duplicates:
            raise ValueError(f"duplicate question ids: {duplicates}")
        known = set(ids)
        ranked = self.importance_order
        repeated_in_order = sorted({qid for qid in ranked if ranked.count(qid) > 1})
        if repeated_in_order:
            raise ValueError(f"importance_order repeats question ids: {repeated_in_order}")
        not_questions = sorted(set(ranked) - known)
        if not_questions:
            raise ValueError(f"importance_order names unknown questions: {not_questions}")
        folded = [old_id for question in self.questions for old_id in question.merged]
        repeated = sorted({old_id for old_id in folded if folded.count(old_id) > 1})
        if repeated:
            raise ValueError(f"merged ids folded into more than one question: {repeated}")
        clashing = sorted(set(folded) & known)
        if clashing:
            raise ValueError(f"merged ids that are still questions of their own: {clashing}")
        for question in self.questions:
            unknown = sorted(set(question.related) - known)
            if unknown:
                raise ValueError(f"{question.id} relates to unknown questions {unknown}")
        if self.feedback and self.feedback.id in known:
            raise ValueError(f"feedback id {self.feedback.id} collides with a question id")
        return self

    def question(self, question_id: str) -> OpenQuestion | None:
        return next((q for q in self.questions if q.id == question_id), None)

    def resolve(self, question_id: str) -> OpenQuestion | None:
        """The question with this id, or the one an earlier question was merged into."""
        return self.question(question_id) or next((q for q in self.questions if question_id in q.merged), None)

    def is_feedback(self, question_id: str) -> bool:
        return self.feedback is not None and self.feedback.id == question_id

    def media_names(self) -> set[str]:
        return {
            example.image
            for question in self.questions
            for example in question.examples
            if example.image
        }


class FeedbackChannel(BaseModel):
    """Free-form feedback that is not tied to one question."""

    id: str = Field(pattern=r"^GENERAL$")
    title: str
    prompt: str
    suggestions: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)


OpenQuestionCatalog.model_rebuild()


class AttachmentMeta(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    name: str = Field(min_length=1, max_length=140)
    content_type: str
    size: int = Field(gt=0)
    kind: Literal["image", "document"]


class QuestionResponseIn(BaseModel):
    author_name: str = Field(min_length=1, max_length=80)
    author_org: str | None = Field(default=None, max_length=80)
    answer: str = Field(default="", max_length=8000)
    topic: str | None = Field(default=None, max_length=60)
    # One-click reply to a working assumption: "confirm" needs no text, "reject" says what is different.
    stance: Literal["confirm", "reject"] | None = None

    @field_validator("author_name", "author_org", "answer", "topic", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("author_org", "topic")
    @classmethod
    def _blank_to_none(cls, value):
        return value or None


class QuestionResponse(QuestionResponseIn):
    id: str
    question_id: str
    catalog_version: str
    created_at: datetime
    attachments: list[AttachmentMeta] = Field(default_factory=list)
    completes_question: bool = False
