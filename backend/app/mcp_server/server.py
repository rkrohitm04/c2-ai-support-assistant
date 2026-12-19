"""Official MCP server exposing authorized Support Ticket operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from app.core.exceptions import AppError
from app.db.session import SessionLocal
from app.models.ticket import Ticket
from app.models.user import User
from app.repositories.comment_repository import CommentRepository
from app.repositories.ticket_repository import TicketRepository
from app.repositories.user_repository import UserRepository
from app.schemas.comment import CommentCreate
from app.schemas.ticket import Priority, TicketCreate, TicketFilters, TicketStatus
from app.services.authorization import AuthorizationService
from app.services.comment_service import CommentService
from app.services.ticket_service import TicketService

mcp = MCPServer("support-ticket-mcp")
_auth = AuthorizationService()


def _serialize_ticket(
    ticket: Ticket,
    *,
    include_comments: bool = False,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": ticket.id,
        "title": ticket.title,
        "description": ticket.description,
        "priority": ticket.priority,
        "status": ticket.status,
        "assigned_to": ticket.assigned_to,
        "created_by": ticket.created_by,
        "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
        "updated_at": ticket.updated_at.isoformat() if ticket.updated_at else None,
    }
    if include_comments:
        data["comments"] = [
            {
                "id": c.id,
                "message": c.message,
                "created_by": c.created_by,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in ticket.comments
        ]
    return data


def _run_with_user(
    user_id: int,
    handler: Callable[[User, TicketService, CommentService], dict[str, Any]],
) -> dict[str, Any]:
    """Open a DB session, authenticate user_id, and map domain errors cleanly."""
    with SessionLocal() as db:
        user_repo = UserRepository(db)
        user = user_repo.get_by_id(user_id)
        if user is None:
            return {
                "ok": False,
                "code": "INVALID_USER_HEADER",
                "error": f"Unknown user id: {user_id}",
            }
        ticket_repo = TicketRepository(db)
        comment_repo = CommentRepository(db)
        ticket_svc = TicketService(ticket_repo, user_repo, db)
        comment_svc = CommentService(comment_repo, ticket_repo, user_repo, db)
        try:
            return handler(user, ticket_svc, comment_svc)
        except AppError as exc:
            return {"ok": False, "code": exc.code, "error": exc.detail}
        except ValidationError as exc:
            return {"ok": False, "code": "VALIDATION_ERROR", "error": str(exc)}
        except ValueError as exc:
            return {"ok": False, "code": "VALIDATION_ERROR", "error": str(exc)}


def get_ticket_details(ticket_id: int, user_id: int) -> dict[str, Any]:
    """Retrieve live ticket details and comments if caller is authorized."""

    def _op(
        user: User,
        ticket_svc: TicketService,
        _comment_svc: CommentService,
    ) -> dict[str, Any]:
        ticket = ticket_svc.get(ticket_id)
        _auth.require_view_ticket(user, ticket)
        return {"ok": True, "ticket": _serialize_ticket(ticket, include_comments=True)}

    return _run_with_user(user_id, _op)


def search_tickets(
    query: str,
    user_id: int,
    status: str | None = None,
    priority: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Search live tickets visible to the authenticated caller."""

    def _op(
        user: User,
        ticket_svc: TicketService,
        _comment_svc: CommentService,
    ) -> dict[str, Any]:
        status_enum = TicketStatus(status) if status else None
        priority_enum = Priority(priority.lower()) if priority else None
        filters = TicketFilters(
            q=query.strip() or None,
            status=status_enum,
            priority=priority_enum,
        )
        items, _ = ticket_svc.list(filters, skip=0, limit=100)
        visible = _auth.filter_visible_tickets(user, items)[: max(1, min(limit, 50))]
        return {
            "ok": True,
            "count": len(visible),
            "tickets": [_serialize_ticket(t) for t in visible],
        }

    return _run_with_user(user_id, _op)


def create_ticket(
    title: str,
    description: str,
    priority: str,
    user_id: int,
    assigned_to: int | None = None,
) -> dict[str, Any]:
    """Create a new support ticket for the authenticated caller."""

    def _op(
        user: User,
        ticket_svc: TicketService,
        _comment_svc: CommentService,
    ) -> dict[str, Any]:
        payload = TicketCreate(
            title=title,
            description=description,
            priority=Priority(priority.lower()),
            assigned_to=assigned_to,
        )
        ticket = ticket_svc.create(payload, created_by=user.id)
        return {"ok": True, "ticket": _serialize_ticket(ticket)}

    return _run_with_user(user_id, _op)


def add_ticket_comment(
    ticket_id: int,
    comment: str,
    user_id: int,
) -> dict[str, Any]:
    """Append a comment to an authorized ticket."""

    def _op(
        user: User,
        ticket_svc: TicketService,
        comment_svc: CommentService,
    ) -> dict[str, Any]:
        ticket = ticket_svc.get(ticket_id)
        _auth.require_comment_ticket(user, ticket)
        created = comment_svc.add_comment(
            ticket_id,
            CommentCreate(message=comment),
            created_by=user.id,
        )
        return {
            "ok": True,
            "comment": {
                "id": created.id,
                "ticket_id": created.ticket_id,
                "message": created.message,
                "created_by": created.created_by,
                "created_at": (
                    created.created_at.isoformat() if created.created_at else None
                ),
            },
        }

    return _run_with_user(user_id, _op)


def update_ticket_status(
    ticket_id: int,
    status: str,
    user_id: int,
) -> dict[str, Any]:
    """Transition an authorized ticket through the enforced state machine."""

    def _op(
        user: User,
        ticket_svc: TicketService,
        _comment_svc: CommentService,
    ) -> dict[str, Any]:
        ticket = ticket_svc.get(ticket_id)
        target = TicketStatus(status).value
        _auth.require_transition_status(user, ticket, target)
        updated = ticket_svc.transition_status(ticket_id, target)
        return {"ok": True, "ticket": _serialize_ticket(updated)}

    return _run_with_user(user_id, _op)


for _tool_fn in (
    get_ticket_details,
    search_tickets,
    create_ticket,
    add_ticket_comment,
    update_ticket_status,
):
    mcp.tool()(_tool_fn)


if __name__ == "__main__":
    mcp.run(transport="stdio")
