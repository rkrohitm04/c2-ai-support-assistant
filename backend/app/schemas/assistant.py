"""Pydantic schemas for the AI Support Assistant API."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AssistantChatRequest(BaseModel):
    """User message sent to the AI Support Assistant."""

    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("message must not be empty or whitespace")
        return trimmed


class AssistantChatResponse(BaseModel):
    """Structured response returned by the AI Support Assistant."""

    session_id: str
    reply: str
    route: str
    sources: list[str] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)
    requires_confirmation: bool = False
    pending_action: dict[str, Any] | None = None
    degraded: bool = False


class ConversationMessageRead(BaseModel):
    """Serialized conversation turn."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    created_at: datetime


class ConversationSessionRead(BaseModel):
    """Summary metadata for a user's conversation session."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    summary: str | None
    created_at: datetime
    updated_at: datetime


class ConversationSessionDetail(ConversationSessionRead):
    """Full conversation session including persisted turns."""

    messages: list[ConversationMessageRead] = Field(default_factory=list)


class ReindexResponse(BaseModel):
    """Result of re-indexing the static RAG knowledge pack."""

    indexed_chunks: int
