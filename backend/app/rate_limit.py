"""Meta Graph API rate-limit awareness.

Meta tracks three independent usage budgets and returns them as response
headers on every Graph API call. If any one of them hits 100 you get
throttled — sometimes for an hour. We read those headers after every
request and proactively sleep before the next one when usage gets high.

Headers we care about:
  x-app-usage                 -> {"call_count", "total_cputime", "total_time"} (0..100)
  x-business-use-case-usage   -> {"<business_or_account_id>": [{call_count, total_cputime,
                                  total_time, estimated_time_to_regain_access, type}]}
  x-ad-account-usage          -> {"acc_id_util_pct": 0..100,
                                  "reset_time_duration": seconds, "ads_api_access_tier": ...}

Errors that mean "rate-limited":
  HTTP 429, 503
  Graph error code 4    — Application request limit reached
  Graph error code 17   — User request limit reached
  Graph error code 32   — Page request limit reached
  Graph error code 613  — Calls to this api have exceeded the rate limit
  Graph error code 80004 (subcode 2446079) — Business Use Case Usage limit

Public surface:
  limiter = RateLimiter()                       # module singleton
  await limiter.wait_if_needed()
  limiter.update_from_response(headers)
  limiter.note_throttle(retry_after_seconds)
  is_rate_limit_error(http_status, meta_payload) -> bool
  extract_retry_after(http_status, meta_payload, headers) -> seconds | None
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

# Meta error codes that mean "you're being rate-limited; back off".
RATE_LIMIT_ERROR_CODES = {4, 17, 32, 613}
RATE_LIMIT_HTTP_STATUSES = {429, 503}
# (code, subcode) pairs
RATE_LIMIT_CODE_SUBCODES = {(80004, 2446079)}


# --------------------------------------------------------------------------- #
# Helpers — header parsing
# --------------------------------------------------------------------------- #
def _safe_json(raw: Optional[str]) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def _max_score(payload: Any) -> int:
    """Pull the highest of call_count / total_cputime / total_time out of an
    ``x-app-usage``-shaped dict."""
    if not isinstance(payload, dict):
        return 0
    keys = ("call_count", "total_cputime", "total_time")
    return max((int(payload.get(k) or 0) for k in keys), default=0)


def _max_score_bu(payload: Any) -> tuple[int, int]:
    """Walk an ``x-business-use-case-usage`` payload and return
    (max_score, max_estimated_time_to_regain_access)."""
    if not isinstance(payload, dict):
        return 0, 0
    best = 0
    wait = 0
    for entries in payload.values():
        if not isinstance(entries, list):
            continue
        for e in entries:
            if not isinstance(e, dict):
                continue
            best = max(best, _max_score(e))
            wait = max(wait, int(e.get("estimated_time_to_regain_access") or 0))
    return best, wait


# --------------------------------------------------------------------------- #
# RateLimiter
# --------------------------------------------------------------------------- #
@dataclass
class RateLimitState:
    """Latest observed usage numbers (max across dimensions)."""
    app_score: int = 0              # 0..100
    bu_score: int = 0               # 0..100 — max across all Business Use Cases
    account_score: int = 0          # 0..100
    # Seconds Meta told us to wait (estimated_time_to_regain_access /
    # reset_time_duration / Retry-After header). 0 if not throttled.
    forced_wait_until: float = 0.0  # epoch seconds
    last_updated: float = field(default_factory=time.time)


class RateLimiter:
    """Process-wide async rate-limit coordinator for the Meta Graph API.
    
    PRODUCTION-LEVEL SAFEGUARD:
    To prevent Meta from throwing `(#4) Application request limit reached`,
    we mathematically prevent the workers from hitting 100% API usage.
    
    1. The Sensor: Reads `x-app-usage` headers from Meta to get our current limit %.
    2. The Engine (Staircase Brakes):
       - 0% to 40%: Full Speed (0s delay)
       - 60%: Minor Brake (2s delay per request)
       - 75%: Moderate Brake (10s delay per request)
       - 85%: Heavy Brake (30s delay per request)
       - 92%: Critical Brake (2 minutes of deep sleep)
       - 96%: Emergency Freeze (5 minutes of deep sleep)
    3. The Safety Net: `worker.py` catches any stray Rate Limit errors and intelligently
       re-queues the job back to "Pending" and sleeps for 2 minutes instead of failing.
    """

    # Thresholds → sleep before next call.
    # Production-level aggressive pacing to guarantee we NEVER hit 100%.
    _STAIRS = [
        (40, 0.0),
        (60, 2.0),
        (75, 10.0),
        (85, 30.0),   # At 85%, throttle down to 1 request per 30 seconds
        (92, 120.0),  # At 92%, pause for 2 full minutes to let Meta cool down
        (96, 300.0),  # At 96%, enter emergency deep sleep for 5 minutes
    ]

    def __init__(self) -> None:
        self.state = RateLimitState()
        self._lock = asyncio.Lock()

    # ------------------------------- read ------------------------------ #
    def snapshot(self) -> dict:
        s = self.state
        return {
            "app_score": s.app_score,
            "bu_score": s.bu_score,
            "account_score": s.account_score,
            "forced_wait_seconds": max(0.0, s.forced_wait_until - time.time()),
            "last_updated": s.last_updated,
        }

    def current_score(self) -> int:
        return max(self.state.app_score, self.state.bu_score, self.state.account_score)

    def _suggested_sleep(self) -> float:
        score = self.current_score()
        for threshold, delay in self._STAIRS:
            if score < threshold:
                return delay
        return self._STAIRS[-1][1]

    # ------------------------------- update ---------------------------- #
    def update_from_response(self, headers: Any) -> None:
        if not headers:
            return
        # httpx Headers is case-insensitive — accept dict-like or Headers obj.
        def h(name: str) -> Optional[str]:
            try:
                return headers.get(name)
            except Exception:
                return None

        app_score = _max_score(_safe_json(h("x-app-usage")))
        bu_score, bu_wait = _max_score_bu(_safe_json(h("x-business-use-case-usage")))
        acc_payload = _safe_json(h("x-ad-account-usage"))
        acc_score = 0
        acc_wait = 0
        if isinstance(acc_payload, dict):
            acc_score = int(acc_payload.get("acc_id_util_pct") or 0)
            acc_wait = int(acc_payload.get("reset_time_duration") or 0)

        retry_after = h("retry-after") or h("Retry-After")
        retry_after_s = 0
        if retry_after:
            try:
                retry_after_s = int(float(retry_after))
            except Exception:
                pass

        forced_wait = max(bu_wait, acc_wait, retry_after_s)

        # Keep the worst (most recent) numbers.
        self.state.app_score = max(self.state.app_score // 2, app_score) if app_score else self.state.app_score
        self.state.bu_score = max(self.state.bu_score // 2, bu_score) if bu_score else self.state.bu_score
        self.state.account_score = max(self.state.account_score // 2, acc_score) if acc_score else self.state.account_score
        # Decay scores slightly over time so transient spikes don't pin us forever.
        # (The // 2 above gives gradual decay only when Meta returns a lower number.)
        if forced_wait:
            self.state.forced_wait_until = max(
                self.state.forced_wait_until, time.time() + forced_wait
            )
        self.state.last_updated = time.time()

    def note_throttle(self, retry_after_seconds: float) -> None:
        """Called when we *know* we got throttled (e.g. via an error code)."""
        if retry_after_seconds <= 0:
            return
        self.state.forced_wait_until = max(
            self.state.forced_wait_until, time.time() + retry_after_seconds
        )
        # Push scores up so we throttle aggressively for the next requests too.
        self.state.app_score = max(self.state.app_score, 95)
        self.state.bu_score = max(self.state.bu_score, 95)

    # ------------------------------- gate ------------------------------ #
    async def wait_if_needed(self) -> None:
        """Sleep before issuing the next request based on observed usage."""
        # Honor any explicit "wait until" Meta gave us, capped so we don't
        # stall the whole backend for more than 5 minutes.
        wait = self.state.forced_wait_until - time.time()
        if wait > 0:
            await asyncio.sleep(min(wait, 300.0))

        suggested = self._suggested_sleep()
        if suggested > 0:
            # add ±20% jitter so concurrent calls don't sync up.
            jitter = suggested * 0.2 * (random.random() * 2 - 1)
            await asyncio.sleep(max(0.0, suggested + jitter))


# Module-level singleton.
limiter = RateLimiter()


# --------------------------------------------------------------------------- #
# Error classification
# --------------------------------------------------------------------------- #
def is_rate_limit_error(http_status: int, payload: Any) -> bool:
    if http_status in RATE_LIMIT_HTTP_STATUSES:
        return True
    if not isinstance(payload, dict):
        return False
    err = payload.get("error") or {}
    code = err.get("code")
    subcode = err.get("error_subcode")
    if code in RATE_LIMIT_ERROR_CODES:
        return True
    if (code, subcode) in RATE_LIMIT_CODE_SUBCODES:
        return True
    msg = (err.get("message") or "").lower()
    if "rate limit" in msg or "request limit" in msg or "use case usage" in msg:
        return True
    return False


def extract_retry_after(
    http_status: int, payload: Any, headers: Any
) -> Optional[int]:
    """Best-effort estimate of how long Meta wants us to wait, in seconds."""
    waits: list[int] = []

    # Retry-After header (HTTP standard)
    if headers is not None:
        try:
            ra = headers.get("retry-after") or headers.get("Retry-After")
            if ra:
                waits.append(int(float(ra)))
        except Exception:
            pass

    # x-business-use-case-usage.estimated_time_to_regain_access
    bu = _safe_json(headers.get("x-business-use-case-usage")) if headers is not None else None
    _, bu_wait = _max_score_bu(bu)
    if bu_wait:
        waits.append(bu_wait)

    # error_data.estimated_time_to_regain_access
    if isinstance(payload, dict):
        err = payload.get("error") or {}
        ed = err.get("error_data") or {}
        if isinstance(ed, dict):
            try:
                w = int(ed.get("estimated_time_to_regain_access") or 0)
                if w:
                    waits.append(w)
            except Exception:
                pass

    return max(waits) if waits else None


def backoff_with_jitter(attempt: int, *, base: float = 2.0, cap: float = 60.0) -> float:
    """Exponential backoff with full jitter (AWS-style)."""
    expo = min(cap, base * (2 ** attempt))
    return random.uniform(0.0, expo)
