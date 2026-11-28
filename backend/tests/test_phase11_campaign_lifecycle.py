"""Phase 11 tests: ended-campaign retirement, GTA 6 focus, pre-upload guard, and auto-rotation."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.database import init_db
from app.db.repositories import (
    create_campaign,
    create_clip,
    create_social_account,
    create_source,
    get_campaign,
    get_source,
    list_campaigns,
)
from app.ingestor import whop_scanner as ws
from app.ingestor.campaign_lifecycle import CampaignLifecycleManager
from app.ingestor.whop_scanner import parse_campaign_detail_status, parse_content_rewards_discover, scan_whop_bounties
from app.main import app
from app.publisher.auto_publisher import AutoPublisherManager
from app.publisher.scheduler import publish_or_schedule_clip


def _make_flight_html(payload_obj: dict) -> str:
    inner = json.dumps(["dehydrated", {"state": {"data": payload_obj}}])
    escaped = json.dumps(inner)[1:-1]
    return f'<html><body><script>self.__next_f.push([1,"{escaped}"])</script></body></html>'


def test_parse_campaign_detail_status_variants() -> None:
    open_cid = "5c01ecdb-a148-4489-ba26-5aadbbb5bf69"
    open_url = f"https://contentrewards.com/c/campaigns/{open_cid}"
    open_html = _make_flight_html(
        {
            "id": open_cid,
            "name": "$$Boeshi GTA 6 Clipping",
            "status": "active",
            "statusReason": "funded",
            "submissionsClosedAt": None,
            "type": "cpm",
            "description": "Clip Boeshi's GTA 6 Twitch moments",
            "requiresApplication": False,
            "metrics": {"budgetSpentCents": 27486, "budgetProgressBps": 1570, "creatorCount": 18},
            "configuration": {
                "budget": 175000,
                "payoutModel": [{"platform": "tiktok", "rate": 100}, {"platform": "youtube", "rate": 100}],
                "content": {"contentCategories": [{"id": "twitch", "name": "Twitch"}], "contentTypes": [{"id": "clipping", "name": "Clipping"}]},
            },
        }
    )
    res_open = parse_campaign_detail_status(open_html, open_url, status_code=200)
    assert res_open["is_open"] is True
    assert res_open["status"] == "active"
    assert res_open["closed_reason"] is None
    assert res_open["is_gta"] is True
    assert res_open["allowed_platforms"] == ["TIKTOK", "YOUTUBE"]
    assert res_open["budget_total_usd"] == 1750.0
    assert res_open["creator_count"] == 18

    closed_cid = "a5c63fad-cd53-4b81-9305-4a2d1696872a"
    closed_html = _make_flight_html(
        {
            "id": closed_cid,
            "name": "$12,500 LACY GTA VI Marathon",
            "status": "active",
            "statusReason": "manual",
            "submissionsClosedAt": "2026-11-24T05:02:41.730Z",
            "type": "pool",
            "description": "Marathon finished",
            "metrics": {"creatorCount": 8454},
            "configuration": {"budget": 1250000},
        }
    )
    res_closed = parse_campaign_detail_status(
        closed_html, f"https://contentrewards.com/c/campaigns/{closed_cid}", status_code=200
    )
    assert res_closed["is_open"] is False
    assert res_closed["closed_reason"] == "submissions_closed"

    paused_cid = "bbd3a963-9a23-457c-bc15-6697971d9902"
    paused_html = _make_flight_html(
        {
            "id": paused_cid,
            "name": "$2,500 AsianJeff",
            "status": "paused",
            "statusReason": "budget_exhausted",
            "type": "cpm",
            "metrics": {"budgetProgressBps": 10000, "budgetSpentCents": 250000},
            "configuration": {"budget": 250000},
        }
    )
    res_paused = parse_campaign_detail_status(
        paused_html, f"https://contentrewards.com/c/campaigns/{paused_cid}", status_code=200
    )
    assert res_paused["is_open"] is False
    assert res_paused["closed_reason"] == "budget_exhausted"

    res_404 = parse_campaign_detail_status("<html><body>404 back home</body></html>", open_url, status_code=404)
    assert res_404["is_open"] is False
    assert res_404["closed_reason"] == "not_found"


def test_scan_whop_bounties_gta6_focus_and_no_stale_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    now_ms = int(time.time() * 1000)
    raw_cards = [
        {
            "id": "5c01ecdb-a148-4489-ba26-5aadbbb5bf69",
            "title": "Boeshi GTA 6 Clipping",
            "description": "Clip Boeshi GTA 6 twitch.tv/darealboeshi",
            "category": "Twitch",
            "type": "cpm",
            "payoutSortRaw": 1.0,
            "budgetTotalRaw": 1750,
            "availableBudgetRaw": 1475,
            "creatorCountRaw": 18,
            "launchedAtMs": now_ms - 86400_000 * 10,
            "requiresApplication": False,
            "platforms": ["tiktok", "youtube", "instagram"],
            "group": {"id": "5aa9471b-1dc9-4a2a-891b-889c8b985426"},
        },
        {
            "id": "2064cdb1-4357-4380-b99c-119c5b320d31",
            "title": "YourRAGE $7,500 Pool Campaign",
            "description": "Clip YourRAGE https://www.twitch.tv/yourragegaming",
            "category": "Streamer",
            "type": "pool",
            "payoutSortRaw": 0,
            "budgetTotalRaw": 7500,
            "availableBudgetRaw": 7500,
            "creatorCountRaw": 0,
            "launchedAtMs": now_ms - 86400_000 * 2,
            "requiresApplication": False,
            "platforms": ["tiktok", "instagram", "youtube"],
        },
        {
            "id": "686f6547-172e-4b76-99be-c26eabd5a2cf",
            "title": "GTA 6 x GTA Clipper Logo Campaign",
            "description": "Put the GTA Clipper logo bottom-right on GTA 6 clips",
            "category": "Gaming",
            "type": "cpm",
            "payoutSortRaw": 0.5,
            "budgetTotalRaw": 1000,
            "availableBudgetRaw": 750,
            "creatorCountRaw": 35,
            "launchedAtMs": now_ms - 86400_000 * 3,
            "platforms": ["tiktok", "youtube"],
        },
        {
            "id": "d07b29fe-1e8a-4c81-a6fb-97cbf392544e",
            "title": "GTA VI - Clips/Memes - 310babii | Audio Campaign",
            "description": "Post GTA 6 memes with the official sound",
            "category": "GTA",
            "type": "cpm",
            "payoutSortRaw": 1.0,
            "budgetTotalRaw": 1500,
            "availableBudgetRaw": 1470,
            "creatorCountRaw": 2,
            "launchedAtMs": now_ms - 86400_000 * 1,
            "platforms": ["tiktok"],
        },
        {
            "id": "f0b0fbac-c754-45e5-96f6-aef8796dac91",
            "title": "FR $7,000 BICHOU MIAMI GTA 6",
            "description": "Clip Bichouu kick.com/bichouu en français",
            "category": "GTA",
            "type": "cpm",
            "payoutSortRaw": 1.0,
            "budgetTotalRaw": 7000,
            "availableBudgetRaw": 2775,
            "creatorCountRaw": 206,
        },
        {
            "id": "cc01471a-0dd5-471d-95b7-90955b037974",
            "title": "$20,000+ Social Media Justice Clipping Campaign",
            "description": "Clip court reactions",
            "category": "Business",
            "type": "cpm",
            "payoutSortRaw": 3.0,
            "budgetTotalRaw": 20833,
            "availableBudgetRaw": 19599,
            "creatorCountRaw": 7,
        },
    ]
    stream = "".join(json.dumps(c) for c in raw_cards)
    parsed = parse_content_rewards_discover(stream)
    parsed_ids = {p["bounty_id"] for p in parsed}
    # Stale hardcoded ended campaigns must no longer be injected
    assert "be9b123e-ea47-4305-b6c5-af81f503b247" not in parsed_ids
    assert "bbd3a963-9a23-457c-bc15-6697971d9902" not in parsed_ids

    monkeypatch.setattr(ws, "_scrape_whop_live", lambda force_refresh=False: parsed)
    gta_ranked = scan_whop_bounties(category="GTA6")
    gta_ids = [b["bounty_id"] for b in gta_ranked]
    assert "cc01471a-0dd5-471d-95b7-90955b037974" not in gta_ids
    # Top 2 must be the English Twitch GTA 6 streamer campaigns ahead of logo/audio/non-EN
    assert set(gta_ids[:2]) == {
        "5c01ecdb-a148-4489-ba26-5aadbbb5bf69",
        "2064cdb1-4357-4380-b99c-119c5b320d31",
    }
    by_id = {b["bounty_id"]: b for b in gta_ranked}
    assert by_id["686f6547-172e-4b76-99be-c26eabd5a2cf"]["is_logo_campaign"] is True
    assert by_id["d07b29fe-1e8a-4c81-a6fb-97cbf392544e"]["is_audio_campaign"] is True
    assert by_id["f0b0fbac-c754-45e5-96f6-aef8796dac91"]["is_english"] is False
    assert by_id["2064cdb1-4357-4380-b99c-119c5b320d31"]["is_new"] is True


@pytest.mark.asyncio
async def test_lifecycle_sync_retires_ended_and_rotates_gta6(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase11_lifecycle.db"
    await init_db(db_path=db_path)

    ended_camp = await create_campaign(
        {
            "name": "$12,500 LACY GTA VI Marathon",
            "type": "BOUNTY",
            "autonomy_mode": "AUTOPILOT",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/a5c63fad-cd53-4b81-9305-4a2d1696872a",
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    old_rage_camp = await create_campaign(
        {
            "name": "YourRAGE $5,000 GTA 6 Pool Campaign",
            "type": "BOUNTY",
            "autonomy_mode": "AUTOPILOT",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/be9b123e-ea47-4305-b6c5-af81f503b247",
            "status": "COMPLETED",
        },
        db_path=db_path,
    )
    old_rage_src = await create_source(
        {
            "campaign_id": old_rage_camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/yourragegaming",
            "streamer_name": "YourRAGE",
        },
        db_path=db_path,
    )

    fake_discover = [
        {
            "bounty_id": "be9b123e-ea47-4305-b6c5-af81f503b247",
            "creator_name": "YourRAGE",
            "title": "YourRAGE $5,000 GTA 6 Pool Campaign",
            "category": "STREAMERS",
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/yourragegaming",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/be9b123e-ea47-4305-b6c5-af81f503b247",
            "rpm_rate": 1.5,
            "total_budget_usd": 5000.0,
            "remaining_budget_usd": 5000.0,
            "budget_remaining_pct": 100.0,
            "required_tags": "#yourrage #gta6",
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "is_gta": True,
            "is_new": False,
            "is_logo_campaign": False,
            "is_audio_campaign": False,
            "is_english": True,
            "requires_application": False,
            "roi_score": 95,
        },
        {
            "bounty_id": "5c01ecdb-a148-4489-ba26-5aadbbb5bf69",
            "creator_name": "Boeshi",
            "title": "Boeshi GTA 6 Clipping",
            "category": "STREAMERS",
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/darealboeshi",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/5c01ecdb-a148-4489-ba26-5aadbbb5bf69",
            "rpm_rate": 1.0,
            "total_budget_usd": 1750.0,
            "remaining_budget_usd": 1475.0,
            "budget_remaining_pct": 84.3,
            "creator_count": 18,
            "required_tags": "#boeshi #gta6",
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "is_gta": True,
            "is_new": True,
            "is_logo_campaign": False,
            "is_audio_campaign": False,
            "is_english": True,
            "requires_application": False,
            "roi_score": 90,
        },
        {
            "bounty_id": "2064cdb1-4357-4380-b99c-119c5b320d31",
            "creator_name": "YourRAGE",
            "title": "YourRAGE $7,500 Pool Campaign",
            "category": "STREAMERS",
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/yourragegaming",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/2064cdb1-4357-4380-b99c-119c5b320d31",
            "rpm_rate": 1.5,
            "total_budget_usd": 7500.0,
            "remaining_budget_usd": 7500.0,
            "budget_remaining_pct": 100.0,
            "creator_count": 0,
            "required_tags": "#yourrage #gta6",
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "is_gta": True,
            "is_new": True,
            "is_logo_campaign": False,
            "is_audio_campaign": False,
            "is_english": True,
            "requires_application": False,
            "roi_score": 88,
        },
    ]
    monkeypatch.setattr(ws, "_scrape_whop_live", lambda force_refresh=False: fake_discover)

    def _fake_live_status(url: str, *, use_cache: bool = True, ttl_sec: float = 300.0):
        if "a5c63fad" in url:
            return {"is_open": False, "status": "active", "closed_reason": "submissions_closed"}
        return {
            "is_open": True,
            "status": "active",
            "closed_reason": None,
            "allowed_platforms": ["TIKTOK", "YOUTUBE", "INSTAGRAM"],
            "budget_total_usd": 5000.0,
            "budget_remaining_usd": 4500.0,
            "budget_remaining_pct": 90.0,
            "min_creator_views": 250000,
            "requires_application": False,
        }

    monkeypatch.setattr(ws, "fetch_campaign_live_status", _fake_live_status)

    mgr = CampaignLifecycleManager()
    mgr.focus_niche = "GTA6"
    mgr.target_active_campaigns = 2
    summary = await mgr.sync_and_rotate(
        db_path=db_path, force_refresh=True, rotate_new=True, start_monitors=False
    )

    assert len(summary["retired"]) == 1
    assert summary["retired"][0]["campaign_id"] == ended_camp["id"]
    refreshed_ended = await get_campaign(ended_camp["id"], db_path=db_path)
    assert refreshed_ended["status"] == "COMPLETED"

    rotated_urls = {r["whop_campaign_url"] for r in summary["rotated"]}
    assert "https://contentrewards.com/c/campaigns/be9b123e-ea47-4305-b6c5-af81f503b247" not in rotated_urls
    assert rotated_urls == {
        "https://contentrewards.com/c/campaigns/5c01ecdb-a148-4489-ba26-5aadbbb5bf69",
        "https://contentrewards.com/c/campaigns/2064cdb1-4357-4380-b99c-119c5b320d31",
    }

    all_camps = await list_campaigns(db_path=db_path)
    new_rage = next(c for c in all_camps if "7,500" in c["name"])
    migrated_src = await get_source(old_rage_src["id"], db_path=db_path)
    assert migrated_src["campaign_id"] == new_rage["id"]


@pytest.mark.asyncio
async def test_pre_upload_guard_and_gta_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase11_guard.db"
    await init_db(db_path=db_path)

    closed_camp = await create_campaign(
        {
            "name": "Closed GTA Campaign",
            "type": "BOUNTY",
            "autonomy_mode": "BLITZ",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    closed_src = await create_source(
        {
            "campaign_id": closed_camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/darealboeshi",
            "streamer_name": "Boeshi",
        },
        db_path=db_path,
    )
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(b"fake_mp4")
    closed_clip = await create_clip(
        {
            "campaign_id": closed_camp["id"],
            "source_id": closed_src["id"],
            "title": "Closed campaign clip",
            "virality_score": 95,
            "hype_factor": 92.0,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )
    acct = await create_social_account(
        {
            "platform": "YOUTUBE",
            "handle": "@tv.pulseclips",
            "profile_dir": str(tmp_path / "yt"),
            "daily_post_limit": 5,
            "min_interval_minutes": 120,
            "warmup_stage": 3,
            "status": "ACTIVE",
        },
        db_path=db_path,
    )

    upload_called = False

    async def _fail_if_called(*args, **kwargs):
        nonlocal upload_called
        upload_called = True
        return {"post_url": "https://youtube.com/shorts/should_not_run"}

    import app.publisher.scheduler as sched

    monkeypatch.setattr(sched, "upload_to_youtube", _fail_if_called)
    monkeypatch.setattr(
        ws,
        "fetch_campaign_live_status",
        lambda url, use_cache=True: {"is_open": False, "status": "ended", "closed_reason": "submissions_closed"},
    )

    with pytest.raises(RuntimeError, match="CAMPAIGN_ENDED"):
        await publish_or_schedule_clip(
            closed_clip["id"], acct["id"], immediate=True, dry_run=False, db_path=db_path
        )
    assert upload_called is False
    retired = await get_campaign(closed_camp["id"], db_path=db_path)
    assert retired["status"] == "COMPLETED"

    # Now verify AutoPublisher prioritizes active GTA 6 campaign clips over non-GTA higher-hype clips
    non_gta_camp = await create_campaign(
        {
            "name": "$9,000 Jason Pool Campaign",
            "type": "BOUNTY",
            "autonomy_mode": "BLITZ",
            "required_tags": "#JasonTheWeen #clips",
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    gta_camp = await create_campaign(
        {
            "name": "Boeshi GTA 6 Clipping",
            "type": "BOUNTY",
            "autonomy_mode": "BLITZ",
            "required_tags": "#boeshi #gta6",
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    non_gta_src = await create_source(
        {
            "campaign_id": non_gta_camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/jasontheween",
            "streamer_name": "JasonTheWeen",
        },
        db_path=db_path,
    )
    gta_src = await create_source(
        {
            "campaign_id": gta_camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/darealboeshi",
            "streamer_name": "Boeshi",
        },
        db_path=db_path,
    )
    await create_clip(
        {
            "campaign_id": non_gta_camp["id"],
            "source_id": non_gta_src["id"],
            "title": "Non-GTA IRL Clip",
            "virality_score": 96,
            "hype_factor": 96.0,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )
    gta_clip = await create_clip(
        {
            "campaign_id": gta_camp["id"],
            "source_id": gta_src["id"],
            "title": "Boeshi GTA 6 Police Chase",
            "virality_score": 85,
            "hype_factor": 78.0,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": str(mp4),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )

    ap = AutoPublisherManager()
    ap.dry_run = True
    res = await ap.run_cycle_once(db_path=db_path)
    assert len(res["published"]) == 1
    assert res["published"][0]["clip_id"] == gta_clip["id"]


@pytest.mark.asyncio
async def test_campaign_lifecycle_api_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "phase11_api.db"
    await init_db(db_path=db_path)

    import app.config as cfg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(ws, "_scrape_whop_live", lambda force_refresh=False: [])

    with TestClient(app) as client:
        r_disc = client.get("/api/campaigns/whop-discover?category=GTA6")
        assert r_disc.status_code == 200
        assert r_disc.json() == []

        r_st = client.get("/api/campaigns/lifecycle-status")
        assert r_st.status_code == 200
        assert r_st.json()["focus_niche"] in ("GTA6", "STREAMERS", "ALL")

        r_cfg = client.post(
            "/api/campaigns/lifecycle/config",
            json={"focus_niche": "GTA6", "auto_rotate_new": True, "target_active_campaigns": 3},
        )
        assert r_cfg.status_code == 200
        assert r_cfg.json()["target_active_campaigns"] == 3

        r_sync = client.post("/api/campaigns/sync-lifecycle?rotate_new=false&force_refresh=false")
        assert r_sync.status_code == 200
        assert r_sync.json()["summary"]["checked_count"] == 0
