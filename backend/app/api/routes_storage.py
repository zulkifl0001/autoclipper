"""Storage usage inspection, cleanup trigger, and retention configuration routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body
from pydantic import BaseModel, Field

from app.manager.storage_janitor import storage_janitor

router = APIRouter(prefix="/api/storage", tags=["storage"])


class StorageCleanRequest(BaseModel):
    aggressive: bool = False
    delete_published_immediately: bool = False
    prune_browser_caches: bool = True


class StorageConfigRequest(BaseModel):
    enabled: bool | None = None
    max_gb: float | None = Field(None, ge=0.25, le=200.0)
    interval_sec: int | None = Field(None, ge=60, le=86400)
    keep_published_hours: float | None = Field(None, ge=0.0, le=720.0)
    max_queued_per_campaign: int | None = Field(None, ge=1, le=200)
    delete_raw_after_render: bool | None = None
    render_video_crf: int | None = Field(None, ge=16, le=32)


@router.get("")
async def get_storage_status() -> dict[str, Any]:
    return storage_janitor.get_storage_breakdown()


@router.post("/clean")
async def trigger_storage_cleanup(
    payload: StorageCleanRequest = Body(default_factory=StorageCleanRequest),
) -> dict[str, Any]:
    return await storage_janitor.run_cleanup(
        aggressive=payload.aggressive,
        prune_browser_caches=payload.prune_browser_caches,
        delete_published_immediately=payload.delete_published_immediately,
    )


@router.post("/config")
async def update_storage_config(payload: StorageConfigRequest) -> dict[str, Any]:
    storage_janitor.configure(
        enabled=payload.enabled,
        max_gb=payload.max_gb,
        interval_sec=payload.interval_sec,
        keep_published_hours=payload.keep_published_hours,
        max_queued_per_campaign=payload.max_queued_per_campaign,
        delete_raw_after_render=payload.delete_raw_after_render,
        render_video_crf=payload.render_video_crf,
    )
    return storage_janitor.get_storage_breakdown()
