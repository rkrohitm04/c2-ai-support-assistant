"""Tests enforcing server-side authorization and state rules in MCP tools."""

from __future__ import annotations

from typing import Any

import app.mcp_server.server as mcp_server


def test_requester_cannot_read_or_comment_on_other_users_ticket(
    ai_env: dict[str, Any],
) -> None:
    read_res = mcp_server.get_ticket_details(ticket_id=201, user_id=1)
    assert read_res["ok"] is False
    assert read_res["code"] == "FORBIDDEN"

    comment_res = mcp_server.add_ticket_comment(
        ticket_id=201, comment="Snooping", user_id=1
    )
    assert comment_res["ok"] is False
    assert comment_res["code"] == "FORBIDDEN"


def test_agent_sees_assigned_only_while_admin_sees_all(
    ai_env: dict[str, Any],
) -> None:
    agent_unassigned = mcp_server.get_ticket_details(ticket_id=201, user_id=2)
    assert agent_unassigned["ok"] is False
    assert agent_unassigned["code"] == "FORBIDDEN"

    agent_assigned = mcp_server.get_ticket_details(ticket_id=101, user_id=2)
    assert agent_assigned["ok"] is True
    assert agent_assigned["ticket"]["id"] == 101

    admin_any = mcp_server.get_ticket_details(ticket_id=201, user_id=3)
    assert admin_any["ok"] is True
    assert admin_any["ticket"]["id"] == 201


def test_search_filters_out_unauthorized_tickets(ai_env: dict[str, Any]) -> None:
    req1 = mcp_server.search_tickets(query="payroll", user_id=1)
    assert req1["ok"] is True
    assert req1["count"] == 0

    req4 = mcp_server.search_tickets(query="payroll", user_id=4)
    assert req4["ok"] is True
    assert req4["count"] == 1
    assert req4["tickets"][0]["id"] == 201


def test_status_transition_enforces_roles_and_state_machine(
    ai_env: dict[str, Any],
) -> None:
    # Requester cannot move Open -> In Progress (agent/admin only)
    forbidden = mcp_server.update_ticket_status(
        ticket_id=101, status="In Progress", user_id=1
    )
    assert forbidden["ok"] is False
    assert forbidden["code"] == "FORBIDDEN"

    # Invalid transition: Open -> Closed is rejected by state machine
    invalid = mcp_server.update_ticket_status(ticket_id=101, status="Closed", user_id=3)
    assert invalid["ok"] is False
    assert invalid["code"] == "INVALID_STATUS_TRANSITION"

    # Valid transition: requester cancels own Open ticket
    ok = mcp_server.update_ticket_status(ticket_id=101, status="Cancelled", user_id=1)
    assert ok["ok"] is True
    assert ok["ticket"]["status"] == "Cancelled"
