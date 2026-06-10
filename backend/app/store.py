"""Async, DB-backed store. Replaces the legacy JSON session_store.

The ``Session`` dataclass is kept as a lightweight transport shape that
non-DB code can pass around. All persistence happens against Postgres via
the SQLAlchemy ORM models in ``app/db/models.py``.

Surface (all coroutines):
  await store.create_session() -> Session
  await store.get_session(sid) -> Session | None
  await store.update_session(sid, **fields) -> None
  await store.delete_session(sid) -> None
  await store.find_session_by_oauth_state(state) -> Session | None
  await store.upsert_user(user_id, user_name) -> None

  await store.get_user_setups(user_id) -> dict[ad_account_id, dict]
  await store.get_user_setup(user_id, ad_account_id) -> dict | None
  await store.put_user_setup(user_id, ad_account_id, setup) -> None
  await store.get_route_for_date(user_id, ad_account_id, "YYYY-MM-DD")
      -> {page_id, campaign_id, campaign_name, adset_id, adset_name, ...}

  await store.list_uploads(user_id, limit=200) -> list[dict]
  await store.add_upload(user_id, record) -> None
"""
from __future__ import annotations

import datetime as dt
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import selectinload

from .db.base import async_session_factory
from .db.models import (
    AdSet,
    AdUpload,
    CalendarSetup,
    Campaign,
    MetaUser,
    OAuthSession,
)


# --------------------------------------------------------------------------- #
# Transport dataclass — what routers receive from require_auth.
# --------------------------------------------------------------------------- #
@dataclass
class Session:
    session_id: str
    access_token: Optional[str] = None
    token_expires_at: Optional[float] = None  # epoch seconds (legacy shape)
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    oauth_state: Optional[str] = None
    created_at: float = field(default_factory=time.time)

    @property
    def is_authenticated(self) -> bool:
        if not self.access_token:
            return False
        if self.token_expires_at and self.token_expires_at < time.time():
            return False
        return True


def _to_session(row: OAuthSession) -> Session:
    return Session(
        session_id=row.session_id,
        access_token=row.access_token,
        token_expires_at=(
            row.token_expires_at.timestamp() if row.token_expires_at else None
        ),
        user_id=row.user_id,
        user_name=row.user.user_name if row.user else None,
        oauth_state=row.oauth_state,
        created_at=row.created_at.timestamp() if row.created_at else time.time(),
    )


def _setup_to_dict(row: CalendarSetup) -> dict:
    return {
        "ad_account_id": row.ad_account_id,
        "page_id": row.page_id,
        "year": row.year,
        "status": row.status,
        "progress_done": row.progress_done,
        "progress_total": row.progress_total,
        "error": row.error,
        "started_at": row.started_at.isoformat(timespec="seconds") if row.started_at else None,
        "completed_at": row.completed_at.isoformat(timespec="seconds") if row.completed_at else None,
        "by_month": dict(row.by_month or {}),
        "by_date": dict(row.by_date or {}),
    }


def _upload_to_dict(row: AdUpload) -> dict:
    return {
        "ad_name": row.ad_name,
        "date": row.date,
        "product": row.product,
        "format": row.format,
        "source": row.source,
        "primary_text": row.primary_text,
        "headline": row.headline,
        "landing_page_url": row.landing_page_url,
        "file_drive_link": row.file_drive_link,
        "live_status": row.live_status,
        "campaign_id": row.campaign_id,
        "adset_id": row.adset_id,
        "ad_id": row.ad_id,
        "uploaded_at": row.uploaded_at.isoformat(timespec="seconds") if row.uploaded_at else None,
    }


def _parse_iso(s: Optional[str]) -> Optional[dt.datetime]:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Sessions
# --------------------------------------------------------------------------- #
async def create_session() -> Session:
    sid = secrets.token_urlsafe(24)
    async with async_session_factory()() as db:
        row = OAuthSession(session_id=sid)
        db.add(row)
        await db.commit()
        await db.refresh(row)
    return Session(session_id=sid)


async def get_session(session_id: Optional[str]) -> Optional[Session]:
    if not session_id:
        return None
    async with async_session_factory()() as db:
        row = await db.get(OAuthSession, session_id)
        if not row:
            return None
        # eagerly load user.user_name
        user_name = None
        if row.user_id:
            user = await db.get(MetaUser, row.user_id)
            user_name = user.user_name if user else None
        return Session(
            session_id=row.session_id,
            access_token=row.access_token,
            token_expires_at=(
                row.token_expires_at.timestamp() if row.token_expires_at else None
            ),
            user_id=row.user_id,
            user_name=user_name,
            oauth_state=row.oauth_state,
            created_at=row.created_at.timestamp() if row.created_at else time.time(),
        )


