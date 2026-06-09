"""Meta (Facebook) OAuth login flow.

Flow:
  1. GET /api/auth/login   -> creates a session row, returns the FB OAuth URL
  2. user authorizes on facebook.com
  3. Facebook redirects to /api/auth/callback?code=...&state=...
  4. we exchange the code for a (long-lived) token, persist it on the session
     row + upsert the user row, and redirect back to the frontend.
"""
from __future__ import annotations

import secrets
import time
from urllib.parse import urlencode

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .. import store
from ..config import get_settings
from ..deps import SESSION_COOKIE, get_session
from ..meta_client import MetaApiError, MetaClient
from ..models import AuthStatus
from ..store import Session

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/status", response_model=AuthStatus)
async def status(session: Session | None = Depends(get_session)) -> AuthStatus:
    settings = get_settings()
    if session and session.is_authenticated:
        return AuthStatus(
            authenticated=True,
            configured=settings.is_configured,
            user_id=session.user_id,
            user_name=session.user_name,
        )
    return AuthStatus(authenticated=False, configured=settings.is_configured)


@router.get("/login")
async def login() -> JSONResponse:
    """Return the Facebook authorization URL and set a session cookie."""
    settings = get_settings()
    if not settings.is_configured:
        raise HTTPException(
            status_code=500,
            detail="Server is missing META_APP_ID / META_APP_SECRET. "
            "Copy .env.example to .env and fill them in.",
        )

    session = await store.create_session()
    state = secrets.token_urlsafe(16)
    await store.update_session(session.session_id, oauth_state=state)

    query = urlencode(
        {
            "client_id": settings.meta_app_id,
            "redirect_uri": settings.meta_redirect_uri,
            "state": state,
            "scope": ",".join(settings.scopes_list),
            "response_type": "code",
        }
    )
    auth_url = f"https://www.facebook.com/{settings.meta_graph_version}/dialog/oauth?{query}"

    response = JSONResponse({"auth_url": auth_url})
    response.set_cookie(
        SESSION_COOKIE,
        session.session_id,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,
    )
    return response


@router.get("/callback")
async def callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    session_id: str | None = Cookie(default=None),
):
    settings = get_settings()
    session = await store.get_session(session_id)

    def fail(reason: str) -> RedirectResponse:
        return RedirectResponse(f"{settings.frontend_url}/?auth_error={reason}")

    if error:
        return fail(error)
    # If callback arrives on a different host (e.g. ngrok), the cookie may not
    # come through. Fall back to looking up the session via the OAuth state.
    if not session and state:
        session = await store.find_session_by_oauth_state(state)
    if not session:
        return fail("no_session")
    if not state or state != session.oauth_state:
        return fail("state_mismatch")
    if not code:
        return fail("missing_code")

    client = MetaClient()
    try:
        token_resp = await client.exchange_code_for_token(code)
        short_token = token_resp.get("access_token")
        client.access_token = short_token

        try:
            long_resp = await client.exchange_for_long_lived_token(short_token)
            token = long_resp.get("access_token", short_token)
            expires_in = long_resp.get("expires_in")
        except MetaApiError:
            token = short_token
            expires_in = token_resp.get("expires_in")

        client.access_token = token
        me = await client.get_me()
    except MetaApiError:
        return fail("token_exchange_failed")

    user_id = me.get("id")
    user_name = me.get("name")
    if user_id:
        await store.upsert_user(user_id, user_name)

    await store.update_session(
        session.session_id,
        access_token=token,
        token_expires_at=(time.time() + expires_in) if expires_in else None,
        user_id=user_id,
        user_name=user_name,
        oauth_state=None,
    )

    return RedirectResponse(f"{settings.frontend_url}/?auth=success")


@router.post("/logout")
async def logout(session_id: str | None = Cookie(default=None)) -> JSONResponse:
    await store.delete_session(session_id)
    response = JSONResponse({"ok": True})
    response.delete_cookie(SESSION_COOKIE)
    return response
