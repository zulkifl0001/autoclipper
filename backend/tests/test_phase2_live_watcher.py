"""Phase 2 verification tests: live stream ring-buffer watcher, audio RMS, AI intro & B-roll."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import edge_tts
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db.database import init_db
from app.db.repositories import create_campaign, create_source, list_spike_events
from app.ingestor.stream_monitor import LiveStreamMonitor, compute_segment_audio_rms
from app.main import app
from app.manager.orchestrator import process_video_to_clips
from app.utils.ffmpeg_utils import get_ffmpeg_bin, probe_video_info


async def _make_ts_segment(
    out_ts: Path,
    duration_sec: float,
    audio_volume: float,
    speech_text: str | None = None,
    tmp_dir: Path | None = None,
) -> Path:
    ffmpeg = get_ffmpeg_bin()
    vf = (
        f"testsrc2=size=1920x1080:rate=30:duration={duration_sec},"
        "drawbox=x=20:y=20:w=440:h=260:color=navy@0.9:t=fill"
    )
    speech_mp3 = (tmp_dir / f"{out_ts.stem}.mp3") if (speech_text and tmp_dir) else None
    tts_ok = False
    if speech_text and speech_mp3:
        try:
            comm = edge_tts.Communicate(speech_text, voice="en-US-GuyNeural", rate="+5%")
            await asyncio.wait_for(comm.save(str(speech_mp3)), timeout=10.0)
            tts_ok = speech_mp3.exists() and speech_mp3.stat().st_size > 1000
        except Exception:
            tts_ok = False

    if tts_ok and speech_mp3:
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            vf,
            "-i",
            str(speech_mp3),
            "-t",
            str(duration_sec),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-f",
            "mpegts",
            str(out_ts),
        ]
    else:
        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            vf,
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_sec},volume={audio_volume}",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-f",
            "mpegts",
            str(out_ts),
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"Failed generating ts segment {out_ts}: {proc.stderr}"
    return out_ts


@pytest.mark.asyncio
async def test_live_stream_monitor_spike_to_clip_e2e(tmp_path: Path) -> None:
    db_path = tmp_path / "test_phase2_live.db"
    await init_db(db_path=db_path)

    campaign = await create_campaign(
        {
            "name": "Phase2 Live Bounty",
            "type": "BOUNTY",
            "autonomy_mode": "BLITZ",
            "score_threshold": 60,
            "min_duration_sec": 8,
            "max_duration_sec": 25,
            "required_tags": "#twitch #live",
            "rpm_rate": 1.8,
            "editing_preset_json": {
                "captions_style": "hormozi_yellow",
                "enable_cold_open": True,
                "enable_chat_overlay": True,
                "hash_randomize": True,
            },
        },
        db_path=db_path,
    )
    source = await create_source(
        {
            "campaign_id": campaign["id"],
            "platform": "TWITCH",
            "channel_url": "https://twitch.tv/teststreamer",
            "streamer_name": "TestLiveStreamer",
            "spike_z_threshold": 2.2,
        },
        db_path=db_path,
    )

    monitor = LiveStreamMonitor(source, db_path=db_path, post_roll_sec=4.0, cooldown_sec=30.0)
    buf_dir = monitor.ring_buffer.buffer_dir
    shutil.rmtree(buf_dir, ignore_errors=True)
    buf_dir.mkdir(parents=True, exist_ok=True)

    try:
        seg0 = await _make_ts_segment(buf_dir / "seg_000.ts", 6.0, audio_volume=0.05)
        seg1 = await _make_ts_segment(buf_dir / "seg_001.ts", 6.0, audio_volume=0.05)
        seg2 = await _make_ts_segment(
            buf_dir / "seg_002.ts",
            8.0,
            audio_volume=0.85,
            speech_text="Oh my god chat clip that right now! This secret strategy is insane!",
            tmp_dir=tmp_path,
        )

        rms0 = compute_segment_audio_rms(seg0)
        rms2 = compute_segment_audio_rms(seg2)
        assert rms2 > rms0 > 0.0

        t0 = 2000.0
        # Establish baseline across 10 steps
        for step in range(10):
            ts = t0 + step * 2.0
            monitor._on_chat("chatter", "hello", ts)
            monitor.detector.add_audio_rms(rms0, ts)
            _, trig = await monitor.step_once(ts)
            assert trig is None

        # Inject sudden hype chat explosion + loud seg_002 audio
        spike_t = t0 + 22.0
        for i in range(14):
            monitor._on_chat(f"hype_{i}", "OMG CLIP THAT WTF ???", spike_t + i * 0.05)

        telemetry, trig1 = await monitor.step_once(spike_t + 1.0)
        assert telemetry["composite_score"] >= 2.2
        assert trig1 is None  # waiting for post_roll

        # Step past post_roll -> stitches .ts buffer, creates spike_events row, transcribes & renders clip
        _, trig2 = await monitor.step_once(spike_t + 6.0)
        assert trig2 is not None
        assert len(monitor.last_produced_clips) == 1

        clip = monitor.last_produced_clips[0]
        rendered = Path(clip["rendered_mp4_path"])
        assert rendered.exists()
        assert clip["qc_passed"] == 1, clip["qc_notes"]
        info = probe_video_info(rendered)
        assert info["width"] == 1080
        assert info["height"] == 1920

        spikes = await list_spike_events(source_id=source["id"], db_path=db_path)
        assert len(spikes) == 1
        assert spikes[0]["status"] == "CLIPPED"
    finally:
        shutil.rmtree(buf_dir, ignore_errors=True)


@pytest.mark.asyncio
async def test_theme_page_ai_intro_and_broll_e2e(tmp_path: Path) -> None:
    db_path = tmp_path / "test_phase2_theme.db"
    await init_db(db_path=db_path)

    campaign = await create_campaign(
        {
            "name": "Phase2 Theme Page",
            "type": "THEME_PAGE",
            "autonomy_mode": "AUTOPILOT",
            "score_threshold": 60,
            "min_duration_sec": 8,
            "max_duration_sec": 30,
            "required_tags": "#storytime #lore",
            "rpm_rate": 0.9,
            "editing_preset_json": {
                "captions_style": "hormozi_cyan",
                "enable_cold_open": True,
                "enable_ai_intro": True,
                "enable_broll": True,
                "enable_chat_overlay": False,
                "hash_randomize": True,
            },
        },
        db_path=db_path,
    )

    video_mp4 = tmp_path / "theme_src.mp4"
    ts_tmp = await _make_ts_segment(
        tmp_path / "theme_tmp.ts",
        16.0,
        audio_volume=0.5,
        speech_text=(
            "Wait until you hear this crazy secret! "
            "Nobody on YouTube expected this millionaire strategy to work overnight!"
        ),
        tmp_dir=tmp_path,
    )
    ffmpeg = get_ffmpeg_bin()
    proc = subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-i", str(ts_tmp), "-c", "copy", str(video_mp4)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0

    source = await create_source(
        {
            "campaign_id": campaign["id"],
            "platform": "LOCAL",
            "channel_url": str(video_mp4),
            "streamer_name": "LoreChannel",
        },
        db_path=db_path,
    )

    clips = await process_video_to_clips(
        source_id=source["id"],
        video_path_or_url=str(video_mp4),
        max_clips=1,
        db_path=db_path,
    )
    assert len(clips) == 1
    clip = clips[0]
    rendered = Path(clip["rendered_mp4_path"])
    assert rendered.exists()
    assert clip["qc_passed"] == 1, clip["qc_notes"]
    assert clip["status"] == "SCHEDULED"

    info = probe_video_info(rendered)
    main_dur = clip["raw_end_sec"] - clip["raw_start_sec"]
    # Cold open + AI Context Intro makes final video noticeably longer than main_dur alone
    assert info["duration_sec"] > main_dur + 2.0

    broll_cache = settings.assets_dir / "broll_cache"
    assert broll_cache.exists() and any(broll_cache.iterdir())


def test_phase2_api_endpoints() -> None:
    with TestClient(app) as client:
        campaigns = client.get("/api/campaigns").json()
        cid = campaigns[0]["id"]
        src_resp = client.post(
            "/api/sources",
            json={
                "campaign_id": cid,
                "platform": "TWITCH",
                "channel_url": "https://twitch.tv/demo_api_channel",
                "streamer_name": "DemoAPIChannel",
                "spike_z_threshold": 2.5,
            },
        )
        assert src_resp.status_code == 201
        sid = src_resp.json()["id"]

        telem = client.get(f"/api/sources/{sid}/telemetry")
        assert telem.status_code == 200
        assert telem.json()["source_id"] == sid

        sim = client.post(f"/api/sources/{sid}/simulate-spike")
        assert sim.status_code == 200
        assert sim.json()["telemetry"]["composite_score"] > 0

        spikes = client.get("/api/spikes")
        assert spikes.status_code == 200
