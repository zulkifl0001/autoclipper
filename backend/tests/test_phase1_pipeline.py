"""Phase 1 end-to-end integration and component tests for AutoClipper."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import edge_tts
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.composer.ass_generator import generate_kinetic_ass
from app.db.database import init_db
from app.db.repositories import create_campaign, create_source, get_clip
from app.ingestor.spike_detector import MultiSignalSpikeDetector
from app.main import app
from app.manager.gpu_queue import GPUPriority, gpu_queue
from app.manager.orchestrator import process_video_to_clips
from app.utils.ffmpeg_utils import get_ffmpeg_bin, probe_video_info


async def _synthesize_test_streamer_video(out_mp4: Path, tmp_dir: Path) -> Path:
    """Create a 20s 1920x1080 streamer video with corner cam, moving gameplay, and real speech."""
    speech_mp3 = tmp_dir / "speech.mp3"
    script = (
        "Yo chat wait hold on, clip that right now! "
        "Oh my god, this secret strategy makes ten thousand dollars a month "
        "and literally nobody on Twitch is talking about it. "
        "Bro that is actually insane, wait until you see the final number!"
    )
    tts_ok = False
    try:
        comm = edge_tts.Communicate(script, voice="en-US-GuyNeural", rate="+5%")
        await asyncio.wait_for(comm.save(str(speech_mp3)), timeout=10.0)
        tts_ok = speech_mp3.exists() and speech_mp3.stat().st_size > 1000
    except Exception:
        tts_ok = False

    ffmpeg = get_ffmpeg_bin()
    vf = (
        "testsrc2=size=1920x1080:rate=30:duration=20,"
        "drawbox=x=20:y=20:w=440:h=260:color=navy@0.9:t=fill,"
        "drawbox=x=160:y=80:w=160:h=160:color=peachpuff@0.95:t=fill"
    )
    if tts_ok:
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
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(out_mp4),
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
            "sine=frequency=440:duration=20",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(out_mp4),
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, f"Synthetic video creation failed: {proc.stderr}"
    return out_mp4


def _create_test_watermark(path: Path) -> Path:
    img = Image.new("RGBA", (240, 64), (20, 20, 20, 180))
    draw = ImageDraw.Draw(img)
    draw.text((18, 22), "BOUNTY CLIP", fill=(255, 220, 0, 255))
    img.save(str(path))
    return path


def test_spike_detector_triggers_with_post_roll() -> None:
    detector = MultiSignalSpikeDetector(
        z_threshold=2.2,
        bucket_seconds=2.0,
        pre_roll_sec=30.0,
        post_roll_sec=4.0,
        cooldown_sec=30.0,
    )
    t0 = 1000.0
    for step in range(15):
        ts = t0 + step * 2.0
        detector.add_chat_message("viewer1", "hello", ts)
        detector.add_audio_rms(0.05, ts)
        _, trig = detector.evaluate(ts)
        assert trig is None

    # Inject sudden hype chat + audio explosion
    spike_t = t0 + 30.0
    for i in range(12):
        detector.add_chat_message(f"chatter{i}", "OMG CLIP THAT WTF ???", spike_t + 0.1 * i)
    detector.add_audio_rms(0.85, spike_t + 0.5)
    telemetry, trig = detector.evaluate(spike_t + 1.0)
    assert telemetry["composite_score"] >= 2.2
    assert trig is None  # Still waiting for 4s post-roll

    # Advance past post-roll
    _, trig_after = detector.evaluate(spike_t + 6.0)
    assert trig_after is not None
    assert trig_after.composite_score >= 2.2
    assert len(trig_after.chat_slice) >= 12


@pytest.mark.asyncio
async def test_gpu_queue_priority_order() -> None:
    order: list[str] = []

    def _work(label: str) -> str:
        order.append(label)
        return label

    import asyncio

    # Hold the queue briefly with a first task so subsequent ones queue up by priority
    async def _slow_first() -> None:
        await asyncio.sleep(0.08)
        order.append("first")

    t1 = asyncio.create_task(gpu_queue.run_gpu_task(GPUPriority.COPILOT, "first", _slow_first))
    await asyncio.sleep(0.01)
    t2 = asyncio.create_task(gpu_queue.run_gpu_task(GPUPriority.VOD_BATCH, "low", _work, "low"))
    t3 = asyncio.create_task(gpu_queue.run_gpu_task(GPUPriority.BLITZ, "high", _work, "high"))
    await asyncio.gather(t1, t2, t3)
    assert order == ["first", "high", "low"]


def test_ass_generator_creates_kinetic_tags(tmp_path: Path) -> None:
    words = [
        {"word": "wait", "start": 0.5, "end": 0.8},
        {"word": "clip", "start": 0.85, "end": 1.1},
        {"word": "that", "start": 1.15, "end": 1.4},
        {"word": "now", "start": 5.0, "end": 5.5},
    ]
    ass_path = tmp_path / "test_subs.ass"
    generate_kinetic_ass(
        words=words,
        output_ass_path=ass_path,
        clip_start_sec=0.0,
        clip_end_sec=6.0,
        cold_open_start_sec=4.5,
        cold_open_end_sec=6.0,
        hook_banner_text="INSANE STREAM MOMENT",
    )
    content = ass_path.read_text(encoding="utf-8")
    assert "PlayResX: 1080" in content
    assert "PlayResY: 1920" in content
    assert "\\fscx115" in content
    assert "&H00FFFF&" in content
    assert "INSANE STREAM MOMENT" in content


@pytest.mark.asyncio
async def test_end_to_end_phase1_pipeline(tmp_path: Path) -> None:
    db_path = tmp_path / "test_autoclipper.db"
    await init_db(db_path=db_path)

    watermark = _create_test_watermark(tmp_path / "wm.png")
    video_in = await _synthesize_test_streamer_video(tmp_path / "stream_cand.mp4", tmp_path)

    campaign = await create_campaign(
        {
            "name": "Phase1 Test Bounty",
            "type": "BOUNTY",
            "autonomy_mode": "BLITZ",
            "score_threshold": 60,
            "min_duration_sec": 10,
            "max_duration_sec": 25,
            "watermark_path": str(watermark),
            "required_tags": "#twitch #clips",
            "rpm_rate": 2.0,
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
            "platform": "LOCAL",
            "channel_url": str(video_in),
            "streamer_name": "TestStreamer",
        },
        db_path=db_path,
    )

    chat_slice = [
        {"ts": 100.5, "user": "fan1", "text": "OMG CLIP THAT"},
        {"ts": 102.0, "user": "fan2", "text": "W STRATEGY"},
    ]

    clips = await process_video_to_clips(
        source_id=source["id"],
        video_path_or_url=str(video_in),
        max_clips=1,
        chat_slice=chat_slice,
        db_path=db_path,
    )

    assert len(clips) == 1
    clip = clips[0]
    rendered_path = Path(clip["rendered_mp4_path"])
    assert rendered_path.exists()
    assert rendered_path.stat().st_size > 20_000

    out_info = probe_video_info(rendered_path)
    assert out_info["width"] == 1080
    assert out_info["height"] == 1920
    assert out_info["has_audio"] is True

    assert clip["qc_passed"] == 1, clip["qc_notes"]
    assert clip["virality_score"] >= 60
    assert clip["status"] == "APPROVED"
    assert json.loads(clip["cold_open_json"]) is not None

    persisted = await get_clip(clip["id"], db_path=db_path)
    assert persisted is not None
    assert persisted["rendered_mp4_path"] == str(rendered_path)


def test_fastapi_health_and_routes() -> None:
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok"
        assert "ffmpeg_bin" in body
        assert "nvenc_available" in body

        campaigns = client.get("/api/campaigns")
        assert campaigns.status_code == 200
        assert len(campaigns.json()) >= 2
