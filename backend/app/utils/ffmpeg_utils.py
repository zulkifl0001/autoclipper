"""FFmpeg discovery, NVENC hardware probing, and media inspection helpers."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import imageio_ffmpeg

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_ffmpeg_bin() -> str:
    """Return system ffmpeg on PATH or fallback to imageio-ffmpeg static binary."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


@lru_cache(maxsize=1)
def get_ffprobe_bin() -> str | None:
    """Return system ffprobe if available."""
    return shutil.which("ffprobe")


@lru_cache(maxsize=1)
def check_nvenc_available() -> bool:
    """Test whether hardware h264_nvenc encoding works on the local NVIDIA GPU."""
    ffmpeg = get_ffmpeg_bin()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:d=0.1",
        "-c:v",
        "h264_nvenc",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        available = proc.returncode == 0
        if not available:
            logger.info("h264_nvenc unavailable (%s); falling back to libx264.", proc.stderr.strip())
        return available
    except Exception as exc:
        logger.info("h264_nvenc probe failed (%s); falling back to libx264.", exc)
        return False


AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}


def probe_audio_duration(audio_path: str | Path) -> float:
    """Inspect duration of an audio file via ffmpeg stderr without OpenCV VideoCapture."""
    path_str = str(audio_path)
    ffmpeg = get_ffmpeg_bin()
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", path_str],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    stderr = proc.stderr or ""
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if not match:
        return 0.0
    h, m, s = int(match.group(1)), int(match.group(2)), float(match.group(3))
    return round(h * 3600 + m * 60 + s, 3)


def probe_video_info(video_path: str | Path) -> dict[str, Any]:
    """Inspect video dimensions, fps, duration, and audio presence."""
    path = Path(video_path)
    path_str = str(path)
    if not path.exists():
        raise FileNotFoundError(f"Media file not found: {path_str}")

    if path.suffix.lower() in AUDIO_EXTENSIONS:
        duration = probe_audio_duration(path)
        return {
            "width": 0,
            "height": 0,
            "fps": 0.0,
            "frame_count": 0,
            "duration_sec": duration,
            "has_audio": True,
        }

    cap = cv2.VideoCapture(path_str)
    if not cap.isOpened():
        raise FileNotFoundError(f"Unable to open video file: {path_str}")

    try:
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duration = frame_count / fps if fps > 0 and frame_count > 0 else 0.0
    finally:
        cap.release()

    # Use ffmpeg stderr inspection as authoritative duration / audio check when needed
    ffmpeg = get_ffmpeg_bin()
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", path_str],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    stderr = proc.stderr or ""
    has_audio = "Audio:" in stderr
    if duration <= 0.0:
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
        if match:
            h, m, s = int(match.group(1)), int(match.group(2)), float(match.group(3))
            duration = h * 3600 + m * 60 + s

    return {
        "width": width,
        "height": height,
        "fps": round(fps, 3) if fps > 0 else 30.0,
        "frame_count": frame_count,
        "duration_sec": round(duration, 3),
        "has_audio": has_audio,
    }


def run_ffmpeg(
    args: list[str],
    cwd: str | Path | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    """Run an FFmpeg command cleanly and raise a detailed error on failure."""
    ffmpeg = get_ffmpeg_bin()
    cmd = [ffmpeg, "-y", "-hide_banner", *args]
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"FFmpeg command failed (exit {proc.returncode}): {' '.join(cmd)}\n"
            f"STDERR:\n{proc.stderr[-2500:]}"
        )
    return proc
