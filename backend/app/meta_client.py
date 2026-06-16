"""Thin async wrapper around the Meta Graph / Marketing API.

Only the calls needed by this app are implemented:
  - OAuth token exchange
  - listing ad accounts + pages
  - uploading an image to an ad account
  - creating a full campaign (campaign -> ad set -> creative -> ad)

All methods raise ``MetaApiError`` on a non-2xx response so routers can turn
them into clean HTTP errors.
"""
from __future__ import annotations

import asyncio
import re
from urllib.parse import parse_qs, urlparse
from typing import Any, Optional

import httpx

from .config import get_settings
from .rate_limit import (
    backoff_with_jitter,
    extract_retry_after,
    is_rate_limit_error,
    limiter,
)

# How many times to retry a request that Meta says is rate-limited.
RATE_LIMIT_MAX_RETRIES = 4


def normalize_drive_link(link: str) -> str:
    """Convert common Google Drive share links into a direct-download URL.

    Handles:
      https://drive.google.com/file/d/<ID>/view?usp=sharing
      https://drive.google.com/open?id=<ID>
      https://drive.google.com/uc?id=<ID>
    Any other URL is returned unchanged (treated as a direct image URL).
    """
    link = link.strip()
    link = link.strip()
    # If it's already an API link, return it
    if "www.googleapis.com" in link:
        # Actually we shouldn't use googleapis for download, so let's convert it back
        m = re.search(r"files/([A-Za-z0-9_-]+)", link)
        if m:
            return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
            
    m = re.search(r"/file/d/([A-Za-z0-9_-]+)", link)
    if not m:
        m = re.search(r"[?&]id=([A-Za-z0-9_-]+)", link)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    return link


def _is_google_drive_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "drive.google.com" or host.endswith(".drive.google.com")


def _guess_content_type_from_url(url: str) -> str:
    path = (urlparse(url).path or "").lower()
    if path.endswith(".mp4"):
        return "video/mp4"
    if path.endswith(".mov"):
        return "video/quicktime"
    if path.endswith(".webm"):
        return "video/webm"
    if path.endswith(".m4v"):
        return "video/x-m4v"
    if path.endswith(".avi"):
        return "video/x-msvideo"
    if path.endswith(".jpg") or path.endswith(".jpeg"):
        return "image/jpeg"
    if path.endswith(".png"):
        return "image/png"
    if path.endswith(".gif"):
        return "image/gif"
    return ""


def _extract_drive_confirm_token(resp: httpx.Response) -> Optional[str]:
    for name, value in resp.cookies.items():
        if name.startswith("download_warning"):
            return value
    text = resp.text or ""
    m = re.search(r"[?&]confirm=([0-9A-Za-z_]+)", text)
    if m:
        return m.group(1)
    return None


def _extract_drive_form_params(resp: httpx.Response) -> dict[str, str]:
    """Extract hidden form fields from Drive's interstitial download page."""
    text = resp.text or ""
    params: dict[str, str] = {}
    for key in ("id", "confirm", "uuid", "export"):
        m = re.search(rf'name="{key}"\s+value="([^"]+)"', text)
        if m:
            params[key] = m.group(1)
    if "export" not in params:
        params["export"] = "download"
    return params


async def _download_from_google_drive(client: httpx.AsyncClient, url: str) -> httpx.Response:
    first = await client.get(url)
    if first.status_code >= 400:
        return first
    content_type = first.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type and not content_type.startswith("text/html"):
        return first

    qs = parse_qs(urlparse(url).query)
    file_id = (qs.get("id") or [None])[0]
    token = _extract_drive_confirm_token(first)
    if not token:
        # Try extracting from hidden HTML form fields (Google's new virus scan page format)
        form_params = _extract_drive_form_params(first)
        token = form_params.get("confirm")
        
    if not file_id or not token:
        return first
    second = await client.get(
        "https://drive.google.com/uc",
        params={"export": "download", "id": file_id, "confirm": token},
    )
    second_ct = second.headers.get("content-type", "").split(";")[0].strip().lower()
    if second_ct and not second_ct.startswith("text/html"):
        return second

    # Some Drive flows require posting the hidden form params from the HTML page.
    form_params = _extract_drive_form_params(second if second.text else first)
    if "id" not in form_params:
        form_params["id"] = file_id
    third = await client.get("https://drive.google.com/uc", params=form_params)
    return third


