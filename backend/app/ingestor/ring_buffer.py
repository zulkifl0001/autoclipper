"""HLS rolling ring-buffer manager using streamlink/yt-dlp piped into FFmpeg segment muxer."""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import time
from pathlib import Path

from app.config import settings
from app.utils.ffmpeg_utils import get_ffmpeg_bin, run_ffmpeg

logger = logging.getLogger(__name__)


class HLSRingBuffer:
    """Maintains a rolling 6-minute (36 x 10s .ts) buffer for a live stream."""

    def __init__(self, source_id: int, channel_url: str, segment_time: int = 10, segment_wrap: int = 36) -> None:
        self.source_id = source_id
        self.channel_url = channel_url
        self.segment_time = segment_time
        self.segment_wrap = segment_wrap
        self.buffer_dir = settings.ring_buffer_dir / f"source_{source_id}"
        self.buffer_dir.mkdir(parents=True, exist_ok=True)
        self._stream_proc: subprocess.Popen[bytes] | None = None
        self._ffmpeg_proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        """Start piping live stream HLS bytes into FFmpeg's wrapping segment muxer."""
        if self._ffmpeg_proc and self._ffmpeg_proc.poll() is None:
            return

        ffmpeg = get_ffmpeg_bin()
        streamlink = shutil.which("streamlink")
        ytdlp = shutil.which("yt-dlp")
        if streamlink:
            ingestor_cmd = [streamlink, "--stdout", self.channel_url, "best"]
        elif ytdlp:
            ingestor_cmd = [ytdlp, "-o", "-", "-f", "best", self.channel_url]
        else:
            ingestor_cmd = [sys.executable, "-m", "streamlink", "--stdout", self.channel_url, "best"]

        seg_pattern = str(self.buffer_dir / "seg_%03d.ts")
        ffmpeg_cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "warning",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-f",
            "segment",
            "-segment_time",
            str(self.segment_time),
            "-segment_wrap",
            str(self.segment_wrap),
            "-reset_timestamps",
            "1",
            seg_pattern,
        ]

        self._stream_proc = subprocess.Popen(ingestor_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._ffmpeg_proc = subprocess.Popen(
            ffmpeg_cmd,
            stdin=self._stream_proc.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if self._stream_proc.stdout:
            self._stream_proc.stdout.close()
        logger.info("Started HLS ring buffer for source %s (%s)", self.source_id, self.channel_url)

    def stop(self) -> None:
        """Terminate running ingestor & segmenter subprocesses cleanly."""
        for proc in (self._ffmpeg_proc, self._stream_proc):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        self._ffmpeg_proc = None
        self._stream_proc = None

    def stitch_recent_window(self, lookback_seconds: int = 135, output_mp4: Path | None = None) -> Path:
        """Concatenate the newest segments covering lookback_seconds into a single .mp4."""
        segments = sorted(
            self.buffer_dir.glob("seg_*.ts"),
            key=lambda p: p.stat().st_mtime,
        )
        if not segments:
            raise RuntimeError(f"No ring buffer segments found in {self.buffer_dir}")

        needed = max(1, (lookback_seconds + self.segment_time - 1) // self.segment_time)
        selected = segments[-needed:]

        ts_label = int(time.time())
        target = output_mp4 or (settings.raw_clips_dir / f"live_src{self.source_id}_{ts_label}.mp4")
        target.parent.mkdir(parents=True, exist_ok=True)
        concat_file = self.buffer_dir / f"concat_{ts_label}.txt"
        concat_lines = [f"file '{seg.name}'" for seg in selected]
        concat_file.write_text("\n".join(concat_lines), encoding="utf-8")

        try:
            run_ffmpeg(
                [
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    concat_file.name,
                    "-c",
                    "copy",
                    str(target),
                ],
                cwd=self.buffer_dir,
            )
        finally:
            concat_file.unlink(missing_ok=True)
        return target
