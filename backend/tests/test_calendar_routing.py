"""Smoke test: verify calendar setup creates the right structure and that
uploads route to the correct campaign/adset by date.

These tests don't touch Postgres — the store module is patched with a
dict-backed fake so the same assertions exercise the same code paths.

Run with: python -m pytest backend/tests/test_calendar_routing.py -q
"""
from __future__ import annotations

import asyncio
import calendar as _cal
import itertools
import os
import sys
from pathlib import Path

import pytest

# Allow `import app.*` when running pytest from anywhere
BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

# Set BEFORE importing app.* so config doesn't error on a missing URL.
os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")

from app import store as store_module  # noqa: E402
from app.routers import setup as setup_router  # noqa: E402
from app.routers import upload as upload_router  # noqa: E402


# --------------------------------------------------------------------------- #
# In-memory fake store. Replaces the async DB-backed functions with
# coroutines that read/write to a dict — so tests can exercise routing logic
# without spinning up Postgres.
# --------------------------------------------------------------------------- #
class _FakeStore:
    def __init__(self):
        self.sessions: dict[str, store_module.Session] = {}
        # user_id -> {ad_account_id: setup_dict}
        self.user_setups: dict[str, dict[str, dict]] = {}
        self.uploads: list[dict] = []  # flat list with user_id key

    def reset(self):
        self.sessions.clear()
        self.user_setups.clear()
        self.uploads.clear()


_FAKE = _FakeStore()


def _install_fakes(monkeypatch):
    async def get_session(sid):
        return _FAKE.sessions.get(sid) if sid else None

    async def get_user_setup(user_id, ad_account_id, year=None):
        if not user_id:
            return None
        bucket = _FAKE.user_setups.get(user_id, {})
        matches = []
        if ad_account_id in bucket:
            matches.append(bucket[ad_account_id])
        alt = (
            f"act_{ad_account_id}"
            if not ad_account_id.startswith("act_")
            else ad_account_id[4:]
        )
        if alt in bucket:
            matches.append(bucket[alt])
        if year is not None:
            matches = [s for s in matches if s.get("year") == year]
        if not matches:
            return None
        matches.sort(key=lambda s: s.get("year", 0), reverse=True)
        return matches[0]

    async def get_user_setups(user_id):
        return dict(_FAKE.user_setups.get(user_id, {}))

    async def put_user_setup(user_id, ad_account_id, setup):
        _FAKE.user_setups.setdefault(user_id, {})[ad_account_id] = dict(setup)

    async def add_upload(user_id, ad_account_id, record):
        _FAKE.uploads.insert(
            0, {"user_id": user_id, "ad_account_id": ad_account_id, **record}
        )

    async def get_route_for_date(user_id, ad_account_id, date_str):
        if not (user_id and ad_account_id and date_str):
            return None
        bucket = _FAKE.user_setups.get(user_id, {})
        setup = bucket.get(ad_account_id)
        if not setup:
            alt = (
                f"act_{ad_account_id}"
                if not ad_account_id.startswith("act_")
                else ad_account_id[4:]
            )
            setup = bucket.get(alt)
        if not setup:
            return None
        entry = (setup.get("by_date") or {}).get(date_str)
        if not entry:
            return None
        month_key = entry.get("month") or date_str[:7]
        month_entry = (setup.get("by_month") or {}).get(month_key, {})
        return {
            "page_id": setup.get("page_id"),
            "year": setup.get("year"),
            "month": month_key,
            "campaign_id": entry["campaign_id"],
            "campaign_name": month_entry.get("name", month_key),
            "adset_id": entry["adset_id"],
            "adset_name": entry.get("name", date_str),
        }

    # Patch the store module's coroutine surface.
    monkeypatch.setattr(store_module, "get_session", get_session)
    monkeypatch.setattr(store_module, "get_user_setup", get_user_setup)
    monkeypatch.setattr(store_module, "get_user_setups", get_user_setups)
    monkeypatch.setattr(store_module, "put_user_setup", put_user_setup)
    monkeypatch.setattr(store_module, "add_upload", add_upload)
    monkeypatch.setattr(store_module, "get_route_for_date", get_route_for_date)


