"""MCP mutation preparation, duplicate detection, and confirmation execution."""

from __future__ import annotations

from typing import Any

from app.ai.agent.routing import (
    extract_last_ticket_id,
    extract_search_keywords,
    normalize_priority,
    normalize_status,
)
from app.ai.agent.state import AssistantState
from app.ai.mcp_client import TicketMCPClientProtocol
from app.services.ticket_service import ALLOWED_TRANSITIONS


async def execute_confirmed_action(
    mcp: TicketMCPClientProtocol,
    action: dict[str, Any],
    user_id: int,
    tools_used: list[str],
    mcp_results: list[dict[str, Any]],
) -> AssistantState:
    """Execute a previously confirmed mutating MCP tool call."""
    tool_name = str(action.get("tool", ""))
    args = dict(action.get("arguments", {}))
    args["user_id"] = user_id

    res = await mcp.call_tool(tool_name, args)
    tools_used.append(tool_name)
    mcp_results.append({"tool": tool_name, "result": res})

    if not res.get("ok"):
        err = res.get("error", "unknown application error")
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "direct_reply": f"The action could not be completed: {err}.",
        }

    if tool_name == "create_ticket":
        t = res.get("ticket", {})
        reply = (
            f"Ticket #{t.get('id')} has been created with status "
            f"**{t.get('status')}** and priority **{t.get('priority')}**: "
            f"\"{t.get('title')}\"."
        )
    elif tool_name == "add_ticket_comment":
        c = res.get("comment", {})
        reply = (
            f"Comment #{c.get('id')} has been added to ticket "
            f"#{c.get('ticket_id')}."
        )
    elif tool_name == "update_ticket_status":
        t = res.get("ticket", {})
        reply = (
            f"Ticket #{t.get('id')} status has been updated to "
            f"**{t.get('status')}**."
        )
    else:
        reply = "The requested ticket operation succeeded."

    return {
        "tools_used": tools_used,
        "mcp_results": mcp_results,
        "direct_reply": reply,
    }


async def prepare_create_ticket(
    mcp: TicketMCPClientProtocol,
    plan: dict[str, Any],
    user_id: int,
    tools_used: list[str],
    mcp_results: list[dict[str, Any]],
) -> AssistantState:
    """Collect missing fields, check duplicates, and request confirmation."""
    raw_title = plan.get("title")
    raw_desc = plan.get("description")
    title = str(raw_title).strip() if raw_title else ""
    desc = str(raw_desc).strip() if raw_desc else ""
    priority = normalize_priority(plan.get("priority"))

    search_term = title or extract_search_keywords(desc)
    duplicates: list[dict[str, Any]] = []
    if search_term:
        dup_res = await mcp.call_tool(
            "search_tickets",
            {"query": search_term, "user_id": user_id, "limit": 5},
        )
        tools_used.append("search_tickets")
        mcp_results.append({"tool": "search_tickets", "result": dup_res})
        if dup_res.get("ok"):
            for item in dup_res.get("tickets", []):
                if item.get("status") in {"Open", "In Progress"}:
                    duplicates.append(item)

    missing: list[str] = []
    if not title:
        missing.append("a concise **title**")
    if not desc:
        missing.append("a brief **description** (steps, impact, affected users)")
    if not priority:
        missing.append("a **priority** (`low`, `medium`, or `high`)")

    if missing:
        pending_collect = {
            "type": "collect_create_ticket",
            "title": title or None,
            "description": desc or None,
            "priority": priority,
        }
        dup_note = ""
        if duplicates:
            dup_lines = "\n".join(
                f"- Ticket #{d['id']} ({d['status']}, {d['priority']}): "
                f"{d['title']}"
                for d in duplicates[:3]
            )
            dup_note = (
                "\n\nI also found existing active ticket(s) that may be "
                f"duplicates:\n{dup_lines}\n"
                "Let me know if you want to update one of those instead."
            )
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "new_pending_action": pending_collect,
            "pending_action_changed": True,
            "direct_reply": (
                "Before I create this ticket, please provide "
                + ", ".join(missing)
                + "."
                + dup_note
            ),
        }

    pending_confirm = {
        "type": "confirm_tool",
        "tool": "create_ticket",
        "arguments": {
            "title": title,
            "description": desc,
            "priority": priority,
        },
    }
    if duplicates:
        dup_lines = "\n".join(
            f"- Ticket #{d['id']} ({d['status']}, {d['priority']}): " f"{d['title']}"
            for d in duplicates[:3]
        )
        dup_warning = (
            "\n\n**Possible duplicate(s) found:**\n"
            f"{dup_lines}\n"
            "Let me know if you want to update an existing ticket instead, "
            "or reply **confirm** to create a new ticket."
        )
    else:
        dup_warning = (
            "\n\nReply **confirm** to create this ticket, " "or **cancel** to abort."
        )

    summary_card = (
        "Please confirm creating this support ticket:\n"
        f"- **Title:** {title}\n"
        f"- **Description:** {desc}\n"
        f"- **Priority:** {priority}"
        f"{dup_warning}"
    )
    return {
        "tools_used": tools_used,
        "mcp_results": mcp_results,
        "new_pending_action": pending_confirm,
        "pending_action_changed": True,
        "requires_confirmation": True,
        "direct_reply": summary_card,
    }