async def update_session(session_id: str, **fields: Any) -> None:
    """Patch one or more columns on the session row.

    Accepts the same field names exposed on the ``Session`` dataclass.
    ``token_expires_at`` is converted from epoch-seconds float to datetime.
    """
    if not session_id or not fields:
        return
    payload: dict[str, Any] = {}
    if "access_token" in fields:
        payload["access_token"] = fields["access_token"]
    if "token_expires_at" in fields:
        v = fields["token_expires_at"]
        payload["token_expires_at"] = (
            dt.datetime.fromtimestamp(v, tz=dt.timezone.utc) if v else None
        )
    if "user_id" in fields:
        payload["user_id"] = fields["user_id"]
    if "oauth_state" in fields:
        payload["oauth_state"] = fields["oauth_state"]

    async with async_session_factory()() as db:
        # Make sure the MetaUser row exists before linking it.
        if "user_id" in fields and fields["user_id"]:
            await upsert_user(fields["user_id"], fields.get("user_name"), _db=db)
        if payload:
            await db.execute(
                update(OAuthSession)
                .where(OAuthSession.session_id == session_id)
                .values(**payload)
            )
        await db.commit()


async def delete_session(session_id: Optional[str]) -> None:
    if not session_id:
        return
    async with async_session_factory()() as db:
        await db.execute(delete(OAuthSession).where(OAuthSession.session_id == session_id))
        await db.commit()


async def find_session_by_oauth_state(state: Optional[str]) -> Optional[Session]:
    if not state:
        return None
    async with async_session_factory()() as db:
        row = (
            await db.execute(
                select(OAuthSession).where(OAuthSession.oauth_state == state)
            )
        ).scalar_one_or_none()
        if not row:
            return None
        user_name = None
        if row.user_id:
            u = await db.get(MetaUser, row.user_id)
            user_name = u.user_name if u else None
        return Session(
            session_id=row.session_id,
            access_token=row.access_token,
            token_expires_at=(
                row.token_expires_at.timestamp() if row.token_expires_at else None
            ),
            user_id=row.user_id,
            user_name=user_name,
            oauth_state=row.oauth_state,
            created_at=row.created_at.timestamp() if row.created_at else time.time(),
        )


# --------------------------------------------------------------------------- #
# Users
# --------------------------------------------------------------------------- #
async def upsert_user(
    user_id: str, user_name: Optional[str] = None, *, _db=None
) -> None:
    """INSERT … ON CONFLICT DO UPDATE on meta_users."""
    stmt = pg_insert(MetaUser).values(user_id=user_id, user_name=user_name)
    update_fields: dict[str, Any] = {}
    if user_name is not None:
        update_fields["user_name"] = user_name
    if update_fields:
        stmt = stmt.on_conflict_do_update(
            index_elements=[MetaUser.user_id], set_=update_fields
        )
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=[MetaUser.user_id])

    if _db is not None:
        await _db.execute(stmt)
        return
    async with async_session_factory()() as db:
        await db.execute(stmt)
        await db.commit()


# --------------------------------------------------------------------------- #
# Calendar setups (per user_id + ad_account_id)
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# Helpers — turn a CalendarSetup row (with eagerly-loaded campaigns + ad_sets)
# into the dict-shaped object the rest of the app expects.
# --------------------------------------------------------------------------- #
def _setup_with_relations_to_dict(row: CalendarSetup) -> dict:
    by_month: dict[str, dict] = {}
    by_date: dict[str, dict] = {}
    for c in row.campaigns:
        by_month[c.month_key] = {
            "campaign_id": c.meta_campaign_id,
            "name": c.name,
        }
        for a in c.ad_sets:
            by_date[a.date_key] = {
                "campaign_id": c.meta_campaign_id,
                "adset_id": a.meta_adset_id,
                "name": a.name,
                "month": c.month_key,
            }
    base = _setup_to_dict(row)
    # Prefer the normalized tables; fall back to the JSONB cache if a row
    # was written before the normalized tables existed.
    base["by_month"] = by_month or base["by_month"]
    base["by_date"] = by_date or base["by_date"]
    return base


def _alt_account_id(ad_account_id: str) -> str:
    return (
        f"act_{ad_account_id}"
        if not ad_account_id.startswith("act_")
        else ad_account_id[4:]
    )


async def get_user_setups(user_id: Optional[str]) -> dict[str, dict]:
    if not user_id:
        return {}
    async with async_session_factory()() as db:
        rows = (
            await db.execute(
                select(CalendarSetup)
                .where(CalendarSetup.user_id == user_id)
                .options(
                    selectinload(CalendarSetup.campaigns).selectinload(
                        Campaign.ad_sets
                    )
                )
            )
        ).scalars().all()
    return {
        f"{r.ad_account_id}:{r.year}": _setup_with_relations_to_dict(r)
        for r in rows
    }


