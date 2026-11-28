"""Audio loudness, visual motion, and speech-burst Hype Factor scoring."""

from __future__ import annotations

import logging
import math
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.utils.ffmpeg_utils import get_ffmpeg_bin

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 8000
_WIN_SEC = 0.25
_WIN_SAMPLES = int(_SAMPLE_RATE * _WIN_SEC)
_OPENING_WINDOW_SEC = 3.5


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(val)))


def _norm(val: float, lo: float, hi: float) -> float:
    if hi <= lo:
        return 0.0
    return _clamp(((val - lo) / (hi - lo)) * 100.0, 0.0, 100.0)


def _extract_audio_windows_db(mp4_path: Path) -> list[float]:
    """Decode audio via FFmpeg to 8 kHz mono s16le PCM and compute 0.25s RMS levels in dBFS."""
    ffmpeg = get_ffmpeg_bin()
    proc = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(mp4_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(_SAMPLE_RATE),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        timeout=30,
    )
    raw = proc.stdout or b""
    if proc.returncode != 0 or len(raw) < _WIN_SAMPLES * 2:
        return []

    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n_win = len(samples) // _WIN_SAMPLES
    if n_win <= 0:
        return []
    blocks = samples[: n_win * _WIN_SAMPLES].reshape(n_win, _WIN_SAMPLES)
    rms = np.sqrt(np.mean(blocks * blocks, axis=1) + 1e-12)
    return [round(float(20.0 * math.log10(max(float(r), 1e-6))), 2) for r in rms]


def _extract_motion_metrics(mp4_path: Path) -> dict[str, float]:
    """Measure opening (first 4s) and peak short-delta visual activity via OpenCV."""
    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {"opening_motion": 0.0, "peak_motion": 0.0}

    opening_diffs: list[float] = []
    peak_diffs: list[float] = []
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        if fps <= 1.0:
            fps = 30.0
        total_frames = max(int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0), 1)
        dur_sec = total_frames / fps

        # Opening motion: 6 evenly spaced samples across first min(4.0s, dur_sec)
        open_span = min(4.0, max(1.0, dur_sec))
        prev_open: np.ndarray | None = None
        for i in range(6):
            t_sec = (open_span * i) / 5.0
            idx = min(max(int(t_sec * fps), 0), total_frames - 1)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (180, 320))
            if prev_open is not None:
                diff = float(np.mean(cv2.absdiff(small, prev_open)))
                opening_diffs.append(diff)
                peak_diffs.append(diff)
            prev_open = small

        # Peak motion across 10 short-delta (0.35s) pairs distributed over clip
        delta_frames = max(2, int(round(0.35 * fps)))
        for i in range(10):
            base_idx = int((i + 0.5) / 10.0 * max(1, total_frames - delta_frames - 1))
            base_idx = min(max(base_idx, 0), max(0, total_frames - 1))
            cap.set(cv2.CAP_PROP_POS_FRAMES, base_idx)
            ok1, f1 = cap.read()
            if not ok1 or f1 is None:
                continue
            target_idx = min(total_frames - 1, base_idx + delta_frames)
            cap.set(cv2.CAP_PROP_POS_FRAMES, target_idx)
            ok2, f2 = cap.read()
            if not ok2 or f2 is None:
                continue
            g1 = cv2.resize(cv2.cvtColor(f1, cv2.COLOR_BGR2GRAY), (180, 320))
            g2 = cv2.resize(cv2.cvtColor(f2, cv2.COLOR_BGR2GRAY), (180, 320))
            peak_diffs.append(float(np.mean(cv2.absdiff(g2, g1))))
    finally:
        cap.release()

    return {
        "opening_motion": round(float(np.mean(opening_diffs)) if opening_diffs else 0.0, 2),
        "peak_motion": round(float(np.max(peak_diffs)) if peak_diffs else 0.0, 2),
    }


def _extract_speech_burst(
    transcript_words: list[dict[str, Any]] | None,
    duration_sec: float | None = None,
) -> dict[str, float]:
    """Measure opening 3.5s word velocity and maximum 3.0s speech burst rate."""
    words = transcript_words or []
    if not words:
        return {"has_words": 0.0, "opening_wps": 0.0, "peak_wps": 0.0}

    raw_starts = [float(w.get("start", 0.0)) for w in words]
    anchor = min(raw_starts)
    rel_times = [max(0.0, t - anchor) for t in raw_starts]
    span = max(float(duration_sec or 0.0), max(rel_times, default=0.0) + 0.5, 1.0)

    opening_count = sum(1 for t in rel_times if t <= _OPENING_WINDOW_SEC)
    opening_wps = opening_count / min(_OPENING_WINDOW_SEC, span)

    max_in_3s = 0
    right = 0
    n = len(rel_times)
    rel_sorted = sorted(rel_times)
    for left in range(n):
        while right < n and rel_sorted[right] <= rel_sorted[left] + 3.0:
            right += 1
        if (right - left) > max_in_3s:
            max_in_3s = right - left
    peak_wps = max_in_3s / min(3.0, span)

    return {
        "has_words": 1.0,
        "opening_wps": round(opening_wps, 2),
        "peak_wps": round(peak_wps, 2),
    }


