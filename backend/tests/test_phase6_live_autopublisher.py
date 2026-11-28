"""Phase 6 live URL validation, Whop claim safety, and Auto-Publisher tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.database import init_db
from app.db.repositories import (
    create_campaign,
    create_clip,
    create_publication,
    create_social_account,
    create_source,
    get_clip,
    list_publications,
)
from app.main import app
from app.publisher.auto_publisher import AutoPublisherManager, auto_publisher
from app.publisher.whop_claimer import is_real_post_url, submit_whop_bounty_claim


def test_is_real_post_url_filters_placeholders() -> None:
    assert is_real_post_url("https://www.tiktok.com/@livepulseclips/video/7448912345678901234")
    assert is_real_post_url("https://www.youtube.com/shorts/dQw4w9WgXcQ")
    assert is_real_post_url("https://www.instagram.com/reel/C9xYzAb1234/")

    assert not is_real_post_url("")
    assert not is_real_post_url("not-a-url")
    assert not is_real_post_url("https://www.youtube.com/shorts/yt_short_42")
    assert not is_real_post_url("https://www.instagram.com/reel/ig_reel_42/")
    assert not is_real_post_url("https://www.tiktok.com/@livepulseclips/video/7400000042")


@pytest.mark.asyncio
async def test_whop_claimer_rejects_placeholder_url_in_live_mode(tmp_path: Path) -> None:
    res = await submit_whop_bounty_claim(
        "https://contentrewards.com/c/campaigns/demo-123",
        "https://www.youtube.com/shorts/yt_short_99",
        whop_account={"id": 1, "platform": "WHOP", "handle": "@tester", "profile_dir": str(tmp_path)},
        dry_run=False,
    )
    assert res["whop_submission_status"] == "FAILED"
    assert res["mode"] == "rejected_placeholder_url"


@pytest.mark.asyncio
async def test_autopublisher_respects_warmup_cap_and_avoids_duplicates(tmp_path: Path) -> None:
    db_path = tmp_path / "phase6_auto.db"
    await init_db(db_path=db_path)

    camp_copilot = await create_campaign(
        {
            "name": "Copilot Bounty",
            "type": "BOUNTY",
            "autonomy_mode": "COPILOT",
            "score_threshold": 75,
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "required_tags": "#clips",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/copilot-1",
            "rpm_rate": 1.5,
        },
        db_path=db_path,
    )
    src = await create_source(
        {
            "campaign_id": camp_copilot["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/demo",
            "streamer_name": "Demo",
        },
        db_path=db_path,
    )

    mp4_high = tmp_path / "clip_high.mp4"
    mp4_low = tmp_path / "clip_low.mp4"
    mp4_review = tmp_path / "clip_review.mp4"
    for p in (mp4_high, mp4_low, mp4_review):
        p.write_bytes(b"fake-mp4")

    clip_low = await create_clip(
        {
            "campaign_id": camp_copilot["id"],
            "source_id": src["id"],
            "title": "Approved Lower Score",
            "virality_score": 81,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 25.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 25.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4_low),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )
    clip_high = await create_clip(
        {
            "campaign_id": camp_copilot["id"],
            "source_id": src["id"],
            "title": "Approved Highest Score",
            "virality_score": 96,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 25.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 25.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4_high),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )
    clip_review = await create_clip(
        {
            "campaign_id": camp_copilot["id"],
            "source_id": src["id"],
            "title": "Copilot Review Clip",
            "virality_score": 99,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 25.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 25.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4_review),
            "qc_passed": True,
            "status": "REVIEW",
        },
        db_path=db_path,
    )

    tt = await create_social_account(
        {
            "platform": "TIKTOK",
            "handle": "@livepulseclips",
            "profile_dir": str(tmp_path / "tt"),
            "daily_post_limit": 5,
            "min_interval_minutes": 120,
            "warmup_stage": 1,
            "status": "ACTIVE",
        },
        db_path=db_path,
    )

    mgr = AutoPublisherManager()
    mgr.configure(enabled=True, dry_run=True, include_review_high_score=False)

    # First cycle picks clip_high (96), skips clip_review (99, COPILOT REVIEW), and hits 1/day cap
    cycle1 = await mgr.run_cycle_once(db_path=db_path)
    assert len(cycle1["published"]) == 1
    assert cycle1["published"][0]["clip_id"] == clip_high["id"]
    assert (await get_clip(clip_high["id"], db_path=db_path))["status"] == "PUBLISHED"
    assert (await get_clip(clip_review["id"], db_path=db_path))["status"] == "REVIEW"

    # Second cycle skips TikTok because Stage 1 cap (1/day) is already reached
    cycle2 = await mgr.run_cycle_once(db_path=db_path)
    assert len(cycle2["published"]) == 0
    assert len(cycle2["skipped"]) == 1
    assert "Daily warmup cap reached" in cycle2["skipped"][0]["reason"]

    # Add a YouTube Stage 2 account with include_review_high_score=True -> picks clip_review (99)
    yt = await create_social_account(
        {
            "platform": "YOUTUBE",
            "handle": "@tv.pulseclips",
            "profile_dir": str(tmp_path / "yt"),
            "daily_post_limit": 5,
            "min_interval_minutes": 10,
            "warmup_stage": 2,
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    mgr.configure(include_review_high_score=True)
    cycle3 = await mgr.run_cycle_once(db_path=db_path)
    yt_pubs = [p for p in cycle3["published"] if p["account_id"] == yt["id"]]
    assert len(yt_pubs) == 1
    assert yt_pubs[0]["clip_id"] == clip_review["id"]

    # Calling run_cycle_once again immediately hits YouTube interval cooldown
    cycle4 = await mgr.run_cycle_once(db_path=db_path)
    yt_skips = [s for s in cycle4["skipped"] if s["account_id"] == yt["id"]]
    assert len(yt_skips) == 1
    assert "Cooldown active" in yt_skips[0]["reason"]
    assert (await get_clip(clip_low["id"], db_path=db_path))["status"] == "APPROVED"

    pubs = await list_publications(account_id=tt["id"], db_path=db_path)
    assert len(pubs) == 1


@pytest.mark.asyncio
async def test_autopublisher_and_retry_whop_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase6_api.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "browser_profiles_dir", tmp_path / "profiles")

    camp = await create_campaign(
        {
            "name": "API Bounty",
            "type": "BOUNTY",
            "autonomy_mode": "AUTOPILOT",
            "score_threshold": 70,
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "required_tags": "#clix",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/api-1",
            "rpm_rate": 2.0,
        },
        db_path=db_path,
    )
    src = await create_source(
        {
            "campaign_id": camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/clix",
            "streamer_name": "Clix",
        },
        db_path=db_path,
    )
    mp4 = tmp_path / "clix.mp4"
    mp4.write_bytes(b"fake-mp4")
    clip = await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "Clix Victory",
            "virality_score": 92,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 22.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 22.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4),
            "qc_passed": True,
            "status": "REVIEW",
        },
        db_path=db_path,
    )
    acct = await create_social_account(
        {
            "platform": "INSTAGRAM",
            "handle": "@livepulseclips",
            "profile_dir": str(tmp_path / "ig"),
            "daily_post_limit": 5,
            "min_interval_minutes": 120,
            "warmup_stage": 1,
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    failed_pub = await create_publication(
        {
            "clip_id": clip["id"],
            "account_id": acct["id"],
            "scheduled_for": "2026-11-23 01:00:00",
            "published_at": "2026-11-23 01:00:00",
            "post_url": "https://www.instagram.com/reel/C9xYzAb1234/",
            "whop_submission_status": "FAILED",
        },
        db_path=db_path,
    )

    try:
        with TestClient(app) as client:
            st = client.get("/api/autopublisher/status")
            assert st.status_code == 200
            assert st.json()["enabled"] is False
            assert len(st.json()["accounts_pacing"]) == 1

            cfg_resp = client.post(
                "/api/autopublisher/config",
                json={"enabled": True, "dry_run": True, "poll_interval_sec": 45},
            )
            assert cfg_resp.status_code == 200
            assert cfg_resp.json()["enabled"] is True
            assert cfg_resp.json()["dry_run"] is True
            assert cfg_resp.json()["poll_interval_sec"] == 45

            run_resp = client.post("/api/autopublisher/run-once")
            assert run_resp.status_code == 200
            assert len(run_resp.json()["result"]["skipped"]) == 1

            retry_resp = client.post(f"/api/publications/{failed_pub['id']}/retry-whop?dry_run=true")
            assert retry_resp.status_code == 200
            assert retry_resp.json()["whop_submission_status"] == "SUBMITTED"
    finally:
        auto_publisher.configure(enabled=False, dry_run=False, poll_interval_sec=60, include_review_high_score=False)


@pytest.mark.asyncio
async def test_autopublisher_retries_recent_failed_whop_claim_and_skips_expired(
    tmp_path: Path,
) -> None:
    from datetime import datetime, timedelta, timezone

    db_path = tmp_path / "phase6_delayed_retry.db"
    await init_db(db_path=db_path)

    camp = await create_campaign(
        {
            "name": "Delayed Retry Bounty",
            "type": "BOUNTY",
            "autonomy_mode": "AUTOPILOT",
            "score_threshold": 70,
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "required_tags": "#kaicenat",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/retry-demo",
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    src = await create_source(
        {
            "campaign_id": camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/demo",
            "streamer_name": "Demo",
        },
        db_path=db_path,
    )
    tt = await create_social_account(
        {
            "platform": "TIKTOK",
            "handle": "@livepulseclips",
            "profile_dir": str(tmp_path / "tt"),
            "daily_post_limit": 5,
            "min_interval_minutes": 120,
            "warmup_stage": 3,
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"fake")
    clip_recent = await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "Recent TikTok",
            "virality_score": 95,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 25.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 25.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4),
            "qc_passed": True,
            "status": "PUBLISHED",
        },
        db_path=db_path,
    )
    clip_expired = await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "Expired TikTok",
            "virality_score": 90,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 25.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 25.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4),
            "qc_passed": True,
            "status": "PUBLISHED",
        },
        db_path=db_path,
    )

    now = datetime.now(timezone.utc)
    recent_ts = (now - timedelta(minutes=6)).strftime("%Y-%m-%d %H:%M:%S")
    expired_ts = (now - timedelta(minutes=45)).strftime("%Y-%m-%d %H:%M:%S")

    pub_recent = await create_publication(
        {
            "clip_id": clip_recent["id"],
            "account_id": tt["id"],
            "scheduled_for": recent_ts,
            "published_at": recent_ts,
            "post_url": "https://www.tiktok.com/@livepulseclips/video/7711900000000000001",
            "whop_submission_status": "FAILED",
        },
        db_path=db_path,
    )
    pub_expired = await create_publication(
        {
            "clip_id": clip_expired["id"],
            "account_id": tt["id"],
            "scheduled_for": expired_ts,
            "published_at": expired_ts,
            "post_url": "https://www.tiktok.com/@livepulseclips/video/7711900000000000002",
            "whop_submission_status": "FAILED",
        },
        db_path=db_path,
    )

    mgr = AutoPublisherManager()
    mgr.configure(enabled=True, dry_run=True)

    # Cooldown prevents another TikTok upload; delayed retry picks up pub_recent only
    cycle1 = await mgr.run_cycle_once(db_path=db_path)
    assert len(cycle1["whop_retried"]) == 1
    assert cycle1["whop_retried"][0]["publication_id"] == pub_recent["id"]
    assert cycle1["whop_retried"][0]["whop_submission_status"] == "SUBMITTED"

    pubs_after = {p["id"]: p for p in await list_publications(db_path=db_path)}
    assert pubs_after[pub_recent["id"]]["whop_submission_status"] == "SUBMITTED"
    assert pubs_after[pub_expired["id"]]["whop_submission_status"] == "FAILED"

    # Simulate another recent FAILED pub to verify per-pub retry cooldown on immediate second cycle
    pub_recent2 = await create_publication(
        {
            "clip_id": clip_recent["id"],
            "account_id": tt["id"],
            "scheduled_for": recent_ts,
            "published_at": recent_ts,
            "post_url": "https://www.tiktok.com/@livepulseclips/video/7711900000000000003",
            "whop_submission_status": "FAILED",
        },
        db_path=db_path,
    )
    cycle2 = await mgr.run_cycle_once(db_path=db_path)
    assert [r["publication_id"] for r in cycle2["whop_retried"]] == [pub_recent2["id"]]

    # Immediate second cycle respects per-publication retry cooldown when still FAILED
    pub_still_failed = await create_publication(
        {
            "clip_id": clip_expired["id"],
            "account_id": tt["id"],
            "scheduled_for": recent_ts,
            "published_at": recent_ts,
            "post_url": "https://www.tiktok.com/@livepulseclips/video/7711900000000000005",
            "whop_submission_status": "FAILED",
        },
        db_path=db_path,
    )
    mgr._last_whop_retry_ts[pub_still_failed["id"]] = __import__("time").monotonic()
    cycle3 = await mgr.run_cycle_once(db_path=db_path)
    assert pub_still_failed["id"] not in [r["publication_id"] for r in cycle3["whop_retried"]]

