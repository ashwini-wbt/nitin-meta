"""FastAPI entrypoint for the Meta Ads automation backend."""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings
from .rate_limit import limiter as rate_limiter
from .routers import accounts, auth, setup, upload

settings = get_settings()

from contextlib import asynccontextmanager
from .worker import start_workers

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start the background workers when FastAPI starts
    await start_workers()
    yield
    # Cleanup logic (if any) goes here

app = FastAPI(
    title="Meta Ads Automation API",
    description="Authenticate with a Meta Business account and upload campaigns / creatives.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(accounts.router)
app.include_router(setup.router)
app.include_router(upload.router)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "meta_configured": settings.is_configured}


@app.get("/api/rate-limit")
def rate_limit_state() -> dict:
    """Current view of Meta API usage (parsed from response headers)."""
    return rate_limiter.snapshot()
