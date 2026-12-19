"""LangGraph state definition for the Support Assistant workflow."""

from __future__ import annotations

from typing import Any, TypedDict


class AssistantState(TypedDict, total=False):
    """Mutable workflow state passed across LangGraph nodes."""

    user_id: int
    session_id: str
    user_message: str
    session_summary: str
    recent_history: list[dict[str, str]]
    cross_session_context: str
    pending_action: dict[str, Any] | None

    route: str
    plan: dict[str, Any]
    blocked_reason: str | None

    rag_context: str
    rag_sources: list[str]
    rag_sufficient: bool
    rag_error: str | None

    mcp_results: list[dict[str, Any]]
    tools_used: list[str]
    mcp_error: str | None

    new_pending_action: dict[str, Any] | None
    pending_action_changed: bool
    requires_confirmation: bool
    degraded: bool
    direct_reply: str | None
    final_reply: str
