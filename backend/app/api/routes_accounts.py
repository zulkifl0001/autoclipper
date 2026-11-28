"""Social & bounty accounts vault CRUD and Official OAuth 2.0 routes."""

from __future__ import annotations

import html
import re
import time
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.db.repositories import (
    create_social_account,
    get_social_account,
    list_social_accounts,
    update_social_account,
)
from app.publisher.oauth_manager import (
    build_authorize_url,
    clear_account_tokens,
    get_account_oauth_status,
    get_oauth_app_config,
    handle_oauth_callback,
    save_account_tokens,
    save_oauth_app_config,
)
from app.publisher.profile_manager import launch_account_login_session

router = APIRouter(prefix="/api/accounts", tags=["accounts"])
oauth_router = APIRouter(prefix="/api/oauth", tags=["oauth"])


def _enrich_account(acct: dict[str, Any]) -> dict[str, Any]:
    return {**acct, **get_account_oauth_status(acct)}


class SocialAccountCreate(BaseModel):
    platform: Literal["TIKTOK", "YOUTUBE", "INSTAGRAM", "WHOP"]
    handle: str = Field(..., min_length=1, max_length=120)
    proxy_url: str | None = None
    daily_post_limit: int = Field(4, ge=1, le=20)
    min_interval_minutes: int = Field(150, ge=10, le=1440)
    warmup_stage: int = Field(1, ge=1, le=3)
    status: Literal["ACTIVE", "NEEDS_LOGIN", "COOLDOWN", "DISABLED"] = "NEEDS_LOGIN"


class SocialAccountUpdate(BaseModel):
    handle: str | None = Field(None, min_length=1, max_length=120)
    proxy_url: str | None = None
    daily_post_limit: int | None = Field(None, ge=1, le=20)
    min_interval_minutes: int | None = Field(None, ge=10, le=1440)
    warmup_stage: int | None = Field(None, ge=1, le=3)
    status: Literal["ACTIVE", "NEEDS_LOGIN", "COOLDOWN", "DISABLED"] | None = None


class OAuthConfigUpdate(BaseModel):
    youtube_client_id: str | None = None
    youtube_client_secret: str | None = None
    youtube_default_privacy: str | None = None
    tiktok_client_key: str | None = None
    tiktok_client_secret: str | None = None
    tiktok_post_mode: str | None = None
    instagram_app_id: str | None = None
    instagram_app_secret: str | None = None
    oauth_redirect_base_url: str | None = None


class ManualOAuthTokenRequest(BaseModel):
    access_token: str = Field(..., min_length=5)
    refresh_token: str | None = None
    ig_user_id: str | None = None
    expires_in: int | None = Field(None, ge=60)


@router.get("")
async def get_accounts() -> list[dict[str, Any]]:
    return [_enrich_account(a) for a in await list_social_accounts()]


@router.post("", status_code=201)
async def add_account(payload: SocialAccountCreate) -> dict[str, Any]:
    safe_handle = re.sub(r"[^a-zA-Z0-9_-]+", "_", payload.handle.strip().lstrip("@")).strip("_") or "acct"
    profile_path = settings.browser_profiles_dir / f"{payload.platform.lower()}_{safe_handle}"
    profile_path.mkdir(parents=True, exist_ok=True)
    data = payload.model_dump()
    data["profile_dir"] = str(profile_path)
    created = await create_social_account(data)
    return _enrich_account(created)


