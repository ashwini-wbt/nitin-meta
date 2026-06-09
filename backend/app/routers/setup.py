"""Calendar setup endpoints.

When a user first connects an ad_account, we pre-build:
  - 12 campaigns (one per month of the year)        — OUTCOME_SALES, PAUSED
  - one ad_set per day of each month (~365 ad_sets) — LINK_CLICKS / IMPRESSIONS,
                                                       India targeting, ₹100/day, PAUSED

After setup is complete, every uploaded ad is routed to the campaign for the
date's month and the ad_set for the date's day. The user never creates a
campaign/ad_set themselves again.

Endpoints:
  POST /api/accounts/setup           -> start (or resume) setup for an account
  GET  /api/accounts/setup           -> list all setups for this session
  GET  /api/accounts/setup/{acct_id} -> current state of one setup (poll this)
"""
from __future__ import annotations

import asyncio
import calendar as cal
import datetime as dt
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException

from .. import store
from ..deps import require_auth
from ..meta_client import MetaApiError, MetaClient
from ..models import (
    CALENDAR_DEFAULTS,
    CalendarDayEntry,
    CalendarMonthEntry,
    CalendarSetupRequest,
    CalendarSetupStatus,
)
from ..store import Session

router = APIRouter(prefix="/api/accounts", tags=["setup"])

MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]

# Run a few Meta create calls in parallel to keep setup tolerable
# (~377 entities). The MetaClient already throttles itself based on
# response headers, so this is more of an upper bound than a fine-tune.
PARALLELISM = 3
AUTO_RETRY_DELAY_SECONDS = 5
_ACTIVE_SETUP_TASKS: dict[str, asyncio.Task] = {}


# --------------------------------------------------------------------------- #
# Helpers — convert the dict-shaped setup that lives on the session into the
# Pydantic response model.
# --------------------------------------------------------------------------- #
def _setup_to_status(setup: dict) -> CalendarSetupStatus:
    by_month: dict[str, dict] = setup.get("by_month") or {}
    by_date: dict[str, dict] = setup.get("by_date") or {}

    months: list[CalendarMonthEntry] = []
    for month_key in sorted(by_month.keys()):
        m = by_month[month_key]
        day_entries = [
            CalendarDayEntry(
                date=d_key,
                campaign_id=d["campaign_id"],
                adset_id=d["adset_id"],
                name=d.get("name", d_key),
            )
            for d_key, d in sorted(by_date.items())
            if d.get("month") == month_key
        ]
        months.append(
            CalendarMonthEntry(
                month=month_key,
                campaign_id=m["campaign_id"],
                name=m.get("name", month_key),
                days=day_entries,
            )
        )

    return CalendarSetupStatus(
        ad_account_id=setup["ad_account_id"],
        page_id=setup.get("page_id"),
        year=setup.get("year"),
        status=setup.get("status", "pending"),
        progress_done=setup.get("progress_done", 0),
        progress_total=setup.get("progress_total", 0),
        error=setup.get("error"),
        started_at=setup.get("started_at"),
        completed_at=setup.get("completed_at"),
        months=months,
    )


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _setup_task_key(user_id: str, ad_account_id: str, year: int) -> str:
    return f"{user_id}:{ad_account_id}:{year}"


def _schedule_setup_task(session_id: str, user_id: str, ad_account_id: str, year: int) -> None:
    key = _setup_task_key(user_id, ad_account_id, year)
    existing = _ACTIVE_SETUP_TASKS.get(key)
    if existing and not existing.done():
        return

    task = asyncio.create_task(_run_setup(session_id, ad_account_id, year))
    _ACTIVE_SETUP_TASKS[key] = task

    def _cleanup(_task: asyncio.Task) -> None:
        current = _ACTIVE_SETUP_TASKS.get(key)
        if current is _task:
            _ACTIVE_SETUP_TASKS.pop(key, None)

    task.add_done_callback(_cleanup)