async def get_user_setup(
    user_id: Optional[str], ad_account_id: str, year: Optional[int] = None
) -> Optional[dict]:
    if not user_id:
        return None
    async with async_session_factory()() as db:
        row = (
            await db.execute(
                select(CalendarSetup)
                .where(
                    CalendarSetup.user_id == user_id,
                    CalendarSetup.ad_account_id.in_(
                        [ad_account_id, _alt_account_id(ad_account_id)]
                    ),
                    *([CalendarSetup.year == year] if year is not None else []),
                )
                .order_by(CalendarSetup.year.desc())
                .options(
                    selectinload(CalendarSetup.campaigns).selectinload(
                        Campaign.ad_sets
                    )
                )
            )
        ).scalars().first()
    return _setup_with_relations_to_dict(row) if row else None


async def get_route_for_date(
    user_id: Optional[str], ad_account_id: str, date_str: str
) -> Optional[dict]:
    """Direct lookup: given (user, account, YYYY-MM-DD) return the matching
    {campaign_id, campaign_name, adset_id, adset_name, page_id, month, year}
    using the normalized tables. Returns None if no calendar covers the date.
    """
    if not user_id or not ad_account_id or not date_str:
        return None
    async with async_session_factory()() as db:
        row = (
            await db.execute(
                select(
                    CalendarSetup.page_id,
                    CalendarSetup.year,
                    Campaign.meta_campaign_id,
                    Campaign.name.label("campaign_name"),
                    Campaign.month_key,
                    AdSet.meta_adset_id,
                    AdSet.name.label("adset_name"),
                )
                .select_from(CalendarSetup)
                .join(Campaign, Campaign.calendar_setup_id == CalendarSetup.id)
                .join(AdSet, AdSet.campaign_id == Campaign.id)
                .where(
                    CalendarSetup.user_id == user_id,
                    CalendarSetup.ad_account_id.in_(
                        [ad_account_id, _alt_account_id(ad_account_id)]
                    ),
                    AdSet.date_key == date_str,
                )
                .limit(1)
            )
        ).first()
    if not row:
        return None
    return {
        "page_id": row.page_id,
        "year": row.year,
        "month": row.month_key,
        "campaign_id": row.meta_campaign_id,
        "campaign_name": row.campaign_name,
        "adset_id": row.meta_adset_id,
        "adset_name": row.adset_name,
    }


async def put_user_setup(
    user_id: str, ad_account_id: str, setup: dict
) -> None:
    """UPSERT a calendar setup AND its child campaigns/ad_sets.

    All three tables are written in a single transaction so the normalized
    rows can never get out of sync with the JSONB blob.
    """
    parent_payload = {
        "user_id": user_id,
        "ad_account_id": ad_account_id,
        "page_id": setup.get("page_id"),
        "year": int(setup["year"]),
        "status": setup.get("status", "pending"),
        "progress_done": int(setup.get("progress_done", 0)),
        "progress_total": int(setup.get("progress_total", 0)),
        "error": setup.get("error"),
        "started_at": _parse_iso(setup.get("started_at")),
        "completed_at": _parse_iso(setup.get("completed_at")),
        "by_month": setup.get("by_month") or {},
        "by_date": setup.get("by_date") or {},
    }

    async with async_session_factory()() as db:
        await upsert_user(user_id, _db=db)

        # 1. UPSERT the parent calendar_setups row and grab its id.
        parent_stmt = pg_insert(CalendarSetup).values(**parent_payload)
        parent_stmt = parent_stmt.on_conflict_do_update(
            constraint="uq_setup_user_acct_year",
            set_={
                k: v for k, v in parent_payload.items()
                if k not in ("user_id", "ad_account_id", "year")
            },
        ).returning(CalendarSetup.id)
        setup_id = (await db.execute(parent_stmt)).scalar_one()

        # 2. Bulk UPSERT campaigns.
        by_month: dict[str, dict] = parent_payload["by_month"] or {}
        by_date: dict[str, dict] = parent_payload["by_date"] or {}
        if by_month:
            campaign_rows = [
                {
                    "calendar_setup_id": setup_id,
                    "month_key": month_key,
                    "meta_campaign_id": m["campaign_id"],
                    "name": m.get("name") or month_key,
                    "objective": setup.get("objective"),
                    "status": setup.get("campaign_status") or "PAUSED",
                }
                for month_key, m in by_month.items()
                if m.get("campaign_id")
            ]
            if campaign_rows:
                c_stmt = pg_insert(Campaign).values(campaign_rows)
                c_stmt = c_stmt.on_conflict_do_update(
                    constraint="uq_campaign_setup_month",
                    set_={
                        "meta_campaign_id": c_stmt.excluded.meta_campaign_id,
                        "name": c_stmt.excluded.name,
                    },
                )
                await db.execute(c_stmt)

        # 3. Look up campaign DB-ids so we can FK ad_sets to them.
        if by_date:
            campaign_id_map = {
                row.month_key: row.id
                for row in (
                    await db.execute(
                        select(Campaign.month_key, Campaign.id).where(
                            Campaign.calendar_setup_id == setup_id
                        )
                    )
                ).all()
            }

            adset_rows = []
            for date_key, d in by_date.items():
                if not d.get("adset_id"):
                    continue
                month_key = d.get("month") or date_key[:7]
                campaign_db_id = campaign_id_map.get(month_key)
                if not campaign_db_id:
                    # Skip — the parent campaign hasn't been created yet
                    # (this iteration of _persist will write it later).
                    continue
                adset_rows.append(
                    {
                        "campaign_id": campaign_db_id,
                        "date_key": date_key,
                        "meta_adset_id": d["adset_id"],
                        "name": d.get("name") or date_key,
                    }
                )
            if adset_rows:
                a_stmt = pg_insert(AdSet).values(adset_rows)
                a_stmt = a_stmt.on_conflict_do_update(
                    constraint="uq_adset_campaign_date",
                    set_={
                        "meta_adset_id": a_stmt.excluded.meta_adset_id,
                        "name": a_stmt.excluded.name,
                    },
                )
                await db.execute(a_stmt)

        await db.commit()


