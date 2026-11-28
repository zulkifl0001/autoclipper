"""Phase 4 publisher, Whop bounty claimer, analytics poller & prompt memory tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.analyzer.prompt_memory import build_winning_examples_prompt
from app.db.database import init_db
from app.db.repositories import create_campaign, create_clip, create_source, get_clip
from app.main import app


@pytest.mark.asyncio
async def test_phase4_publish_whop_claim_poll_and_prompt_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase4_pub.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "browser_profiles_dir", tmp_path / "profiles")

    campaign = await create_campaign(
        {
            "name": "Whop $2 RPM Bounty",
            "type": "BOUNTY",
            "autonomy_mode": "AUTOPILOT",
            "score_threshold": 75,
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "required_tags": "#twitch #bounty",
            "whop_campaign_url": "https://whop.com/content-rewards/demo-campaign",
            "rpm_rate": 2.0,
        },
        db_path=db_path,
    )
    source = await create_source(
        {
            "campaign_id": campaign["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/p4streamer",
            "streamer_name": "P4Streamer",
        },
        db_path=db_path,
    )
    clip = await create_clip(
        {
            "campaign_id": campaign["id"],
            "source_id": source["id"],
            "title": "Streamer Secret Million Dollar Play",
            "virality_score": 91,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 34.5,
            "raw_start_sec": 5.0,
            "raw_end_sec": 39.5,
            "cold_open_json": {"start_sec": 22.0, "end_sec": 25.0, "text": "Clip that right now!"},
            "transcript_json": [],
            "copy_metadata_json": {"post_caption": "Unbelievable play live!", "hashtags": ["#clips"]},
            "rendered_mp4_path": str(tmp_path / "p4_clip.mp4"),
            "qc_passed": True,
            "qc_notes": "QC PASSED",
            "status": "APPROVED",
        },
        db_path=db_path,
    )

    with TestClient(app) as client:
        # 1. Create TikTok & Whop accounts and activate via dry_run login
        tt_acct = client.post(
            "/api/accounts",
            json={
                "platform": "TIKTOK",
                "handle": "@bountyclipper",
                "daily_post_limit": 4,
                "min_interval_minutes": 120,
                "warmup_stage": 3,
            },
        )
        assert tt_acct.status_code == 201
        tt_id = tt_acct.json()["id"]

        login_resp = client.post(f"/api/accounts/{tt_id}/login?dry_run=true")
        assert login_resp.status_code == 200
        assert login_resp.json()["account"]["status"] == "ACTIVE"
        assert (Path(login_resp.json()["account"]["profile_dir"]) / "session_state.json").exists()

        # 2. Test paced scheduling first (immediate=False)
        sched_clip = await create_clip(
            {
                "campaign_id": campaign["id"],
                "source_id": source["id"],
                "title": "Scheduled Clip",
                "virality_score": 80,
                "layout_mode": "SINGLE_SPEAKER_TRACK",
                "duration_sec": 28.0,
                "raw_start_sec": 0.0,
                "raw_end_sec": 28.0,
                "transcript_json": [],
                "qc_passed": True,
                "status": "APPROVED",
            },
            db_path=db_path,
        )
        sched_resp = client.post(
            f"/api/clips/{sched_clip['id']}/publish",
            json={"account_id": tt_id, "immediate": False, "dry_run": True},
        )
        assert sched_resp.status_code == 200
        assert sched_resp.json()["scheduled_for"] is not None
        assert (await get_clip(sched_clip["id"], db_path=db_path))["status"] == "SCHEDULED"

        # 3. Publish clip immediately -> auto-claims Whop bounty
        pub_resp = client.post(
            f"/api/clips/{clip['id']}/publish",
            json={"account_id": tt_id, "immediate": True, "dry_run": True},
        )
        assert pub_resp.status_code == 200
        pub = pub_resp.json()
        assert pub["post_url"] == f"https://www.tiktok.com/@bountyclipper/video/74000000{clip['id']}"
        assert pub["whop_submission_status"] == "SUBMITTED"

        updated_clip = await get_clip(clip["id"], db_path=db_path)
        assert updated_clip is not None and updated_clip["status"] == "PUBLISHED"

        # 4. Poll analytics with 25,000 views -> $50.00 earnings at $2.00 RPM
        poll_resp = client.post("/api/analytics/poll", json={"simulated_views": 25000})
        assert poll_resp.status_code == 200
        poll_body = poll_resp.json()
        assert poll_body["polled_count"] == 1
        assert poll_body["publications"][0]["views_24h"] == 25000
        assert poll_body["publications"][0]["estimated_earnings_usd"] == 50.0
        assert poll_body["summary"]["total_views"] == 25000
        assert poll_body["summary"]["total_earnings_usd"] == 50.0

        pubs_list = client.get("/api/publications")
        assert pubs_list.status_code == 200
        assert len(pubs_list.json()) == 2

    # 5. Closed-loop prompt memory injects winning published clip
    memory_text = await build_winning_examples_prompt(campaign["id"], db_path=db_path)
    assert "Streamer Secret Million Dollar Play" in memory_text
    assert "25000" in memory_text
    assert "Clip that right now!" in memory_text
