"""Phase 9 real analytics poller, snapshot history & breakdown aggregation tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db.database import init_db
from app.db.repositories import (
    create_campaign,
    create_clip,
    create_publication,
    create_social_account,
    create_source,
    get_analytics_summary,
    list_metric_snapshots,
    reset_stale_publication_metrics,
)
from app.main import app
from app.optimizer.analytics_poller import (
    extract_platform_post_key,
    poll_publication_metrics,
)
from app.publisher.youtube_uploader import (
    classify_upload_progress_text,
    parse_youtube_playability_html,
)


def test_youtube_upload_progress_and_playability_parsers() -> None:
    assert classify_upload_progress_text("Uploading 42% · 1 minute left") == "uploading"
    assert classify_upload_progress_text("Keep this tab open until upload completes") == "uploading"
    assert classify_upload_progress_text("Upload complete ... Processing SD") == "processing"
    assert classify_upload_progress_text("Checks complete. No issues found.") == "ready"
    assert classify_upload_progress_text("Finished processing") == "ready"
    assert classify_upload_progress_text("") == "unknown"

    assert parse_youtube_playability_html('..."playabilityStatus":{"status":"OK"}...') == ("OK", "")
    assert parse_youtube_playability_html(
        '..."playabilityStatus":{"status":"ERROR","reason":"Video unavailable"}...'
    ) == ("ERROR", "Video unavailable")


def test_extract_platform_post_key_normalizes_urls() -> None:
    assert extract_platform_post_key("https://www.youtube.com/shorts/R1ZyfNsoQ8s") == (
        "youtube",
        "R1ZyfNsoQ8s",
    )
    assert extract_platform_post_key("https://www.youtube.com/watch?v=R1ZyfNsoQ8s") == (
        "youtube",
        "R1ZyfNsoQ8s",
    )
    assert extract_platform_post_key("https://youtu.be/wYaShLDxxW0?si=abc") == (
        "youtube",
        "wYaShLDxxW0",
    )
    assert extract_platform_post_key("https://www.instagram.com/reel/DgIwqfoBVd6/") == (
        "instagram",
        "DgIwqfoBVd6",
    )
    assert (
        extract_platform_post_key("https://www.tiktok.com/@livepulseclips/video/7711834005762592006")
        == ("tiktok", "7711834005762592006")
    )


@pytest.mark.asyncio
async def test_live_poller_never_fabricates_views_and_honors_eligibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase9_analytics.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr("app.optimizer.analytics_poller._fetch_remote_metrics", lambda _url: None)

    camp_a = await create_campaign(
        {
            "name": "Kai Pool $10K",
            "type": "BOUNTY",
            "autonomy_mode": "AUTOPILOT",
            "score_threshold": 75,
            "min_duration_sec": 18,
            "max_duration_sec": 58,
            "rpm_rate": 1.5,
        },
        db_path=db_path,
    )
    camp_b = await create_campaign(
        {
            "name": "Lacy Pool $12.5K",
            "type": "BOUNTY",
            "autonomy_mode": "AUTOPILOT",
            "score_threshold": 75,
            "min_duration_sec": 18,
            "max_duration_sec": 58,
            "rpm_rate": 2.0,
        },
        db_path=db_path,
    )
    src = await create_source(
        {
            "campaign_id": camp_a["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/kai",
            "streamer_name": "KaiCenat",
        },
        db_path=db_path,
    )

    clip_a1 = await create_clip(
        {
            "campaign_id": camp_a["id"],
            "source_id": src["id"],
            "title": "Kai Insane Moment",
            "virality_score": 98,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "status": "PUBLISHED",
        },
        db_path=db_path,
    )
    clip_b1 = await create_clip(
        {
            "campaign_id": camp_b["id"],
            "source_id": src["id"],
            "title": "Lacy Clutch Clip",
            "virality_score": 90,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 32.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 32.0,
            "transcript_json": [],
            "status": "PUBLISHED",
        },
        db_path=db_path,
    )

    yt = await create_social_account(
        {"platform": "YOUTUBE", "handle": "@tv.pulseclips", "profile_dir": str(tmp_path / "yt"), "status": "ACTIVE"},
        db_path=db_path,
    )
    ig = await create_social_account(
        {"platform": "INSTAGRAM", "handle": "@livepulseclips", "profile_dir": str(tmp_path / "ig"), "status": "ACTIVE"},
        db_path=db_path,
    )
    tt = await create_social_account(
        {"platform": "TIKTOK", "handle": "@livepulseclips", "profile_dir": str(tmp_path / "tt"), "status": "ACTIVE"},
        db_path=db_path,
    )

    # Seed polluted stale fake views (like 17,640!) on three posts across same & different clips
    pub_tt_failed = await create_publication(
        {
            "clip_id": clip_a1["id"],
            "account_id": tt["id"],
            "published_at": "2026-11-24 19:42:18",
            "post_url": "https://www.tiktok.com/@livepulseclips/video/7711825621910899974",
            "whop_submission_status": "FAILED",
            "views_24h": 17640,
            "views_72h": 17640,
            "estimated_earnings_usd": 26.46,
            "metrics_source": "NONE",
        },
        db_path=db_path,
    )
    pub_ig_live = await create_publication(
        {
            "clip_id": clip_a1["id"],
            "account_id": ig["id"],
            "published_at": "2026-11-24 20:00:02",
            "post_url": "https://www.instagram.com/reel/DgIwqfoBVd6/",
            "whop_submission_status": "SUBMITTED",
            "views_24h": 17640,
            "views_72h": 17640,
            "estimated_earnings_usd": 26.46,
            "metrics_source": "NONE",
        },
        db_path=db_path,
    )
    pub_yt_eligible = await create_publication(
        {
            "clip_id": clip_b1["id"],
            "account_id": yt["id"],
            "published_at": "2026-11-24 10:00:00",
            "post_url": "https://www.youtube.com/shorts/wYaShLDxxW0",
            "whop_submission_status": "SUBMITTED",
            "views_24h": 0,
            "views_72h": 0,
            "metrics_source": "NONE",
        },
        db_path=db_path,
    )

    # Content Rewards returns real data: IG=117 (below 1000 min), YT=1500 approved w/ $3.00 payout
    cr_map: dict[tuple[str, str], dict[str, Any]] = {
        ("instagram", "DgIwqfoBVd6"): {
            "submission_id": "sub-ig-1",
            "status": "pending",
            "review_status": "tracking",
            "views": 117,
            "likes": 4,
            "comments": 1,
            "shares": 2,
            "min_clip_views": 1000,
            "eligible": False,
            "verified_earnings_usd": 0.0,
        },
        ("youtube", "wYaShLDxxW0"): {
            "submission_id": "sub-yt-2",
            "status": "approved",
            "review_status": "approved",
            "views": 1500,
            "likes": 45,
            "comments": 6,
            "shares": 3,
            "min_clip_views": 500,
            "eligible": True,
            "verified_earnings_usd": 3.0,
        },
    }

    # 1. Failed TikTok claim where scrape fails must NEVER invent 17,640 -> resets to 0 & $0.00
    polled_tt = await poll_publication_metrics(
        pub_tt_failed["id"], db_path=db_path, cr_metrics_map=cr_map
    )
    assert polled_tt["views_24h"] == 0
    assert polled_tt["views_72h"] == 0
    assert polled_tt["estimated_earnings_usd"] == 0.0
    assert polled_tt["metrics_source"] == "UNAVAILABLE"

    # 2. IG reel gets real 117 views overwriting stale 17,640; below 1000 min -> $0.00 estimated
    polled_ig = await poll_publication_metrics(
        pub_ig_live["id"], db_path=db_path, cr_metrics_map=cr_map
    )
    assert polled_ig["views_72h"] == 117
    assert polled_ig["views_24h"] == 117
    assert polled_ig["likes"] == 4
    assert polled_ig["shares"] == 2
    assert polled_ig["metrics_source"] == "CONTENT_REWARDS"
    assert polled_ig["cr_min_clip_views"] == 1000
    assert polled_ig["estimated_earnings_usd"] == 0.0

    # 3. YT short gets real 1500 views, VERIFIED status, and $3.00 verified payout
    polled_yt = await poll_publication_metrics(
        pub_yt_eligible["id"], db_path=db_path, cr_metrics_map=cr_map
    )
    assert polled_yt["views_72h"] == 1500
    assert polled_yt["whop_submission_status"] == "VERIFIED"
    assert polled_yt["verified_earnings_usd"] == 3.0
    assert polled_yt["estimated_earnings_usd"] == 3.0

    # 4. Snapshots recorded for all 3 polls
    snaps = await list_metric_snapshots(db_path=db_path)
    assert len(snaps) == 3

    # 5. Summary breakdowns calculate accurately without multi-publication clip fan-out
    summary = await get_analytics_summary(db_path=db_path)
    assert summary["total_views"] == 1617
    assert summary["total_verified_earnings_usd"] == 3.0
    assert summary["live_tracked_publications"] == 2
    assert summary["unavailable_publications"] == 1

    by_camp = {c["id"]: c for c in summary["per_campaign"]}
    assert by_camp[camp_a["id"]]["clip_count"] == 1  # NOT 2 despite 2 pubs!
    assert by_camp[camp_a["id"]]["published_count"] == 2
    assert by_camp[camp_a["id"]]["views"] == 117
    assert by_camp[camp_b["id"]]["verified_earnings_usd"] == 3.0

    by_plat = {p["platform"]: p for p in summary["per_platform"]}
    assert by_plat["YOUTUBE"]["views"] == 1500
    assert by_plat["INSTAGRAM"]["views"] == 117
    assert by_plat["TIKTOK"]["views"] == 0

    assert summary["top_videos"][0]["publication_id"] == pub_yt_eligible["id"]
    assert len(summary["timeline"]) >= 1

    # 6. Stale reset clears non-live rows cleanly and API history route responds 200
    await reset_stale_publication_metrics(all_rows=False, db_path=db_path)
    with TestClient(app) as client:
        hist_resp = client.get("/api/analytics/history?days=30")
        assert hist_resp.status_code == 200
        assert hist_resp.json()["count"] == 3
        sum_resp = client.get("/api/analytics/summary")
        assert sum_resp.status_code == 200
        assert "poller" in sum_resp.json()
