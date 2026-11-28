"""Campaign CRUD and Whop Content Rewards auto-searcher routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel, Field

from app.db.repositories import create_campaign, get_campaign, list_campaigns, update_campaign
from app.ingestor.campaign_lifecycle import campaign_lifecycle
from app.ingestor.stream_monitor import stream_manager
from app.ingestor.whop_scanner import auto_import_bounties, scan_whop_bounties

router = APIRouter(prefix="/api/campaigns", tags=["campaigns"])


class CampaignCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    type: Literal["BOUNTY", "THEME_PAGE"] = "BOUNTY"
    autonomy_mode: Literal["COPILOT", "AUTOPILOT", "BLITZ"] = "COPILOT"
    score_threshold: int = Field(75, ge=1, le=100)
    min_duration_sec: int = Field(18, ge=5, le=180)
    max_duration_sec: int = Field(58, ge=10, le=300)
    watermark_path: str | None = None
    required_tags: str | None = None
    whop_campaign_url: str | None = None
    rpm_rate: float = 0.0
    editing_preset_json: dict[str, Any] = Field(default_factory=dict)


class CampaignUpdate(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=120)
    autonomy_mode: Literal["COPILOT", "AUTOPILOT", "BLITZ"] | None = None
    score_threshold: int | None = Field(None, ge=1, le=100)
    min_duration_sec: int | None = Field(None, ge=5, le=180)
    max_duration_sec: int | None = Field(None, ge=10, le=300)
    watermark_path: str | None = None
    required_tags: str | None = None
    whop_campaign_url: str | None = None
    rpm_rate: float | None = None
    editing_preset_json: dict[str, Any] | None = None
    status: Literal["ACTIVE", "PAUSED", "COMPLETED"] | None = None


class WhopAutoImportRequest(BaseModel):
    category: Literal["GTA6", "STREAMERS", "PODCASTS_BUSINESS", "MUSIC_CULTURE", "ALL"] = "STREAMERS"
    max_count: int = Field(4, ge=1, le=10)
    bounty_ids: list[str] | None = None


class CampaignLifecycleConfigUpdate(BaseModel):
    enabled: bool | None = None
    poll_interval_sec: int | None = Field(None, ge=60, le=86400)
    focus_niche: Literal["GTA6", "STREAMERS", "ALL"] | None = None
    auto_rotate_new: bool | None = None
    target_active_campaigns: int | None = Field(None, ge=1, le=10)
    include_logo_campaigns: bool | None = None


@router.get("")
async def get_campaigns() -> list[dict[str, Any]]:
    return await list_campaigns()


@router.post("", status_code=201)
async def add_campaign(payload: CampaignCreate) -> dict[str, Any]:
    if payload.min_duration_sec > payload.max_duration_sec:
        raise HTTPException(status_code=400, detail="min_duration_sec cannot exceed max_duration_sec")
    return await create_campaign(payload.model_dump())


@router.get("/whop-discover")
async def whop_discover(
    category: Literal["GTA6", "STREAMERS", "PODCASTS_BUSINESS", "MUSIC_CULTURE", "ALL"] = Query("GTA6"),
    resolve_vods: bool = Query(False),
    refresh: bool = Query(False),
) -> list[dict[str, Any]]:
    return scan_whop_bounties(category=category, resolve_vods=resolve_vods, force_refresh=refresh)


@router.post("/whop-auto-import")
async def whop_auto_import(
    payload: WhopAutoImportRequest = Body(default_factory=WhopAutoImportRequest),
) -> dict[str, Any]:
    return await auto_import_bounties(
        category=payload.category,
        max_count=payload.max_count,
        bounty_ids=payload.bounty_ids,
    )


@router.get("/lifecycle-status")
async def get_lifecycle_status() -> dict[str, Any]:
    return campaign_lifecycle.status()


@router.post("/lifecycle/config")
async def configure_lifecycle(payload: CampaignLifecycleConfigUpdate) -> dict[str, Any]:
    campaign_lifecycle.configure(
        enabled=payload.enabled,
        poll_interval_sec=payload.poll_interval_sec,
        focus_niche=payload.focus_niche,
        auto_rotate_new=payload.auto_rotate_new,
        target_active_campaigns=payload.target_active_campaigns,
        include_logo_campaigns=payload.include_logo_campaigns,
    )
    return campaign_lifecycle.status()


@router.post("/sync-lifecycle")
async def sync_campaign_lifecycle(
    rotate_new: bool = Query(True),
    force_refresh: bool = Query(True),
) -> dict[str, Any]:
    summary = await campaign_lifecycle.sync_and_rotate(
        force_refresh=force_refresh,
        rotate_new=rotate_new,
        start_monitors=True,
    )
    return {
        "summary": summary,
        "status": campaign_lifecycle.status(),
    }


@router.get("/{campaign_id}")
async def read_campaign(campaign_id: int) -> dict[str, Any]:
    item = await get_campaign(campaign_id)
    if not item:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return item


@router.patch("/{campaign_id}")
async def patch_campaign(campaign_id: int, payload: CampaignUpdate) -> dict[str, Any]:
    existing = await get_campaign(campaign_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Campaign not found")
    updated = await update_campaign(campaign_id, payload.model_dump(exclude_unset=True))
    if payload.status in ("PAUSED", "COMPLETED"):
        await stream_manager.stop_sources_for_campaign(campaign_id, purge_buffers=True)
    elif payload.status == "ACTIVE":
        await stream_manager.start_sources_for_campaign(campaign_id)
    return updated or existing