# --------------------------------------------------------------------------- #
# Fake MetaClient — returns deterministic IDs we can assert against.
# --------------------------------------------------------------------------- #
class _FakeMeta:
    def __init__(self, access_token=None):
        self.access_token = access_token
        self._c = itertools.count(1)
        self._a = itertools.count(1)
        self._cr = itertools.count(1)
        self._ad = itertools.count(1)
        self.created_campaigns = []
        self.created_adsets = []
        self.existing_campaigns: dict[str, list[dict]] = {}
        self.existing_adsets: dict[str, list[dict]] = {}
        self.fail_campaign_once = False

    def reset(self):
        self.created_campaigns.clear()
        self.created_adsets.clear()
        self.existing_campaigns.clear()
        self.existing_adsets.clear()
        self.fail_campaign_once = False

    async def list_campaigns(self, ad_account_id):
        return list(self.existing_campaigns.get(ad_account_id, []))

    async def list_ad_sets(self, campaign_id):
        return list(self.existing_adsets.get(campaign_id, []))

    async def create_campaign(self, *, ad_account_id, name, objective, status, **_):
        if self.fail_campaign_once:
            self.fail_campaign_once = False
            raise setup_router.MetaApiError(500, {"error": {"message": "temporary failure"}})
        self.created_campaigns.append((ad_account_id, name))
        return {"id": f"camp_{next(self._c)}", "name": name}

    async def create_ad_set(self, *, name, campaign_id, **_):
        self.created_adsets.append((campaign_id, name))
        return {"id": f"adset_{next(self._a)}", "name": name, "campaign_id": campaign_id}

    async def create_creative(self, **_):
        return {"id": f"cre_{next(self._cr)}"}

    async def create_ad(self, *, adset_id, **_):
        return {"id": f"ad_{next(self._ad)}", "adset_id": adset_id}


_FAKE_META = _FakeMeta()


def _patch_meta(monkeypatch):
    monkeypatch.setattr(setup_router, "MetaClient", lambda *a, **kw: _FAKE_META)
    monkeypatch.setattr(upload_router, "MetaClient", lambda *a, **kw: _FAKE_META)


# --------------------------------------------------------------------------- #
# Test helpers
# --------------------------------------------------------------------------- #
def _make_session(user_id: str = "uid") -> store_module.Session:
    sid = f"sess_{user_id}_{len(_FAKE.sessions)}"
    s = store_module.Session(
        session_id=sid,
        access_token="FAKE",
        token_expires_at=None,
        user_id=user_id,
        user_name="Tester",
    )
    _FAKE.sessions[sid] = s
    return s


def _seed_setup(user_id: str, ad_account_id: str, year: int, page_id: str) -> None:
    _FAKE.user_setups.setdefault(user_id, {})[ad_account_id] = {
        "ad_account_id": ad_account_id,
        "page_id": page_id,
        "year": year,
        "status": "pending",
        "progress_done": 0,
        "progress_total": setup_router._compute_total(year),
        "error": None,
        "started_at": None,
        "completed_at": None,
        "by_month": {},
        "by_date": {},
    }


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    _FAKE.reset()
    _FAKE_META.reset()
    _install_fakes(monkeypatch)
    yield


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_setup_builds_full_year(monkeypatch):
    _patch_meta(monkeypatch)
    session = _make_session()
    year = 2026
    _seed_setup(session.user_id, "act_999", year, "pg_1")

    await setup_router._run_setup(session.session_id, "act_999")

    setup = _FAKE.user_setups[session.user_id]["act_999"]
    assert setup["status"] == "complete", setup
    expected_days = sum(_cal.monthrange(year, m)[1] for m in range(1, 13))
    assert len(setup["by_month"]) == 12
    assert len(setup["by_date"]) == expected_days
    assert setup["progress_done"] == 12 + expected_days

    for date_key, entry in setup["by_date"].items():
        month_key = date_key[:7]
        assert entry["month"] == month_key
        assert entry["campaign_id"] == setup["by_month"][month_key]["campaign_id"]
        assert entry["adset_id"].startswith("adset_")


@pytest.mark.asyncio
async def test_resolve_route_picks_correct_campaign_and_adset(monkeypatch):
    _patch_meta(monkeypatch)
    session = _make_session()
    _seed_setup(session.user_id, "act_42", 2026, "pg_xyz")
    await setup_router._run_setup(session.session_id, "act_42")

    route = await upload_router._resolve_route(session, "act_42", "2026-05-30")
    setup = _FAKE.user_setups[session.user_id]["act_42"]
    assert route["page_id"] == "pg_xyz"
    assert route["month"] == "2026-05"
    assert route["campaign_id"] == setup["by_month"]["2026-05"]["campaign_id"]
    assert route["adset_id"] == setup["by_date"]["2026-05-30"]["adset_id"]
    assert route["adset_name"] == "2026-05-30"


