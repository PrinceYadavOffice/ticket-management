"""AI assistant chat API."""

import json
from functools import lru_cache

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.assistant import memory
from app.assistant.agent import AssistantDeps, run_turn
from app.assistant.llm import GeminiLLM
from app.assistant.mcp_client import McpGateway
from app.assistant.rag import KnowledgeBase
from app.core.dependencies import ActingUser, DbSession
from app.core.exceptions import AppError

router = APIRouter(prefix="/assistant", tags=["assistant"])


@lru_cache
def get_assistant_deps() -> AssistantDeps:
    llm = GeminiLLM()
    return AssistantDeps(llm=llm, kb=KnowledgeBase(llm), gateway=McpGateway())


class ChatRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    message: str = Field(default="", max_length=2000)
    session_id: str | None = Field(default=None, alias="sessionId")
    # Sent by the Confirm / Cancel buttons; typing "yes" / "no" works too.
    confirm: bool | None = None


@router.post("/chat")
async def chat(
    payload: ChatRequest,
    db: DbSession,
    acting_user: ActingUser,
    deps: AssistantDeps = Depends(get_assistant_deps),
) -> dict:
    if not payload.message.strip() and payload.confirm is None:
        raise AppError(
            "VALIDATION_ERROR",
            "Message must not be blank",
            details={"fields": {"message": "Required"}},
            status_code=422,
        )
    session = memory.get_or_create_session(db, acting_user.id, payload.session_id)
    return await run_turn(db, acting_user, session, payload.message, payload.confirm, deps)


@router.get("/sessions")
def list_sessions(db: DbSession, acting_user: ActingUser) -> dict:
    return {
        "items": [
            {"id": s.id, "title": s.title, "updatedAt": s.updated_at.isoformat()}
            for s in memory.list_sessions(db, acting_user.id)
        ]
    }


@router.get("/sessions/{session_id}")
def get_session(session_id: str, db: DbSession, acting_user: ActingUser) -> dict:
    session = memory.get_or_create_session(db, acting_user.id, session_id)
    pending = memory.get_pending(session)
    return {
        "id": session.id,
        "title": session.title,
        "pendingAction": {"tool": pending["tool"], "args": pending["args"]} if pending else None,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "createdAt": m.created_at.isoformat(),
                **{k: v for k, v in (json.loads(m.meta) if m.meta else {}).items() if k != "proposal"},
            }
            for m in session.messages
        ],
    }
