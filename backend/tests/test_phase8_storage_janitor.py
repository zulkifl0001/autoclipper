"""Phase 8 verification tests: StorageJanitor pruning, queue cap, browser caches, and /api/storage."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.config as cfg
from app.db.database import init_db
from app.db.repositories import (
    create_campaign,
    create_clip,
    create_source,
    get_clip,
)
from app.main import app
from app.manager.storage_janitor import storage_janitor


def _patch_storage_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> dict[str, Path]:
    dirs = {
        "data_dir": tmp_path / "data",
        "raw_clips_dir": tmp_path / "data" / "raw_clips",
        "rendered_clips_dir": tmp_path / "data" / "rendered_clips",
        "ring_buffer_dir": tmp_path / "data" / "ring_buffers",
        "browser_profiles_dir": tmp_path / "data" / "browser_profiles",
        "temp_dir": tmp_path / "data" / "tmp",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cfg.settings, "project_root", tmp_path)
    monkeypatch.setattr(cfg.settings, "db_path", db_path)
    for attr, val in dirs.items():
        monkeypatch.setattr(cfg.settings, attr, val)
    monkeypatch.setattr(cfg.settings, "storage_delete_raw_after_render", True)
    monkeypatch.setattr(cfg.settings, "storage_max_gb", 4.0)
    monkeypatch.setattr(cfg.settings, "storage_max_queued_clips_per_campaign", 2)
    monkeypatch.setattr(cfg.settings, "storage_keep_published_hours", 24.0)
    monkeypatch.setattr(cfg.settings, "storage_janitor_enabled", True)
    monkeypatch.setattr(cfg.settings, "render_video_crf", 24)
    storage_janitor.invalidate_cache()
    return dirs


def test_cleanup_raw_file_scoped_to_raw_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "data" / "test_raw.db"
    dirs = _patch_storage_dirs(tmp_path, monkeypatch, db_path)

    inside_raw = dirs["raw_clips_dir"] / "live_src1_test.mp4"
    inside_raw.write_bytes(b"raw-bytes")

    external_file = tmp_path / "outside.mp4"
    external_file.write_bytes(b"keep-me")

    assert storage_janitor.cleanup_raw_file(inside_raw) is True
    assert not inside_raw.exists()
    assert storage_janitor.cleanup_raw_file(external_file) is False
    assert external_file.exists()


@pytest.mark.asyncio
async def test_janitor_prunes_dead_campaigns_queue_cap_orphans_and_browser_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "data" / "test_janitor.db"
    dirs = _patch_storage_dirs(tmp_path, monkeypatch, db_path)
    await init_db(db_path=db_path)

    active_camp = await create_campaign(
        {"name": "Active Campaign", "type": "BOUNTY", "autonomy_mode": "COPILOT", "score_threshold": 75, "status": "ACTIVE"},
        db_path=db_path,
    )
    paused_camp = await create_campaign(
        {"name": "Paused Campaign", "type": "BOUNTY", "autonomy_mode": "COPILOT", "score_threshold": 75, "status": "PAUSED"},
        db_path=db_path,
    )
    src_active = await create_source(
        {"campaign_id": active_camp["id"], "platform": "TWITCH", "channel_url": "https://twitch.tv/a", "streamer_name": "Act"},
        db_path=db_path,
    )
    src_paused = await create_source(
        {"campaign_id": paused_camp["id"], "platform": "TWITCH", "channel_url": "https://twitch.tv/p", "streamer_name": "Paused"},
        db_path=db_path,
    )

    def _make_clip_file(name: str, size_bytes: int = 1024 * 64) -> str:
        p = dirs["rendered_clips_dir"] / name
        p.write_bytes(b"x" * size_bytes)
        return str(p)

    # 3 queued REVIEW QC-passed clips for active campaign (limit is 2 -> lowest score should be pruned)
    c_high = await create_clip(
        {
            "campaign_id": active_camp["id"],
            "source_id": src_active["id"],
            "title": "High",
            "virality_score": 95,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": _make_clip_file("high.mp4"),
            "qc_passed": True,
            "status": "REVIEW",
        },
        db_path=db_path,
    )
    c_mid = await create_clip(
        {
            "campaign_id": active_camp["id"],
            "source_id": src_active["id"],
            "title": "Mid",
            "virality_score": 88,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": _make_clip_file("mid.mp4"),
            "qc_passed": True,
            "status": "REVIEW",
        },
        db_path=db_path,
    )
    c_low = await create_clip(
        {
            "campaign_id": active_camp["id"],
            "source_id": src_active["id"],
            "title": "Low",
            "virality_score": 78,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": _make_clip_file("low.mp4"),
            "qc_passed": True,
            "status": "REVIEW",
        },
        db_path=db_path,
    )
    c_bad_qc = await create_clip(
        {
            "campaign_id": active_camp["id"],
            "source_id": src_active["id"],
            "title": "BadQC",
            "virality_score": 82,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": _make_clip_file("bad_qc.mp4"),
            "qc_passed": False,
            "status": "REVIEW",
        },
        db_path=db_path,
    )
    c_paused = await create_clip(
        {
            "campaign_id": paused_camp["id"],
            "source_id": src_paused["id"],
            "title": "PausedClip",
            "virality_score": 99,
            "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
            "duration_sec": 30.0,
            "raw_start_sec": 0.0,
            "raw_end_sec": 30.0,
            "transcript_json": [],
            "rendered_mp4_path": _make_clip_file("paused.mp4"),
            "qc_passed": True,
            "status": "REVIEW",
        },
        db_path=db_path,
    )

    orphan = dirs["rendered_clips_dir"] / "orphan.mp4"
    orphan.write_bytes(b"o" * 4096)
    old_ts = time.time() - 1200
    os.utime(orphan, (old_ts, old_ts))

    # Paused ring buffer should be removed; active ring buffer should remain
    paused_buf = dirs["ring_buffer_dir"] / f"source_{src_paused['id']}"
    paused_buf.mkdir(parents=True, exist_ok=True)
    (paused_buf / "seg_000.ts").write_bytes(b"ts-dead")

    active_buf = dirs["ring_buffer_dir"] / f"source_{src_active['id']}"
    active_buf.mkdir(parents=True, exist_ok=True)
    (active_buf / "seg_000.ts").write_bytes(b"ts-alive")

    # Browser profile caches vs session files
    prof = dirs["browser_profiles_dir"] / "tiktok_demo"
    (prof / "Default" / "Cache").mkdir(parents=True, exist_ok=True)
    (prof / "Default" / "Cache" / "blob_1").write_bytes(b"c" * 8192)
    (prof / "Default" / "Cookies").parent.mkdir(parents=True, exist_ok=True)
    (prof / "Default" / "Cookies").write_bytes(b"cookie-data")
    (prof / "session_state.json").write_text("{}", encoding="utf-8")

    summary = await storage_janitor.run_cleanup(db_path=db_path, aggressive=False, prune_browser_caches=True)
    assert summary["deleted_files"] >= 6

    assert Path(c_high["rendered_mp4_path"]).exists()
    assert Path(c_mid["rendered_mp4_path"]).exists()
    assert not Path(c_low["rendered_mp4_path"]).exists()
    assert not Path(c_bad_qc["rendered_mp4_path"]).exists()
    assert not Path(c_paused["rendered_mp4_path"]).exists()
    assert not orphan.exists()

    # DB rows preserved with rendered_mp4_path set to NULL
    refreshed_low = await get_clip(c_low["id"], db_path=db_path)
    refreshed_paused = await get_clip(c_paused["id"], db_path=db_path)
    assert refreshed_low is not None and refreshed_low["rendered_mp4_path"] is None
    assert refreshed_paused is not None and refreshed_paused["rendered_mp4_path"] is None

    assert not (paused_buf / "seg_000.ts").exists()
    assert (active_buf / "seg_000.ts").exists()
    assert not (prof / "Default" / "Cache" / "blob_1").exists()
    assert (prof / "Default" / "Cookies").exists()
    assert (prof / "session_state.json").exists()


@pytest.mark.asyncio
async def test_storage_api_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "data" / "test_api_storage.db"
    dirs = _patch_storage_dirs(tmp_path, monkeypatch, db_path)
    await init_db(db_path=db_path)

    stale_raw = dirs["raw_clips_dir"] / "stale_vod.mp4"
    stale_raw.write_bytes(b"r" * 4096)

    with TestClient(app) as client:
        st_resp = client.get("/api/storage")
        assert st_resp.status_code == 200
        assert "categories" in st_resp.json()

        cfg_resp = client.post(
            "/api/storage/config",
            json={"max_gb": 5.5, "max_queued_per_campaign": 12, "render_video_crf": 25},
        )
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()["config"]["max_gb"] == 5.5
        assert cfg_resp.json()["config"]["max_queued_per_campaign"] == 12
        assert cfg_resp.json()["config"]["render_video_crf"] == 25

        clean_resp = client.post(
            "/api/storage/clean",
            json={"aggressive": True, "prune_browser_caches": True},
        )
        assert clean_resp.status_code == 200
        assert not stale_raw.exists()