def compute_clip_hype_factor(
    mp4_path: str | Path,
    transcript_words: list[dict[str, Any]] | None = None,
    duration_sec: float | None = None,
) -> dict[str, Any]:
    """Compute Opening Hype (first 3.5s), Peak Hype (at max), and Total Hype Factor (0-100)."""
    path = Path(str(mp4_path or ""))
    if not path.is_file() or path.stat().st_size < 4096:
        return {
            "total_hype_factor": 0.0,
            "opening_hype": 0.0,
            "peak_hype": 0.0,
            "opening_mean_db": -60.0,
            "opening_peak_db": -60.0,
            "peak_burst_db": -60.0,
            "max_peak_db": -60.0,
            "dynamic_surge_db": 0.0,
            "opening_motion": 0.0,
            "peak_motion": 0.0,
            "opening_wps": 0.0,
            "peak_wps": 0.0,
        }

    try:
        windows_db = _extract_audio_windows_db(path)
    except Exception as exc:
        logger.warning("Audio extraction failed for hype factor (%s): %s", path.name, exc)
        windows_db = []

    try:
        motion = _extract_motion_metrics(path)
    except Exception as exc:
        logger.warning("Motion extraction failed for hype factor (%s): %s", path.name, exc)
        motion = {"opening_motion": 0.0, "peak_motion": 0.0}

    speech = _extract_speech_burst(transcript_words, duration_sec=duration_sec)

    if windows_db:
        open_n = min(len(windows_db), int(round(_OPENING_WINDOW_SEC / _WIN_SEC)))
        open_wins = windows_db[: max(1, open_n)]
        opening_mean_db = float(np.mean(open_wins))
        opening_peak_db = float(np.max(open_wins))
        opening_active_ratio = sum(1 for d in open_wins if d >= -26.0) / len(open_wins)

        max_peak_db = float(np.max(windows_db))
        if len(windows_db) >= 6:
            burst_means = [
                float(np.mean(windows_db[i : i + 6])) for i in range(len(windows_db) - 5)
            ]
            peak_burst_db = max(burst_means)
        else:
            peak_burst_db = float(np.mean(windows_db))
        median_db = float(np.median(windows_db))
        dynamic_surge_db = max(0.0, peak_burst_db - median_db)
        loud_fraction = sum(1 for d in windows_db if d >= -20.0) / len(windows_db)
    else:
        opening_mean_db = -60.0
        opening_peak_db = -60.0
        opening_active_ratio = 0.0
        max_peak_db = -60.0
        peak_burst_db = -60.0
        dynamic_surge_db = 0.0
        loud_fraction = 0.0

    # Audio component scores (0-100)
    open_audio_score = (
        0.45 * _norm(opening_mean_db, -40.0, -14.0)
        + 0.35 * _norm(opening_peak_db, -32.0, -6.0)
        + 0.20 * _clamp(opening_active_ratio * 100.0)
    )
    peak_audio_score = (
        0.40 * _norm(peak_burst_db, -34.0, -8.0)
        + 0.35 * _norm(max_peak_db, -28.0, -3.0)
        + 0.15 * _norm(dynamic_surge_db, 1.0, 14.0)
        + 0.10 * _clamp(loud_fraction * 100.0)
    )

    open_motion_score = _norm(motion["opening_motion"], 1.5, 22.0)
    peak_motion_score = _norm(motion["peak_motion"], 3.0, 34.0)

    if speech["has_words"] > 0:
        open_speech_score = _norm(speech["opening_wps"], 0.8, 4.2)
        peak_speech_score = _norm(speech["peak_wps"], 1.5, 5.2)
        opening_hype = 0.55 * open_audio_score + 0.25 * open_motion_score + 0.20 * open_speech_score
        peak_hype = 0.60 * peak_audio_score + 0.25 * peak_motion_score + 0.15 * peak_speech_score
    else:
        opening_hype = 0.70 * open_audio_score + 0.30 * open_motion_score
        peak_hype = 0.70 * peak_audio_score + 0.30 * peak_motion_score

    opening_hype_r = round(_clamp(opening_hype), 1)
    peak_hype_r = round(_clamp(peak_hype), 1)
    total_hype_r = round(_clamp(0.45 * opening_hype_r + 0.55 * peak_hype_r), 1)

    return {
        "total_hype_factor": total_hype_r,
        "opening_hype": opening_hype_r,
        "peak_hype": peak_hype_r,
        "opening_mean_db": round(opening_mean_db, 1),
        "opening_peak_db": round(opening_peak_db, 1),
        "peak_burst_db": round(peak_burst_db, 1),
        "max_peak_db": round(max_peak_db, 1),
        "dynamic_surge_db": round(dynamic_surge_db, 1),
        "opening_motion": motion["opening_motion"],
        "peak_motion": motion["peak_motion"],
        "opening_wps": speech["opening_wps"],
        "peak_wps": speech["peak_wps"],
    }
