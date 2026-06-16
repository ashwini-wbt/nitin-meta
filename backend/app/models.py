"""Pydantic request/response schemas."""
from __future__ import annotations

import re
from typing import Optional, Literal, Any

from pydantic import BaseModel, Field, field_validator


# --------------------------------------------------------------------------- #
# Calendar / Setup defaults (used when an ad_account is connected for the
# first time and we pre-build a year of campaigns + daily ad_sets).
# --------------------------------------------------------------------------- #
CALENDAR_DEFAULTS = {
    "objective": "OUTCOME_SALES",          # campaign objective
    "campaign_status": "PAUSED",
    "adset_status": "PAUSED",
    "optimization_goal": "LINK_CLICKS",    # no pixel required
    "billing_event": "IMPRESSIONS",
    "daily_budget_major": 100,             # ₹100 / day
    "countries": ["IN"],                   # India
    "age_min": 18,
    "age_max": 65,
}


class AuthStatus(BaseModel):
    authenticated: bool
    configured: bool
    user_id: Optional[str] = None
    user_name: Optional[str] = None


class AdAccount(BaseModel):
    id: str
    account_id: Optional[str] = None
    name: Optional[str] = None
    account_status: Optional[int] = None
    currency: Optional[str] = None
    timezone_name: Optional[str] = None
    business_name: Optional[str] = None


class Page(BaseModel):
    id: str
    name: str


class Targeting(BaseModel):
    countries: list[str] = Field(default_factory=lambda: ["US"])
    age_min: int = 18
    age_max: int = 65
    # 0 = all, 1 = male, 2 = female
    genders: list[int] = Field(default_factory=list)

    def to_meta(self) -> dict:
        targeting: dict = {
            "geo_locations": {"countries": self.countries},
            "age_min": self.age_min,
            "age_max": self.age_max,
        }
        if self.genders:
            targeting["genders"] = self.genders
        return targeting


# --------------------------------------------------------------------------- #
# Maps the user-facing "Campaign Type" to a Meta objective.
# --------------------------------------------------------------------------- #
CAMPAIGN_TYPE_TO_OBJECTIVE = {
    "Traffic": "OUTCOME_TRAFFIC",
    "Awareness": "OUTCOME_AWARENESS",
    "Engagement": "OUTCOME_ENGAGEMENT",
    "Leads": "OUTCOME_LEADS",
    "Sales": "OUTCOME_SALES",
    "App Promotion": "OUTCOME_APP_PROMOTION",
}

# Maps the user-facing "Live Status" to a Meta effective_status value.
LIVE_STATUS_TO_META = {
    "Paused": "PAUSED",
    "Live": "ACTIVE",
    "Draft": "PAUSED",
}


class CampaignUploadRequest(BaseModel):
    """Form fields submitted when uploading a single ad.

    The campaign + ad_set are NOT created here — they were pre-built when the
    user connected the ad_account. We route the new ad to the campaign for
    the date's month and the ad_set for the date's day.
    """

    ad_account_id: str

    # ---- tracker columns visible in the form ----
    ad_name: str
    date: str  # ISO YYYY-MM-DD — required, used for routing
    product: Optional[str] = None
    format: str = "Image"  # Image / Video / Carousel
    source: Optional[str] = None
    primary_text: str
    headline: Optional[str] = None
    landing_page_url: str
    file_drive_link: str
    live_status: str = "Paused"  # Paused -> PAUSED, Live -> ACTIVE
    call_to_action_type: Optional[str] = "LEARN_MORE"
    fallback_pixel_id: Optional[str] = None

    @field_validator("date", mode="before")
    @classmethod
    def coerce_date(cls, v: Any) -> str:
        if isinstance(v, (float, int)):
            # Convert Excel serial date to YYYY-MM-DD
            import datetime
            dt = datetime.datetime(1899, 12, 30) + datetime.timedelta(days=float(v))
            return dt.strftime("%Y-%m-%d")
        return str(v)

    @property
    def meta_status(self) -> str:
        return LIVE_STATUS_TO_META.get(self.live_status, "PAUSED")

    @property
    def media_links(self) -> list[str]:
        """File Drive Link split into individual links (for carousel, the user
        can paste several, one per line or comma-separated)."""
        parts = re.split(r"[\n,]+", self.file_drive_link or "")
        return [p.strip() for p in parts if p.strip()]


# --------------------------------------------------------------------------- #
# Calendar setup
# --------------------------------------------------------------------------- #
class CalendarSetupRequest(BaseModel):
    """Kicks off the year's campaign + daily ad_set pre-build."""

    ad_account_id: str
    page_id: str
    year: Optional[int] = None  # defaults to the current calendar year


class CalendarDayEntry(BaseModel):
    date: str            # YYYY-MM-DD
    campaign_id: str
    adset_id: str
    name: str


class CalendarMonthEntry(BaseModel):
    month: str           # YYYY-MM
    campaign_id: str
    name: str
    days: list[CalendarDayEntry] = Field(default_factory=list)


class CalendarSetupStatus(BaseModel):
    ad_account_id: str
    page_id: Optional[str] = None
    year: Optional[int] = None
    status: Literal["pending", "running", "complete", "error"] = "pending"
    progress_done: int = 0
    progress_total: int = 0
    error: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    months: list[CalendarMonthEntry] = Field(default_factory=list)


class UploadPreview(BaseModel):
    """What /api/upload-campaign/preview returns for a given date."""

    date: str
    month: str
    campaign_id: str
    campaign_name: str
    adset_id: str
    adset_name: str


class UploadResult(BaseModel):
    campaign_id: str
    adset_id: str
    creative_id: str
    ad_id: str
    status: str
    message: str
    record: "UploadRecord"


class UploadRecord(BaseModel):
    """A row in the in-memory tracker, mirroring the form columns."""

    ad_name: str
    date: Optional[str] = None
    product: Optional[str] = None
    format: str
    source: Optional[str] = None
    primary_text: str
    headline: Optional[str] = None
    landing_page_url: str
    file_drive_link: str
    live_status: str
    # results (routed by date into a pre-built campaign + adset)
    campaign_id: Optional[str] = None
    adset_id: Optional[str] = None
    ad_id: Optional[str] = None
    uploaded_at: Optional[str] = None


UploadResult.model_rebuild()
