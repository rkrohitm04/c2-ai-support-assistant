"""FastAPI endpoints for the AI Support Assistant."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.ai.agent.graph import SupportAssistantAgent
from app.ai.agent.state import AssistantState
from app.ai.memory.service import MemoryService
from app.ai.rag.retriever import RAGRetriever
from app.ai.runtime import get_assistant_agent, get_rag_retriever
from app.api.deps import DbSession, RequireUserId
from app.core.config import get_settings
from app.schemas.assistant import (
    AssistantChatRequest,
    AssistantChatResponse,
    ConversationMessageRead,
    ConversationSessionDetail,
    ConversationSessionRead,
    ReindexResponse,
)

router = APIRouter(prefix="/assistant", tags=["assistant"])

AssistantAgentDep = Annotated[SupportAssistantAgent, Depends(get_assistant_agent)]
RAGRetrieverDep = Annotated[RAGRetriever, Depends(get_rag_retriever)]


def get_memory_service(db: DbSession) -> MemoryService:
    """Provide a request-scoped conversation MemoryService."""
    settings = get_settings()
    return MemoryService(db, summary_threshold=settings.memory_summary_threshold)


MemorySvc = Annotated[MemoryService, Depends(get_memory_service)]


@router.post("/chat", response_model=AssistantChatResponse)
async def chat_with_assistant(
    payload: AssistantChatRequest,
    user_id: RequireUserId,
    memory: MemorySvc,
    agent: AssistantAgentDep,
) -> AssistantChatResponse:
    """Process one user turn with RAG, MCP tools, and conversation memory."""
    session = memory.get_or_create_session(user_id, payload.session_id)
    recent_msgs = memory.get_recent_messages(session.id, limit=10)
    cross_context = memory.get_cross_session_context(
        user_id, exclude_session_id=session.id
    )
    pending = memory.get_pending_action(session)

    initial_state: AssistantState = {
        "user_id": user_id,
        "session_id": session.id,
        "user_message": payload.message,
        "session_summary": session.summary or "",
        "recent_history": [{"role": m.role, "content": m.content} for m in recent_msgs],
        "cross_session_context": cross_context,
        "pending_action": pending,
    }

    result = await agent.invoke(initial_state)

    if result.get("pending_action_changed"):
        memory.set_pending_action(session, result.get("new_pending_action"))

    memory.append_message(session, "user", payload.message)
    memory.append_message(
        session,
        "assistant",
        result["final_reply"],
        metadata={
            "route": result.get("route", "rag"),
            "sources": result.get("rag_sources", []),
            "tools_used": result.get("tools_used", []),
        },
    )
    await memory.maybe_summarize(session, agent.summarize_history)

    return AssistantChatResponse(
        session_id=session.id,
        reply=result["final_reply"],
        route=result.get("route", "rag"),
        sources=result.get("rag_sources", []),
        tools_used=result.get("tools_used", []),
        requires_confirmation=bool(result.get("requires_confirmation", False)),
        pending_action=memory.get_pending_action(session),
        degraded=bool(result.get("degraded", False)),
    )


@router.get("/sessions", response_model=list[ConversationSessionRead])
def list_sessions(
    user_id: RequireUserId,
    memory: MemorySvc,
) -> list[ConversationSessionRead]:
    """List the caller's conversation sessions."""
    sessions = memory.list_sessions(user_id)
    return [ConversationSessionRead.model_validate(s) for s in sessions]


@router.get("/sessions/{session_id}", response_model=ConversationSessionDetail)
def get_session_detail(
    session_id: str,
    user_id: RequireUserId,
    memory: MemorySvc,
) -> ConversationSessionDetail:
    """Retrieve one owned conversation session with its message history."""
    session = memory.get_session(user_id, session_id)
    return ConversationSessionDetail(
        id=session.id,
        title=session.title,
        summary=session.summary,
        created_at=session.created_at,
        updated_at=session.updated_at,
        messages=[ConversationMessageRead.model_validate(m) for m in session.messages],
    )


@router.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_session(
    session_id: str,
    user_id: RequireUserId,
    memory: MemorySvc,
) -> Response:
    """Delete one owned conversation session."""
    memory.delete_session(user_id, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/rag/reindex", response_model=ReindexResponse)
def reindex_rag(
    _user_id: RequireUserId,
    retriever: RAGRetrieverDep,
) -> ReindexResponse:
    """Force re-ingestion of the static RAG knowledge pack."""
    count = retriever.ensure_indexed(force=True)
    return ReindexResponse(indexed_chunks=count)
