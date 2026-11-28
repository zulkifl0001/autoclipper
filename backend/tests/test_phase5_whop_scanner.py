"""Phase 5 Whop Content Rewards live parser & Streamer bucket importer tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db.database import init_db
from app.db.repositories import create_campaign, create_clip, create_source
from app.ingestor.whop_scanner import (
    _classify_bucket,
    _extract_creator_name,
    parse_whop_forum_posts,
)
from app.main import app
from app.utils.ffmpeg_utils import get_ffmpeg_bin


SAMPLE_WHOP_HTML = """
<html><body><script>
($R=>($R[349]={__typename:"FeedForumPostUniversalPost",forumPost:$R[350]={id:"post_1",createdAt:"1794920155",title:"SypherPK $7,500 Clipping Campaign",content:"Budget: $7,500\\nCPM: $2 per 1,000 views\\nPlatforms: TikTok, Instagram, YouTube\\nCampaign link: https://contentrewards.com/c/campaigns/f2c529a0-6777-4e8a-b50b-4c8bd4e4d90f"}},{__typename:"FeedForumPostUniversalPost",forumPost:$R[351]={id:"post_2",createdAt:"1794920156",title:"Cartier2Real Stream Clips – $1/1K views",content:"Budget: $1,000\\nCPM: $1 per 1,000 views\\nPlatforms: TikTok, Instagram\\nCampaign link: https://contentrewards.com/c/campaigns/74fcae70-3739-42e7-b532-312582b1f15c"}}))
</script></body></html>
"""


def test_parse_whop_forum_posts_and_classification() -> None:
    parsed = parse_whop_forum_posts(SAMPLE_WHOP_HTML)
    assert len(parsed) == 2
    assert parsed[0]["bounty_id"] == "f2c529a0-6777-4e8a-b50b-4c8bd4e4d90f"
    assert parsed[0]["total_budget_usd"] == 7500.0
    assert parsed[0]["rpm_rate"] == 2.0
    assert _extract_creator_name(parsed[0]["title"]) == "SypherPK"
    assert _extract_creator_name(parsed[1]["title"]) == "Cartier2Real"
    assert _classify_bucket(["streamer"], "SypherPK $7,500 Clipping Campaign", "stream VODs") == "STREAMERS"


@pytest.mark.asyncio
async def test_whop_discover_and_auto_import_streamer_bucket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase5_whop.db"
    await init_db(db_path=db_path)

    import app.config as cfg
    import app.ingestor.whop_scanner as ws

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "browser_profiles_dir", tmp_path / "profiles")

    fake_live_items = [
        {
            "bounty_id": "f2c529a0-6777-4e8a-b50b-4c8bd4e4d90f",
            "creator_name": "SypherPK",
            "title": "SypherPK $7,500 Clipping Campaign",
            "category": "STREAMERS",
            "platform": "YOUTUBE",
            "channel_url": "https://www.youtube.com/@sypherpk",
            "latest_vod_url": None,
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/f2c529a0-6777-4e8a-b50b-4c8bd4e4d90f",
            "rpm_rate": 2.0,
            "total_budget_usd": 7500.0,
            "remaining_budget_usd": 7500.0,
            "budget_remaining_pct": 100.0,
            "required_tags": "#sypherpk #clips",
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "description": "Clip Sypher stream VODs",
            "roi_score": 87,
        },
        {
            "bounty_id": "74fcae70-3739-42e7-b532-312582b1f15c",
            "creator_name": "Cartier2Real",
            "title": "Cartier2Real Stream Clips – $1/1K views",
            "category": "STREAMERS",
            "platform": "KICK",
            "channel_url": "https://kick.com/cartier2real",
            "latest_vod_url": None,
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/74fcae70-3739-42e7-b532-312582b1f15c",
            "rpm_rate": 1.0,
            "total_budget_usd": 1000.0,
            "remaining_budget_usd": 1000.0,
            "budget_remaining_pct": 100.0,
            "required_tags": "#cartier2real #clips",
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "description": "Clip Cartier2Real Kick stream VODs",
            "roi_score": 61,
        },
    ]
    monkeypatch.setattr(ws, "_scrape_whop_live", lambda force_refresh=False: fake_live_items)

    with TestClient(app) as client:
        disc = client.get("/api/campaigns/whop-discover?category=STREAMERS")
        assert disc.status_code == 200
        bounties = disc.json()
        assert len(bounties) == 2
        assert bounties[0]["creator_name"] == "SypherPK"
        assert bounties[0]["roi_score"] >= bounties[1]["roi_score"]

        imp = client.post(
            "/api/campaigns/whop-auto-import",
            json={"category": "STREAMERS", "max_count": 2},
        )
        assert imp.status_code == 200
        body = imp.json()
        assert body["bucket_account"]["handle"] == "@streamer_clips_hq"
        assert len(body["imported_campaigns"]) == 2
        assert len(body["imported_sources"]) == 2

        accounts = client.get("/api/accounts").json()
        assert len(accounts) == 1
        assert accounts[0]["handle"] == "@streamer_clips_hq"

        imp2 = client.post(
            "/api/campaigns/whop-auto-import",
            json={"category": "STREAMERS", "max_count": 2},
        )
        assert imp2.status_code == 200
        assert len(imp2.json()["imported_campaigns"]) == 0
        assert len(imp2.json()["imported_sources"]) == 0


@pytest.mark.asyncio
async def test_zero_cost_clip_grader_and_batch_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "phase5_grader.db"
    await init_db(db_path=db_path)

    import app.config as cfg
    import app.analyzer.clip_grader as cg

    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    monkeypatch.setattr(cfg.settings, "data_dir", tmp_path)
    monkeypatch.setattr(cfg.settings, "project_root", tmp_path)
    monkeypatch.setattr(cfg.settings, "gemini_api_key", "")
    monkeypatch.setattr(cfg.settings, "groq_api_key", "")

    mp4_path = tmp_path / "rendered_test_clip.mp4"
    ffmpeg = get_ffmpeg_bin()
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=540x960:rate=15:duration=6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=6,volume=0.45",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(mp4_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr

    camp = await create_campaign(
        {
            "name": "GTA 6 Grader Test",
            "type": "BOUNTY",
            "autonomy_mode": "COPILOT",
            "score_threshold": 72,
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "required_tags": "#gta6 #clips",
            "rpm_rate": 1.2,
            "status": "ACTIVE",
        },
        db_path=db_path,
    )
    src = await create_source(
        {
            "campaign_id": camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://www.twitch.tv/kaicenat",
            "streamer_name": "Kai Cenat",
            "spike_z_threshold": 2.5,
        },
        db_path=db_path,
    )
    clip = await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "Insane GTA 6 police chase clip",
            "virality_score": 84,
            "score_breakdown_json": {"hook_score": 85},
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 24.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 24.0,
            "cold_open_json": {"start_sec": 10.0, "end_sec": 13.0, "text": "No way bro clip that!"},
            "transcript_json": [
                {"word": "No", "start": 0.2, "end": 0.4},
                {"word": "way", "start": 0.45, "end": 0.7},
                {"word": "chat", "start": 0.75, "end": 1.1},
                {"word": "clip", "start": 1.2, "end": 1.5},
                {"word": "that", "start": 1.6, "end": 1.9},
                {"word": "insane", "start": 2.0, "end": 2.5},
                {"word": "GTA", "start": 2.6, "end": 3.0},
                {"word": "escape", "start": 3.1, "end": 3.6},
            ],
            "copy_metadata_json": {
                "hook_banner_text": "NO WAY HE ESCAPED",
                "title": "Insane GTA 6 police chase",
                "post_caption": "Wait for the ending",
                "hashtags": ["#gta6", "#clips"],
            },
            "rendered_mp4_path": str(mp4_path),
            "qc_passed": True,
            "qc_notes": "QC PASSED",
            "status": "REVIEW",
        },
        db_path=db_path,
    )
    clip2 = await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "GTA 6 Lucia car key heist fail",
            "virality_score": 81,
            "score_breakdown_json": {"hook_score": 82},
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 22.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 22.0,
            "cold_open_json": {"start_sec": 8.0, "end_sec": 11.0, "text": "Wait you have to clone keys?!"},
            "transcript_json": [
                {"word": "Wait", "start": 0.1, "end": 0.35},
                {"word": "bro", "start": 0.4, "end": 0.7},
                {"word": "you", "start": 0.8, "end": 1.0},
                {"word": "have", "start": 1.1, "end": 1.4},
                {"word": "to", "start": 1.5, "end": 1.7},
                {"word": "clone", "start": 1.8, "end": 2.2},
                {"word": "keys", "start": 2.3, "end": 2.7},
            ],
            "copy_metadata_json": {
                "hook_banner_text": "CLONING CAR KEYS IN GTA 6",
                "title": "GTA 6 Lucia car key heist fail",
                "post_caption": "Wait until he steals the car",
                "hashtags": ["#gta6", "#clips"],
            },
            "rendered_mp4_path": str(mp4_path),
            "qc_passed": True,
            "qc_notes": "QC PASSED",
            "status": "REVIEW",
        },
        db_path=db_path,
    )

    with TestClient(app) as client:
        single = client.post(f"/api/clips/{clip['id']}/grade")
        assert single.status_code == 200
        single_data = single.json()
        grade = single_data["grade"]
        assert grade["token_cost_usd"] == 0.0
        assert grade["tokens_used"] == 0
        assert grade["letter_grade"] in {"S", "A", "B", "C", "D"}
        assert set(grade["subscores"].keys()) == {
            "entertainment_value_score",
            "hook_velocity_score",
            "pacing_cadence_score",
            "visual_engagement_score",
            "audio_dynamics_score",
            "bounty_compliance_score",
            "loop_payoff_score",
        }
        assert grade["judge_agent"] == "VideoCriticAgent (local_fallback)"
        assert "wpm" in grade["telemetry"]
        assert "dead_air_pct" in grade["telemetry"]

        saved_breakdown = json.loads(single_data["clip"]["score_breakdown_json"])
        assert "grader" in saved_breakdown

        report_resp = client.get("/api/clips/grader-report?refresh=true")
        assert report_resp.status_code == 200
        report = report_resp.json()
        assert report["total_graded"] == 2
        assert report["api_requests_used"] == 0
        assert report["token_cost_usd"] == 0.0
        assert report["tokens_used"] == 0
        assert len(report["system_tuning_recommendations"]) >= 1
        md_path = Path(report["report_markdown_path"])
        assert md_path.exists()
        assert "AutoClipper LLM Clip Judge & Self-Improvement Report" in md_path.read_text(encoding="utf-8")

        # 2. Test /api/clips/grader-config + Multimodal LLM Judge path (mocking Gemini response)
        cfg_resp = client.post("/api/clips/grader-config", json={"gemini_api_key": "test-gem-key"})
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()["llm_configured"] is True
        assert cfg_resp.json()["active_provider"] == "GEMINI"
        assert (tmp_path / ".env").exists()

        captured_images_counts: list[int] = []
        seen_sys_prompts: list[str] = []
        llm_call_count = 0

        async def _fake_invoke_llm_json(
            prompt: str,
            images_b64=None,
            system_instruction=None,
            prefer_provider="GEMINI",
            temperature=0.25,
        ):
            nonlocal llm_call_count
            llm_call_count += 1
            captured_images_counts.append(len(images_b64 or []))
            if system_instruction:
                seen_sys_prompts.append(system_instruction)
            if "Batch Summary JSON" in prompt:
                return (
                    {
                        "llm_executive_summary": "GTA 6 hooks start fast and match bounty rules cleanly.",
                        "top_weaknesses": ["Trim tail pauses below 0.5s"],
                        "system_tuning_recommendations": [
                            {
                                "parameter": "score_threshold",
                                "current_behavior": "Tier 1 set to 72",
                                "recommended_change": "Keep at 72 while trimming leading gaps",
                                "reason": "Strong opening hooks already hit A grade",
                            }
                        ],
                    },
                    "GEMINI",
                    420,
                )
            if "Clip Batch JSON" in prompt:
                return (
                    {
                        "clip_grades": [
                            {
                                "clip_id": cid,
                                "overall_grade_score": 89,
                                "letter_grade": "A",
                                "subscores": {
                                    "entertainment_value_score": 92,
                                    "hook_velocity_score": 90,
                                    "pacing_cadence_score": 87,
                                    "visual_engagement_score": 86,
                                    "audio_dynamics_score": 90,
                                    "bounty_compliance_score": 92,
                                    "loop_payoff_score": 84,
                                },
                                "llm_verdict": f"Batch judged strong GTA 6 hook for clip {cid}.",
                                "strengths": ["Fast hook", "Funny reaction"],
                                "weaknesses": ["Minor tail gap"],
                                "actionable_fixes": ["Trim 0.3s ending"],
                            }
                            for cid in (clip["id"], clip2["id"])
                        ]
                    },
                    "GEMINI",
                    950,
                )
            return (
                {
                    "overall_grade_score": 88,
                    "letter_grade": "A",
                    "subscores": {
                        "entertainment_value_score": 93,
                        "hook_velocity_score": 91,
                        "pacing_cadence_score": 87,
                        "visual_engagement_score": 86,
                        "audio_dynamics_score": 90,
                        "bounty_compliance_score": 92,
                        "loop_payoff_score": 82,
                    },
                    "llm_verdict": "Strong facecam framing and hilarious GTA 6 hook within 0.2s.",
                    "strengths": ["Instant 0.2s hook", "High entertainment value"],
                    "weaknesses": ["End clip closer to final word"],
                    "actionable_fixes": ["Trim 0.5s off clip end"],
                },
                "GEMINI",
                770,
            )

        monkeypatch.setattr(cg, "_invoke_llm_json", _fake_invoke_llm_json)

        llm_single = client.post(f"/api/clips/{clip['id']}/grade")
        assert llm_single.status_code == 200
        llm_grade = llm_single.json()["grade"]
        assert llm_grade["llm_powered"] is True
        assert llm_grade["engine"] == "gemini_multimodal_llm_judge"
        assert llm_grade["judge_agent"].startswith("VideoCriticAgent (")
        assert llm_grade["subscores"]["entertainment_value_score"] == 93
        assert llm_grade["letter_grade"] == "A"
        assert llm_grade["overall_grade_score"] == 88
        assert "Strong facecam framing" in llm_grade["llm_verdict"]
        assert captured_images_counts[0] == 3  # Verified 3 keyframes sent to Gemini vision

        llm_call_count = 0
        llm_rep = client.get("/api/clips/grader-report?refresh=true")
        assert llm_rep.status_code == 200
        rep_json = llm_rep.json()
        assert rep_json["llm_powered"] is True
        assert rep_json["llm_provider"] == "GEMINI"
        assert rep_json["report_agent"] == "PipelineStrategistAgent (GEMINI)"
        assert llm_call_count <= 2
        assert rep_json["api_requests_used"] <= 2
        assert any("VideoCriticAgent" in s for s in seen_sys_prompts)
        assert any("PipelineStrategistAgent" in s for s in seen_sys_prompts)
        assert "entertainment_value_score" in rep_json["avg_subscores"]
        assert "GTA 6 hooks start fast" in rep_json["llm_executive_summary"]
        assert rep_json["token_cost_usd"] == 0.0
        assert rep_json["tokens_used"] > 0
