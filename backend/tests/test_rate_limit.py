"""Tests for the Meta rate-limit awareness layer.

Covers:
  - Header parsing for x-app-usage / x-business-use-case-usage / x-ad-account-usage
  - is_rate_limit_error correctly classifies HTTP codes + Meta error codes
  - extract_retry_after pulls the longest wait Meta hints at
  - MetaClient._request retries with backoff on a rate-limit response,
    then succeeds on a second try
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

from app import meta_client as mc  # noqa: E402
from app import rate_limit as rl_mod  # noqa: E402
from app.rate_limit import (  # noqa: E402
    RateLimiter,
    extract_retry_after,
    is_rate_limit_error,
    limiter,
)


async def _no_sleep(*_a, **_k):
    """Replacement for asyncio.sleep used in tests — must NOT call asyncio.sleep
    or we'll recurse forever once monkeypatched in."""
    return None


def _patch_no_sleep(monkeypatch):
    monkeypatch.setattr(mc.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(rl_mod.asyncio, "sleep", _no_sleep)


# --------------------------------------------------------------------------- #
# Header parsing
# --------------------------------------------------------------------------- #
class _Headers(dict):
    """Case-insensitive httpx-Headers-like dict for tests."""

    def get(self, k, default=None):
        for kk, vv in self.items():
            if kk.lower() == k.lower():
                return vv
        return default


def test_app_usage_header_drives_score():
    rl = RateLimiter()
    rl.update_from_response(
        _Headers(**{
            "x-app-usage": json.dumps(
                {"call_count": 42, "total_cputime": 80, "total_time": 12}
            )
        })
    )
    assert rl.state.app_score == 80
    assert rl.current_score() == 80


def test_business_use_case_max_score_and_wait():
    rl = RateLimiter()
    rl.update_from_response(
        _Headers(**{
            "x-business-use-case-usage": json.dumps({
                "act_123": [
                    {
                        "call_count": 10,
                        "total_cputime": 30,
                        "total_time": 20,
                        "estimated_time_to_regain_access": 0,
                        "type": "ads_management",
                    },
                    {
                        "call_count": 50,
                        "total_cputime": 95,
                        "total_time": 70,
                        "estimated_time_to_regain_access": 600,
                        "type": "ads_insights",
                    },
                ]
            })
        })
    )
    # Highest score across the array wins.
    assert rl.state.bu_score == 95
    # Forced wait is set to ~600s from now.
    assert 590 < (rl.state.forced_wait_until - __import__("time").time()) <= 600


def test_ad_account_usage_header():
    rl = RateLimiter()
    rl.update_from_response(
        _Headers(**{
            "x-ad-account-usage": json.dumps(
                {"acc_id_util_pct": 73, "reset_time_duration": 0}
            )
        })
    )
    assert rl.state.account_score == 73


# --------------------------------------------------------------------------- #
# Error classification
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("code", [4, 17, 32, 613])
def test_meta_error_codes_classified_as_rate_limit(code):
    assert is_rate_limit_error(200, {"error": {"code": code, "message": "x"}})


def test_buc_subcode_classified_as_rate_limit():
    assert is_rate_limit_error(
        200,
        {"error": {"code": 80004, "error_subcode": 2446079, "message": "BUC limit"}},
    )


@pytest.mark.parametrize("status", [429, 503])
def test_http_429_and_503_classified_as_rate_limit(status):
    assert is_rate_limit_error(status, {})


def test_normal_error_not_classified():
    assert not is_rate_limit_error(400, {"error": {"code": 100, "message": "bad arg"}})


def test_extract_retry_after_prefers_largest_signal():
    payload = {
        "error": {
            "code": 80004,
            "error_subcode": 2446079,
            "error_data": {"estimated_time_to_regain_access": 120},
        }
    }
    headers = _Headers(**{
        "Retry-After": "30",
        "x-business-use-case-usage": json.dumps(
            {"act_1": [{"estimated_time_to_regain_access": 200}]}
        ),
    })
    assert extract_retry_after(429, payload, headers) == 200


# --------------------------------------------------------------------------- #
# MetaClient retry behavior
# --------------------------------------------------------------------------- #
class _FakeResp:
    def __init__(self, status_code, payload, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = _Headers(**(headers or {}))
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class _FakeClient:
    """Stand-in for httpx.AsyncClient. Returns a queue of canned responses."""

    def __init__(self, responses):
        self._responses = list(responses)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, *a, **kw):
        if not self._responses:
            raise RuntimeError("no more canned responses")
        return self._responses.pop(0)


@pytest.mark.asyncio
async def test_request_retries_on_rate_limit_then_succeeds(monkeypatch):
    # Reset shared limiter so prior tests don't leak.
    limiter.state.app_score = 0
    limiter.state.bu_score = 0
    limiter.state.account_score = 0
    limiter.state.forced_wait_until = 0

    # Don't actually wait during tests.
    _patch_no_sleep(monkeypatch)
    monkeypatch.setattr(mc, "RATE_LIMIT_MAX_RETRIES", 2)

    throttled = _FakeResp(
        429,
        {"error": {"code": 4, "message": "Application request limit reached"}},
        headers={"Retry-After": "1"},
    )
    ok = _FakeResp(200, {"id": "abc123"})

    # Each iteration of _request creates a new AsyncClient — share the same
    # FakeClient (and its shared response queue) so the second attempt
    # actually gets ``ok``.
    shared = _FakeClient([throttled, ok])
    monkeypatch.setattr(mc.httpx, "AsyncClient", lambda *a, **kw: shared)

    client = mc.MetaClient(access_token="FAKE")
    result = await client._request("POST", "act_1/campaigns", data={"name": "X"})
    assert result == {"id": "abc123"}


@pytest.mark.asyncio
async def test_request_gives_up_after_max_retries(monkeypatch):
    limiter.state.forced_wait_until = 0
    _patch_no_sleep(monkeypatch)
    monkeypatch.setattr(mc, "RATE_LIMIT_MAX_RETRIES", 2)

    throttled = lambda: _FakeResp(
        429, {"error": {"code": 4, "message": "rate limit"}}, headers={"Retry-After": "1"}
    )
    shared = _FakeClient([throttled(), throttled(), throttled()])
    monkeypatch.setattr(mc.httpx, "AsyncClient", lambda *a, **kw: shared)

    client = mc.MetaClient(access_token="FAKE")
    with pytest.raises(mc.MetaApiError) as ei:
        await client._request("POST", "act_1/campaigns")
    assert ei.value.status_code == 429


@pytest.mark.asyncio
async def test_non_rate_limit_error_not_retried(monkeypatch):
    _patch_no_sleep(monkeypatch)
    monkeypatch.setattr(mc, "RATE_LIMIT_MAX_RETRIES", 3)

    calls = []
    bad = _FakeResp(400, {"error": {"code": 100, "message": "bad param"}})

    class _CountingClient(_FakeClient):
        async def request(self, *a, **kw):
            calls.append(1)
            return await super().request(*a, **kw)

    shared = _CountingClient([bad])
    monkeypatch.setattr(mc.httpx, "AsyncClient", lambda *a, **kw: shared)

    client = mc.MetaClient(access_token="FAKE")
    with pytest.raises(mc.MetaApiError):
        await client._request("POST", "act_1/campaigns")
    assert len(calls) == 1  # no retry
