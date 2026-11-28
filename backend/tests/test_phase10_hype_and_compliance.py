"""Phase 10 Hype Factor audio/motion scoring & Content Rewards brief compliance tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.analyzer.hype_factor import compute_clip_hype_factor
from app.db.database import init_db
from app.db.repositories import (
    create_campaign,
    create_clip,
    create_social_account,
    create_source,
)
from app.publisher.auto_publisher import AutoPublisherManager
from app.publisher.campaign_compliance import (
    build_compliant_social_copy,
    evaluate_clip_compliance,
)
from app.utils.ffmpeg_utils import get_ffmpeg_bin


def _generate_test_mp4(path: Path, freq_hz: int, volume: float, animated: bool) -> None:
    ffmpeg = get_ffmpeg_bin()
    vsrc = (
        "testsrc2=size=360x640:rate=24:duration=8"
        if animated
        else "color=c=gray:size=360x640:rate=24:duration=8"
    )
    asrc = f"sine=frequency={freq_hz}:sample_rate=44100:duration=8,volume={volume}"
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            vsrc,
            "-f",
            "lavfi",
            "-i",
            asrc,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert proc.returncode == 0, proc.stderr


def test_hype_factor_prefers_loud_active_opening_and_peak(tmp_path: Path) -> None:
    loud_mp4 = tmp_path / "loud_active.mp4"
    quiet_mp4 = tmp_path / "quiet_static.mp4"
    _generate_test_mp4(loud_mp4, freq_hz=440, volume=0.9, animated=True)
    _generate_test_mp4(quiet_mp4, freq_hz=220, volume=0.02, animated=False)

    fast_words = [{"start": i * 0.25, "end": i * 0.25 + 0.2, "word": "yo"} for i in range(28)]
    slow_words = [{"start": 4.5, "end": 5.0, "word": "ok"}]

    loud = compute_clip_hype_factor(loud_mp4, transcript_words=fast_words, duration_sec=8.0)
    quiet = compute_clip_hype_factor(quiet_mp4, transcript_words=slow_words, duration_sec=8.0)

    assert loud["opening_hype"] > quiet["opening_hype"]
    assert loud["peak_hype"] > quiet["peak_hype"]
    assert loud["total_hype_factor"] > quiet["total_hype_factor"]


def test_campaign_compliance_copy_and_validation() -> None:
    kai_camp = {
        "name": "Kai Cenat - $10,000 GTA 6 Pool Campaign",
        "min_duration_sec": 18,
        "max_duration_sec": 55,
        "required_tags": "#KAICENAT #gta6",
        "watermark_path": None,
        "editing_preset_json": json.dumps(
            {
                "compliance": {
                    "creator_name": "Kai Cenat",
                    "required_creator_mentions": ["Kai Cenat"],
                    "required_hashtags": ["#KAICENAT"],
                    "allowed_platforms": ["TIKTOK", "YOUTUBE", "INSTAGRAM"],
                    "forbid_logos": True,
                    "forbid_ai_voice": True,
                    "english_only": True,
                }
            }
        ),
    }
    clip = {
        "title": "Insane robbery reaction テスト",
        "duration_sec": 35.0,
        "status": "APPROVED",
        "copy_metadata_json": json.dumps(
            {"post_caption": "Wait for the crash", "hashtags": ["#gta6", "#kaicenat"]}
        ),
    }
    title, caption = build_compliant_social_copy(clip, kai_camp)
    assert "kai cenat" in title.lower()
    assert "kai cenat" in caption.lower()
    assert "#KAICENAT" in caption
    assert "テスト" not in title
    assert "テスト" not in caption

    # Dasgasd3m disallows Instagram and requires Kick credit
    dom_camp = {
        "name": "Dasgasd3m x RUCKUS",
        "min_duration_sec": 18,
        "max_duration_sec": 55,
        "required_tags": "#dasgasdom3 #gta6",
        "editing_preset_json": json.dumps(
            {
                "compliance": {
                    "creator_name": "Dasgasd3m",
                    "required_creator_mentions": ["Dasgasd3m", "Dom"],
                    "required_hashtags": ["#dasgasdom3"],
                    "required_credit_text": "Credit: dasgasd3m on Kick (https://kick.com/dasgasd3m)",
                    "allowed_platforms": ["TIKTOK", "YOUTUBE"],
                }
            }
        ),
    }
    ig_eval = evaluate_clip_compliance(clip, dom_camp, platform="INSTAGRAM")
    assert ig_eval["compliant"] is False
    yt_eval = evaluate_clip_compliance(clip, dom_camp, platform="YOUTUBE")
    assert yt_eval["compliant"] is True
    _, dom_caption = build_compliant_social_copy(clip, dom_camp)
    assert "https://kick.com/dasgasd3m" in dom_caption
    assert "#dasgasdom3" in dom_caption

    # BenDaDonnn blocks gambling & requires Puffco keywords on unapproved clips
    ben_camp = {
        "name": "BenDaDonnn x Puffco GTA 6",
        "min_duration_sec": 18,
        "max_duration_sec": 55,
        "editing_preset_json": json.dumps(
            {
                "compliance": {
                    "creator_name": "BenDaDonnn",
                    "required_content_keywords": ["puffco", "hash"],
                    "banned_keywords": ["blackjack", "slots"],
                }
            }
        ),
    }
    gambling_clip = {"title": "Playing blackjack in GTA", "duration_sec": 30.0, "status": "APPROVED"}
    assert evaluate_clip_compliance(gambling_clip, ben_camp)["compliant"] is False
    non_puffco_review = {"title": "Driving around downtown", "duration_sec": 30.0, "status": "REVIEW"}
    assert evaluate_clip_compliance(non_puffco_review, ben_camp)["compliant"] is False
    puffco_review = {"title": "Hitting the Puffco Peak live", "duration_sec": 30.0, "status": "REVIEW"}
    assert evaluate_clip_compliance(puffco_review, ben_camp)["compliant"] is True


@pytest.mark.asyncio
async def test_autopublisher_prioritizes_highest_hype_factor(tmp_path: Path) -> None:
    db_path = tmp_path / "phase10_hype.db"
    await init_db(db_path=db_path)

    camp = await create_campaign(
        {
            "name": "Kai Cenat - $10,000 GTA 6 Pool Campaign",
            "type": "BOUNTY",
            "autonomy_mode": "BLITZ",
            "score_threshold": 75,
            "min_duration_sec": 18,
            "max_duration_sec": 55,
            "required_tags": "#KAICENAT",
            "whop_campaign_url": "https://contentrewards.com/c/campaigns/demo",
            "editing_preset_json": {
                "compliance": {
                    "creator_name": "Kai Cenat",
                    "required_creator_mentions": ["Kai Cenat"],
                    "required_hashtags": ["#KAICENAT"],
                    "allowed_platforms": ["YOUTUBE"],
                }
            },
        },
        db_path=db_path,
    )
    src = await create_source(
        {
            "campaign_id": camp["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/kaicenat",
            "streamer_name": "Kai Cenat",
        },
        db_path=db_path,
    )
    f1 = tmp_path / "c1.mp4"
    f2 = tmp_path / "c2.mp4"
    f1.write_bytes(b"fake_mp4")
    f2.write_bytes(b"fake_mp4")

    # Clip 1 has HIGHER virality_score (98) but LOWER hype_factor (41.0)
    await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "Quiet High Score",
            "virality_score": 98,
            "hype_factor": 41.0,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": str(f1),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )
    # Clip 2 has LOWER virality_score (86) but HIGHER hype_factor (92.5) -> MUST be chosen!
    high_hype = await create_clip(
        {
            "campaign_id": camp["id"],
            "source_id": src["id"],
            "title": "Explosive Opening & Peak",
            "virality_score": 86,
            "hype_factor": 92.5,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": str(f2),
            "qc_passed": True,
            "status": "APPROVED",
        },
        db_path=db_path,
    )
    await create_social_account(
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

    ap = AutoPublisherManager()
    ap.dry_run = True
    res = await ap.run_cycle_once(db_path=db_path)
    assert len(res["published"]) == 1
    assert res["published"][0]["clip_id"] == high_hype["id"]
