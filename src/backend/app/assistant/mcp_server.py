"""MCP server exposing support-ticket operations as tools.

Security model (the important part):
- The server is started FOR ONE USER. The user id comes from the trusted backend
  (env var MCP_ACTING_USER_ID), never from a tool argument, so the LLM cannot
  choose or change whose data it sees.
- Every tool checks access in code via access_policy before reading or writing.
- Write tools have two phases. Without confirmed=true they only validate and
  return a preview. The agent hides `confirmed` from the LLM and sets it itself
  only after the human says yes.

Run standalone (stdio):  MCP_ACTING_USER_ID=1 python -m app.assistant.mcp_server
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import TicketPriority, TicketStatus
from app.core.exceptions import AppError
from app.models.ticket import Ticket
from app.models.user import User
from app.schemas.comment import CommentCreate
from app.schemas.ticket import TicketCreate, TicketStatusUpdate
from app.services import access_policy, comment_service, ticket_service
from app.services.status_machine import get_allowed_transitions, validate_transition

WRITE_TOOLS = {"create_ticket", "add_ticket_comment", "update_ticket_status"}

_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "have", "has", "not", "are", "was",
    "issue", "issues", "problem", "problems", "ticket", "tickets", "error", "errors", "cannot",
    "cant", "can", "unable", "about", "please", "help", "need", "when", "does", "doesnt", "our",
}


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 3 and w not in _STOPWORDS}


def _summary(ticket: Ticket) -> dict[str, Any]:
    return {
        "id": ticket.id,
        "title": ticket.title,
        "status": ticket.status,
        "priority": ticket.priority,
        "createdAt": ticket.created_at.isoformat(),
        "updatedAt": ticket.updated_at.isoformat(),
    }


def _error(code: str, message: str, details: dict | None = None) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message, "details": details or {}}}


def build_server(acting_user_id: int, session_factory: Callable[[], Session]) -> MCPServer:
    server = MCPServer(
        "support-tickets",
        instructions="Ticket tools. All calls run as one fixed, already-identified user.",
    )

    def run(fn: Callable[[Session, User], dict[str, Any]]) -> dict[str, Any]:
        """Open a DB session, load the acting user, turn app errors into results."""
        db = session_factory()
        try:
            user = db.get(User, acting_user_id)
            if user is None:
                return _error("ACTING_USER_NOT_FOUND", "The acting user does not exist")
            return fn(db, user)
        except AppError as exc:
            db.rollback()
            return _error(exc.code, exc.message, exc.details)
        except ValidationError as exc:
            db.rollback()
            fields = {".".join(str(p) for p in e["loc"]): e["msg"] for e in exc.errors()}
            return _error("VALIDATION_ERROR", "Invalid input", {"fields": fields})
        finally:
            db.close()

    def visible(db: Session, user: User, limit: int = 200) -> list[Ticket]:
        stmt = select(Ticket)
        where = access_policy.visible_tickets_filter(user)
        if where is not None:
            stmt = stmt.where(where)
        return list(db.scalars(stmt.order_by(Ticket.updated_at.desc()).limit(limit)).all())

    @server.tool()
    def get_ticket_details(ticket_id: int) -> dict[str, Any]:
        """Get the live, current details of one ticket (status, priority, comments)."""

        def work(db: Session, user: User) -> dict[str, Any]:
            access_policy.get_accessible_ticket(db, user, ticket_id)
            d = ticket_service.get_ticket_detail(db, ticket_id)
            return {
                "ok": True,
                "ticket": {
                    "id": d.id,
                    "title": d.title,
                    "description": d.description,
                    "status": d.status,
                    "priority": d.priority,
                    "createdBy": d.creator.name,
                    "assignedTo": d.assignee.name if d.assignee else None,
                    "createdAt": d.created_at.isoformat(),
                    "updatedAt": d.updated_at.isoformat(),
                    "allowedStatusTransitions": d.allowed_status_transitions,
                    "comments": [
                        {
                            "author": c.created_by.name,
                            "message": c.message,
                            "createdAt": c.created_at.isoformat(),
                        }
                        for c in d.comments
                    ],
                },
            }

        return run(work)

    @server.tool()
    def search_tickets(query: str = "", status: str = "", created_by_me: bool = False) -> dict[str, Any]:
        """Search tickets the user is allowed to see, by keywords.

        Empty query lists their most recently updated tickets (use this to find
        "my previous ticket"). Optional status filter: Open, In Progress,
        Resolved, Closed, Cancelled.
        """

        def work(db: Session, user: User) -> dict[str, Any]:
            if status and status not in {s.value for s in TicketStatus}:
                return _error(
                    "VALIDATION_ERROR",
                    "Invalid status",
                    {"allowed": [s.value for s in TicketStatus]},
                )
            tickets = visible(db, user)
            if status:
                tickets = [t for t in tickets if t.status == status]
            if created_by_me:
                tickets = [t for t in tickets if t.created_by_user_id == user.id]
            words = _tokens(query)
            if words:
                scored = []
                for t in tickets:
                    score = 2 * len(words & _tokens(t.title)) + len(words & _tokens(t.description))
                    if score:
                        scored.append((score, t))
                scored.sort(key=lambda pair: -pair[0])
                tickets = [t for _, t in scored]
            return {"ok": True, "count": len(tickets[:10]), "tickets": [_summary(t) for t in tickets[:10]]}

        return run(work)

    @server.tool()
    def create_ticket(title: str, description: str, priority: str, confirmed: bool = False) -> dict[str, Any]:
        """Create a support ticket. Priority: Low, Medium, High or Critical.

        Needs a specific title and a description of the actual problem. The user
        is asked to confirm before anything is saved.
        """

        def work(db: Session, user: User) -> dict[str, Any]:
            if priority not in {p.value for p in TicketPriority}:
                return _error(
                    "VALIDATION_ERROR",
                    "Invalid priority",
                    {"allowed": [p.value for p in TicketPriority]},
                )
            payload = TicketCreate(title=title, description=description, priority=priority)
            if not confirmed:
                new_words = _tokens(payload.title)
                duplicates = []
                for t in visible(db, user):
                    if t.created_by_user_id != user.id:
                        continue
                    if t.status in (TicketStatus.CLOSED.value, TicketStatus.CANCELLED.value):
                        continue
                    old_words = _tokens(t.title)
                    smaller = min(len(new_words), len(old_words))
                    if smaller and len(new_words & old_words) / smaller >= 0.5:
                        duplicates.append(_summary(t))
                return {
                    "ok": True,
                    "status": "needs_confirmation",
                    "preview": {
                        "title": payload.title,
                        "description": payload.description,
                        "priority": payload.priority.value,
                    },
                    "possibleDuplicates": duplicates[:5],
                }
            created = ticket_service.create_ticket(db, payload, user)
            return {"ok": True, "status": "created", "ticket": _summary(db.get(Ticket, created.id))}

        return run(work)

    @server.tool()
    def add_ticket_comment(ticket_id: int, comment: str, confirmed: bool = False) -> dict[str, Any]:
        """Add a comment to a ticket the user can access. Confirmed by the user first."""

        def work(db: Session, user: User) -> dict[str, Any]:
            ticket = access_policy.get_accessible_ticket(db, user, ticket_id)
            payload = CommentCreate(message=comment)
            if not confirmed:
                return {
                    "ok": True,
                    "status": "needs_confirmation",
                    "preview": {"ticket": _summary(ticket), "comment": payload.message},
                }
            saved = comment_service.create_comment(db, ticket_id, payload, user)
            return {"ok": True, "status": "comment_added", "commentId": saved.id, "ticket": _summary(ticket)}

        return run(work)

    @server.tool()
    def update_ticket_status(ticket_id: int, status: str, confirmed: bool = False) -> dict[str, Any]:
        """Change a ticket's status (Open, In Progress, Resolved, Closed, Cancelled).

        Only transitions allowed by the workflow succeed. Confirmed by the user first.
        """

        def work(db: Session, user: User) -> dict[str, Any]:
            ticket = access_policy.get_accessible_ticket(db, user, ticket_id)
            current = TicketStatus(ticket.status)
            if status not in {s.value for s in TicketStatus}:
                return _error(
                    "VALIDATION_ERROR",
                    "Invalid status",
                    {"allowedTransitions": get_allowed_transitions(current)},
                )
            payload = TicketStatusUpdate(status=status)
            validate_transition(current, payload.status)  # raises with allowedTransitions
            if not confirmed:
                return {
                    "ok": True,
                    "status": "needs_confirmation",
                    "preview": {
                        "ticket": _summary(ticket),
                        "fromStatus": current.value,
                        "toStatus": payload.status.value,
                    },
                }
            ticket_service.transition_status(db, ticket_id, payload)
            return {"ok": True, "status": "status_updated", "ticket": _summary(db.get(Ticket, ticket_id))}

        return run(work)

    return server


def main() -> None:
    from app.core.database import SessionLocal

    raw = os.environ.get("MCP_ACTING_USER_ID", "")
    if not raw.isdigit():
        raise SystemExit("MCP_ACTING_USER_ID must be set to a user id")
    build_server(int(raw), SessionLocal).run("stdio")


if __name__ == "__main__":
    main()