from urllib.parse import parse_qs, urlparse

def _extract_drive_confirm_token(resp: httpx.Response) -> Optional[str]:
    for cookie_name, cookie_value in resp.cookies.items():
        if cookie_name.startswith("download_warning"):
            return cookie_value
    return None

def _extract_drive_form_params(resp: httpx.Response) -> dict:
    import re
    params = {}
    if not resp.text:
        return params
    form_match = re.search(r'<form\s+[^>]*id="download-form"[^>]*>(.*?)</form>', resp.text, re.IGNORECASE | re.DOTALL)
    if form_match:
        inputs = re.findall(r'<input\s+type="hidden"\s+name="([^"]+)"\s+value="([^"]+)"', form_match.group(1), re.IGNORECASE)
        for name, value in inputs:
            params[name] = value
    return params

async def _download_from_google_drive(client: httpx.AsyncClient, url: str) -> httpx.Response:
    first = await client.get(url)
    if first.status_code >= 400:
        return first
    content_type = first.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type and not content_type.startswith("text/html"):
        return first

    qs = parse_qs(urlparse(url).query)
    file_id = (qs.get("id") or [None])[0]
    token = _extract_drive_confirm_token(first)
    if not token:
        form_params = _extract_drive_form_params(first)
        token = form_params.get("confirm")
        
    if not file_id or not token:
        return first
    second = await client.get(
        "https://drive.google.com/uc",
        params={"export": "download", "id": file_id, "confirm": token},
    )
    second_ct = second.headers.get("content-type", "").split(";")[0].strip().lower()
    if second_ct and not second_ct.startswith("text/html"):
        return second

    form_params = _extract_drive_form_params(second if second.text else first)
    if "id" not in form_params:
        form_params["id"] = file_id
    third = await client.get("https://drive.google.com/uc", params=form_params)
    return third

