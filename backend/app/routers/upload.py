"""Endpoints that push ad data into a Meta ad account.

  GET  /api/upload-campaign/preview -> what campaign+adset a date will route to
  POST /api/upload-campaign         -> download media from the Drive link(s),
                                       create creative + ad inside the
                                       pre-built campaign/adset for the date.
                                       Supports Image, Video, Carousel formats.
  GET  /api/uploads                 -> in-memory tracker of ads uploaded this session
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query

from ..deps import require_auth
from ..meta_client import MetaApiError, MetaClient, download_media
from ..drive_utils import extract_folder_links
from ..models import (
    CampaignUploadRequest,
    UploadPreview,
    UploadRecord,
    UploadResult,
)
from typing import List
from .. import store
from ..store import Session

router = APIRouter(prefix="/api", tags=["upload"])

CAROUSEL_MIN_CARDS = 2
CAROUSEL_MAX_CARDS = 10


def _raise_stage_error(
    exc: MetaApiError,
    *,
    stage: str,
    function_name: str,
    context: dict | None = None,
) -> None:
    meta_error = None
    if isinstance(exc.payload, dict):
        meta_error = exc.payload.get("error") or exc.payload
    raise HTTPException(
        status_code=exc.status_code,
        detail={
            "message": str(exc),
            "stage": stage,
            "function": function_name,
            "meta_error": meta_error,
            "context": context or {},
        },
    )


# --------------------------------------------------------------------------- #
# Calendar lookup — given an ad_account + date string, return the pre-built
# campaign_id/adset_id/page_id, or raise a clean 4xx with what's wrong.
# --------------------------------------------------------------------------- #
async def _resolve_route(session: Session, ad_account_id: str, date_str: str) -> dict:
    if not date_str:
        raise HTTPException(status_code=400, detail="Date is required to route the ad.")

    # Fast path — single JOIN against the normalized tables.
    route = await store.get_route_for_date(session.user_id, ad_account_id, date_str)
    if route and route.get("campaign_id") and route.get("adset_id"):
        if not route.get("page_id"):
            raise HTTPException(
                status_code=400,
                detail="Setup is missing a Facebook Page. Re-run onboarding to pick one.",
            )
        return route

    # No exact match — figure out *why* so we can give the user a clear error.
    setup = await store.get_user_setup(session.user_id, ad_account_id)
    if not setup:
        raise HTTPException(
            status_code=400,
            detail=(
                "This ad_account hasn't been set up yet. "
                "Run the onboarding (POST /api/accounts/setup) to pre-build "
                "the year's campaigns and ad_sets."
            ),
        )
    if setup.get("status") != "complete":
        raise HTTPException(
            status_code=409,
            detail=(
                f"Setup for ad_account {ad_account_id} is "
                f"'{setup.get('status')}' "
                f"({setup.get('progress_done', 0)}/{setup.get('progress_total', 0)}). "
                "Wait for setup to complete before uploading."
            ),
        )
    raise HTTPException(
        status_code=400,
        detail=(
            f"No pre-built ad_set for {date_str}. The calendar covers "
            f"year {setup.get('year')}. Pick a date inside that year."
        ),
    )


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #
@router.get("/uploads", response_model=list[UploadRecord])
async def uploads(session: Session = Depends(require_auth)):
    return await store.list_uploads(session.user_id)


@router.get("/upload-campaign/preview", response_model=UploadPreview)
async def preview_route(
    ad_account_id: str = Query(...),
    date: str = Query(..., description="YYYY-MM-DD"),
    session: Session = Depends(require_auth),
):
    """Tell the UI which campaign+adset the date will route into."""
    route = await _resolve_route(session, ad_account_id, date)
    return UploadPreview(
        date=date,
        month=route["month"],
        campaign_id=route["campaign_id"],
        campaign_name=route["campaign_name"],
        adset_id=route["adset_id"],
        adset_name=route["adset_name"],
    )

_pixel_cache: dict[str, str] = {}

async def _get_pixel_id(client, ad_account_id: str) -> str | None:
    if ad_account_id in _pixel_cache:
        return _pixel_cache[ad_account_id]
    try:
        pixels = await client.get_ad_account_pixels(ad_account_id)
        if pixels:
            pid = pixels[0]["id"]
            _pixel_cache[ad_account_id] = pid
            return pid
    except Exception as e:
        print(f"Failed to fetch pixel for {ad_account_id}: {e}")
    
    _pixel_cache[ad_account_id] = None
    return None

@router.post("/upload-campaign", response_model=UploadResult)
async def upload_campaign(
    payload: CampaignUploadRequest,
    session: Session = Depends(require_auth),
):
    client = MetaClient(session.access_token)
    acct = payload.ad_account_id

    # ----- 0. Get Tracking Pixel (Cached or Fallback) -----
    pixel_id = await _get_pixel_id(client, acct) or payload.fallback_pixel_id

    # ----- 1. Resolve campaign+adset+page from the calendar by date -----
    route = await _resolve_route(session, acct, payload.date)
    campaign_id = route["campaign_id"]
    adset_id = route["adset_id"]
    page_id = route["page_id"]

    fmt = payload.format.strip().lower()
    if fmt not in {"image", "video", "carousel"}:
        raise HTTPException(status_code=400, detail=f"Unknown format '{payload.format}'.")
    status = payload.meta_status

    # ----- 2. Prepare media -----
    image_hash = None
    video_id = None
    thumbnail_url = None
    image_hashes: list[str] = []
    video_data_list: list[dict[str, str]] = []

    links = payload.media_links
    
    # Check if the user pasted a single drive folder link
    if len(links) == 1 and ("drive.google.com" in links[0] and ("folder" in links[0] or "id=" in links[0])):
        try:
            links = await extract_folder_links(links[0])
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))

    if not links:
        if payload.file_drive_link:
            links = [payload.file_drive_link]

    if not links:
        raise HTTPException(status_code=400, detail="No media links provided.")

    if fmt in {"image", "video"}:
        # SINGLE MEDIA
        try:
            content, ct, fn, _ = await download_media(links[0], ("image/", "video/"))
        except MetaApiError as exc:
            _raise_stage_error(exc, stage="media_download", function_name="download_media")
            
        if ct.startswith("video/"):
            fmt = "video"
            try:
                vid = await client.upload_video(acct, fn, content, ct)
            except MetaApiError as exc:
                _raise_stage_error(exc, stage="media_upload", function_name="upload_video")
            video_id = vid.get("id")
            if not video_id:
                raise HTTPException(status_code=502, detail="Meta did not return a video id.")
            try:
                await client.wait_for_video(video_id)
            except MetaApiError as exc:
                _raise_stage_error(exc, stage="video_processing", function_name="wait_for_video")
            try:
                thumbnail_url = await client.get_video_thumbnail_url(video_id)
            except MetaApiError as exc:
                _raise_stage_error(exc, stage="thumbnail_fetch", function_name="get_video_thumbnail_url")
            if not thumbnail_url:
                raise HTTPException(status_code=502, detail="Video processed but no thumbnail was available.")
        else:
            fmt = "image"
            try:
                img = await client.upload_image(acct, fn, content, ct)
            except MetaApiError as exc:
                _raise_stage_error(exc, stage="media_upload", function_name="upload_image")
            image_hash = img.get("hash")
            if not image_hash:
                raise HTTPException(status_code=502, detail="Meta did not return an image hash.")
                
    else:  # CAROUSEL
        fmt = "carousel"
        if len(links) > CAROUSEL_MAX_CARDS:
            raise HTTPException(status_code=400, detail=f"Carousel supports at most {CAROUSEL_MAX_CARDS} cards.")
            
        for link in links:
            try:
                content, ct, fn, _ = await download_media(link, ("image/", "video/"))
            except MetaApiError as exc:
                _raise_stage_error(exc, stage="media_download", function_name="media_download")
                
            if ct.startswith("video/"):
                try:
                    vid = await client.upload_video(acct, fn, content, ct)
                except MetaApiError as exc:
                    _raise_stage_error(exc, stage="media_upload", function_name="upload_video")
                video_id_h = vid.get("id")
                if not video_id_h:
                    raise HTTPException(status_code=502, detail="Meta did not return a video id.")
                try:
                    await client.wait_for_video(video_id_h)
                except MetaApiError as exc:
                    _raise_stage_error(exc, stage="video_processing", function_name="wait_for_video")
                    
                try:
                    thumb = await client.get_video_thumbnail_url(video_id_h)
                except MetaApiError as exc:
                    _raise_stage_error(exc, stage="thumbnail_fetch", function_name="get_video_thumbnail_url")
                if not thumb:
                    raise HTTPException(status_code=502, detail="Video processed but no thumbnail was available.")
                    
                video_data_list.append({"id": video_id_h, "picture": thumb})
            else:
                try:
                    img = await client.upload_image(acct, fn, content, ct)
                except MetaApiError as exc:
                    _raise_stage_error(exc, stage="media_upload", function_name="upload_image")
                h = img.get("hash")
                if not h:
                    raise HTTPException(status_code=502, detail="Meta did not return an image hash.")
                image_hashes.append(h)

    # ----- 3. Creative (depends on format) -----
    creative_name = f"{payload.ad_name} — Creative"
    if fmt == "image":
        try:
            creative = await client.create_creative(
                ad_account_id=acct,
                name=creative_name,
                page_id=page_id,
                message=payload.primary_text,
                link=payload.landing_page_url,
                image_hash=image_hash,
                headline=payload.headline,
                call_to_action_type=payload.call_to_action_type,
            )
        except MetaApiError as exc:
            _raise_stage_error(exc, stage="creative_create", function_name="create_creative")
    elif fmt == "video":
        try:
            creative = await client.create_video_creative(
                ad_account_id=acct,
                name=creative_name,
                page_id=page_id,
                message=payload.primary_text,
                link=payload.landing_page_url,
                video_id=video_id,
                thumbnail_url=thumbnail_url,
                headline=payload.headline,
                call_to_action_type=payload.call_to_action_type,
            )
        except MetaApiError as exc:
            _raise_stage_error(exc, stage="creative_create", function_name="create_video_creative")
    else:  # carousel
        try:
            creative = await client.create_carousel_creative(
                ad_account_id=acct,
                name=creative_name,
                page_id=page_id,
                message=payload.primary_text,
                link=payload.landing_page_url,
                image_hashes=image_hashes if image_hashes else None,
                video_data_list=video_data_list if video_data_list else None,
                headline=payload.headline,
                call_to_action_type=payload.call_to_action_type,
            )
        except MetaApiError as exc:
            _raise_stage_error(exc, stage="creative_create", function_name="create_carousel_creative")
    creative_id = creative["id"]

    # ----- 4. Ad attached to the pre-built adset -----
    try:
        ad = await client.create_ad(
            ad_account_id=acct,
            name=payload.ad_name,
            adset_id=adset_id,
            creative_id=creative_id,
            status=status,
            pixel_id=pixel_id,
        )
    except MetaApiError as exc:
        _raise_stage_error(
            exc,
            stage="ad_create",
            function_name="create_ad",
            context={"adset_id": adset_id, "campaign_id": campaign_id},
        )
    ad_id = ad["id"]

    record = UploadRecord(
        ad_name=payload.ad_name,
        date=payload.date,
        product=payload.product,
        format=payload.format,
        source=payload.source,
        primary_text=payload.primary_text,
        headline=payload.headline,
        landing_page_url=payload.landing_page_url,
        file_drive_link=payload.file_drive_link,
        live_status=payload.live_status,
        campaign_id=campaign_id,
        adset_id=adset_id,
        ad_id=ad_id,
        uploaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    await store.add_upload(session.user_id, acct, record.model_dump())

    return UploadResult(
        campaign_id=campaign_id,
        adset_id=adset_id,
        creative_id=creative_id,
        ad_id=ad_id,
        status=status,
        message=(
            f"Routed {payload.format.lower()} ad '{payload.ad_name}' to "
            f"{route['campaign_name']} → {route['adset_name']} (status={status})."
        ),
        record=record,
    )

@router.post("/upload-campaign/bulk")
async def upload_campaign_bulk(
    ad_account_id: str,
    payloads: List[dict],
    session: store.Session = Depends(require_auth)
):
    """Queue a batch of ads for background uploading."""
    if not payloads:
        raise HTTPException(status_code=400, detail="Empty bulk payload")
        
    batch_id = await store.create_upload_batch(
        user_id=session.user_id,
        ad_account_id=ad_account_id,
        payload=payloads
    )
    
    return {"status": "queued", "batch_id": batch_id, "count": len(payloads)}

@router.get("/upload-campaign/bulk/{batch_id}")
async def get_bulk_upload_status(
    batch_id: str,
    session: store.Session = Depends(require_auth)
):
    """Check the status of a bulk upload batch."""
    status_data = await store.get_batch_status(batch_id)
    if not status_data:
        raise HTTPException(status_code=404, detail="Batch not found")
        
    from ..rate_limit import limiter
    status_data["rate_limit"] = limiter.snapshot()
    
    return status_data

@router.delete("/upload-campaign/bulk/queue")
async def clear_bulk_upload_queue():
    """Production Admin Endpoint: Clear all stuck or pending jobs in the queue."""
    from sqlalchemy import delete
    from app.db.base import async_session_factory
    from app.db.models import UploadJob
    
    async with async_session_factory()() as db:
        result = await db.execute(
            delete(UploadJob).where(UploadJob.status == "pending")
        )
        await db.commit()
        
    return {"message": f"Successfully cleared {result.rowcount} pending jobs from the queue."}
