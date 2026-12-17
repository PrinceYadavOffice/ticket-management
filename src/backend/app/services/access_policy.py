"""Ticket-level access rules used by the AI assistant's tools.

Rule (enforced in code on the server, never by the LLM prompt):
- Admin: can see and act on every ticket.
- Everyone else: only tickets they created or are assigned to.

A ticket the user may not see is reported exactly like a missing ticket, so the
assistant cannot be used to probe which ticket ids exist.
"""

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.enums import UserRole
from app.core.exceptions import AppError
from app.models.ticket import Ticket
from app.models.user import User


def is_admin(user: User) -> bool:
    return user.role == UserRole.ADMIN.value


def can_access_ticket(user: User, ticket: Ticket) -> bool:
    return is_admin(user) or user.id in (ticket.created_by_user_id, ticket.assigned_to_user_id)


def visible_tickets_filter(user: User):
    """SQLAlchemy WHERE clause limiting a query to tickets the user may see."""
    if is_admin(user):
        return None
    return or_(Ticket.created_by_user_id == user.id, Ticket.assigned_to_user_id == user.id)


def get_accessible_ticket(db: Session, user: User, ticket_id: int) -> Ticket:
    ticket = db.get(Ticket, ticket_id)
    if ticket is None or not can_access_ticket(user, ticket):
        raise AppError(
            "TICKET_NOT_ACCESSIBLE",
            f"Ticket #{ticket_id} does not exist or you do not have access to it",
            details={"ticketId": ticket_id},
            status_code=404,
        )
    return ticket
