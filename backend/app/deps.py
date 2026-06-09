"""Shared FastAPI dependencies."""
from __future__ import annotations

from fastapi import Cookie, HTTPException, status

from . import store
from .store import Session

SESSION_COOKIE = "session_id"


async def get_session(session_id: str | None = Cookie(default=None)) -> Session | None:
    return await store.get_session(session_id)


async def require_auth(
    session_id: str | None = Cookie(default=None),
) -> Session:
    session = await store.get_session(session_id)
    if not session or not session.is_authenticated:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated with Meta. Please log in.",
        )
    return session
