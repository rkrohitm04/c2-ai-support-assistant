"""Application-layer authorization rules for tickets and assistant sessions."""

from __future__ import annotations

from app.core.exceptions import ForbiddenError
from app.models.ticket import Ticket
from app.models.user import User
from app.schemas.ticket import TicketStatus

ADMIN_ROLES = {"admin", "administrator", "team_lead"}
AGENT_ROLES = {"agent", "support_agent"}
REQUESTER_ALLOWED_TARGET_STATUSES = {
    TicketStatus.CANCELLED.value,
    TicketStatus.CLOSED.value,
}


class AuthorizationService:
    """Enforce role and ticket-ownership checks on the server side."""

    @staticmethod
    def is_admin(user: User) -> bool:
        return user.role.lower() in ADMIN_ROLES

    @staticmethod
    def is_agent(user: User) -> bool:
        return user.role.lower() in AGENT_ROLES

    def can_view_ticket(self, user: User, ticket: Ticket) -> bool:
        """Admins view all; agents view own/assigned; requesters view own only."""
        if self.is_admin(user):
            return True
        if self.is_agent(user):
            return ticket.created_by == user.id or ticket.assigned_to == user.id
        return ticket.created_by == user.id

    def require_view_ticket(self, user: User, ticket: Ticket) -> None:
        """Raise ForbiddenError if the user cannot read this ticket."""
        if not self.can_view_ticket(user, ticket):
            raise ForbiddenError(
                detail="Access denied: you are not authorized to view this ticket."
            )

    def require_comment_ticket(self, user: User, ticket: Ticket) -> None:
        """Users may only comment on tickets they are authorized to access."""
        if not self.can_view_ticket(user, ticket):
            raise ForbiddenError(
                detail=(
                    "Access denied: you are not authorized "
                    "to comment on this ticket."
                )
            )

    def require_transition_status(
        self,
        user: User,
        ticket: Ticket,
        target_status: str,
    ) -> None:
        """Verify ticket access and role permission for the target status."""
        if not self.can_view_ticket(user, ticket):
            raise ForbiddenError(
                detail="Access denied: you are not authorized to update this ticket."
            )
        if self.is_admin(user) or self.is_agent(user):
            return
        if target_status not in REQUESTER_ALLOWED_TARGET_STATUSES:
            raise ForbiddenError(
                detail=(
                    f"Access denied: role '{user.role}' cannot set status "
                    f"to '{target_status}'."
                )
            )

    def filter_visible_tickets(self, user: User, tickets: list[Ticket]) -> list[Ticket]:
        """Filter a ticket sequence down to records the caller may see."""
        return [t for t in tickets if self.can_view_ticket(user, t)]