@pytest.mark.asyncio
async def test_setup_survives_relogin(monkeypatch):
    """User logs in, builds calendar, gets a brand new session cookie next
    login — the calendar must still be there (keyed by user_id, not session)."""
    _patch_meta(monkeypatch)
    session = _make_session()
    user_id = session.user_id
    _seed_setup(user_id, "act_relogin", 2026, "pg_r")
    await setup_router._run_setup(session.session_id, "act_relogin")

    # Brand new session for the same user (simulates re-login).
    new_session = _make_session(user_id)

    setups = await store_module.get_user_setups(user_id)
    assert "act_relogin" in setups
    assert setups["act_relogin"]["status"] == "complete"

    route = await upload_router._resolve_route(new_session, "act_relogin", "2026-07-04")
    assert route["page_id"] == "pg_r"
    assert route["month"] == "2026-07"


@pytest.mark.asyncio
async def test_setup_reuses_existing_meta_campaigns_and_adsets(monkeypatch):
    _patch_meta(monkeypatch)
    session = _make_session()
    year = 2026
    _seed_setup(session.user_id, "act_reuse", year, "pg_1")

    jan_name = "WBT 2026-01 January"
    _FAKE_META.existing_campaigns["act_reuse"] = [{"id": "camp_existing_1", "name": jan_name}]
    _FAKE_META.existing_adsets["camp_existing_1"] = [
        {"id": "adset_existing_1", "name": "2026-01-01"}
    ]

    await setup_router._run_setup(session.session_id, "act_reuse")

    setup = _FAKE.user_setups[session.user_id]["act_reuse"]
    assert setup["by_month"]["2026-01"]["campaign_id"] == "camp_existing_1"
    assert setup["by_date"]["2026-01-01"]["adset_id"] == "adset_existing_1"
    assert ("act_reuse", jan_name) not in _FAKE_META.created_campaigns
    assert ("camp_existing_1", "2026-01-01") not in _FAKE_META.created_adsets


@pytest.mark.asyncio
async def test_setup_retries_after_backend_error(monkeypatch):
    _patch_meta(monkeypatch)
    session = _make_session()
    year = 2026
    _seed_setup(session.user_id, "act_retry", year, "pg_1")
    _FAKE_META.fail_campaign_once = True
    monkeypatch.setattr(setup_router, "AUTO_RETRY_DELAY_SECONDS", 0)

    await setup_router._run_setup(session.session_id, "act_retry")

    setup = _FAKE.user_setups[session.user_id]["act_retry"]
    assert setup["status"] == "complete"
    assert setup["error"] is None
    assert len(setup["by_month"]) == 12


@pytest.mark.asyncio
async def test_resolve_route_rejects_unbuilt_account():
    session = _make_session()
    with pytest.raises(Exception) as ei:
        await upload_router._resolve_route(session, "act_nope", "2026-05-30")
    assert "hasn't been set up" in str(ei.value.detail)


@pytest.mark.asyncio
async def test_route_lookup_uses_get_route_for_date(monkeypatch):
    """Sanity check: upload's _resolve_route hits store.get_route_for_date
    (the dedicated normalized lookup), not the older JSONB shape."""
    _patch_meta(monkeypatch)
    session = _make_session()
    _seed_setup(session.user_id, "act_77", 2026, "pg_77")
    await setup_router._run_setup(session.session_id, "act_77")

    calls = []
    real = store_module.get_route_for_date

    async def spy(*args, **kwargs):
        calls.append(args)
        return await real(*args, **kwargs)

    monkeypatch.setattr(store_module, "get_route_for_date", spy)

    route = await upload_router._resolve_route(session, "act_77", "2026-03-15")
    assert calls, "_resolve_route should have called store.get_route_for_date"
    assert route["adset_name"] == "2026-03-15"


@pytest.mark.asyncio
async def test_resolve_route_rejects_out_of_range_date(monkeypatch):
    _patch_meta(monkeypatch)
    session = _make_session()
    _seed_setup(session.user_id, "act_1", 2026, "pg_1")
    await setup_router._run_setup(session.session_id, "act_1")
    with pytest.raises(Exception) as ei:
        await upload_router._resolve_route(session, "act_1", "2027-01-01")
    assert "No pre-built ad_set" in str(ei.value.detail)
