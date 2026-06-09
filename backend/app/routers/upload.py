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
from ..models import (
    CampaignUploadRequest,
    UploadPreview,
    UploadRecord,
    UploadResult,
)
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


@router.post("/upload-campaign", response_model=UploadResult)
async def upload_campaign(
    payload: CampaignUploadRequest,
    session: Session = Depends(require_auth),
):
    client = MetaClient(session.access_token)
    acct = payload.ad_account_id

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

    if fmt == "image":
        try:
            content, ct, fn, _ = await download_media(payload.file_drive_link, ("image/",))
        except MetaApiError as exc:
            _raise_stage_error(exc, stage="media_download", function_name="download_media")
        try:
            img = await client.upload_image(acct, fn, content, ct)
        except MetaApiError as exc:
            _raise_stage_error(exc, stage="media_upload", function_name="upload_image")
        image_hash = img.get("hash")
        if not image_hash:
            raise HTTPException(status_code=502, detail="Meta did not return an image hash.")

    elif fmt == "video":
        try:
            content, ct, fn, _ = await download_media(payload.file_drive_link, ("video/",))
        except MetaApiError as exc:
            _raise_stage_error(exc, stage="media_download", function_name="download_media")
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
            raise HTTPException(
                status_code=502,
                detail="Video processed but no thumbnail was available yet.",
            )

    else:  # carousel
        links = payload.media_links
        if len(links) < CAROUSEL_MIN_CARDS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Carousel needs at least {CAROUSEL_MIN_CARDS} image links. "
                    "Put one link per line (or comma-separated) in File Drive Link."
                ),
            )
        if len(links) > CAROUSEL_MAX_CARDS:
            raise HTTPException(
                status_code=400,
                detail=f"Carousel supports at most {CAROUSEL_MAX_CARDS} cards.",
            )
        for link in links:
            try:
                content, ct, fn, _ = await download_media(link, ("image/",))
            except MetaApiError as exc:
                _raise_stage_error(exc, stage="media_download", function_name="download_media")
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
                image_hashes=image_hashes,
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
