"""Source watcher configuration, live stream monitoring, and spike telemetry routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.db.repositories import (
    create_source,
    get_campaign,
    get_source,
    list_sources,
    list_spike_events,
)
from app.ingestor.stream_monitor import stream_manager

router = APIRouter(prefix="/api", tags=["sources"])


class SourceCreate(BaseModel):
    campaign_id: int
    platform: Literal["TWITCH", "KICK", "YOUTUBE", "LOCAL"] = "TWITCH"
    channel_url: str = Field(..., min_length=1)
    streamer_name: str = Field(..., min_length=1, max_length=120)
    spike_z_threshold: float = Field(2.8, ge=1.0, le=10.0)
    webcam_roi_override_json: dict[str, float] | None = None


@router.get("/sources")
async def get_sources() -> list[dict[str, Any]]:
    return await list_sources()


@router.post("/sources", status_code=201)
async def add_source(payload: SourceCreate) -> dict[str, Any]:
    campaign = await get_campaign(payload.campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return await create_source(payload.model_dump())


@router.get("/spikes")
@router.get("/sources/spikes")
async def get_spikes(source_id: int | None = Query(None), limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
    return await list_spike_events(source_id=source_id, limit=limit)


@router.post("/sources/{source_id}/watch/start")
async def start_source_watch(source_id: int, start_subprocess: bool = True) -> dict[str, Any]:
    try:
        return await stream_manager.start_source(source_id, start_subprocess=start_subprocess)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/sources/{source_id}/watch/stop")
async def stop_source_watch(source_id: int) -> dict[str, Any]:
    try:
        return await stream_manager.stop_source(source_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/sources/{source_id}/force-clip")
async def force_clip_source(source_id: int, lookback_seconds: int = Query(60, ge=10, le=300)) -> dict[str, Any]:
    try:
        clips = await stream_manager.force_clip(source_id, lookback_seconds=lookback_seconds)
        return {"count": len(clips), "clips": clips}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sources/{source_id}/simulate-spike")
async def simulate_source_spike(source_id: int) -> dict[str, Any]:
    try:
        return await stream_manager.simulate_spike(source_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/sources/{source_id}/telemetry")
async def get_source_telemetry(source_id: int) -> dict[str, Any]:
    source = await get_source(source_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source not found")
    snap = stream_manager.get_source_telemetry(source_id)
    if snap:
        return snap
    return {
        "source_id": source_id,
        "streamer_name": source["streamer_name"],
        "platform": source["platform"],
        "is_running": False,
        "latest_telemetry": None,
        "history": [],
        "recent_chat_count": 0,
    }
