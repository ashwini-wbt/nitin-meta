"""Endpoints for browsing the Meta business assets (ad accounts + pages)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import require_auth
from ..meta_client import MetaApiError, MetaClient
from ..models import AdAccount, Page
from ..store import Session

router = APIRouter(prefix="/api", tags=["accounts"])


@router.get("/ad-accounts", response_model=list[AdAccount])
async def ad_accounts(session: Session = Depends(require_auth)):
    client = MetaClient(session.access_token)
    try:
        raw = await client.list_ad_accounts()
    except MetaApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))

    accounts: list[AdAccount] = []
    for a in raw:
        business = a.get("business") or {}
        accounts.append(
            AdAccount(
                id=a.get("id"),
                account_id=a.get("account_id"),
                name=a.get("name"),
                account_status=a.get("account_status"),
                currency=a.get("currency"),
                timezone_name=a.get("timezone_name"),
                business_name=business.get("name"),
            )
        )
    return accounts


@router.get("/pages", response_model=list[Page])
async def pages(session: Session = Depends(require_auth)):
    client = MetaClient(session.access_token)
    try:
        raw = await client.list_pages()
    except MetaApiError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return [Page(id=p["id"], name=p.get("name", p["id"])) for p in raw]
