"""Phase 3 dashboard backend API tests (campaigns PATCH, clips PATCH/media_url, accounts, analytics)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.database import init_db
from app.db.repositories import create_clip, create_source, list_campaigns
from app.main import app


@pytest.mark.asyncio
async def test_phase3_dashboard_crud_and_analytics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "phase3_api.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "browser_profiles_dir", tmp_path / "profiles")

    campaigns = await list_campaigns(db_path=db_path)
    cid = campaigns[0]["id"]
    src = await create_source(
        {
            "campaign_id": cid,
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/p3demo",
            "streamer_name": "P3Demo",
        },
        db_path=db_path,
    )
    clip = await create_clip(
        {
            "campaign_id": cid,
            "source_id": src["id"],
            "title": "Initial Title",
            "virality_score": 84,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 32.0,
            "raw_start_sec": 10.0,
            "raw_end_sec": 42.0,
            "transcript_json": [],
            "rendered_mp4_path": str(tmp_path / "demo_clip.mp4"),
            "qc_passed": True,
            "qc_notes": "QC PASSED",
            "status": "REVIEW",
        },
        db_path=db_path,
    )

    with TestClient(app) as client:
        # 1. PATCH campaign autonomy & preset
        patch_camp = client.patch(
            f"/api/campaigns/{cid}",
            json={
                "autonomy_mode": "BLITZ",
                "score_threshold": 80,
                "editing_preset_json": {"enable_cold_open": True, "enable_broll": True},
            },
        )
        assert patch_camp.status_code == 200
        assert patch_camp.json()["autonomy_mode"] == "BLITZ"
        assert patch_camp.json()["score_threshold"] == 80

        # 2. GET clips includes media_url & PATCH updates metadata
        clips_resp = client.get("/api/clips")
        assert clips_resp.status_code == 200
        fetched = next(c for c in clips_resp.json() if c["id"] == clip["id"])
        assert fetched["media_url"] == "/media/clips/demo_clip.mp4"

        patch_clip = client.patch(
            f"/api/clips/{clip['id']}",
            json={
                "title": "Edited Viral Hook",
                "raw_start_sec": 12.0,
                "raw_end_sec": 40.0,
                "copy_metadata_json": {"post_caption": "Updated caption", "hashtags": ["#clips"]},
            },
        )
        assert patch_clip.status_code == 200
        assert patch_clip.json()["title"] == "Edited Viral Hook"
        assert patch_clip.json()["raw_start_sec"] == 12.0

        # 3. Accounts CRUD
        acct_create = client.post(
            "/api/accounts",
            json={
                "platform": "TIKTOK",
                "handle": "@clipempire1",
                "daily_post_limit": 5,
                "min_interval_minutes": 120,
                "warmup_stage": 2,
            },
        )
        assert acct_create.status_code == 201
        acct = acct_create.json()
        assert acct["platform"] == "TIKTOK"
        assert "tiktok_clipempire1" in acct["profile_dir"]

        acct_patch = client.patch(
            f"/api/accounts/{acct['id']}",
            json={"status": "ACTIVE", "warmup_stage": 3},
        )
        assert acct_patch.status_code == 200
        assert acct_patch.json()["status"] == "ACTIVE"

        accts = client.get("/api/accounts")
        assert accts.status_code == 200
        assert len(accts.json()) == 1

        # 4. Analytics Summary
        analytics = client.get("/api/analytics/summary")
        assert analytics.status_code == 200
        summary = analytics.json()
        assert summary["total_clips"] == 1
        assert summary["qc_pass_rate"] == 100.0
        assert summary["avg_virality_score"] == 84.0
        assert len(summary["per_campaign"]) >= 2