# --------------------------------------------------------------------------- #
# The actual setup worker — runs in the background.
# --------------------------------------------------------------------------- #
async def _run_setup(session_id: str, ad_account_id: str, year: Optional[int] = None) -> None:
    session = await store.get_session(session_id)
    if not session or not session.is_authenticated:
        return

    user_id = session.user_id
    if not user_id:
        return
    setup = await store.get_user_setup(user_id, ad_account_id, year)
    if not setup:
        setup = await store.get_user_setup(user_id, ad_account_id)
    if not setup:
        return

    async def _persist() -> None:
        await store.put_user_setup(user_id, ad_account_id, setup)

    def _recompute_progress() -> None:
        setup["progress_done"] = len(setup.get("by_month") or {}) + len(setup.get("by_date") or {})

    year = setup["year"]
    client = MetaClient(session.access_token)

    daily_budget_minor = CALENDAR_DEFAULTS["daily_budget_major"] * 100
    targeting = {
        "geo_locations": {"countries": CALENDAR_DEFAULTS["countries"]},
        "age_min": CALENDAR_DEFAULTS["age_min"],
        "age_max": CALENDAR_DEFAULTS["age_max"],
    }

    setup["status"] = "running"
    setup["started_at"] = _now_iso()
    setup["error"] = None
    _recompute_progress()
    await _persist()

    while True:
        try:
            # ------------------------------------------------------------------ #
            # 1. Create the 12 monthly campaigns in parallel (small fan-out).
            # ------------------------------------------------------------------ #
            sem = asyncio.Semaphore(PARALLELISM)

            existing_campaigns = {
                c.get("name"): c
                for c in await client.list_campaigns(ad_account_id)
                if c.get("id") and c.get("name")
            }

            async def _make_campaign(month_index: int) -> tuple[str, dict]:
                month_num = month_index + 1
                month_key = f"{year}-{month_num:02d}"
                name = f"WBT {month_key} {MONTH_NAMES[month_index]}"
                existing = existing_campaigns.get(name)
                if existing:
                    return month_key, {"campaign_id": existing["id"], "name": name}
                async with sem:
                    resp = await client.create_campaign(
                        ad_account_id=ad_account_id,
                        name=name,
                        objective=CALENDAR_DEFAULTS["objective"],
                        status=CALENDAR_DEFAULTS["campaign_status"],
                    )
                return month_key, {"campaign_id": resp["id"], "name": name}

            pending_months = [
                i for i in range(12)
                if f"{year}-{i + 1:02d}" not in (setup.get("by_month") or {})
            ]
            results = await asyncio.gather(
                *[_make_campaign(i) for i in pending_months],
                return_exceptions=True,
            )
            by_month = dict(setup.get("by_month") or {})
            for r in results:
                if isinstance(r, Exception):
                    raise r
                month_key, payload = r
                by_month[month_key] = payload
                setup["by_month"] = by_month
                _recompute_progress()
                await _persist()

            # ------------------------------------------------------------------ #
            # 2. Create daily ad_sets for every day of every month.
            # ------------------------------------------------------------------ #
            by_date = dict(setup.get("by_date") or {})

            existing_adsets_by_campaign: dict[str, dict[str, dict]] = {}

            async def _make_adset(date_key: str, month_key: str, campaign_id: str) -> tuple[str, dict]:
                name = date_key
                existing = existing_adsets_by_campaign.get(campaign_id, {}).get(name)
                if existing:
                    return date_key, {
                        "campaign_id": campaign_id,
                        "adset_id": existing["id"],
                        "name": name,
                        "month": month_key,
                    }
                async with sem:
                    resp = await client.create_ad_set(
                        ad_account_id=ad_account_id,
                        name=name,
                        campaign_id=campaign_id,
                        daily_budget_minor=daily_budget_minor,
                        optimization_goal=CALENDAR_DEFAULTS["optimization_goal"],
                        billing_event=CALENDAR_DEFAULTS["billing_event"],
                        targeting=targeting,
                        status=CALENDAR_DEFAULTS["adset_status"],
                    )
                return date_key, {
                    "campaign_id": campaign_id,
                    "adset_id": resp["id"],
                    "name": name,
                    "month": month_key,
                }

            adset_tasks: list[asyncio.Task] = []
            for month_index in range(12):
                month_num = month_index + 1
                month_key = f"{year}-{month_num:02d}"
                campaign_id = by_month[month_key]["campaign_id"]
                existing_adsets_by_campaign[campaign_id] = {
                    a.get("name"): a
                    for a in await client.list_ad_sets(campaign_id)
                    if a.get("id") and a.get("name")
                }
                days_in_month = cal.monthrange(year, month_num)[1]
                for day in range(1, days_in_month + 1):
                    date_key = f"{year}-{month_num:02d}-{day:02d}"
                    if date_key in by_date:
                        continue
                    adset_tasks.append(_make_adset(date_key, month_key, campaign_id))

            CHUNK = 20
            for i in range(0, len(adset_tasks), CHUNK):
                chunk = adset_tasks[i : i + CHUNK]
                chunk_results = await asyncio.gather(*chunk, return_exceptions=True)
                for r in chunk_results:
                    if isinstance(r, Exception):
                        raise r
                    date_key, payload = r
                    by_date[date_key] = payload
                    setup["by_date"] = by_date
                    _recompute_progress()
                await _persist()

            setup["status"] = "complete"
            setup["completed_at"] = _now_iso()
            setup["error"] = None
            await _persist()
            return

        except MetaApiError as exc:
            meta_err = exc.payload.get("error") if isinstance(exc.payload, dict) else None
            setup["status"] = "error"
            setup["error"] = f"Meta API error: {exc!s}" + (
                f" (code={meta_err.get('code')}, subcode={meta_err.get('error_subcode')})"
                if isinstance(meta_err, dict) else ""
            )
            await _persist()
        except Exception as exc:  # pragma: no cover - defensive
            setup["status"] = "error"
            setup["error"] = f"Unexpected error during setup: {exc!s}"
            await _persist()

        await asyncio.sleep(AUTO_RETRY_DELAY_SECONDS)
        session = await store.get_session(session_id)
        if not session or not session.is_authenticated:
            return
        setup = await store.get_user_setup(user_id, ad_account_id, year)
        if not setup:
            return
        setup["status"] = "pending"
        await _persist()


