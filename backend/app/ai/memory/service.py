"""Conversation memory service: sessions, cross-session recall, summarization."""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.conversation import ConversationMessage, ConversationSession

SummarizerFn = Callable[[str, list[dict[str, str]]], Awaitable[str]]


class MemoryService:
    """Manages persistent conversation sessions separate from RAG and tickets."""

    def __init__(self, db: Session, summary_threshold: int = 10) -> None:
        self._db = db
        self._summary_threshold = summary_threshold

    def get_or_create_session(
        self,
        user_id: int,
        session_id: str | None = None,
        title: str = "Support Chat",
    ) -> ConversationSession:
        """Fetch an owned session or create a new one for user_id."""
        if session_id:
            session = self._db.get(ConversationSession, session_id)
            if session is not None:
                if session.user_id != user_id:
                    raise ForbiddenError(
                        detail="Access denied: cannot access another user's session."
                    )
                return session
            new_id = session_id
        else:
            new_id = uuid.uuid4().hex

        session = ConversationSession(id=new_id, user_id=user_id, title=title)
        self._db.add(session)
        self._db.commit()
        self._db.refresh(session)
        return session

    def get_session(self, user_id: int, session_id: str) -> ConversationSession:
        """Fetch a session strictly owned by user_id."""
        session = self._db.get(ConversationSession, session_id)
        if session is None:
            raise NotFoundError(detail=f"Session '{session_id}' not found")
        if session.user_id != user_id:
            raise ForbiddenError(
                detail="Access denied: cannot access another user's session."
            )
        return session

    def list_sessions(self, user_id: int, limit: int = 20) -> list[ConversationSession]:
        """List recent conversation sessions for the caller."""
        stmt = (
            select(ConversationSession)
            .where(ConversationSession.user_id == user_id)
            .order_by(ConversationSession.updated_at.desc())
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def delete_session(self, user_id: int, session_id: str) -> None:
        """Delete an owned session and its messages."""
        session = self.get_session(user_id, session_id)
        self._db.delete(session)
        self._db.commit()

    def append_message(
        self,
        session: ConversationSession,
        role: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> ConversationMessage:
        """Persist a single turn in the conversation session."""
        msg = ConversationMessage(
            session_id=session.id,
            role=role,
            content=content,
            metadata_json=json.dumps(metadata) if metadata else None,
        )
        self._db.add(msg)
        session.updated_at = datetime.now(UTC)
        if session.title == "Support Chat" and role == "user":
            session.title = content.strip()[:80] or "Support Chat"
        self._db.commit()
        self._db.refresh(msg)
        return msg

    def get_recent_messages(
        self,
        session_id: str,
        limit: int = 12,
    ) -> list[ConversationMessage]:
        """Return the latest messages in chronological order."""
        stmt = (
            select(ConversationMessage)
            .where(ConversationMessage.session_id == session_id)
            .order_by(ConversationMessage.id.desc())
            .limit(limit)
        )
        rows = list(self._db.scalars(stmt).all())
        rows.reverse()
        return rows

    def get_cross_session_context(
        self,
        user_id: int,
        exclude_session_id: str | None = None,
        limit: int = 5,
    ) -> str:
        """Build a concise summary of the user's prior sessions for continuity."""
        stmt = (
            select(ConversationSession)
            .where(ConversationSession.user_id == user_id)
            .order_by(ConversationSession.updated_at.desc())
            .limit(limit + 1)
        )
        sessions = [
            s
            for s in self._db.scalars(stmt).all()
            if exclude_session_id is None or s.id != exclude_session_id
        ][:limit]

        snippets: list[str] = []
        for prior in sessions:
            if prior.summary:
                snippets.append(f"- Session '{prior.title}': {prior.summary}")
            else:
                recent = self.get_recent_messages(prior.id, limit=4)
                if recent:
                    joined = " | ".join(f"{m.role}: {m.content[:140]}" for m in recent)
                    snippets.append(f"- Session '{prior.title}': {joined}")
        return "\n".join(snippets)

    def get_pending_action(self, session: ConversationSession) -> dict[str, Any] | None:
        """Return any unconfirmed mutating action awaiting user approval."""
        if not session.pending_action_json:
            return None
        parsed: Any = json.loads(session.pending_action_json)
        return parsed if isinstance(parsed, dict) else None

    def set_pending_action(
        self,
        session: ConversationSession,
        action: dict[str, Any] | None,
    ) -> None:
        """Persist or clear a pending write confirmation."""
        session.pending_action_json = json.dumps(action) if action else None
        session.updated_at = datetime.now(UTC)
        self._db.commit()

    async def maybe_summarize(
        self,
        session: ConversationSession,
        summarizer: SummarizerFn,
        keep_recent: int = 6,
    ) -> str | None:
        """Summarize older messages once history exceeds the configured threshold."""
        stmt = (
            select(ConversationMessage)
            .where(ConversationMessage.session_id == session.id)
            .order_by(ConversationMessage.id.asc())
        )
        all_messages = list(self._db.scalars(stmt).all())
        if len(all_messages) <= self._summary_threshold:
            return session.summary

        older = all_messages[:-keep_recent]
        if not older:
            return session.summary

        payload = [{"role": m.role, "content": m.content} for m in older]
        new_summary = await summarizer(session.summary or "", payload)
        session.summary = new_summary.strip()
        for msg in older:
            self._db.delete(msg)
        session.updated_at = datetime.now(UTC)
        self._db.commit()
        return session.summary