# --------------------------------------------------------------------------- #
# Uploads
# --------------------------------------------------------------------------- #
async def list_uploads(user_id: Optional[str], limit: int = 200) -> list[dict]:
    if not user_id:
        return []
    async with async_session_factory()() as db:
        rows = (
            await db.execute(
                select(AdUpload)
                .where(AdUpload.user_id == user_id)
                .order_by(AdUpload.uploaded_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    return [_upload_to_dict(r) for r in rows]


async def add_upload(
    user_id: str, ad_account_id: Optional[str], record: dict
) -> None:
    async with async_session_factory()() as db:
        await upsert_user(user_id, _db=db)
        row = AdUpload(
            user_id=user_id,
            ad_account_id=ad_account_id,
            ad_name=record.get("ad_name") or "",
            date=record.get("date"),
            product=record.get("product"),
            format=record.get("format"),
            source=record.get("source"),
            primary_text=record.get("primary_text"),
            headline=record.get("headline"),
            landing_page_url=record.get("landing_page_url"),
            file_drive_link=record.get("file_drive_link"),
            live_status=record.get("live_status"),
            campaign_id=record.get("campaign_id"),
            adset_id=record.get("adset_id"),
            ad_id=record.get("ad_id"),
        )
        db.add(row)
        await db.commit()

import uuid

async def create_upload_batch(user_id: str, ad_account_id: str, payload: list) -> str:
    batch_id = str(uuid.uuid4())
    async with async_session_factory()() as db:
        from .db.models import UploadBatch, UploadJob
        await upsert_user(user_id, _db=db)
        
        batch = UploadBatch(
            batch_id=batch_id,
            user_id=user_id,
            ad_account_id=ad_account_id,
            total_count=len(payload),
            status="pending"
        )
        db.add(batch)
        
        for record in payload:
            job = UploadJob(
                batch_id=batch_id,
                payload=record,
                status="pending"
            )
            db.add(job)
            
        await db.commit()
    return batch_id

async def get_batch_status(batch_id: str) -> Optional[dict]:
    async with async_session_factory()() as db:
        from .db.models import UploadBatch, UploadJob
        batch = (await db.execute(
            select(UploadBatch).where(UploadBatch.batch_id == batch_id)
        )).scalar_one_or_none()
        
        if not batch:
            return None
            
        jobs = (await db.execute(
            select(UploadJob).where(UploadJob.batch_id == batch_id).order_by(UploadJob.id)
        )).scalars().all()
        
        return {
            "batch_id": batch.batch_id,
            "status": batch.status,
            "total_count": batch.total_count,
            "created_at": batch.created_at.isoformat(timespec="seconds") if batch.created_at else None,
            "jobs": [
                {
                    "id": j.id,
                    "status": j.status,
                    "stage": j.stage,
                    "error_log": j.error_log,
                    "payload": j.payload,
                    "updated_at": j.updated_at.isoformat(timespec="seconds") if j.updated_at else None,
                }
                for j in jobs
            ]
        }
