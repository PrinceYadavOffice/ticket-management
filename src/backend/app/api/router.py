"""API router aggregation."""

from fastapi import APIRouter

from app.api import assistant, tickets, users

api_router = APIRouter(prefix="/api")
api_router.include_router(users.router)
api_router.include_router(tickets.router)
api_router.include_router(assistant.router)
