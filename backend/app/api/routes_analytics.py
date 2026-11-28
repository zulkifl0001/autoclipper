"""Revenue, views & clipping performance analytics routes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel

from app.db.repositories import (
    get_analytics_summary,
    list_metric_snapshots,
    reset_stale_publication_metrics,
)
from app.optimizer.analytics_poller import (
    analytics_poller_worker,
    poll_all_published_clips,
)

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class AnalyticsPollRequest(BaseModel):
    simulated_views: int | None = None
    include_content_rewards: bool = True
    reset_stale: bool = False


@router.get("/summary")
async def analytics_summary() -> dict[str, Any]:
    summary = await get_analytics_summary()
    summary["poller"] = analytics_poller_worker.status()
    return summary


@router.get("/history")
async def analytics_history(
    days: int = Query(default=30, ge=1, le=365),
    publication_id: int | None = Query(default=None),
) -> dict[str, Any]:
    snapshots = await list_metric_snapshots(publication_id=publication_id, days=days)
    return {"snapshots": snapshots, "count": len(snapshots)}


@router.post("/poll")
async def poll_analytics(
    payload: AnalyticsPollRequest = Body(default_factory=AnalyticsPollRequest),
) -> dict[str, Any]:
    if payload.reset_stale:
        await reset_stale_publication_metrics(all_rows=False)

    polled = await poll_all_published_clips(
        simulated_views=payload.simulated_views,
        include_content_rewards=payload.include_content_rewards,
    )
    cr_matched_count = sum(
        1
        for p in polled
        if p.get("metrics_source") == "CONTENT_REWARDS" or p.get("cr_submission_id")
    )
    if payload.simulated_views is None:
        analytics_poller_worker.last_run_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        analytics_poller_worker.last_polled_count = len(polled)
        analytics_poller_worker.last_cr_matched = cr_matched_count
        analytics_poller_worker.last_error = None

    summary = await get_analytics_summary()
    summary["poller"] = analytics_poller_worker.status()
    return {
        "polled_count": len(polled),
        "cr_matched_count": cr_matched_count,
        "publications": polled,
        "summary": summary,
        "poller": analytics_poller_worker.status(),
    }
