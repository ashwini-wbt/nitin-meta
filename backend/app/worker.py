import asyncio
import traceback
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, update

from .db.base import async_session_factory
from .db.models import UploadJob, UploadBatch
from .store import Session
from .routers.upload import upload_campaign
from .models import CampaignUploadRequest
from .config import get_settings

# Maximum number of concurrent upload workers
# Kept low (2) to prevent Google Drive from throwing 'text/html' rate limit errors
WORKER_COUNT = 2

async def process_job(job_id: int):
    """Fetch the job, execute the upload, and record the result."""
    async with async_session_factory()() as db:
        job = await db.get(UploadJob, job_id)
        if not job:
            return
            
        batch = (await db.execute(
            select(UploadBatch).where(UploadBatch.batch_id == job.batch_id)
        )).scalar_one_or_none()
        user_id = batch.user_id if batch else ""
        ad_account_id = batch.ad_account_id if batch else ""
        
        # Mark as uploading
        job.status = "uploading"
        await db.commit()

        # Build request payload
        payload_data = job.payload
        req = CampaignUploadRequest(
            ad_account_id=ad_account_id,
            ad_name=payload_data.get("ad_name", "Untitled Ad"),
            date=payload_data.get("date", ""),
            product=payload_data.get("product"),
            format=payload_data.get("format", "image").lower(),
            source=payload_data.get("source"),
            primary_text=payload_data.get("primary_text"),
            headline=payload_data.get("headline"),
            landing_page_url=payload_data.get("landing_page_url", "https://example.com"),
            file_drive_link=payload_data.get("file_drive_link", ""),
            live_status=payload_data.get("live_status", "Paused"),
            call_to_action_type=payload_data.get("call_to_action_type") or None,
            media_links=payload_data.get("media_links") or [],
            fallback_pixel_id=payload_data.get("fallback_pixel_id"),
        )
        
        # Fetch the user's latest access token
        from .db.models import OAuthSession
        user_session = (await db.execute(
            select(OAuthSession)
            .where(OAuthSession.user_id == user_id)
            .order_by(OAuthSession.created_at.desc())
            .limit(1)
        )).scalar_one_or_none()
        
        access_token = user_session.access_token if user_session else None
        
        # Dummy session object for the upload_campaign function
        dummy_session = Session(session_id="background_worker", user_id=user_id, access_token=access_token)
        
    try:
        # Call the existing upload logic
        await upload_campaign(req, dummy_session)
        
        # Success
        async with async_session_factory()() as db:
            await db.execute(
                update(UploadJob).where(UploadJob.id == job_id).values(
                    status="done",
                    error_log=None,
                    stage=None
                )
            )
            await db.commit()
            
    except HTTPException as exc:
        # Check if it's an Application Rate Limit / OAuthException
        err_msg = str(exc.detail).lower()
        if "request limit reached" in err_msg or "rate limit" in err_msg or "error code 4" in err_msg:
            print(f"[Worker] Rate limit hit. Requeueing Job {job_id} for later.")
            async with async_session_factory()() as db:
                await db.execute(
                    update(UploadJob).where(UploadJob.id == job_id).values(
                        status="pending",
                        error_log=None,
                        stage=None
                    )
                )
                await db.commit()
            # Force this specific worker to sleep an extra 2 minutes before polling again
            await asyncio.sleep(120)
            return

        # Regular Meta errors
        async with async_session_factory()() as db:
            await db.execute(
                update(UploadJob).where(UploadJob.id == job_id).values(
                    status="error",
                    error_log=exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)},
                    stage=exc.detail.get("stage") if isinstance(exc.detail, dict) else "unknown"
                )
            )
            await db.commit()
    except Exception as exc:
        # Unexpected errors
        async with async_session_factory()() as db:
            await db.execute(
                update(UploadJob).where(UploadJob.id == job_id).values(
                    status="error",
                    error_log={"message": str(exc), "traceback": traceback.format_exc()},
                    stage="unknown"
                )
            )
            await db.commit()

async def worker_loop(worker_id: int):
    """Infinite loop pulling jobs from the DB."""
    while True:
        try:
            job_id_to_process = None
            
            # Use a transaction to safely pick exactly 1 pending job
            async with async_session_factory()() as db:
                # Find oldest pending job, and lock the row to prevent other workers from grabbing the exact same job
                job = (await db.execute(
                    select(UploadJob)
                    .where(UploadJob.status == "pending")
                    .order_by(UploadJob.created_at.asc())
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )).scalar_one_or_none()
                
                if job:
                    job_id_to_process = job.id
                    # "Lock" it by marking uploading immediately in this quick txn
                    job.status = "uploading"
                    await db.commit()
                    
            if job_id_to_process:
                print(f"[Worker {worker_id}] Processing Job ID: {job_id_to_process}")
                await process_job(job_id_to_process)
                # Cool down to avoid hammering Meta
                await asyncio.sleep(2)
            else:
                # No jobs found, sleep before polling again
                await asyncio.sleep(3)
                
        except Exception as exc:
            print(f"[Worker {worker_id}] Critical error in loop: {exc}")
            await asyncio.sleep(5)

_active_workers = []

async def start_workers():
    """Start the pool of workers as background asyncio tasks."""
    
    # 1. Rescue any jobs stuck in 'uploading' from a previous crash/restart
    try:
        async with async_session_factory()() as db:
            await db.execute(
                update(UploadJob)
                .where(UploadJob.status == "uploading")
                .values(status="pending", stage="recovered_from_crash")
            )
            await db.commit()
        print("Recovered any stuck uploading jobs to pending.")
    except Exception as e:
        print(f"Error recovering stuck jobs: {e}")

    # 2. Start worker loop and prevent GC killing them
    for i in range(WORKER_COUNT):
        task = asyncio.create_task(worker_loop(i))
        _active_workers.append(task)
        print(f"Started Background Worker {i}")
