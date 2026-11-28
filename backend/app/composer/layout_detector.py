"""Vision-based 16:9 to 9:16 layout classifier and crop box calculator."""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np


def _even_clamp(val: int, lo: int, hi: int) -> int:
    clamped = max(lo, min(hi, val))
    return clamped & ~1


def _detect_faces_normalized(gray: np.ndarray, cascade: cv2.CascadeClassifier) -> list[tuple[float, float, float, float]]:
    h, w = gray.shape[:2]
    if cascade.empty() or w == 0 or h == 0:
        return []
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    eq = clahe.apply(gray)
    faces = cascade.detectMultiScale(eq, scaleFactor=1.1, minNeighbors=4, minSize=(30, 30))
    return [(x / w, y / h, fw / w, fh / h) for (x, y, fw, fh) in faces]


def _make_corner_cam_box(cx: float, cy: float, w_norm: float, h_norm: float) -> dict[str, float]:
    """Center a 1080x672-proportioned webcam crop box around the detected corner face."""
    box_h = min(0.32, max(0.24, h_norm * 3.8))
    box_w = min(0.34, max(0.22, round(box_h * 0.904, 4)))
    bx = 0.0 if cx < 0.22 else (1.0 - box_w if cx > 0.78 else max(0.0, min(1.0 - box_w, cx - box_w * 0.5)))
    by = max(0.0, min(1.0 - box_h, cy - box_h * 0.50))
    return {"x": round(float(bx), 4), "y": round(float(by), 4), "w": round(float(box_w), 4), "h": round(float(box_h), 4)}


def detect_layout_and_crops(
    video_path: str,
    start_sec: float,
    end_sec: float,
    webcam_roi_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Sample frames across the clip window and classify into a 9:16 layout mode."""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise FileNotFoundError(f"Cannot open video for layout detection: {video_path}")

    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
        src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)

        if webcam_roi_override:
            return {
                "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
                "src_width": src_w,
                "src_height": src_h,
                "facecam_box": webcam_roi_override,
                "gameplay_box": {"x": 0.22, "y": 0.0, "w": 0.56, "h": 1.0},
            }

        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        sample_times = np.linspace(start_sec, max(start_sec + 0.1, end_sec - 0.1), 10)

        all_faces: list[tuple[float, float, float, float]] = []
        corner_faces: list[tuple[float, float, float, float]] = []
        frame_grays: list[np.ndarray] = []

        for t in sample_times:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(t * fps))
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            frame_grays.append(gray)
            for (fx, fy, fw, fh) in _detect_faces_normalized(gray, cascade):
                all_faces.append((fx, fy, fw, fh))
                cx, cy = fx + fw * 0.5, fy + fh * 0.5
                in_corner = (cx < 0.34 or cx > 0.66) and (0.06 <= cy <= 0.58) and (0.0012 <= fw * fh < 0.12)
                if in_corner:
                    corner_faces.append((fx, fy, fw, fh))

        # Check motion difference between top-left/top-right corner and center gameplay region
        center_motion = 0.0
        corner_motion = 0.0
        if len(frame_grays) >= 2:
            diffs = [cv2.absdiff(frame_grays[i], frame_grays[i - 1]) for i in range(1, len(frame_grays))]
            h_g, w_g = frame_grays[0].shape
            center_motion = float(np.mean([d[int(h_g * 0.25):int(h_g * 0.75), int(w_g * 0.25):int(w_g * 0.75)] for d in diffs]))
            corner_motion = float(np.mean([d[:int(h_g * 0.32), :int(w_g * 0.32)] for d in diffs]))

        # Mode 1: Streamer Split-Screen (clustered corner webcam + gameplay)
        if corner_faces:
            best_cluster: list[tuple[float, float, float, float]] = []
            for seed in corner_faces:
                scx, scy = seed[0] + seed[2] * 0.5, seed[1] + seed[3] * 0.5
                cluster = [
                    f for f in corner_faces
                    if abs((f[0] + f[2] * 0.5) - scx) < 0.10 and abs((f[1] + f[3] * 0.5) - scy) < 0.10
                ]
                if len(cluster) > len(best_cluster):
                    best_cluster = cluster
            if len(best_cluster) >= 2 or (len(best_cluster) >= 1 and center_motion > max(6.0, corner_motion * 1.3)):
                avg_fx = sum(f[0] + f[2] * 0.5 for f in best_cluster) / len(best_cluster)
                avg_fy = sum(f[1] + f[3] * 0.5 for f in best_cluster) / len(best_cluster)
                avg_fw = sum(f[2] for f in best_cluster) / len(best_cluster)
                avg_fh = sum(f[3] for f in best_cluster) / len(best_cluster)
                return {
                    "layout_mode": "SPLIT_GAMEPLAY_FACECAM",
                    "src_width": src_w,
                    "src_height": src_h,
                    "facecam_box": _make_corner_cam_box(avg_fx, avg_fy, avg_fw, avg_fh),
                    "gameplay_box": {"x": 0.22, "y": 0.0, "w": 0.56, "h": 1.0},
                }

        # Mode 3: Dual Speaker Split (two horizontally separated persistent speakers)
        if len(all_faces) >= 4:
            xs = [f[0] + f[2] * 0.5 for f in all_faces]
            left_xs = [x for x in xs if x < 0.45]
            right_xs = [x for x in xs if x > 0.55]
            if len(left_xs) >= 2 and len(right_xs) >= 2:
                return {
                    "layout_mode": "DUAL_SPEAKER_VERTICAL_SPLIT",
                    "src_width": src_w,
                    "src_height": src_h,
                    "speaker_a_box": {"x": 0.0, "y": 0.0, "w": 0.5, "h": 1.0},
                    "speaker_b_box": {"x": 0.5, "y": 0.0, "w": 0.5, "h": 1.0},
                }

        # Mode 2: Dynamic Single Speaker Track (smoothed center crop)
        if all_faces:
            center_xs = [f[0] + f[2] * 0.5 for f in all_faces]
            smoothed_x = sum(center_xs) / len(center_xs)
        else:
            smoothed_x = 0.5

        return {
            "layout_mode": "SINGLE_SPEAKER_TRACK",
            "src_width": src_w,
            "src_height": src_h,
            "crop_x_center": round(max(0.18, min(0.82, smoothed_x)), 4),
        }
    finally:
        cap.release()
