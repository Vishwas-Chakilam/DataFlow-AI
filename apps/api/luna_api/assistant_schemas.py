"""Request and response models for Luna's conversations and the model connection."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr

from luna_domain.assistant import MAX_QUESTION_CHARS, Card, Focus, Provider, Source, Step
from luna_domain.contracts import Strict
from luna_domain.questions import Answer

Effort = Literal["none", "low", "medium", "high"]


class ProviderView(BaseModel):
    provider: Provider
    label: str
    address: str | None = Field(description="Fixed by the provider, or None when the admin enters it")
    example: str | None = None
    needs_key: bool
    lists_models: bool
    efforts: list[Effort] = Field(description="How long the model can be told to think")


class ModelTest(BaseModel):
    passed: bool
    problem: str | None = None
    detail: str | None = Field(None, description="The provider's own words")
    used_tool: bool = False
    seconds: float = 0
    tokens: int = 0
    model: str | None = None


class ModelSettings(BaseModel):
    provider: Provider
    address: str
    model: str | None
    effort: Effort | None
    has_key: bool
    private_approved: bool
    share_categories: bool
    use_for_planning: bool
    enabled: bool
    daily_questions: int
    monthly_tokens: int
    revision: int
    tested: bool = Field(description="This exact connection passed the test")
    test_result: ModelTest | None
    tested_at: datetime | None


class ModelPage(BaseModel):
    providers: list[ProviderView]
    connection: ModelSettings | None
    outside_allowed: bool = Field(description="The organization's rules allow an outside provider")
    running: bool = Field(description="The service that reaches the model is running")
    sent: list[str]
    never_sent: list[str]
    tokens_this_month: int


class ModelConnectionChange(Strict):
    provider: Provider
    address: str | None = Field(None, max_length=500)
    model: str | None = Field(None, min_length=1, max_length=200)
    effort: Effort | None = Field(None, description="How long the model may think. None leaves it to the model")
    key: SecretStr | None = Field(None, max_length=1000, description="Leave out to keep the stored key")
    private_approved: bool = False
    share_categories: bool = False
    use_for_planning: bool = False
    daily_questions: int = Field(200, ge=1, le=100_000)
    monthly_tokens: int = Field(5_000_000, ge=1_000, le=100_000_000_000)
    expected_revision: int | None = Field(None, description="None for a first connection")


class ModelSwitch(Strict):
    enabled: bool


class Started(BaseModel):
    request_id: UUID


class SetupResult(BaseModel):
    done: bool
    problem: str | None = None
    detail: str | None = None
    models: list[str] | None = Field(None, description="None when the provider has no list to choose from")
    test: ModelTest | None = None


class AssistantStatus(BaseModel):
    available: bool
    reason: str | None = Field(description="Why Luna cannot answer now")
    can_connect: bool = Field(description="This person can set up the model")
    model: str | None
    remembers: bool = Field(description="A long-term memory is connected")
    questions_today: int = 0
    daily_questions: int | None = None


class Ask(Strict):
    text: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    focus: Focus = Field(default_factory=Focus)


class ConversationItem(BaseModel):
    id: UUID
    project_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationRename(Strict):
    title: str = Field(min_length=1, max_length=120)


class AnswerView(BaseModel):
    id: UUID
    dataset_version_id: UUID
    run_id: UUID | None
    result: Answer | None = Field(description="None when this person may no longer see it")


class ProposalView(BaseModel):
    id: UUID
    kind: str
    card: Card
    digest: str
    status: Literal["open", "confirmed", "declined", "expired"]
    result: dict[str, str] | None = Field(description="kind, id and label of what was created")


class ProposalConfirm(Strict):
    digest: str = Field(min_length=64, max_length=64, description="Of the suggestion the person was shown")


class MemoryNote(BaseModel):
    id: str
    text: str
    undone: bool


class MessageView(BaseModel):
    id: UUID
    number: int
    author: Literal["person", "luna"]
    status: Literal["waiting", "answering", "complete", "stopped", "interrupted", "failed", "removed"]
    content: str
    focus: Focus
    steps: list[Step]
    sources: list[Source]
    memories: list[MemoryNote]
    unverified: list[str] = Field(description="Figures in the answer that no result contains")
    answers: list[AnswerView]
    proposals: list[ProposalView]
    model: str | None
    error_code: str | None
    error_message: str | None
    last_seq: int
    created_at: datetime


class ConversationView(ConversationItem):
    messages: list[MessageView]
    words: dict[str, str] = Field(description="The category behind each stand-in, such as value_3")


class MessageEvent(BaseModel):
    seq: int
    type: Literal["text", "replace", "step", "source", "answer", "proposal", "memory", "end"]
    data: dict[str, Any]
