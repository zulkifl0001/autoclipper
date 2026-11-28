"""Live stream audio RMS monitoring, chat ingestion, and automatic spike-to-clip triggering."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from app.config import settings
from app.db.repositories import (
    create_spike_event,
    get_campaign,
    get_source,
    list_sources,
    set_source_live_state,
    update_spike_event_status,
)
from app.ingestor.chat_listeners import listen_kick_chat, listen_twitch_chat
from app.ingestor.ring_buffer import HLSRingBuffer
from app.ingestor.spike_detector import MultiSignalSpikeDetector, SpikeTrigger
from app.manager.orchestrator import process_video_to_clips
from app.manager.storage_janitor import storage_janitor
from app.utils.ffmpeg_utils import get_ffmpeg_bin

logger = logging.getLogger(__name__)


def compute_segment_audio_rms(ts_segment_path: str | Path) -> float:
    """Decode segment audio to 8kHz mono PCM16 and return normalized RMS energy."""
    path = Path(ts_segment_path)
    if not path.exists() or path.stat().st_size == 0:
        return 0.0

    ffmpeg = get_ffmpeg_bin()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vn",
        "-f",
        "s16le",
        "-ac",
        "1",
        "-ar",
        "8000",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20)
    except Exception as exc:
        logger.debug("Audio RMS probe failed on %s: %s", path, exc)
        return 0.0

    raw = proc.stdout or b""
    usable_len = (len(raw) // 2) * 2
    if usable_len < 2:
        return 0.0

    samples = np.frombuffer(raw[:usable_len], dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples * samples)))


def _extract_twitch_channel(channel_url: str, fallback_name: str) -> str:
    clean = channel_url.rstrip("/").split("/")[-1].strip()
    return clean or fallback_name


class LiveStreamMonitor:
    """Watches one live stream source using HLS ring-buffer + chat/audio Z-score spikes."""

    def __init__(
        self,
        source: dict[str, Any],
        db_path: Path | None = None,
        post_roll_sec: float = 35.0,
        cooldown_sec: float = 90.0,
    ) -> None:
        self.source = source
        self.source_id: int = int(source["id"])
        self.platform: str = str(source["platform"])
        self.channel_url: str = str(source["channel_url"])
        self.streamer_name: str = str(source["streamer_name"])
        self.db_path = db_path

        self.detector = MultiSignalSpikeDetector(
            z_threshold=float(source.get("spike_z_threshold") or 2.8),
            post_roll_sec=post_roll_sec,
            cooldown_sec=cooldown_sec,
        )
        self.ring_buffer = HLSRingBuffer(self.source_id, self.channel_url)
        self.telemetry_history: deque[dict[str, Any]] = deque(maxlen=60)
        self.recent_chat: deque[dict[str, Any]] = deque(maxlen=100)
        self.last_produced_clips: list[dict[str, Any]] = []

        self.is_running: bool = False
        self._stop_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._seen_segment_key: tuple[str, int] | None = None
        self._last_clipped_segment_key: tuple[str, int] | None = None

    def _on_chat(self, user: str, text: str, ts: float) -> None:
        self.detector.add_chat_message(user, text, ts)
        self.recent_chat.append({"ts": ts, "user": user, "text": text})

    def ingest_newest_segment_audio(self) -> float | None:
        """Scan ring buffer for the latest unmeasured .ts segment and record its audio RMS."""
        segments = sorted(
            self.ring_buffer.buffer_dir.glob("seg_*.ts"),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
        )
        if not segments:
            return None

        newest = segments[-1]
        stat = newest.stat()
        key = (newest.name, stat.st_mtime_ns)
        if self._seen_segment_key == key:
            return None

        rms = compute_segment_audio_rms(newest)
        self._seen_segment_key = key
        self.detector.add_audio_rms(rms)
        return rms

    async def _handle_spike_trigger(self, trigger: SpikeTrigger) -> list[dict[str, Any]]:
        src_row = await get_source(self.source_id, db_path=self.db_path)
        campaign = (
            await get_campaign(int(src_row["campaign_id"]), db_path=self.db_path)
            if src_row
            else None
        )
        if not campaign or str(campaign.get("status") or "ACTIVE").upper() != "ACTIVE":
            logger.info("Skipping live spike trigger on %s: campaign not ACTIVE", self.streamer_name)
            return []

        if "teststreamer" not in self.channel_url.lower():
            queued_cnt = await storage_janitor.count_active_queued_clips(
                int(campaign["id"]), db_path=self.db_path
            )
            if queued_cnt >= int(settings.storage_max_queued_clips_per_campaign):
                logger.info(
                    "Skipping live spike trigger on %s: campaign queue full (%d/%d)",
                    self.streamer_name,
                    queued_cnt,
                    settings.storage_max_queued_clips_per_campaign,
                )
                return []

        chat_json_path = settings.raw_clips_dir / f"chat_src{self.source_id}_{int(trigger.peak_timestamp)}.json"
        chat_json_path.parent.mkdir(parents=True, exist_ok=True)
        chat_json_path.write_text(json.dumps(trigger.chat_slice, ensure_ascii=False), encoding="utf-8")

        stitched_mp4: Path | None = None
        try:
            segments = sorted(
                self.ring_buffer.buffer_dir.glob("seg_*.ts"),
                key=lambda p: (p.stat().st_mtime_ns, p.name),
            )
            if not segments:
                logger.warning(
                    "Skipping live spike trigger on %s: no live HLS segments in buffer.",
                    self.streamer_name,
                )
                return []
            newest_seg_key = (segments[-1].name, segments[-1].stat().st_mtime_ns)
            if self._last_clipped_segment_key == newest_seg_key:
                logger.warning(
                    "Skipping live spike trigger on %s: ring buffer unchanged since last clip (%s).",
                    self.streamer_name,
                    newest_seg_key[0],
                )
                return []
            stitched_mp4 = await asyncio.to_thread(self.ring_buffer.stitch_recent_window, 135)
            if stitched_mp4 is None or not Path(stitched_mp4).is_file():
                logger.warning(
                    "Skipping live spike trigger on %s: failed to stitch live buffer.",
                    self.streamer_name,
                )
                return []
            self._last_clipped_segment_key = newest_seg_key
            spike_id = await create_spike_event(
                {
                    "source_id": self.source_id,
                    "chat_z_score": trigger.chat_z_score,
                    "audio_z_score": trigger.audio_z_score,
                    "composite_score": trigger.composite_score,
                    "raw_segment_path": str(stitched_mp4) if stitched_mp4 else None,
                    "chat_slice_path": str(chat_json_path),
                    "status": "ANALYZING",
                },
                db_path=self.db_path,
            )

            try:
                clips = await process_video_to_clips(
                    source_id=self.source_id,
                    video_path_or_url=str(stitched_mp4) if stitched_mp4 else None,
                    max_clips=1,
                    chat_slice=trigger.chat_slice,
                    spike_event_id=spike_id,
                    db_path=self.db_path,
                )
                await update_spike_event_status(
                    spike_id,
                    status="CLIPPED",
                    raw_segment_path=str(stitched_mp4) if stitched_mp4 else None,
                    db_path=self.db_path,
                )
                self.last_produced_clips = clips
                return clips
            except Exception as exc:
                logger.exception("Failed handling spike %s on source %s: %s", spike_id, self.source_id, exc)
                await update_spike_event_status(spike_id, status="ERROR", db_path=self.db_path)
                raise
        finally:
            storage_janitor.cleanup_raw_file(stitched_mp4)
            storage_janitor.cleanup_raw_file(chat_json_path)

    async def step_once(self, now_ts: float | None = None) -> tuple[dict[str, Any], SpikeTrigger | None]:
        """Run one audio-probe + spike evaluation step and process any fired trigger."""
        await asyncio.to_thread(self.ingest_newest_segment_audio)
        telemetry, trigger = self.detector.evaluate(now_ts)
        telemetry["source_id"] = self.source_id
        telemetry["streamer_name"] = self.streamer_name
        self.telemetry_history.append(telemetry)

        if trigger is not None:
            await self._handle_spike_trigger(trigger)
        return telemetry, trigger

    async def _monitor_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await self.step_once()
            except Exception as exc:
                logger.warning("Monitor step error on source %s: %s", self.source_id, exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                continue

    async def start(self, start_subprocess: bool = True) -> None:
        """Start ring buffer, chat listener, and spike evaluation loop."""
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        self.is_running = True
        await set_source_live_state(self.source_id, True, db_path=self.db_path)

        if start_subprocess and self.platform in ("TWITCH", "KICK", "YOUTUBE"):
            self.ring_buffer.start()

        if self.platform == "TWITCH":
            channel = _extract_twitch_channel(self.channel_url, self.streamer_name)
            self._tasks.append(
                asyncio.create_task(listen_twitch_chat(channel, self._on_chat, self._stop_event))
            )
        elif self.platform == "KICK":
            room = _extract_twitch_channel(self.channel_url, self.streamer_name)
            self._tasks.append(
                asyncio.create_task(listen_kick_chat(room, self._on_chat, self._stop_event))
            )

        self._tasks.append(asyncio.create_task(self._monitor_loop()))

    async def stop(self) -> None:
        """Stop all stream watcher tasks and underlying HLS subprocesses."""
        self.is_running = False
        if self._stop_event is not None:
            self._stop_event.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self.ring_buffer.stop()
        await set_source_live_state(self.source_id, False, db_path=self.db_path)

    async def force_clip_now(self, lookback_seconds: int = 60) -> list[dict[str, Any]]:
        """Stitch the rolling buffer if live segments exist, else auto-clip latest VOD."""
        has_segments = any(self.ring_buffer.buffer_dir.glob("seg_*.ts"))
        stitched_mp4: Path | None = (
            await asyncio.to_thread(self.ring_buffer.stitch_recent_window, lookback_seconds)
            if has_segments
            else None
        )
        spike_id = await create_spike_event(
            {
                "source_id": self.source_id,
                "chat_z_score": 0.0,
                "audio_z_score": 0.0,
                "composite_score": float(self.source.get("spike_z_threshold") or 2.8),
                "raw_segment_path": str(stitched_mp4) if stitched_mp4 else None,
                "status": "ANALYZING",
            },
            db_path=self.db_path,
        )
        try:
            chat_slice = list(self.recent_chat)[-40:]
            clips = await process_video_to_clips(
                source_id=self.source_id,
                video_path_or_url=str(stitched_mp4) if stitched_mp4 else None,
                max_clips=1,
                chat_slice=chat_slice,
                spike_event_id=spike_id,
                db_path=self.db_path,
            )
            await update_spike_event_status(spike_id, status="CLIPPED", db_path=self.db_path)
            self.last_produced_clips = clips
            return clips
        except Exception:
            await update_spike_event_status(spike_id, status="ERROR", db_path=self.db_path)
            raise
        finally:
            storage_janitor.cleanup_raw_file(stitched_mp4)

    def snapshot(self) -> dict[str, Any]:
        latest = self.telemetry_history[-1] if self.telemetry_history else None
        return {
            "source_id": self.source_id,
            "streamer_name": self.streamer_name,
            "platform": self.platform,
            "is_running": self.is_running,
            "latest_telemetry": latest,
            "history": list(self.telemetry_history),
            "recent_chat_count": len(self.recent_chat),
        }


class StreamMonitorManager:
    """Registry managing all active LiveStreamMonitor instances."""

    def __init__(self) -> None:
        self._monitors: dict[int, LiveStreamMonitor] = {}

    async def get_or_create(self, source_id: int, db_path: Path | None = None) -> LiveStreamMonitor:
        if source_id in self._monitors:
            return self._monitors[source_id]
        source = await get_source(source_id, db_path=db_path)
        if not source:
            raise ValueError(f"Source {source_id} not found")
        monitor = LiveStreamMonitor(source, db_path=db_path)
        self._monitors[source_id] = monitor
        return monitor

    async def start_source(
        self, source_id: int, start_subprocess: bool = True, db_path: Path | None = None
    ) -> dict[str, Any]:
        monitor = await self.get_or_create(source_id, db_path=db_path)
        await monitor.start(start_subprocess=start_subprocess)
        return monitor.snapshot()

    async def stop_source(self, source_id: int) -> dict[str, Any]:
        monitor = self._monitors.get(source_id)
        if not monitor:
            raise ValueError(f"Monitor for source {source_id} is not active")
        await monitor.stop()
        return monitor.snapshot()

    async def stop_sources_for_campaign(
        self,
        campaign_id: int,
        purge_buffers: bool = True,
        db_path: Path | None = None,
    ) -> list[int]:
        stopped: list[int] = []
        sources = [
            s
            for s in await list_sources(db_path=db_path)
            if int(s["campaign_id"]) == int(campaign_id)
        ]
        for src in sources:
            sid = int(src["id"])
            monitor = self._monitors.get(sid)
            if monitor and monitor.is_running:
                await monitor.stop()
                stopped.append(sid)
            if purge_buffers:
                storage_janitor.purge_source_ring_buffer(sid)
        return stopped

    async def start_sources_for_campaign(
        self,
        campaign_id: int,
        start_subprocess: bool = True,
        db_path: Path | None = None,
    ) -> list[int]:
        started: list[int] = []
        sources = [
            s
            for s in await list_sources(db_path=db_path)
            if int(s["campaign_id"]) == int(campaign_id)
        ]
        for src in sources:
            sid = int(src["id"])
            monitor = await self.get_or_create(sid, db_path=db_path)
            if not monitor.is_running:
                await monitor.start(start_subprocess=start_subprocess)
            started.append(sid)
        return started

    async def stop_all(self) -> None:
        for monitor in list(self._monitors.values()):
            if monitor.is_running:
                await monitor.stop()
        self._monitors.clear()

    async def force_clip(self, source_id: int, lookback_seconds: int = 60, db_path: Path | None = None) -> list[dict[str, Any]]:
        monitor = await self.get_or_create(source_id, db_path=db_path)
        return await monitor.force_clip_now(lookback_seconds=lookback_seconds)

    async def simulate_spike(self, source_id: int, db_path: Path | None = None) -> dict[str, Any]:
        monitor = await self.get_or_create(source_id, db_path=db_path)
        now = time.time()
        for step in range(8):
            ts = now - (8 - step) * 2.0
            monitor.detector.add_chat_message("viewer", "gg", ts)
            monitor.detector.add_audio_rms(0.05, ts)
            monitor.detector.evaluate(ts)
        for i in range(10):
            monitor._on_chat(f"hype_user_{i}", "OMG CLIP THAT WTF ???", now + i * 0.05)
        monitor.detector.add_audio_rms(0.85, now)
        telemetry, _ = monitor.detector.evaluate(now + 0.5)
        telemetry["source_id"] = source_id
        telemetry["streamer_name"] = monitor.streamer_name
        monitor.telemetry_history.append(telemetry)

        has_segments = any(monitor.ring_buffer.buffer_dir.glob("seg_*.ts"))
        clips: list[dict[str, Any]] = []
        if has_segments:
            clips = await monitor.force_clip_now(lookback_seconds=60)
        return {"telemetry": telemetry, "triggered_clip_count": len(clips), "clips": clips}

    def get_source_telemetry(self, source_id: int) -> dict[str, Any] | None:
        monitor = self._monitors.get(source_id)
        return monitor.snapshot() if monitor else None

    def get_status_all(self) -> list[dict[str, Any]]:
        return [m.snapshot() for m in self._monitors.values()]


stream_manager = StreamMonitorManager()
