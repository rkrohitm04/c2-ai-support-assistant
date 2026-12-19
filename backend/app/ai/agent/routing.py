"""Deterministic extraction, slot-merging, and fallback routing helpers."""

from __future__ import annotations

import re
from typing import Any

TICKET_ID_RE = re.compile(r"(?:#|ticket\s*#?|tck[-_\s]?)(\d+)", re.IGNORECASE)

PRIORITY_MAP = {
    "p1": "high",
    "p2": "high",
    "critical": "high",
    "urgent": "high",
    "high": "high",
    "p3": "medium",
    "medium": "medium",
    "normal": "medium",
    "p4": "low",
    "low": "low",
    "minor": "low",
}

STATUS_ALIASES = {
    "open": "Open",
    "in progress": "In Progress",
    "in_progress": "In Progress",
    "resolved": "Resolved",
    "resolve": "Resolved",
    "closed": "Closed",
    "close": "Closed",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
    "cancel": "Cancelled",
}

CREATE_TRIGGERS = (
    "create a ticket",
    "open a ticket",
    "file a ticket",
    "new ticket",
)
COMMENT_TRIGGERS = (
    "add a comment",
    "add comment",
    "comment on",
    "leave a comment",
)
FOLLOWUP_TRIGGERS = (
    "yesterday",
    "earlier",
    "any update",
    "my ticket",
    "my tickets",
    "previous ticket",
    "follow up",
)
STOP_WORDS = {
    "what",
    "is",
    "the",
    "any",
    "there",
    "update",
    "updates",
    "status",
    "about",
    "my",
    "previous",
    "ticket",
    "tickets",
    "contacted",
    "you",
    "yesterday",
    "earlier",
    "last",
    "week",
    "for",
    "an",
    "a",
    "to",
    "on",
    "in",
    "of",
    "with",
    "please",
    "check",
    "show",
    "me",
    "issue",
    "problem",
    "create",
    "open",
    "new",
    "add",
    "comment",
    "cancel",
    "close",
}


def extract_ticket_id(text: str) -> int | None:
    """Extract an integer ticket ID from patterns like #123 or TCK-123."""
    match = TICKET_ID_RE.search(text)
    return int(match.group(1)) if match else None


def extract_last_ticket_id(
    recent_history: list[dict[str, str]],
    session_summary: str,
    cross_session_context: str,
) -> int | None:
    """Find the most recently referenced ticket ID across memory layers."""
    for msg in reversed(recent_history):
        found = extract_ticket_id(msg.get("content", ""))
        if found is not None:
            return found
    for blob in (session_summary, cross_session_context):
        matches = TICKET_ID_RE.findall(blob)
        if matches:
            return int(matches[-1])
    return None


def normalize_priority(raw: Any) -> str | None:
    """Map natural-language or P1-P4 priority values to backend enum values."""
    if not isinstance(raw, str):
        return None
    return PRIORITY_MAP.get(raw.strip().lower())


def normalize_status(raw: Any) -> str | None:
    """Map status synonyms to exact backend TicketStatus strings."""
    if not isinstance(raw, str):
        return None
    return STATUS_ALIASES.get(raw.strip().lower())


def extract_search_keywords(text: str) -> str:
    """Extract up to 4 domain keywords for MCP ticket search."""
    words = re.findall(r"[a-zA-Z0-9]{3,}", text.lower())
    keywords = [w for w in words if w not in STOP_WORDS]
    return " ".join(keywords[:4])


def merge_create_fields(
    pending: dict[str, Any],
    message: str,
) -> dict[str, Any]:
    """Merge follow-up user details into an in-progress ticket creation draft."""
    merged = dict(pending)
    merged["route"] = "prepare_create_ticket"
    lower = message.lower()
    for token, mapped in PRIORITY_MAP.items():
        if re.search(rf"\b{re.escape(token)}\b", lower):
            merged["priority"] = mapped
            break

    title_m = re.search(r"title\s*[:=-]\s*([^\n,;]+)", message, re.I)
    desc_m = re.search(r"description\s*[:=-]\s*(.+)", message, re.I)
    if title_m:
        merged["title"] = title_m.group(1).strip()
    if desc_m:
        merged["description"] = desc_m.group(1).strip()

    if not title_m and not desc_m:
        cleaned = re.sub(
            r"\b(priority\s*[:=-]?\s*)?"
            r"(p1|p2|p3|p4|critical|urgent|high|medium|low)\b",
            "",
            message,
            flags=re.I,
        ).strip(" ,.-:")
        if cleaned:
            if not merged.get("title"):
                merged["title"] = cleaned[:100]
            if not merged.get("description"):
                merged["description"] = message.strip()
    return merged


def merge_comment_fields(
    pending: dict[str, Any],
    message: str,
) -> dict[str, Any]:
    """Merge follow-up ticket ID or comment text into a pending comment draft."""
    merged = dict(pending)
    merged["route"] = "prepare_add_comment"
    tid = extract_ticket_id(message)
    if tid is not None:
        merged["ticket_id"] = tid
    if not merged.get("comment"):
        stripped = TICKET_ID_RE.sub("", message).strip(" :,-")
        if stripped:
            merged["comment"] = stripped
    return merged


def heuristic_plan(
    message: str,
    recent_history: list[dict[str, str]],
    session_summary: str,
    cross_session_context: str,
) -> dict[str, Any]:
    """Deterministic fallback router when LLM planning is unavailable."""
    lower = message.lower()
    explicit_id = extract_ticket_id(message)
    inferred_id = explicit_id or extract_last_ticket_id(
        recent_history, session_summary, cross_session_context
    )

    if any(k in lower for k in CREATE_TRIGGERS):
        prio = None
        for token, mapped in PRIORITY_MAP.items():
            if re.search(rf"\b{re.escape(token)}\b", lower):
                prio = mapped
                break
        return {
            "route": "prepare_create_ticket",
            "title": None,
            "description": None,
            "priority": prio,
            "needs_rag": False,
        }

    if any(k in lower for k in COMMENT_TRIGGERS):
        comment_match = re.search(
            r"(?:saying|comment:|note:|that)\s+[\"']?(.+?)[\"']?$",
            message,
            re.I,
        )
        return {
            "route": "prepare_add_comment",
            "ticket_id": inferred_id,
            "comment": comment_match.group(1).strip() if comment_match else None,
            "needs_rag": False,
        }

    if any(k in lower for k in ("cancel", "close", "resolve", "mark as")) and (
        "ticket" in lower or inferred_id is not None
    ):
        target = None
        for key, val in STATUS_ALIASES.items():
            if key in lower:
                target = val
                break
        return {
            "route": "prepare_update_status",
            "ticket_id": inferred_id,
            "target_status": target,
            "needs_rag": False,
        }

    if explicit_id is not None:
        return {
            "route": "mcp_get_ticket",
            "ticket_id": explicit_id,
            "needs_rag": False,
        }

    if any(k in lower for k in FOLLOWUP_TRIGGERS):
        kw = extract_search_keywords(message)
        if not kw and cross_session_context:
            kw = extract_search_keywords(cross_session_context)
        return {
            "route": "mcp_search_tickets",
            "ticket_id": inferred_id,
            "search_query": kw,
            "needs_rag": False,
        }

    return {"route": "rag", "needs_rag": True}