def _compute_total(year: int) -> int:
    """12 campaigns + (days in each month) ad_sets."""
    months = 12
    days = sum(cal.monthrange(year, m)[1] for m in range(1, 13))
    return months + days


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
@router.post("/setup", response_model=CalendarSetupStatus)
async def start_setup(
    payload: CalendarSetupRequest,
    session: Session = Depends(require_auth),
):
    """Kick off (or resume) the year's campaign + adset pre-build."""
    ad_account_id = payload.ad_account_id
    year = payload.year or dt.date.today().year
    user_id = session.user_id
    if not user_id:
        raise HTTPException(status_code=401, detail="No user_id on session.")

    existing = await store.get_user_setup(user_id, ad_account_id, year)
    if not existing:
        existing = await store.get_user_setup(user_id, ad_account_id)
    if existing and existing.get("status") == "running":
        return _setup_to_status(existing)

    if existing and existing.get("status") == "complete" and existing.get("year") == year:
        # Already done for this year — return as-is.
        return _setup_to_status(existing)

    # Fresh (or resumable) setup
    setup = existing if existing and existing.get("year") == year else {
        "ad_account_id": ad_account_id,
        "page_id": payload.page_id,
        "year": year,
        "status": "pending",
        "progress_done": 0,
        "progress_total": _compute_total(year),
        "error": None,
        "started_at": None,
        "completed_at": None,
        "by_month": {},
        "by_date": {},
    }
    setup["page_id"] = payload.page_id
    setup["status"] = "pending"
    setup["error"] = None
    setup["progress_done"] = len(setup.get("by_month") or {}) + len(setup.get("by_date") or {})
    setup["progress_total"] = _compute_total(year)
    await store.put_user_setup(user_id, ad_account_id, setup)

    _schedule_setup_task(session.session_id, user_id, ad_account_id, year)
    return _setup_to_status(setup)


@router.get("/setup", response_model=list[CalendarSetupStatus])
async def list_setups(session: Session = Depends(require_auth)):
    """All setups for the logged-in Meta user (survives logout/login)."""
    setups = await store.get_user_setups(session.user_id)
    for setup in setups.values():
        if setup.get("status") != "complete":
            _schedule_setup_task(
                session.session_id,
                session.user_id,
                setup["ad_account_id"],
                setup["year"],
            )
    return [_setup_to_status(s) for s in setups.values()]


@router.get("/setup/{ad_account_id}", response_model=CalendarSetupStatus)
async def get_setup(ad_account_id: str, session: Session = Depends(require_auth)):
    """Poll this to watch setup progress / fetch the finished calendar."""
    setup = await store.get_user_setup(session.user_id, ad_account_id, dt.date.today().year)
    if not setup:
        setup = await store.get_user_setup(session.user_id, ad_account_id)
    if not setup:
        raise HTTPException(
            status_code=404,
            detail=f"No setup exists for ad_account {ad_account_id}. POST /api/accounts/setup first.",
        )
    if setup.get("status") != "complete":
        _schedule_setup_task(
            session.session_id,
            session.user_id,
            setup["ad_account_id"],
            setup["year"],
        )
    return _setup_to_status(setup)