async def download_media(
    link: str, allowed_prefixes: tuple[str, ...] = ("image/",)
) -> tuple[bytes, str, str, str]:
    """Download media from a (possibly Drive) link using gdown for robust bypass.

    Returns (content, content_type, filename, kind) where kind is "image" or "video".
    Raises MetaApiError on failure or type mismatch.
    """
    import tempfile
    import os
    import gdown
    import filetype
    import httpx

    original_url = link.strip()
    url = normalize_drive_link(original_url)
    
    # Create a secure temporary file on disk
    fd, temp_path = tempfile.mkstemp()
    os.close(fd)
    
    try:
        # Use gdown for Google Drive URLs (handles virus scan warnings automatically)
        if _is_google_drive_url(url):
            # Stagger downloads to avoid triggering Google Drive's aggressive bot-detection rate limits
            import asyncio
            import random
            await asyncio.sleep(random.uniform(0.5, 3.0))
            
            # Run gdown synchronously in an async executor to prevent blocking the event loop
            loop = asyncio.get_running_loop()
            try:
                # Add a strict 5-minute timeout to prevent gdown from hanging the worker permanently
                output_path = await asyncio.wait_for(
                    loop.run_in_executor(None, lambda: gdown.download(url, temp_path, quiet=True, fuzzy=True)),
                    timeout=300.0
                )
                if not output_path:
                    raise Exception("gdown returned None")
            except Exception as e:
                print(f"[gdown warning] {e} -> Falling back to manual httpx download")
                async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
                    resp = await _download_from_google_drive(client, url)
                    if resp.status_code >= 400:
                        raise MetaApiError(resp.status_code, {"error": {"message": f"Could not download file from Google Drive ({resp.status_code})."}})
                    with open(temp_path, "wb") as f:
                        f.write(resp.content)
        else:
            # Standard httpx download for non-Drive URLs
            async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
                resp = await client.get(url)
                if resp.status_code >= 400:
                    raise MetaApiError(resp.status_code, {"error": {"message": f"Could not download file from link ({resp.status_code})."}})
                with open(temp_path, "wb") as f:
                    f.write(resp.content)

        # 1. Byte-level file type validation (Magic Numbers)
        kind_guess = filetype.guess(temp_path)
        if kind_guess:
            content_type = kind_guess.mime
            ext = kind_guess.extension
        else:
            # Fallback if filetype cannot determine it (e.g., text/html)
            with open(temp_path, "rb") as f:
                header = f.read(2048)
            if b"<html" in header.lower() or b"<!doctype html" in header.lower():
                content_type = "text/html"
            else:
                content_type = "application/octet-stream"
            ext = "bin"

        if not any(content_type.startswith(p) for p in allowed_prefixes):
            wanted = " or ".join(p.rstrip("/") for p in allowed_prefixes)
            raise MetaApiError(
                400,
                {"error": {"message": (
                    f"The link did not return {wanted} content (got '{content_type}'). "
                    "If it's a Google Drive link, make sure sharing is set to "
                    "'Anyone with the link' and that it points to the right file."
                )}},
            )

        kind = "video" if content_type.startswith("video/") else "image"
        
        # 2. Memory-Safe Reading
        with open(temp_path, "rb") as f:
            content_bytes = f.read()
            
        if not content_bytes:
            raise MetaApiError(
                400, 
                {"error": {"message": "Downloaded file is empty (0 bytes). Google Drive may have blocked the download due to quota limits or the file is actually empty."}}
            )
            
        # 3. Auto-compress huge images to prevent "Resized image is too large" Meta error
        if kind == "image":
            try:
                import io
                from PIL import Image
                
                img = Image.open(io.BytesIO(content_bytes))
                if img.mode in ("RGBA", "P"):
                    img = img.convert("RGB")
                    
                needs_save = False
                if img.width > 1920 or img.height > 1920:
                    img.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                    needs_save = True
                elif len(content_bytes) > 2_000_000:
                    needs_save = True
                    
                if needs_save:
                    out = io.BytesIO()
                    img.save(out, format="JPEG", quality=85, optimize=True)
                    content_bytes = out.getvalue()
                    content_type = "image/jpeg"
                    ext = "jpg"
            except Exception as e:
                print(f"[Image Optimization Warning] Failed to compress image: {e}")
                
        return content_bytes, content_type, f"creative.{ext}", kind
        
    finally:
        # Guaranteed Disk Cleanup
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


async def download_image(link: str) -> tuple[bytes, str, str]:
    """Backwards-compatible image-only download."""
    content, content_type, filename, _ = await download_media(link, ("image/",))
    return content, content_type, filename


class MetaApiError(Exception):
    def __init__(self, status_code: int, payload: Any):
        self.status_code = status_code
        self.payload = payload
        message = payload
        if isinstance(payload, dict):
            err = payload.get("error", {})
            message = err.get("message") or err.get("error_user_msg")
            if not message:
                message = f"HTTP {status_code}: {payload}"
        super().__init__(str(message))


