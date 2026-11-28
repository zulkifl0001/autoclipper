"""Clip queue review, inline metadata editing & end-to-end pipeline execution routes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel, Field

from app.analyzer.clip_grader import (
    generate_batch_improvement_report,
    grade_rendered_clip_async,
)
from app.analyzer.hype_factor import compute_clip_hype_factor
from app.config import persist_env_keys, settings
from app.db.repositories import (
    get_campaign,
    get_clip,
    list_campaigns,
    list_clips,
    list_publications,
    update_clip_metadata,
    update_clip_status,
)
from app.manager.orchestrator import process_video_to_clips
from app.publisher.auto_publisher import auto_publisher
from app.publisher.campaign_compliance import evaluate_clip_compliance
from app.publisher.scheduler import publish_or_schedule_clip, retry_whop_claim

router = APIRouter(prefix="/api", tags=["clips"])


class PipelineRunRequest(BaseModel):
    source_id: int
    video_path_or_url: str | None = None
    max_clips: int = Field(1, ge=1, le=5)


class ClipPublishRequest(BaseModel):
    account_id: int
    immediate: bool = True
    dry_run: bool = True


class ClipUpdateRequest(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=180)
    copy_metadata_json: dict[str, Any] | None = None
    raw_start_sec: float | None = Field(None, ge=0.0)
    raw_end_sec: float | None = Field(None, gt=0.0)
    layout_mode: Literal[
        "SPLIT_GAMEPLAY_FACECAM",
        "SINGLE_SPEAKER_TRACK",
        "DUAL_SPEAKER_VERTICAL_SPLIT",
    ] | None = None
    status: Literal["RENDERING", "REVIEW", "APPROVED", "SCHEDULED", "PUBLISHED", "REJECTED"] | None = None


class GraderConfigRequest(BaseModel):
    gemini_api_key: str | None = None
    groq_api_key: str | None = None
    gemini_judge_model: str | None = None


class AutoPublisherConfigRequest(BaseModel):
    enabled: bool | None = None
    dry_run: bool | None = None
    poll_interval_sec: int | None = Field(None, ge=10, le=3600)
    include_review_high_score: bool | None = None


class RetryWhopRequest(BaseModel):
    post_url: str | None = None
    dry_run: bool | None = None


def _build_grader_config() -> dict[str, Any]:
    gem_set = bool(settings.gemini_api_key.strip())
    groq_set = bool(settings.groq_api_key.strip())
    active = "GEMINI" if gem_set else ("GROQ" if groq_set else "NONE")
    return {
        "llm_configured": gem_set or groq_set,
        "active_provider": active,
        "gemini_model": settings.gemini_model,
        "gemini_judge_model": settings.gemini_judge_model,
        "groq_model": settings.groq_model,
        "gemini_key_set": gem_set,
        "groq_key_set": groq_set,
    }


def _attach_media_url(clip: dict[str, Any]) -> dict[str, Any]:
    mp4_path = clip.get("rendered_mp4_path")
    clip["media_url"] = f"/media/clips/{Path(mp4_path).name}" if mp4_path else None
    return clip


def _attach_clip_extras(
    clip: dict[str, Any], campaign: dict[str, Any] | None = None
) -> dict[str, Any]:
    _attach_media_url(clip)
    if campaign is not None:
        comp = evaluate_clip_compliance(clip, campaign)
        clip["compliance"] = {
            "compliant": comp["compliant"],
            "reasons": comp["reasons"],
            "warnings": comp["warnings"],
        }
    return clip


@router.get("/clips")
async def get_clips(status: str | None = Query(None)) -> list[dict[str, Any]]:
    rows = await list_clips(status=status)
    campaigns_by_id = {int(c["id"]): c for c in await list_campaigns()}
    return [_attach_clip_extras(c, campaigns_by_id.get(int(c["campaign_id"]))) for c in rows]


@router.post("/clips/recompute-hype")
async def recompute_hype_factors() -> dict[str, Any]:
    """Compute real audio loudness + visual motion + speech burst Hype Factor for all rendered clips on disk."""
    rows = await list_clips()
    campaigns_by_id = {int(c["id"]): c for c in await list_campaigns()}
    updated_count = 0
    for c in rows:
        mp4 = str(c.get("rendered_mp4_path") or "")
        if not mp4 or not Path(mp4).exists():
            continue
        try:
            words = json.loads(c.get("transcript_json") or "[]")
        except Exception:
            words = []
        hype = await asyncio.to_thread(
            compute_clip_hype_factor,
            mp4,
            words if isinstance(words, list) else [],
            c.get("duration_sec"),
        )
        try:
            sb = json.loads(c.get("score_breakdown_json") or "{}")
            if not isinstance(sb, dict):
                sb = {}
        except Exception:
            sb = {}
        sb["hype_factor"] = hype
        updated = await update_clip_metadata(
            int(c["id"]),
            {"hype_factor": float(hype["total_hype_factor"]), "score_breakdown_json": sb},
        )
        if updated:
            c.update(updated)
        updated_count += 1

    sorted_rows = sorted(
        rows,
        key=lambda c: (
            float(c.get("hype_factor") or 0.0),
            int(c.get("virality_score") or 0),
            int(c.get("id") or 0),
        ),
        reverse=True,
    )
    return {
        "updated_count": updated_count,
        "clips": [_attach_clip_extras(c, campaigns_by_id.get(int(c["campaign_id"]))) for c in sorted_rows],
    }


@router.get("/clips/grader-config")
async def get_grader_config() -> dict[str, Any]:
    return _build_grader_config()


@router.post("/clips/grader-config")
async def save_grader_config(payload: GraderConfigRequest) -> dict[str, Any]:
    updates: dict[str, str] = {}
    if payload.gemini_api_key is not None:
        cleaned = payload.gemini_api_key.strip()
        settings.gemini_api_key = cleaned
        updates["GEMINI_API_KEY"] = cleaned
    if payload.groq_api_key is not None:
        cleaned = payload.groq_api_key.strip()
        settings.groq_api_key = cleaned
        updates["GROQ_API_KEY"] = cleaned
    if payload.gemini_judge_model is not None:
        cleaned_model = payload.gemini_judge_model.strip()
        if cleaned_model:
            settings.gemini_judge_model = cleaned_model
            updates["GEMINI_JUDGE_MODEL"] = cleaned_model
    if updates:
        persist_env_keys(updates)
    return _build_grader_config()


@router.get("/clips/grader-report")
async def get_grader_report(
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return await generate_batch_improvement_report(refresh_all=refresh)


@router.post("/clips/{clip_id}/grade")
async def grade_single_clip(clip_id: int) -> dict[str, Any]:
    clip = await get_clip(clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")
    campaign = await get_campaign(int(clip["campaign_id"]))
    grade = await grade_rendered_clip_async(clip, campaign)
    try:
        breakdown = json.loads(clip.get("score_breakdown_json") or "{}")
        if not isinstance(breakdown, dict):
            breakdown = {}
    except Exception:
        breakdown = {}
    breakdown["grader"] = grade
    updated = await update_clip_metadata(clip_id, {"score_breakdown_json": breakdown})
    return {
        "clip": _attach_media_url(updated or clip),
        "grade": grade,
    }


@router.patch("/clips/{clip_id}")
async def patch_clip(clip_id: int, payload: ClipUpdateRequest) -> dict[str, Any]:
    existing = await get_clip(clip_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Clip not found")
    updated = await update_clip_metadata(clip_id, payload.model_dump(exclude_unset=True))
    return _attach_media_url(updated or existing)


@router.post("/clips/{clip_id}/approve")
async def approve_clip(clip_id: int) -> dict[str, Any]:
    clip = await get_clip(clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")
    updated = await update_clip_status(clip_id, status="APPROVED")
    return _attach_media_url(updated or clip)


@router.post("/clips/{clip_id}/reject")
async def reject_clip(clip_id: int) -> dict[str, Any]:
    clip = await get_clip(clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")
    updated = await update_clip_status(clip_id, status="REJECTED")
    return _attach_media_url(updated or clip)


@router.post("/clips/{clip_id}/publish")
async def publish_clip(clip_id: int, payload: ClipPublishRequest) -> dict[str, Any]:
    try:
        pub = await publish_or_schedule_clip(
            clip_id=clip_id,
            account_id=payload.account_id,
            immediate=payload.immediate,
            dry_run=payload.dry_run,
        )
        return pub
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/publications")
async def get_publications(
    clip_id: int | None = Query(None),
    account_id: int | None = Query(None),
) -> list[dict[str, Any]]:
    return await list_publications(clip_id=clip_id, account_id=account_id)


@router.post("/publications/{publication_id}/retry-whop")
async def retry_publication_whop(
    publication_id: int,
    dry_run: bool = Query(False),
    post_url: str | None = Query(None),
    payload: RetryWhopRequest | None = Body(default=None),
) -> dict[str, Any]:
    effective_dry_run = payload.dry_run if payload and payload.dry_run is not None else dry_run
    effective_post_url = payload.post_url if payload and payload.post_url is not None else post_url
    try:
        return await retry_whop_claim(
            publication_id,
            dry_run=effective_dry_run,
            post_url_override=effective_post_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/autopublisher/status")
async def get_autopublisher_status() -> dict[str, Any]:
    return await auto_publisher.status()


@router.post("/autopublisher/config")
async def update_autopublisher_config(payload: AutoPublisherConfigRequest) -> dict[str, Any]:
    auto_publisher.configure(
        enabled=payload.enabled,
        dry_run=payload.dry_run,
        poll_interval_sec=payload.poll_interval_sec,
        include_review_high_score=payload.include_review_high_score,
    )
    return await auto_publisher.status()


@router.post("/autopublisher/run-once")
async def run_autopublisher_once() -> dict[str, Any]:
    result = await auto_publisher.run_cycle_once()
    return {"result": result, "status": await auto_publisher.status()}


@router.post("/pipeline/run")
async def run_pipeline(payload: PipelineRunRequest) -> dict[str, Any]:
    try:
        clips = await process_video_to_clips(
            source_id=payload.source_id,
            video_path_or_url=payload.video_path_or_url,
            max_clips=payload.max_clips,
        )
        return {"count": len(clips), "clips": [_attach_media_url(c) for c in clips]}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