@router.patch("/{account_id}")
async def patch_account(account_id: int, payload: SocialAccountUpdate) -> dict[str, Any]:
    existing = await get_social_account(account_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Account not found")
    updated = await update_social_account(account_id, payload.model_dump(exclude_unset=True))
    return _enrich_account(updated or existing)


@router.post("/{account_id}/login")
async def login_account(
    account_id: int,
    dry_run: bool = Query(False),
) -> dict[str, Any]:
    account = await get_social_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    session_info = await launch_account_login_session(account, dry_run=dry_run)
    updated = await update_social_account(account_id, {"status": "ACTIVE"})
    return {"account": _enrich_account(updated or account), "session": session_info}


@router.post("/{account_id}/oauth-token")
async def save_manual_oauth_token(
    account_id: int,
    payload: ManualOAuthTokenRequest,
) -> dict[str, Any]:
    account = await get_social_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    token_data: dict[str, Any] = {
        "platform": str(account["platform"]).upper(),
        "access_token": payload.access_token.strip(),
        "mode": "manual",
    }
    if payload.refresh_token:
        token_data["refresh_token"] = payload.refresh_token.strip()
    if payload.ig_user_id:
        token_data["ig_user_id"] = payload.ig_user_id.strip()
    if payload.expires_in is not None:
        token_data["expires_at"] = time.time() + int(payload.expires_in)
    save_account_tokens(account, token_data)
    updated = await update_social_account(account_id, {"status": "ACTIVE"})
    enriched = _enrich_account(updated or account)
    return {"account": enriched, "oauth": get_account_oauth_status(account)}


@router.delete("/{account_id}/oauth-token")
async def delete_oauth_token(account_id: int) -> dict[str, Any]:
    account = await get_social_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    cleared = clear_account_tokens(account)
    return {"account": _enrich_account(account), "cleared": cleared}


@oauth_router.get("/config")
async def get_oauth_config() -> dict[str, Any]:
    return get_oauth_app_config()


@oauth_router.post("/config")
async def update_oauth_config(payload: OAuthConfigUpdate) -> dict[str, Any]:
    try:
        return save_oauth_app_config(payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@oauth_router.get("/{platform}/authorize")
async def authorize_oauth(
    platform: str,
    account_id: int = Query(...),
) -> dict[str, str]:
    account = await get_social_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    if str(account["platform"]).upper() != platform.strip().upper():
        raise HTTPException(
            status_code=400,
            detail=f"Account #{account_id} is {account['platform']}, not {platform.upper()}",
        )
    try:
        return build_authorize_url(platform, account_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@oauth_router.get("/{platform}/callback", response_class=HTMLResponse)
async def oauth_callback(
    platform: str,
    code: str | None = Query(None),
    state: str | None = Query(None),
    error: str | None = Query(None),
    error_description: str | None = Query(None),
) -> HTMLResponse:
    dashboard_url = html.escape(settings.frontend_origin, quote=True)
    if error or not code or not state:
        detail = html.escape(error_description or error or "Missing OAuth code or state")
        return HTMLResponse(
            f"""<!doctype html><html><body style="font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:40px">
            <h2>OAuth Connection Failed ({html.escape(platform.upper())})</h2>
            <p style="color:#fda4af">{detail}</p>
            <p><a href="{dashboard_url}" style="color:#38bdf8">Return to AutoClipper</a></p>
            </body></html>""",
            status_code=400,
        )
    try:
        res = await handle_oauth_callback(platform, code, state)
        handle = html.escape(str(res["account"]["handle"]))
        plat = html.escape(str(res["account"]["platform"]))
        return HTMLResponse(
            f"""<!doctype html><html><body style="font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:40px">
            <h2 style="color:#34d399">Connected {plat} ({handle}) via Official API</h2>
            <p>OAuth tokens were saved and your account is now ACTIVE. You can close this window and refresh Accounts Vault.</p>
            <p><a href="{dashboard_url}" style="color:#38bdf8">Back to AutoClipper Dashboard</a></p>
            <script>if (window.opener) {{ window.opener.postMessage({{type: "autoclipper-oauth-done", platform: "{plat}"}}, "*"); }}</script>
            </body></html>"""
        )
    except Exception as exc:
        detail = html.escape(str(exc))
        return HTMLResponse(
            f"""<!doctype html><html><body style="font-family:sans-serif;background:#0f172a;color:#f8fafc;padding:40px">
            <h2>OAuth Exchange Error ({html.escape(platform.upper())})</h2>
            <p style="color:#fda4af">{detail}</p>
            <p><a href="{dashboard_url}" style="color:#38bdf8">Return to AutoClipper</a></p>
            </body></html>""",
            status_code=400,
        )
