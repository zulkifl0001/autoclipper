"""Multimodal vision & audio quality gate for rendered 9:16 vertical shorts."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.utils.ffmpeg_utils import get_ffmpeg_bin, probe_video_info


def _measure_audio_volume(video_path: str) -> tuple[bool, float | None]:
    """Run ffmpeg volumedetect filter and return (has_audio, mean_volume_db)."""
    ffmpeg = get_ffmpeg_bin()
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", video_path, "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    stderr = proc.stderr or ""
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", stderr)
    if not match:
        return ("Audio:" in stderr, None)
    return (True, float(match.group(1)))


def run_clip_qc(rendered_mp4_path: str | Path) -> dict[str, Any]:
    """Verify rendered MP4 dimensions, non-blank frames, face safe zones, and non-silent audio."""
    path = Path(rendered_mp4_path)
    issues: list[str] = []
    notes: list[str] = []

    if not path.exists():
        return {"qc_passed": False, "qc_notes": "Rendered file does not exist.", "metrics": {}}

    size_bytes = path.stat().st_size
    if size_bytes < 10_240:
        return {
            "qc_passed": False,
            "qc_notes": f"Rendered file too small ({size_bytes} bytes).",
            "metrics": {"size_bytes": size_bytes},
        }

    info = probe_video_info(path)
    width, height = info["width"], info["height"]
    if width <= 0 or height <= 0 or height <= width:
        issues.append(f"Invalid vertical resolution {width}x{height}; expected 9:16 portrait.")

    cap = cv2.VideoCapture(str(path))
    frame_stats: list[dict[str, float]] = []
    faces_checked = 0
    face_violations = 0
    try:
        total_frames = max(int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0), 1)
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        face_cascade = cv2.CascadeClassifier(cascade_path)

        for ratio in (0.15, 0.50, 0.85):
            idx = min(max(int(total_frames * ratio), 0), total_frames - 1)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                issues.append(f"Failed to decode sample frame at {int(ratio * 100)}%.")
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            mean_lum = float(np.mean(gray))
            std_lum = float(np.std(gray))
            frame_stats.append({"ratio": ratio, "mean": round(mean_lum, 2), "std": round(std_lum, 2)})

            if mean_lum <= 14.0 or std_lum <= 3.0:
                issues.append(
                    f"Frame at {int(ratio * 100)}% appears blank or frozen (mean={mean_lum:.1f}, std={std_lum:.1f})."
                )

            if not face_cascade.empty():
                faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(48, 48))
                for (x, y, w, h) in faces:
                    faces_checked += 1
                    face_center_y = y + h * 0.5
                    if x < 2 or (x + w) > (width - 2) or face_center_y > (height * 0.86):
                        face_violations += 1
    finally:
        cap.release()

    if face_violations > 0:
        issues.append(f"{face_violations}/{faces_checked} detected face boxes violate 9:16 safe-zone margins.")
    elif faces_checked > 0:
        notes.append(f"{faces_checked} face detections verified inside safe zone.")
    else:
        notes.append("No frontal face detected in sampled frames; visual variance healthy.")

    has_audio, mean_volume_db = _measure_audio_volume(str(path))
    if not has_audio:
        issues.append("Output MP4 has no audio track.")
    elif mean_volume_db is not None and mean_volume_db <= -55.0:
        issues.append(f"Audio track is effectively silent (mean_volume={mean_volume_db} dB).")
    elif mean_volume_db is not None:
        notes.append(f"Audio loudness verified ({mean_volume_db:.1f} dB).")

    passed = len(issues) == 0
    summary = "QC PASSED: " + " ".join(notes) if passed else "QC FAILED: " + " | ".join(issues)
    return {
        "qc_passed": passed,
        "qc_notes": summary,
        "metrics": {
            "size_bytes": size_bytes,
            "width": width,
            "height": height,
            "duration_sec": info["duration_sec"],
            "mean_volume_db": mean_volume_db,
            "faces_checked": faces_checked,
            "face_violations": face_violations,
            "frame_stats": frame_stats,
        },
    }