class MetaClient:
    def __init__(self, access_token: Optional[str] = None):
        self.settings = get_settings()
        self.access_token = access_token

    # ------------------------------------------------------------------ #
    # low level helpers
    # ------------------------------------------------------------------ #
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        data: Optional[dict] = None,
        files: Optional[dict] = None,
        timeout: float | httpx.Timeout = 60,
        skip_rate_limit: bool = False,
    ) -> Any:
        """Send a request to the Meta Graph API."""
        url = f"{self.settings.graph_base}/{path.lstrip('/')}"
        base_params = dict(params or {})
        if self.access_token and "access_token" not in base_params:
            base_params["access_token"] = self.access_token

        last_error: Optional[MetaApiError] = None

        # For UI critical requests, we don't want to retry or sleep if we are heavily throttled.
        max_retries = 0 if skip_rate_limit else RATE_LIMIT_MAX_RETRIES

        for attempt in range(max_retries + 1):
            if not skip_rate_limit:
                await limiter.wait_if_needed()

            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    resp = await client.request(
                        method, url, params=base_params, data=data, files=files
                    )
            except httpx.TimeoutException as exc:
                # Network-timeouts aren't rate-limit issues; surface immediately.
                raise MetaApiError(
                    504,
                    {"error": {"message": (
                        "Network timeout while contacting Meta API. "
                        "For video uploads, try a smaller file or retry on a stable connection."
                    )}},
                ) from exc
            except httpx.HTTPError as exc:
                raise MetaApiError(
                    502,
                    {"error": {"message": f"Network error while contacting Meta API: {exc!s}"}},
                ) from exc

            # Always update the limiter with whatever Meta just told us.
            limiter.update_from_response(resp.headers)

            try:
                payload = resp.json()
            except Exception:
                payload = {"raw": resp.text}

            if resp.status_code < 400:
                return payload

            # Decide if it's worth retrying.
            if is_rate_limit_error(resp.status_code, payload):
                wait = extract_retry_after(resp.status_code, payload, resp.headers)
                if wait:
                    limiter.note_throttle(wait)
                if attempt < RATE_LIMIT_MAX_RETRIES:
                    # Sleep min(wait, exponential backoff), capped so we
                    # don't hang the request for >60s before giving up.
                    sleep_for = wait if wait else backoff_with_jitter(attempt)
                    await asyncio.sleep(min(sleep_for, 60.0))
                    last_error = MetaApiError(resp.status_code, payload)
                    continue
                # Out of retries — fall through and raise.

            raise MetaApiError(resp.status_code, payload)

        # Defensive — only reachable if loop exits without return/raise.
        if last_error:
            raise last_error
        raise MetaApiError(
            502, {"error": {"message": "Meta API: retry loop exited unexpectedly."}}
        )

    async def _get_all_pages(
        self,
        path: str,
        *,
        params: Optional[dict] = None,
        data_key: str = "data",
    ) -> list[dict]:
        items: list[dict] = []
        base_params = dict(params or {})
        after: Optional[str] = None

        while True:
            page_params = dict(base_params)
            if after:
                page_params["after"] = after
            payload = await self._request("GET", path, params=page_params)
            batch = payload.get(data_key, []) if isinstance(payload, dict) else []
            if isinstance(batch, list):
                items.extend(batch)

            paging = payload.get("paging", {}) if isinstance(payload, dict) else {}
            cursors = paging.get("cursors", {}) if isinstance(paging, dict) else {}
            after = cursors.get("after") if isinstance(cursors, dict) else None
            if not after or not batch:
                break

        return items

    # ------------------------------------------------------------------ #
    # OAuth
    # ------------------------------------------------------------------ #
    async def exchange_code_for_token(self, code: str) -> dict:
        """Exchange an OAuth ``code`` for a short-lived access token."""
        return await self._request(
            "GET",
            "oauth/access_token",
            params={
                "client_id": self.settings.meta_app_id,
                "client_secret": self.settings.meta_app_secret,
                "redirect_uri": self.settings.meta_redirect_uri,
                "code": code,
            },
        )

    async def exchange_for_long_lived_token(self, short_token: str) -> dict:
        """Trade a short-lived token for a ~60 day long-lived token."""
        return await self._request(
            "GET",
            "oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": self.settings.meta_app_id,
                "client_secret": self.settings.meta_app_secret,
                "fb_exchange_token": short_token,
            },
        )

    async def get_me(self) -> dict:
        return await self._request("GET", "me", params={"fields": "id,name"})

    # ------------------------------------------------------------------ #
    # discovery
    # ------------------------------------------------------------------ #
    async def list_ad_accounts(self) -> list[dict]:
        """Fetch ad accounts accessible to the user."""
        res = await self._request(
            "GET", 
            "me/adaccounts", 
            params={"fields": "id,account_id,name,account_status,currency,timezone_name,business{name}", "limit": 100},
            skip_rate_limit=True
        )
        return res.get("data", [])

    async def list_pages(self) -> list[dict]:
        """Fetch Facebook Pages accessible to the user."""
        res = await self._request(
            "GET", 
            "me/accounts", 
            params={"fields": "id,name", "limit": 100},
            skip_rate_limit=True
        )
        return res.get("data", [])

    async def list_campaigns(self, ad_account_id: str) -> list[dict]:
        act = _normalize_account(ad_account_id)
        return await self._get_all_pages(
            f"{act}/campaigns",
            params={"fields": "id,name,objective,status", "limit": 200},
        )

    async def list_ad_sets(self, campaign_id: str) -> list[dict]:
        return await self._get_all_pages(
            f"{campaign_id}/adsets",
            params={"fields": "id,name,status", "limit": 500},
        )

    # ------------------------------------------------------------------ #
    # media upload
    # ------------------------------------------------------------------ #
    async def upload_image(
        self, ad_account_id: str, filename: str, content: bytes, content_type: str
    ) -> dict:
        """Upload an image. Returns a dict keyed by filename containing the
        ``hash`` you reference when building a creative."""
        act = _normalize_account(ad_account_id)
        result = await self._request(
            "POST",
            f"{act}/adimages",
            files={"filename": (filename, content, content_type)},
        )
        images = result.get("images", {})
        # Graph returns the file keyed by the uploaded filename; normalize it.
        first = next(iter(images.values()), {}) if images else {}
        return {"hash": first.get("hash"), "raw": result}

    async def upload_video(
        self, ad_account_id: str, filename: str, content: bytes, content_type: str
    ) -> dict:
        """Upload a video using Meta's Resumable Chunked Upload API to prevent 413 Payload Too Large errors.
        Returns the Graph response containing the video ``id``.
        Note: Meta processes videos asynchronously, so the id is usable only
        after ``wait_for_video`` reports it ready."""
        act = _normalize_account(ad_account_id)
        file_size = len(content)

        # 1. START PHASE
        start_resp = await self._request(
            "POST",
            f"{act}/advideos",
            data={
                "upload_phase": "start",
                "file_size": file_size,
            }
        )
        upload_session_id = start_resp.get("upload_session_id")
        video_id = start_resp.get("video_id")
        
        if not upload_session_id or not video_id:
            raise MetaApiError(500, {"error": {"message": f"Meta Resumable Upload Start Phase failed. {start_resp}"}})

        # 2. TRANSFER PHASE
        # Reduced to 8MB to prevent Meta throwing "Please reduce the amount of data" error on heavy files
        CHUNK_SIZE = 8 * 1024 * 1024
        start_offset = int(start_resp.get("start_offset", 0))
        end_offset = min(file_size, start_offset + CHUNK_SIZE)
        
        while start_offset < file_size:
            chunk = content[start_offset:end_offset]
            
            transfer_resp = await self._request(
                "POST",
                f"{act}/advideos",
                data={
                    "upload_phase": "transfer",
                    "upload_session_id": upload_session_id,
                    "start_offset": start_offset,
                },
                files={
                    "video_file_chunk": (filename, chunk, content_type)
                },
                timeout=httpx.Timeout(connect=30.0, read=120.0, write=600.0, pool=60.0),
            )
            
            start_offset = int(transfer_resp.get("start_offset", end_offset))
            # Force massive chunks for maximum upload speed
            end_offset = min(file_size, start_offset + CHUNK_SIZE)

        # 3. FINISH PHASE
        finish_resp = await self._request(
            "POST",
            f"{act}/advideos",
            data={
                "upload_phase": "finish",
                "upload_session_id": upload_session_id,
            }
        )
        
        return {"id": video_id, "success": finish_resp.get("success"), "raw": finish_resp}

    async def get_video_status(self, video_id: str) -> str:
        """Return the video processing status: 'ready', 'processing', or 'error'."""
        result = await self._request("GET", video_id, params={"fields": "status"})
        return (result.get("status") or {}).get("video_status", "processing")

    async def wait_for_video(
        self, video_id: str, *, max_wait_seconds: int = 300
    ) -> None:
        """Poll until the uploaded video finishes processing.

        Uses an highly optimized progressive backoff (15s, 30s, 60s...) to
        prevent burning through Meta's API rate limits on long videos.
        """
        waited = 0
        attempt = 0
        while waited < max_wait_seconds:
            status = await self.get_video_status(video_id)
            if status == "ready":
                return
            if status == "error":
                raise MetaApiError(502, {"error": {"message": "Meta failed to process the video."}})
            
            # Optimized backoff: 15s, 30s, 60s... capped at 60s.
            interval = min(60, 15 * (2 ** attempt))
            await asyncio.sleep(interval)
            waited += interval
            attempt += 1
            
        raise MetaApiError(
            504,
            {"error": {"message": (
                "Video is still processing on Meta's side after "
                f"{max_wait_seconds}s. Try again, or use a smaller/shorter video."
            )}},
        )

    async def get_video_thumbnail_url(self, video_id: str) -> Optional[str]:
        """Return a thumbnail image URL for a processed video (preferred if any)."""
        result = await self._request(
            "GET", f"{video_id}/thumbnails", params={"fields": "uri,is_preferred"}
        )
        thumbs = result.get("data", [])
        if not thumbs:
            return None
        preferred = next((t for t in thumbs if t.get("is_preferred")), thumbs[0])
        return preferred.get("uri")

    # ------------------------------------------------------------------ #
    # campaign creation
    # ------------------------------------------------------------------ #
    async def create_campaign(
        self,
        ad_account_id: str,
        name: str,
        objective: str,
        status: str = "PAUSED",
        special_ad_categories: Optional[list[str]] = None,
        is_adset_budget_sharing_enabled: bool = False,
    ) -> dict:
        act = _normalize_account(ad_account_id)
        return await self._request(
            "POST",
            f"{act}/campaigns",
            data={
                "name": name,
                "objective": objective,
                "status": status,
                "special_ad_categories": _json_list(special_ad_categories or []),
                "is_adset_budget_sharing_enabled": is_adset_budget_sharing_enabled,
            },
        )

    async def create_ad_set(
        self,
        ad_account_id: str,
        name: str,
        campaign_id: str,
        daily_budget_minor: int,
        optimization_goal: str,
        billing_event: str,
        targeting: dict,
        status: str = "PAUSED",
        bid_strategy: str = "LOWEST_COST_WITHOUT_CAP",
        bid_amount: Optional[int] = None,
    ) -> dict:
        import json

        act = _normalize_account(ad_account_id)
        data = {
            "name": name,
            "campaign_id": campaign_id,
            "daily_budget": daily_budget_minor,
            "optimization_goal": optimization_goal,
            "billing_event": billing_event,
            "targeting": json.dumps(targeting),
            "status": status,
            "bid_strategy": bid_strategy,
        }
        if bid_amount is not None:
            data["bid_amount"] = bid_amount
        return await self._request("POST", f"{act}/adsets", data=data)

    async def create_creative(
        self,
        ad_account_id: str,
        name: str,
        page_id: str,
        message: str,
        link: str,
        image_hash: str,
        headline: Optional[str] = None,
        description: Optional[str] = None,
        call_to_action_type: Optional[str] = None,
    ) -> dict:
        import json

        act = _normalize_account(ad_account_id)
        link_data: dict[str, Any] = {
            "message": message,
            "link": link,
            "image_hash": image_hash,
        }
        if headline:
            link_data["name"] = headline
        if description:
            link_data["description"] = description
        if call_to_action_type:
            link_data["call_to_action"] = {
                "type": call_to_action_type,
                "value": {"link": link},
            }

        object_story_spec = {"page_id": page_id, "link_data": link_data}
        return await self._request(
            "POST",
            f"{act}/adcreatives",
            data={
                "name": name,
                "object_story_spec": json.dumps(object_story_spec),
            },
        )

    async def create_video_creative(
        self,
        ad_account_id: str,
        name: str,
        page_id: str,
        message: str,
        link: str,
        video_id: str,
        thumbnail_url: str,
        headline: Optional[str] = None,
        description: Optional[str] = None,
        call_to_action_type: Optional[str] = None,
    ) -> dict:
        import json

        act = _normalize_account(ad_account_id)
        video_data: dict[str, Any] = {
            "video_id": video_id,
            "message": message,
            "image_url": thumbnail_url,
        }
        if headline:
            video_data["title"] = headline
        if description:
            video_data["link_description"] = description
        # A video ad needs a destination; the CTA carries the link.
        video_data["call_to_action"] = {
            "type": call_to_action_type or "LEARN_MORE",
            "value": {"link": link},
        }

        object_story_spec = {"page_id": page_id, "video_data": video_data}
        return await self._request(
            "POST",
            f"{act}/adcreatives",
            data={"name": name, "object_story_spec": json.dumps(object_story_spec)},
        )

    async def create_carousel_creative(
        self,
        ad_account_id: str,
        name: str,
        page_id: str,
        message: str,
        link: str,
        image_hashes: Optional[list[str]] = None,
        video_data_list: Optional[list[dict[str, str]]] = None,
        headline: Optional[str] = None,
        description: Optional[str] = None,
        call_to_action_type: Optional[str] = None,
    ) -> dict:
        import json

        act = _normalize_account(ad_account_id)
        child_attachments: list[dict[str, Any]] = []
        
        if video_data_list:
            for vdata in video_data_list:
                card: dict[str, Any] = {
                    "link": link,
                    "video_id": vdata["id"],
                    "picture": vdata["picture"]
                }
                if headline: card["name"] = headline
                if description: card["description"] = description
                if call_to_action_type:
                    card["call_to_action"] = {"type": call_to_action_type, "value": {"link": link}}
                child_attachments.append(card)
                
        if image_hashes:
            for h in image_hashes:
                card: dict[str, Any] = {"link": link, "image_hash": h}
                if headline: card["name"] = headline
                if description: card["description"] = description
                if call_to_action_type:
                    card["call_to_action"] = {"type": call_to_action_type, "value": {"link": link}}
                child_attachments.append(card)


        link_data: dict[str, Any] = {
            "message": message,
            "link": link,
            "child_attachments": child_attachments,
            "multi_share_optimized": True,
            "multi_share_end_card": True,
        }
        object_story_spec = {"page_id": page_id, "link_data": link_data}
        return await self._request(
            "POST",
            f"{act}/adcreatives",
            data={"name": name, "object_story_spec": json.dumps(object_story_spec)},
        )

    async def get_ad_account_pixels(self, ad_account_id: str) -> list[dict]:
        """Fetch pixels associated with an ad account."""
        act = _normalize_account(ad_account_id)
        res = await self._request("GET", f"{act}/adspixels", params={"fields": "id,name"})
        return res.get("data", [])

    async def create_ad(
        self,
        ad_account_id: str,
        name: str,
        adset_id: str,
        creative_id: str,
        status: str = "PAUSED",
        pixel_id: Optional[str] = None,
    ) -> dict:
        import json

        act = _normalize_account(ad_account_id)
        data = {
            "name": name,
            "adset_id": adset_id,
            "creative": json.dumps({"creative_id": creative_id}),
            "status": status,
        }
        if pixel_id:
            data["tracking_specs"] = json.dumps([
                {
                    "action.type": ["offsite_conversion"],
                    "fb_pixel": [pixel_id]
                }
            ])
            
        return await self._request("POST", f"{act}/ads", data=data)


def _normalize_account(ad_account_id: str) -> str:
    """Ensure the account id is prefixed with ``act_``."""
    ad_account_id = ad_account_id.strip()
    if ad_account_id.startswith("act_"):
        return ad_account_id
    return f"act_{ad_account_id}"


def _json_list(values: list[str]) -> str:
    import json

    return json.dumps(values)