async def prepare_add_comment(
    mcp: TicketMCPClientProtocol,
    state: AssistantState,
    plan: dict[str, Any],
    user_id: int,
    tools_used: list[str],
    mcp_results: list[dict[str, Any]],
) -> AssistantState:
    """Resolve ticket target, check authorization, and request confirmation."""
    tid = plan.get("ticket_id")
    if not isinstance(tid, int):
        tid = extract_last_ticket_id(
            state.get("recent_history", []),
            state.get("session_summary", ""),
            state.get("cross_session_context", ""),
        )
    raw_comment = plan.get("comment")
    comment_text = str(raw_comment).strip() if raw_comment else ""

    if not isinstance(tid, int):
        search_res = await mcp.call_tool(
            "search_tickets",
            {"query": "", "user_id": user_id, "limit": 5},
        )
        tools_used.append("search_tickets")
        mcp_results.append({"tool": "search_tickets", "result": search_res})
        tickets = search_res.get("tickets", []) if search_res.get("ok") else []
        if len(tickets) == 1:
            tid = int(tickets[0]["id"])
        else:
            choices = "\n".join(
                f"- Ticket #{t['id']} ({t['status']}): {t['title']}"
                for t in tickets[:5]
            )
            prompt = (
                f"Here are your recent tickets:\n{choices}"
                if choices
                else "Please specify the ticket ID."
            )
            return {
                "tools_used": tools_used,
                "mcp_results": mcp_results,
                "new_pending_action": {
                    "type": "collect_add_comment",
                    "ticket_id": None,
                    "comment": comment_text or None,
                },
                "pending_action_changed": True,
                "direct_reply": (
                    f"Which ticket would you like to comment on? {prompt}"
                ),
            }

    detail_res = await mcp.call_tool(
        "get_ticket_details",
        {"ticket_id": tid, "user_id": user_id},
    )
    tools_used.append("get_ticket_details")
    mcp_results.append({"tool": "get_ticket_details", "result": detail_res})
    if not detail_res.get("ok"):
        err = detail_res.get("error", "Unable to access that ticket.")
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "direct_reply": str(err),
        }

    if not comment_text:
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "new_pending_action": {
                "type": "collect_add_comment",
                "ticket_id": tid,
                "comment": None,
            },
            "pending_action_changed": True,
            "direct_reply": (
                f"What comment text would you like me to add to ticket #{tid}?"
            ),
        }

    pending = {
        "type": "confirm_tool",
        "tool": "add_ticket_comment",
        "arguments": {"ticket_id": tid, "comment": comment_text},
    }
    return {
        "tools_used": tools_used,
        "mcp_results": mcp_results,
        "new_pending_action": pending,
        "pending_action_changed": True,
        "requires_confirmation": True,
        "direct_reply": (
            f"Please confirm adding this comment to ticket **#{tid}**:\n"
            f"> {comment_text}\n\n"
            "Reply **confirm** to post it, or **cancel** to abort."
        ),
    }


async def prepare_update_status(
    mcp: TicketMCPClientProtocol,
    state: AssistantState,
    plan: dict[str, Any],
    user_id: int,
    tools_used: list[str],
    mcp_results: list[dict[str, Any]],
) -> AssistantState:
    """Validate ticket access and state transitions before requesting confirmation."""
    tid = plan.get("ticket_id")
    if not isinstance(tid, int):
        tid = extract_last_ticket_id(
            state.get("recent_history", []),
            state.get("session_summary", ""),
            state.get("cross_session_context", ""),
        )
    target = normalize_status(plan.get("target_status"))

    if not isinstance(tid, int):
        search_res = await mcp.call_tool(
            "search_tickets",
            {"query": "", "user_id": user_id, "limit": 5},
        )
        tools_used.append("search_tickets")
        mcp_results.append({"tool": "search_tickets", "result": search_res})
        tickets = search_res.get("tickets", []) if search_res.get("ok") else []
        choices = "\n".join(
            f"- Ticket #{t['id']} ({t['status']}): {t['title']}" for t in tickets[:5]
        )
        suffix = f"\n{choices}" if choices else ""
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "direct_reply": (
                f"Please specify which ticket ID you want to update.{suffix}"
            ),
        }

    detail_res = await mcp.call_tool(
        "get_ticket_details",
        {"ticket_id": tid, "user_id": user_id},
    )
    tools_used.append("get_ticket_details")
    mcp_results.append({"tool": "get_ticket_details", "result": detail_res})
    if not detail_res.get("ok"):
        err = detail_res.get("error", "Unable to access that ticket.")
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "direct_reply": str(err),
        }

    ticket = detail_res["ticket"]
    current_status = str(ticket["status"])
    allowed = sorted(ALLOWED_TRANSITIONS.get(current_status, set()))
    allowed_str = ", ".join(allowed) if allowed else "none (terminal status)"

    if not target:
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "direct_reply": (
                f"Ticket #{tid} is currently **{current_status}**. "
                f"Allowed next statuses: {allowed_str}. "
                "Which status would you like to transition it to?"
            ),
        }

    if target not in allowed:
        return {
            "tools_used": tools_used,
            "mcp_results": mcp_results,
            "direct_reply": (
                f"Ticket #{tid} cannot transition from **{current_status}** "
                f"to **{target}**. Allowed transitions from "
                f"{current_status}: {allowed_str}."
            ),
        }

    pending = {
        "type": "confirm_tool",
        "tool": "update_ticket_status",
        "arguments": {"ticket_id": tid, "status": target},
    }
    return {
        "tools_used": tools_used,
        "mcp_results": mcp_results,
        "new_pending_action": pending,
        "pending_action_changed": True,
        "requires_confirmation": True,
        "direct_reply": (
            f"Please confirm updating ticket **#{tid}** "
            f"(\"{ticket['title']}\") from **{current_status}** "
            f"to **{target}**.\n\n"
            "Reply **confirm** to proceed, or **cancel** to abort."
        ),
    }
