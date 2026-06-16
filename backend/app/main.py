"""FastAPI entrypoint for the Meta Ads automation backend."""
from __future__ import annotations

from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .rate_limit import limiter as rate_limiter
from .routers import accounts, auth, setup, upload
from .db.base import get_db_session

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
    allow_origins=[
        settings.frontend_url, 
        "https://nitin-meta.vercel.app",
        "https://nitin-meta-jt17tmj47-ashwini-wbts-projects.vercel.app"
    ],
    allow_origin_regex=r"https://.*vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(accounts.router)
app.include_router(setup.router)
app.include_router(upload.router)


@app.get("/api/health")
async def health(db: AsyncSession = Depends(get_db_session)) -> dict:
    try:
        await db.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception as e:
        db_status = f"error: {str(e)}"
        
    return {
        "status": "ok", 
        "meta_configured": settings.is_configured,
        "db_status": db_status
    }


@app.get("/api/rate-limit")
def rate_limit_state() -> dict:
    """Current view of Meta API usage (parsed from response headers)."""
    return rate_limiter.snapshot()
