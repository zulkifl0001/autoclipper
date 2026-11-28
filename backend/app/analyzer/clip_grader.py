"""Zero-cost LLM multimodal video judge & batch self-improvement report generator."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import socket
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import httpx
import numpy as np

from app.analyzer.viral_director import VIRAL_KEYWORDS, _strip_json_fences
from app.config import settings
from app.db.repositories import list_campaigns, list_clips, update_clip_metadata
from app.manager.clip_qc import _measure_audio_volume

logger = logging.getLogger(__name__)

PILLAR_WEIGHTS: dict[str, float] = {
    "entertainment_value_score": 0.22,
    "hook_velocity_score": 0.20,
    "pacing_cadence_score": 0.16,
    "visual_engagement_score": 0.14,
    "audio_dynamics_score": 0.10,
    "bounty_compliance_score": 0.10,
    "loop_payoff_score": 0.08,
}

VIDEO_CRITIC_SYSTEM_PROMPT = (
    "You are VideoCriticAgent, a ruthless TikTok & YouTube Shorts Entertainment Critic and Visual Quality Judge. "
    "You grade individual streamer clips on genuine entertainment value (humor, shock, GTA 6 chaos, story payoff) "
    "as well as hook speed, pacing, visuals, audio, bounty compliance, and loopability."
)

PIPELINE_STRATEGIST_SYSTEM_PROMPT = (
    "You are PipelineStrategistAgent, an independent Chief Growth Engineer & Autonomous Clipping Systems Architect. "
    "You are a separate agent auditing the clip grades produced by VideoCriticAgent after a multi-hour stream capture run. "
    "Your job is to spot false positives, compare entertainment scores vs technical pacing across streamers, "
    "and write the final engineering tuning report."
)

ENGINE_BY_PROVIDER: dict[str, str] = {
    "GEMINI": "gemini_multimodal_llm_judge",
    "GROQ": "groq_llm_judge",
    "OLLAMA": "ollama_llm_judge",
}


def _safe_json(raw: Any, fallback: Any) -> Any:
    if raw is None:
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return fallback


def _letter_grade(score: int) -> str:
    if score >= 90:
        return "S"
    if score >= 82:
        return "A"
    if score >= 74:
        return "B"
    if score >= 65:
        return "C"
    return "D"


def _clamp_int(val: Any, default: int, lo: int = 1, hi: int = 100) -> int:
    try:
        return max(lo, min(hi, int(round(float(val)))))
    except Exception:
        return default


def _analyze_transcript_metrics(
    words: list[dict[str, Any]],
    raw_start: float,
    raw_end: float,
    duration_sec: float,
    cold_open: dict[str, Any] | None,
) -> dict[str, Any]:
    """Compute speech timing, dead-air percentage, hook speed, and ending payoff metrics."""
    span = max(raw_end - raw_start, duration_sec, 1.0)
    clip_words = [
        w
        for w in words
        if float(w.get("end", 0.0)) >= raw_start - 0.15
        and float(w.get("start", 0.0)) <= raw_end + 0.15
    ]
    if not clip_words and words:
        clip_words = list(words)

    if not clip_words:
        co_txt = str((cold_open or {}).get("text") or "").lower()
        return {
            "word_count": 0,
            "first_word_delay_sec": round(min(span, 3.0), 2),
            "opening_words": 0,
            "wpm": 0.0,
            "max_silence_gap_sec": round(span, 2),
            "dead_air_pct": 100.0,
            "tail_silence_sec": round(min(span, 3.0), 2),
            "final_3s_words": 0,
            "hype_hits": sum(1 for kw in VIRAL_KEYWORDS if kw in co_txt),
            "transcript_text": "",
        }

    first_start = float(clip_words[0].get("start", raw_start))
    first_delay = max(0.0, round(first_start - raw_start, 2))
    if first_delay > span:
        first_delay = 0.0

    rel_words: list[tuple[float, float, str]] = []
    anchor = (
        raw_start
        if float(clip_words[0].get("start", 0.0)) >= raw_start - 0.5
        else float(clip_words[0].get("start", 0.0))
    )
    for w in clip_words:
        s = max(0.0, float(w.get("start", anchor)) - anchor)
        e = max(s + 0.05, float(w.get("end", s + 0.1)) - anchor)
        rel_words.append((s, e, str(w.get("word") or "")))

    effective_span = max(span, rel_words[-1][1], 1.0)
    spoken_total = 0.0
    max_gap = first_delay
    prev_end = rel_words[0][0]
    for s, e, _txt in rel_words:
        gap = max(0.0, s - prev_end)
        if gap > max_gap:
            max_gap = gap
        spoken_total += min(0.85, e - s)
        prev_end = max(prev_end, e)

    tail_silence = max(0.0, round(effective_span - rel_words[-1][1], 2))
    opening_words = sum(1 for s, _e, _txt in rel_words if s <= 3.5)
    final_3s_words = sum(1 for s, _e, _txt in rel_words if s >= max(0.0, effective_span - 3.0))
    dead_air_pct = round(
        max(0.0, min(100.0, (1.0 - min(effective_span, spoken_total * 1.45) / effective_span) * 100.0)),
        1,
    )
    wpm = round((len(rel_words) / effective_span) * 60.0, 1)

    joined_text = " ".join(txt.strip() for _s, _e, txt in rel_words if txt.strip())
    lower_joined = joined_text.lower()
    co_text = str((cold_open or {}).get("text") or "").lower()
    hype_hits = sum(1 for kw in VIRAL_KEYWORDS if kw in lower_joined or kw in co_text)

    return {
        "word_count": len(rel_words),
        "first_word_delay_sec": first_delay,
        "opening_words": opening_words,
        "wpm": wpm,
        "max_silence_gap_sec": round(max_gap, 2),
        "dead_air_pct": dead_air_pct,
        "tail_silence_sec": tail_silence,
        "final_3s_words": final_3s_words,
        "hype_hits": hype_hits,
        "transcript_text": joined_text,
    }


def _analyze_video_frames(mp4_path: Path) -> dict[str, Any]:
    """Sample frames from rendered MP4 using OpenCV to measure motion, sharpness & dual-zone balance."""
    if not mp4_path.exists() or mp4_path.stat().st_size < 4096:
        return {
            "has_video": False,
            "motion_energy": 0.0,
            "top_motion": 0.0,
            "bottom_motion": 0.0,
            "sharpness": 0.0,
            "mean_luma": 0.0,
            "std_luma": 0.0,
        }

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return {
            "has_video": False,
            "motion_energy": 0.0,
            "top_motion": 0.0,
            "bottom_motion": 0.0,
            "sharpness": 0.0,
            "mean_luma": 0.0,
            "std_luma": 0.0,
        }

    motion_vals: list[float] = []
    top_vals: list[float] = []
    bottom_vals: list[float] = []
    sharp_vals: list[float] = []
    luma_means: list[float] = []
    luma_stds: list[float] = []
    prev_small: np.ndarray | None = None

    try:
        total_frames = max(int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0), 1)
        sample_count = 8
        for i in range(sample_count):
            ratio = (i + 0.5) / sample_count
            idx = min(max(int(total_frames * ratio), 0), total_frames - 1)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            luma_means.append(float(np.mean(gray)))
            luma_stds.append(float(np.std(gray)))

            small = cv2.resize(gray, (270, 480))
            sharp_vals.append(float(cv2.Laplacian(small, cv2.CV_64F).var()))

            if prev_small is not None:
                diff = cv2.absdiff(small, prev_small)
                motion_vals.append(float(np.mean(diff)))
                split_y = int(small.shape[0] * 0.4)
                top_vals.append(float(np.mean(diff[:split_y, :])))
                bottom_vals.append(float(np.mean(diff[split_y:, :])))
            prev_small = small
    finally:
        cap.release()

    return {
        "has_video": bool(luma_means),
        "motion_energy": round(float(np.mean(motion_vals)) if motion_vals else 0.0, 2),
        "top_motion": round(float(np.mean(top_vals)) if top_vals else 0.0, 2),
        "bottom_motion": round(float(np.mean(bottom_vals)) if bottom_vals else 0.0, 2),
        "sharpness": round(float(np.mean(sharp_vals)) if sharp_vals else 0.0, 1),
        "mean_luma": round(float(np.mean(luma_means)) if luma_means else 0.0, 1),
        "std_luma": round(float(np.mean(luma_stds)) if luma_stds else 0.0, 1),
    }


def _extract_base64_keyframes(mp4_path: Path, count: int = 3) -> list[str]:
    """Extract 360x640 JPEG keyframes (15%, 50%, 85%) encoded as base64 for multimodal LLM vision."""
    if not mp4_path.exists() or mp4_path.stat().st_size < 4096:
        return []

    cap = cv2.VideoCapture(str(mp4_path))
    if not cap.isOpened():
        return []

    ratios = (0.15, 0.50, 0.85) if count == 3 else tuple((i + 0.5) / count for i in range(count))
    frames_b64: list[str] = []
    try:
        total_frames = max(int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0), 1)
        for ratio in ratios:
            idx = min(max(int(total_frames * ratio), 0), total_frames - 1)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            resized = cv2.resize(frame, (360, 640))
            encoded_ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), 78])
            if encoded_ok:
                frames_b64.append(base64.b64encode(buf.tobytes()).decode("ascii"))
    finally:
        cap.release()
    return frames_b64


def _score_hook_velocity(t_metrics: dict[str, Any], has_cold_open: bool) -> int:
    delay = t_metrics["first_word_delay_sec"]
    delay_score = 45.0 if delay <= 0.4 else max(10.0, 45.0 - (delay - 0.4) * 14.0)
    opening_wps = t_metrics["opening_words"] / 3.5
    wps_score = min(28.0, opening_wps * 12.0)
    co_bonus = 15.0 if has_cold_open else 0.0
    hype_bonus = min(12.0, t_metrics["hype_hits"] * 4.0)
    return int(round(max(20, min(100, delay_score + wps_score + co_bonus + hype_bonus))))


def _score_pacing_cadence(t_metrics: dict[str, Any]) -> int:
    wpm = t_metrics["wpm"]
    if 135.0 <= wpm <= 215.0:
        wpm_score = 48.0
    elif wpm > 0:
        dist = min(abs(wpm - 135.0), abs(wpm - 215.0))
        wpm_score = max(18.0, 48.0 - dist * 0.35)
    else:
        wpm_score = 15.0

    dead_penalty = t_metrics["dead_air_pct"] * 0.55
    gap_penalty = max(0.0, (t_metrics["max_silence_gap_sec"] - 1.5) * 8.0)
    return int(round(max(20, min(100, 52.0 + wpm_score - dead_penalty - gap_penalty))))


def _score_visual_engagement(v_metrics: dict[str, Any], has_mp4: bool) -> int:
    if not has_mp4 or not v_metrics["has_video"]:
        return 60
    motion = v_metrics["motion_energy"]
    motion_score = (
        52.0
        if 6.0 <= motion <= 32.0
        else min(52.0, motion * 6.5 if motion < 6.0 else max(30.0, 52.0 - (motion - 32.0) * 0.5))
    )
    sharp_score = min(26.0, v_metrics["sharpness"] / 12.0)
    contrast_score = min(22.0, v_metrics["std_luma"] * 0.45)
    return int(round(max(25, min(100, motion_score + sharp_score + contrast_score))))


def _score_audio_dynamics(has_audio: bool, mean_db: float | None, has_mp4: bool) -> int:
    if not has_mp4:
        return 70
    if not has_audio or mean_db is None:
        return 35
    if -18.5 <= mean_db <= -9.5:
        return 94
    if -24.0 <= mean_db < -18.5:
        return int(round(76 + (mean_db + 24.0) * 3.0))
    if mean_db < -24.0:
        return max(30, int(round(75 - (-24.0 - mean_db) * 2.5)))
    return max(65, int(round(94 - (mean_db + 9.5) * 3.0)))


def _score_bounty_compliance(
    duration_sec: float,
    copy_meta: dict[str, Any],
    campaign: dict[str, Any] | None,
) -> tuple[int, list[str]]:
    missing: list[str] = []
    score = 55.0
    min_d = float((campaign or {}).get("min_duration_sec") or 18)
    max_d = float((campaign or {}).get("max_duration_sec") or 58)

    if min_d <= duration_sec <= max_d:
        score += 20.0
    elif abs(duration_sec - min_d) <= 4.0:
        score += 10.0
    else:
        missing.append(f"Duration {duration_sec:.1f}s outside campaign target {min_d:.0f}-{max_d:.0f}s")

    if 20.0 <= duration_sec <= 44.0:
        score += 5.0

    clip_tags = {str(t).strip().lower() for t in (copy_meta.get("hashtags") or []) if str(t).strip()}
    req_raw = str((campaign or {}).get("required_tags") or "").strip()
    req_tags = [t.strip() for t in req_raw.split() if t.strip()]
    if req_tags:
        missing_tags = [t for t in req_tags if t.lower() not in clip_tags]
        if not missing_tags:
            score += 15.0
        else:
            score += max(0.0, 15.0 - len(missing_tags) * 5.0)
            missing.append(f"Missing required campaign tags: {' '.join(missing_tags)}")
    else:
        score += 12.0 if clip_tags else 5.0

    banner = str(copy_meta.get("hook_banner_text") or "").strip()
    if 4 <= len(banner) <= 38:
        score += 5.0
    elif len(banner) > 38:
        missing.append("Hook banner text exceeds 38 chars (may wrap on mobile UI)")

    return int(round(max(25, min(100, score)))), missing


def _score_loop_payoff(t_metrics: dict[str, Any]) -> int:
    tail = t_metrics["tail_silence_sec"]
    tail_score = 65.0 if tail <= 0.8 else max(25.0, 65.0 - (tail - 0.8) * 14.0)
    ending_words = min(35.0, t_metrics["final_3s_words"] * 7.0)
    return int(round(max(25, min(100, tail_score + ending_words))))


def _score_entertainment_value(
    t_metrics: dict[str, Any], v_metrics: dict[str, Any], has_cold_open: bool
) -> int:
    """Baseline entertainment estimate combining hype density, cadence energy, motion & climax."""
    hype_pts = min(28.0, t_metrics["hype_hits"] * 7.0)
    speech_energy = 26.0 if t_metrics["wpm"] >= 145.0 else min(24.0, t_metrics["wpm"] * 0.16)
    motion_pts = min(18.0, v_metrics["motion_energy"] * 0.9) if v_metrics["has_video"] else 10.0
    climax_pts = 14.0 if has_cold_open else 4.0
    base = 16.0 if t_metrics["word_count"] >= 5 else 8.0
    return int(round(max(20, min(100, base + hype_pts + speech_energy + motion_pts + climax_pts))))


def _collect_feedback(
    subscores: dict[str, int],
    t_metrics: dict[str, Any],
    v_metrics: dict[str, Any],
    mean_db: float | None,
    compliance_issues: list[str],
) -> tuple[list[str], list[str], list[str]]:
    strengths: list[str] = []
    weaknesses: list[str] = []
    fixes: list[str] = []

    if subscores["entertainment_value_score"] >= 80:
        strengths.append(f"High entertainment punch ({t_metrics['hype_hits']} hype triggers)")
    elif subscores["entertainment_value_score"] < 65:
        weaknesses.append("Low comedic/drama payoff (feels like routine gameplay)")
        fixes.append("Raise score_threshold or filter out low-energy dialogue clips before queue approval.")

    if subscores["hook_velocity_score"] >= 82:
        strengths.append(f"Fast opening hook ({t_metrics['first_word_delay_sec']:.1f}s first-word delay)")
    elif t_metrics["first_word_delay_sec"] > 0.8 or subscores["hook_velocity_score"] < 72:
        weaknesses.append(f"Slow opening hook ({t_metrics['first_word_delay_sec']:.1f}s before first word)")
        fixes.append("Trim leading silence or tighten 3s Cold Open directly onto the scream/punchline.")

    if subscores["pacing_cadence_score"] >= 82:
        strengths.append(f"Strong pacing ({t_metrics['wpm']:.0f} WPM, {t_metrics['dead_air_pct']:.0f}% dead air)")
    else:
        weaknesses.append(
            f"Pacing drag ({t_metrics['dead_air_pct']:.0f}% dead air, max gap {t_metrics['max_silence_gap_sec']:.1f}s)"
        )
        fixes.append("Tighten clip bounds or enable jump-cut silence trimming for pauses > 1.2s.")

    if v_metrics["has_video"]:
        if subscores["visual_engagement_score"] >= 78:
            strengths.append(f"Active visual motion ({v_metrics['motion_energy']:.1f}px delta)")
        else:
            weaknesses.append(f"Low visual motion ({v_metrics['motion_energy']:.1f}px frame delta)")
            fixes.append("Raise chat/audio spike_z_threshold by +0.2 or target high-action chase/cutscene segments.")

    if mean_db is not None:
        if -18.5 <= mean_db <= -9.5:
            strengths.append(f"Punchy loudness ({mean_db:.1f} dB)")
        elif mean_db < -20.0:
            weaknesses.append(f"Quiet mix ({mean_db:.1f} dB vs -14 dB target)")
            fixes.append("Apply +6 dB audio normalization/loudnorm in FFmpeg render pipeline.")

    if not compliance_issues:
        strengths.append("Full bounty tag & duration compliance")
    else:
        weaknesses.extend(compliance_issues)
        fixes.append("Verify hashtags match the campaign brief before approving.")

    if subscores["loop_payoff_score"] < 70 and t_metrics["tail_silence_sec"] > 1.2:
        weaknesses.append(f"Trailing dead air ({t_metrics['tail_silence_sec']:.1f}s after last word)")
        fixes.append("End clip within 0.4s of final punchline to boost TikTok loop rate.")

    return strengths, weaknesses, fixes


def _compute_local_baseline(
    clip: dict[str, Any],
    campaign: dict[str, Any] | None = None,
    extract_keyframes: bool = True,
) -> dict[str, Any]:
    """Extract local Whisper, OpenCV motion/keyframes & FFmpeg audio metrics in a sync worker."""
    words = _safe_json(clip.get("transcript_json"), [])
    copy_meta = _safe_json(clip.get("copy_metadata_json"), {})
    cold_open = _safe_json(clip.get("cold_open_json"), None)
    raw_start = float(clip.get("raw_start_sec") or 0.0)
    raw_end = float(clip.get("raw_end_sec") or clip.get("duration_sec") or 20.0)
    duration_sec = float(clip.get("duration_sec") or max(1.0, raw_end - raw_start))

    t_metrics = _analyze_transcript_metrics(words, raw_start, raw_end, duration_sec, cold_open)

    mp4_raw = clip.get("rendered_mp4_path")
    mp4_path = Path(str(mp4_raw)) if mp4_raw else Path("__nonexistent__.mp4")
    has_mp4 = mp4_path.exists() and mp4_path.is_file()

    v_metrics = _analyze_video_frames(mp4_path)
    keyframes_b64 = (
        _extract_base64_keyframes(mp4_path, count=3)
        if (extract_keyframes and has_mp4 and settings.gemini_api_key)
        else []
    )
    has_audio, mean_db = _measure_audio_volume(str(mp4_path)) if has_mp4 else (True, -14.0)

    bounty_score, compliance_issues = _score_bounty_compliance(duration_sec, copy_meta, campaign)
    subscores = {
        "entertainment_value_score": _score_entertainment_value(t_metrics, v_metrics, bool(cold_open)),
        "hook_velocity_score": _score_hook_velocity(t_metrics, bool(cold_open)),
        "pacing_cadence_score": _score_pacing_cadence(t_metrics),
        "visual_engagement_score": _score_visual_engagement(v_metrics, has_mp4),
        "audio_dynamics_score": _score_audio_dynamics(has_audio, mean_db, has_mp4),
        "bounty_compliance_score": bounty_score,
        "loop_payoff_score": _score_loop_payoff(t_metrics),
    }

    overall = _clamp_int(sum(subscores[k] * w for k, w in PILLAR_WEIGHTS.items()), 65)
    strengths, weaknesses, fixes = _collect_feedback(
        subscores, t_metrics, v_metrics, mean_db, compliance_issues
    )

    telemetry = {
        "duration_sec": round(duration_sec, 2),
        "wpm": t_metrics["wpm"],
        "dead_air_pct": t_metrics["dead_air_pct"],
        "first_word_delay_sec": t_metrics["first_word_delay_sec"],
        "max_silence_gap_sec": t_metrics["max_silence_gap_sec"],
        "tail_silence_sec": t_metrics["tail_silence_sec"],
        "mean_volume_db": mean_db,
        "motion_energy": v_metrics["motion_energy"],
        "sharpness": v_metrics["sharpness"],
    }

    return {
        "overall": overall,
        "letter": _letter_grade(overall),
        "subscores": subscores,
        "telemetry": telemetry,
        "strengths": strengths,
        "weaknesses": weaknesses,
        "fixes": fixes,
        "transcript_text": t_metrics["transcript_text"],
        "cold_open": cold_open,
        "copy_meta": copy_meta,
        "keyframes_b64": keyframes_b64,
    }


_ollama_down_until: float = 0.0


def _is_ollama_port_open(base_url: str) -> bool:
    """Fast 150ms TCP port probe so closed local Ollama never stalls batch grading."""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(base_url)
        host = parsed.hostname or "127.0.0.1"
        if host == "localhost":
            host = "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=0.15):
            return True
    except Exception:
        return False


_unavailable_gemini_models: set[str] = set()


async def _call_gemini_json(
    prompt: str,
    images_b64: list[str] | None = None,
    system_instruction: str | None = None,
    temperature: float = 0.25,
) -> tuple[dict[str, Any] | None, str, int]:
    if not settings.gemini_api_key:
        return None, "NONE", 0

    parts: list[dict[str, Any]] = [{"text": prompt}]
    for b64 in images_b64 or []:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
    payload: dict[str, Any] = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": temperature},
    }
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    models_to_try: list[str] = []
    for candidate_model in (
        settings.gemini_judge_model,
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite",
        settings.gemini_model,
    ):
        if (
            candidate_model
            and candidate_model not in models_to_try
            and candidate_model not in _unavailable_gemini_models
        ):
            models_to_try.append(candidate_model)

    for model_name in models_to_try:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={settings.gemini_api_key}"
        )
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, json=payload)
                if resp.status_code == 404:
                    _unavailable_gemini_models.add(model_name)
                resp.raise_for_status()
                data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_strip_json_fences(text))
            tokens = int(
                (data.get("usageMetadata") or {}).get("totalTokenCount")
                or (len(prompt) // 4 + len(images_b64 or []) * 258 + 180)
            )
            return parsed, "GEMINI", tokens
        except Exception as exc:
            logger.warning("Gemini model %s call failed (%s); trying fallback.", model_name, exc)
    return None, "NONE", 0


async def _call_groq_json(
    prompt: str,
    system_instruction: str | None = None,
    temperature: float = 0.25,
) -> tuple[dict[str, Any] | None, str, int]:
    if not settings.groq_api_key:
        return None, "NONE", 0

    messages: list[dict[str, str]] = []
    if system_instruction:
        messages.append({"role": "system", "content": system_instruction})
    messages.append({"role": "user", "content": prompt})

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {settings.groq_api_key}"}
    payload = {
        "model": settings.groq_model,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "temperature": temperature,
    }
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        text = data["choices"][0]["message"]["content"]
        parsed = json.loads(_strip_json_fences(text))
        tokens = int(
            (data.get("usage") or {}).get("total_tokens")
            or (len(prompt) // 4 + 180)
        )
        return parsed, "GROQ", tokens
    except Exception as exc:
        logger.warning("Groq call failed (%s); trying next provider.", exc)
        return None, "NONE", 0


async def _invoke_llm_json(
    prompt: str,
    images_b64: list[str] | None = None,
    system_instruction: str | None = None,
    prefer_provider: str = "GEMINI",
    temperature: float = 0.25,
) -> tuple[dict[str, Any] | None, str, int]:
    """Call preferred LLM provider (GEMINI/GROQ -> fallback -> Ollama) with agent system prompt."""
    order = ["GROQ", "GEMINI"] if (prefer_provider == "GROQ" and settings.groq_api_key) else ["GEMINI", "GROQ"]
    for provider in order:
        if provider == "GEMINI":
            res = await _call_gemini_json(prompt, images_b64, system_instruction, temperature)
        else:
            res = await _call_groq_json(prompt, system_instruction, temperature)
        if res[0] is not None:
            return res

    global _ollama_down_until
    if time.monotonic() < _ollama_down_until:
        return None, "NONE", 0

    ollama_base = settings.ollama_base_url.rstrip("/").replace("://localhost", "://127.0.0.1")
    if not await asyncio.to_thread(_is_ollama_port_open, ollama_base):
        _ollama_down_until = time.monotonic() + 60.0
        return None, "NONE", 0

    ollama_messages: list[dict[str, str]] = []
    if system_instruction:
        ollama_messages.append({"role": "system", "content": system_instruction})
    ollama_messages.append({"role": "user", "content": prompt})

    ollama_url = f"{ollama_base}/api/chat"
    ollama_payload = {
        "model": settings.ollama_model,
        "messages": ollama_messages,
        "format": "json",
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=1.0, read=25.0, write=10.0, pool=1.0)
        ) as client:
            resp = await client.post(ollama_url, json=ollama_payload)
            resp.raise_for_status()
            data = resp.json()
        text = data["message"]["content"]
        parsed = json.loads(_strip_json_fences(text))
        tokens = int(data.get("eval_count") or (len(prompt) // 4 + 150))
        return parsed, "OLLAMA", tokens
    except Exception:
        _ollama_down_until = time.monotonic() + 60.0
        return None, "NONE", 0


def _is_worth_llm_request(baseline: dict[str, Any]) -> bool:
    """Reject silent/dead-air/AFK clips locally before spending any free-tier LLM API request."""
    tel = baseline.get("telemetry") or {}
    if float(tel.get("wpm") or 0.0) <= 5.0:
        return False
    if float(tel.get("dead_air_pct") or 100.0) >= 92.0:
        return False
    mean_db = tel.get("mean_volume_db")
    if mean_db is not None and float(mean_db) < -38.0:
        return False
    return True


def _normalize_llm_clip_entry(
    raw_entry: dict[str, Any],
    baseline: dict[str, Any],
    provider: str,
    tokens_used: int,
) -> dict[str, Any]:
    raw_subs = raw_entry.get("subscores") if isinstance(raw_entry.get("subscores"), dict) else {}
    subscores = {
        k: _clamp_int(raw_subs.get(k), baseline["subscores"][k])
        for k in PILLAR_WEIGHTS
    }
    overall = _clamp_int(raw_entry.get("overall_grade_score"), baseline["overall"])
    letter = str(raw_entry.get("letter_grade") or _letter_grade(overall)).strip().upper()
    if letter not in {"S", "A", "B", "C", "D"}:
        letter = _letter_grade(overall)
    model_label = settings.gemini_judge_model if provider == "GEMINI" else provider
    return {
        "provider": provider,
        "judge_agent": f"VideoCriticAgent ({model_label})",
        "tokens_used": tokens_used,
        "overall_grade_score": overall,
        "letter_grade": letter,
        "subscores": subscores,
        "llm_verdict": str(raw_entry.get("llm_verdict") or "").strip(),
        "strengths": [str(x) for x in (raw_entry.get("strengths") or baseline["strengths"])][:6],
        "weaknesses": [str(x) for x in (raw_entry.get("weaknesses") or baseline["weaknesses"])][:6],
        "actionable_fixes": [
            str(x) for x in (raw_entry.get("actionable_fixes") or baseline["fixes"])
        ][:6],
    }


async def _call_llm_clip_judge(
    clip: dict[str, Any],
    campaign: dict[str, Any] | None,
    baseline: dict[str, Any],
) -> dict[str, Any] | None:
    """Agent 1 (VideoCriticAgent): Evaluate 1 clip using 3 keyframes, entertainment value & visuals."""
    tel = baseline["telemetry"]
    prompt = (
        "Evaluate this rendered 9:16 gaming/streamer short clip (primarily GTA 6 / Twitch/YouTube).\n"
        "Inspect any attached rendered keyframes (start 15%, middle 50%, end 85% showing facecam crop, "
        "gameplay, hook banner, and kinetic captions) alongside the transcript and measured audio/motion telemetry.\n"
        "Score genuine entertainment value (comedy, shock, GTA 6 chaos, chat reaction, rewatchability) rigorously.\n\n"
        f"Campaign Name: {(campaign or {}).get('name', 'Unknown')}\n"
        f"Campaign Duration Target: {(campaign or {}).get('min_duration_sec', 18)}s - "
        f"{(campaign or {}).get('max_duration_sec', 55)}s | Required Tags: {(campaign or {}).get('required_tags', '')}\n"
        f"Clip Title: {clip.get('title', '')} | Layout: {clip.get('layout_mode', '')}\n"
        f"3s Cold Open Text: {json.dumps(baseline['cold_open'], ensure_ascii=False)}\n"
        f"Post Copy & Tags: {json.dumps(baseline['copy_meta'], ensure_ascii=False)}\n"
        f"Measured Audio/Visual Telemetry: {json.dumps(tel)}\n"
        f"Transcript: {baseline['transcript_text'] or '[NO SPEECH DETECTED]'}\n"
        f"Baseline Subscores: {json.dumps(baseline['subscores'])}\n\n"
        "Return ONLY valid JSON with exact keys:\n"
        "overall_grade_score (int 1-100),\n"
        "letter_grade ('S'|'A'|'B'|'C'|'D'),\n"
        "subscores ({entertainment_value_score, hook_velocity_score, pacing_cadence_score, visual_engagement_score, "
        "audio_dynamics_score, bounty_compliance_score, loop_payoff_score}, each int 1-100),\n"
        "llm_verdict (2-3 crisp sentences judging entertainment value, hook punch, framing/captions, and viral odds),\n"
        "strengths (list of short bullet strings),\n"
        "weaknesses (list of short bullet strings),\n"
        "actionable_fixes (list of concrete edits or clipping pipeline fixes)."
    )
    parsed, provider, tokens = await _invoke_llm_json(
        prompt,
        images_b64=baseline["keyframes_b64"],
        system_instruction=VIDEO_CRITIC_SYSTEM_PROMPT,
        prefer_provider="GEMINI",
        temperature=0.25,
    )
    if not isinstance(parsed, dict):
        return None
    return _normalize_llm_clip_entry(parsed, baseline, provider, tokens)


async def _call_llm_batch_clip_judge(
    items: list[dict[str, Any]],
) -> tuple[dict[int, dict[str, Any]], int]:
    """Agent 1 Batch Mode: Judge up to 8 valid clips in ONE single LLM API request."""
    batch = items[:8]
    if not batch:
        return {}, 0

    clip_summaries: list[dict[str, Any]] = []
    batch_images: list[str] = []
    for item in batch:
        clip = item["clip"]
        camp = item.get("campaign") or {}
        base = item["baseline"]
        kfs = base.get("keyframes_b64") or []
        has_img = bool(kfs)
        if kfs:
            batch_images.append(kfs[len(kfs) // 2])
        clip_summaries.append(
            {
                "clip_id": int(clip["id"]),
                "title": str(clip.get("title") or ""),
                "campaign_name": str(camp.get("name") or "Unknown"),
                "target_duration": f"{camp.get('min_duration_sec', 18)}-{camp.get('max_duration_sec', 55)}s",
                "required_tags": str(camp.get("required_tags") or ""),
                "cold_open": base["cold_open"],
                "hashtags": (base["copy_meta"] or {}).get("hashtags") or [],
                "telemetry": base["telemetry"],
                "transcript": base["transcript_text"][:500] or "[NO SPEECH]",
                "baseline_subscores": base["subscores"],
                "has_attached_mid_keyframe": has_img,
            }
        )

    prompt = (
        "Evaluate EVERY clip in this batch in one pass. Middle keyframes are attached in order "
        "for clips marked has_attached_mid_keyframe=true.\n"
        "Score entertainment_value_score rigorously based on humor, shock, GTA 6 drama, and hook impact.\n\n"
        f"Clip Batch JSON:\n{json.dumps(clip_summaries, ensure_ascii=False)}\n\n"
        "Return ONLY valid JSON with key clip_grades (list of objects, one per clip_id in the batch):\n"
        "clip_id (int), overall_grade_score (int 1-100), letter_grade ('S'|'A'|'B'|'C'|'D'), "
        "subscores ({entertainment_value_score, hook_velocity_score, pacing_cadence_score, visual_engagement_score, "
        "audio_dynamics_score, bounty_compliance_score, loop_payoff_score}), "
        "llm_verdict (1-2 crisp sentences), strengths (list[str]), weaknesses (list[str]), actionable_fixes (list[str])."
    )
    parsed, provider, tokens = await _invoke_llm_json(
        prompt,
        images_b64=batch_images,
        system_instruction=VIDEO_CRITIC_SYSTEM_PROMPT,
        prefer_provider="GEMINI",
        temperature=0.25,
    )
    if not isinstance(parsed, dict):
        return {}, 0

    raw_list = parsed.get("clip_grades")
    if not isinstance(raw_list, list):
        return {}, tokens

    by_id = {int(it["clip"]["id"]): it["baseline"] for it in batch}
    per_clip_tokens = max(1, tokens // max(1, len(batch)))
    out: dict[int, dict[str, Any]] = {}
    for entry in raw_list:
        if not isinstance(entry, dict) or "clip_id" not in entry:
            continue
        try:
            cid = int(entry["clip_id"])
        except (TypeError, ValueError):
            continue
        if cid in by_id:
            out[cid] = _normalize_llm_clip_entry(entry, by_id[cid], provider, per_clip_tokens)
    return out, tokens


async def _call_llm_batch_report_writer(summary_payload: dict[str, Any]) -> dict[str, Any] | None:
    """Agent 2 (PipelineStrategistAgent): Independent audit of VideoCriticAgent's batch grades."""
    prompt = (
        "Review this batch of rendered clips judged by VideoCriticAgent after an AutoClipper run "
        "for GTA 6 / Streamer Whop Content Rewards campaigns.\n"
        "Compare entertainment_value_score vs technical pacing across clips, identify false positives, "
        "and recommend exact configuration/code threshold adjustments.\n\n"
        f"Batch Summary JSON:\n{json.dumps(summary_payload, ensure_ascii=False)}\n\n"
        "Return ONLY valid JSON with keys:\n"
        "llm_executive_summary (2 concise paragraphs summarizing overall clip quality, entertainment vs hook performance, which streamer/style works best, and main retention leaks),\n"
        "top_weaknesses (list of 3-5 recurring clip problems across the batch),\n"
        "system_tuning_recommendations (list of 3-5 objects, each with exact string keys: "
        "parameter, current_behavior, recommended_change, reason)."
    )
    parsed, provider, tokens = await _invoke_llm_json(
        prompt,
        images_b64=None,
        system_instruction=PIPELINE_STRATEGIST_SYSTEM_PROMPT,
        prefer_provider="GROQ",
        temperature=0.35,
    )
    if not isinstance(parsed, dict):
        return None

    raw_recs = parsed.get("system_tuning_recommendations")
    clean_recs: list[dict[str, str]] = []
    if isinstance(raw_recs, list):
        for r in raw_recs[:6]:
            if isinstance(r, dict) and r.get("parameter") and r.get("recommended_change"):
                clean_recs.append(
                    {
                        "parameter": str(r["parameter"]),
                        "current_behavior": str(r.get("current_behavior") or ""),
                        "recommended_change": str(r["recommended_change"]),
                        "reason": str(r.get("reason") or ""),
                    }
                )

    return {
        "provider": provider,
        "report_agent": f"PipelineStrategistAgent ({provider})",
        "tokens_used": tokens,
        "llm_executive_summary": str(parsed.get("llm_executive_summary") or "").strip(),
        "top_weaknesses": [str(x) for x in (parsed.get("top_weaknesses") or [])][:6],
        "system_tuning_recommendations": clean_recs,
    }


def _assemble_final_grade(
    baseline: dict[str, Any], llm_result: dict[str, Any] | None
) -> dict[str, Any]:
    if llm_result:
        provider = llm_result["provider"]
        engine = ENGINE_BY_PROVIDER.get(provider, "llm_clip_judge")
        verdict = llm_result["llm_verdict"] or (
            f"Judged {llm_result['letter_grade']} ({llm_result['overall_grade_score']}/100) by {provider}."
        )
        return {
            "engine": engine,
            "judge_agent": llm_result["judge_agent"],
            "llm_powered": True,
            "llm_provider": provider,
            "token_cost_usd": 0.0,
            "tokens_used": llm_result["tokens_used"],
            "overall_grade_score": llm_result["overall_grade_score"],
            "letter_grade": llm_result["letter_grade"],
            "subscores": llm_result["subscores"],
            "telemetry": baseline["telemetry"],
            "llm_verdict": verdict,
            "strengths": llm_result["strengths"],
            "weaknesses": llm_result["weaknesses"],
            "actionable_fixes": llm_result["actionable_fixes"],
            "graded_at": datetime.now(timezone.utc).isoformat(),
        }

    top_issue = baseline["weaknesses"][0] if baseline["weaknesses"] else "Solid hook and pacing metrics"
    return {
        "engine": "local_multimodal_fallback",
        "judge_agent": "VideoCriticAgent (local_fallback)",
        "llm_powered": False,
        "llm_provider": "NONE",
        "token_cost_usd": 0.0,
        "tokens_used": 0,
        "overall_grade_score": baseline["overall"],
        "letter_grade": baseline["letter"],
        "subscores": baseline["subscores"],
        "telemetry": baseline["telemetry"],
        "llm_verdict": (
            f"Local fallback scored {baseline['letter']} ({baseline['overall']}/100): {top_issue}. "
            "Add a free GEMINI_API_KEY or GROQ_API_KEY in Clip Studio to activate full LLM video judging."
        ),
        "strengths": baseline["strengths"],
        "weaknesses": baseline["weaknesses"],
        "actionable_fixes": baseline["fixes"],
        "graded_at": datetime.now(timezone.utc).isoformat(),
    }


async def grade_rendered_clip_async(
    clip: dict[str, Any], campaign: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Grade one rendered clip using the free-tier multimodal LLM judge (with local fallback)."""
    baseline = await asyncio.to_thread(_compute_local_baseline, clip, campaign)
    llm_result = await _call_llm_clip_judge(clip, campaign, baseline)
    return _assemble_final_grade(baseline, llm_result)


def grade_rendered_clip(
    clip: dict[str, Any], campaign: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Synchronous wrapper around local multimodal baseline for direct non-async callers."""
    baseline = _compute_local_baseline(clip, campaign, extract_keyframes=False)
    return _assemble_final_grade(baseline, None)


def _reconstruct_baseline_from_cached_grade(
    clip: dict[str, Any],
    existing_grade: dict[str, Any],
    campaign: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rebuild baseline from cached telemetry/subscores without re-running FFmpeg or 8-frame OpenCV."""
    words = _safe_json(clip.get("transcript_json"), [])
    copy_meta = _safe_json(clip.get("copy_metadata_json"), {})
    cold_open = _safe_json(clip.get("cold_open_json"), None)
    tel = dict(existing_grade.get("telemetry") or {})
    raw_start = float(clip.get("raw_start_sec") or 0.0)
    raw_end = float(clip.get("raw_end_sec") or clip.get("duration_sec") or 20.0)
    duration_sec = float(tel.get("duration_sec") or clip.get("duration_sec") or max(1.0, raw_end - raw_start))

    t_metrics = _analyze_transcript_metrics(words, raw_start, raw_end, duration_sec, cold_open)
    has_mp4 = bool(clip.get("rendered_mp4_path"))
    motion_val = float(tel.get("motion_energy") or 0.0)
    sharp_val = float(tel.get("sharpness") or 0.0)
    v_metrics = {
        "has_video": bool(has_mp4 and (motion_val > 0.0 or sharp_val > 0.0)),
        "motion_energy": motion_val,
        "top_motion": motion_val,
        "bottom_motion": motion_val,
        "sharpness": sharp_val,
        "mean_luma": 120.0,
        "std_luma": 40.0,
    }
    mean_db = tel.get("mean_volume_db")
    cached_subs = dict(existing_grade.get("subscores") or {})
    bounty_score, compliance_issues = _score_bounty_compliance(duration_sec, copy_meta, campaign)

    if all(k in cached_subs for k in PILLAR_WEIGHTS):
        subscores = {k: _clamp_int(cached_subs[k], 65) for k in PILLAR_WEIGHTS}
    else:
        has_audio = mean_db is not None or not has_mp4
        subscores = {
            "entertainment_value_score": _clamp_int(
                cached_subs.get("entertainment_value_score"),
                _score_entertainment_value(t_metrics, v_metrics, bool(cold_open)),
            ),
            "hook_velocity_score": _clamp_int(
                cached_subs.get("hook_velocity_score"),
                _score_hook_velocity(t_metrics, bool(cold_open)),
            ),
            "pacing_cadence_score": _clamp_int(
                cached_subs.get("pacing_cadence_score"),
                _score_pacing_cadence(t_metrics),
            ),
            "visual_engagement_score": _clamp_int(
                cached_subs.get("visual_engagement_score"),
                _score_visual_engagement(v_metrics, has_mp4),
            ),
            "audio_dynamics_score": _clamp_int(
                cached_subs.get("audio_dynamics_score"),
                _score_audio_dynamics(has_audio, mean_db, has_mp4),
            ),
            "bounty_compliance_score": _clamp_int(
                cached_subs.get("bounty_compliance_score"),
                bounty_score,
            ),
            "loop_payoff_score": _clamp_int(
                cached_subs.get("loop_payoff_score"),
                _score_loop_payoff(t_metrics),
            ),
        }

    overall = _clamp_int(sum(subscores[k] * w for k, w in PILLAR_WEIGHTS.items()), 65)
    strengths, weaknesses, fixes = _collect_feedback(
        subscores, t_metrics, v_metrics, mean_db, compliance_issues
    )
    return {
        "overall": overall,
        "letter": _letter_grade(overall),
        "subscores": subscores,
        "telemetry": {
            "duration_sec": round(duration_sec, 2),
            "wpm": float(tel.get("wpm") if tel.get("wpm") is not None else t_metrics["wpm"]),
            "dead_air_pct": float(tel.get("dead_air_pct") if tel.get("dead_air_pct") is not None else t_metrics["dead_air_pct"]),
            "first_word_delay_sec": float(tel.get("first_word_delay_sec") if tel.get("first_word_delay_sec") is not None else t_metrics["first_word_delay_sec"]),
            "max_silence_gap_sec": float(tel.get("max_silence_gap_sec") if tel.get("max_silence_gap_sec") is not None else t_metrics["max_silence_gap_sec"]),
            "tail_silence_sec": float(tel.get("tail_silence_sec") if tel.get("tail_silence_sec") is not None else t_metrics["tail_silence_sec"]),
            "mean_volume_db": mean_db,
            "motion_energy": v_metrics["motion_energy"],
            "sharpness": v_metrics["sharpness"],
        },
        "strengths": list(existing_grade.get("strengths") or strengths),
        "weaknesses": list(existing_grade.get("weaknesses") or weaknesses),
        "fixes": list(existing_grade.get("actionable_fixes") or fixes),
        "transcript_text": t_metrics["transcript_text"],
        "cold_open": cold_open,
        "copy_meta": copy_meta,
        "keyframes_b64": [],
    }


def _build_system_tuning_recommendations(
    avg_subscores: dict[str, float],
    avg_tel: dict[str, Any],
) -> list[dict[str, str]]:
    recs: list[dict[str, str]] = []
    if avg_tel.get("avg_first_word_delay_sec", 0.0) > 0.7 or avg_subscores.get("hook_velocity_score", 100.0) < 76.0:
        recs.append(
            {
                "parameter": "clip_start & Cold Open offset",
                "current_behavior": f"Avg {avg_tel.get('avg_first_word_delay_sec', 0.0):.2f}s delay before first spoken word.",
                "recommended_change": "Snap clip_start to first_word_start - 0.10s and always enable 3s Cold Open.",
                "reason": "TikTok scroll drop-off happens in the first 1.5 seconds if silence precedes speech.",
            }
        )
    if avg_tel.get("avg_dead_air_pct", 0.0) > 35.0 or avg_subscores.get("pacing_cadence_score", 100.0) < 76.0:
        recs.append(
            {
                "parameter": "score_threshold & pause trimming",
                "current_behavior": f"Fleet dead air averages {avg_tel.get('avg_dead_air_pct', 0.0):.1f}%.",
                "recommended_change": "Raise campaign score_threshold by +4 or clamp max_duration_sec to 38s.",
                "reason": "Shorter, higher-density GTA 6 reaction clips retain higher completion rates.",
            }
        )
    if avg_tel.get("avg_mean_volume_db") is not None and float(avg_tel["avg_mean_volume_db"]) < -19.5:
        recs.append(
            {
                "parameter": "FFmpeg audio loudnorm",
                "current_behavior": f"Average clip loudness is {float(avg_tel['avg_mean_volume_db']):.1f} dB.",
                "recommended_change": "Normalize rendered audio toward -14 dB LUFS in nvenc_pipeline.py.",
                "reason": "Quiet stream clips sound flat next to normalized TikTok FYP feeds.",
            }
        )
    if avg_subscores.get("visual_engagement_score", 100.0) < 74.0:
        recs.append(
            {
                "parameter": "spike_z_threshold",
                "current_behavior": f"Mean frame motion delta is {avg_tel.get('avg_motion_energy', 0.0):.2f}.",
                "recommended_change": "Raise Live Radar spike_z_threshold by +0.2 on Tier 1 sources to skip static menu screens.",
                "reason": "Higher Z-score gates filter out slow inventory/loading screen banter.",
            }
        )
    if avg_subscores.get("bounty_compliance_score", 100.0) < 82.0:
        recs.append(
            {
                "parameter": "required_tags & hook_banner_text",
                "current_behavior": "Some clips are missing campaign-specific tags or exceed ideal banner length.",
                "recommended_change": "Keep hook banners <= 35 chars and verify campaign #tags before Publish.",
                "reason": "Protects Content Rewards payout eligibility against missing tag disqualifications.",
            }
        )
    if not recs:
        recs.append(
            {
                "parameter": "Pipeline Calibration Healthy",
                "current_behavior": "All 7 multimodal pillars meet or exceed target thresholds.",
                "recommended_change": "Keep current spike thresholds and review top S/A clips after 24h TikTok analytics sync.",
                "reason": "No structural bottlenecks detected in entertainment punch, hook speed, pacing, motion, or audio levels.",
            }
        )
    return recs


def _render_markdown_report(report: dict[str, Any]) -> str:
    tel = report["avg_telemetry"]
    subs = report["avg_subscores"]
    judge_badge = (
        f"VideoCriticAgent (`{report['llm_provider']}`)"
        if report.get("llm_powered")
        else "`local_multimodal_fallback` (no API key set yet)"
    )
    report_badge = report.get("report_agent") or "PipelineStrategistAgent (local_fallback)"
    lines = [
        "# AutoClipper LLM Clip Judge & Self-Improvement Report",
        "",
        f"- **Generated:** {report['generated_at']}",
        f"- **Per-Clip Judge:** {judge_badge} | **Report Architect:** `{report_badge}`",
        f"- **API Requests Used:** {report.get('api_requests_used', 0)} request(s) ($0.00 Quota-Saver Batch Mode, {report.get('tokens_used', 0)} free-tier tokens)",
        f"- **Clips Graded:** {report['total_graded']} | **Fleet Avg Score:** {report['avg_overall_score']}/100 ({_letter_grade(int(round(report['avg_overall_score'])))})",
        f"- **Letter Distribution:** `S={report['letter_counts']['S']}` · `A={report['letter_counts']['A']}` · `B={report['letter_counts']['B']}` · `C={report['letter_counts']['C']}` · `D={report['letter_counts']['D']}`",
        "",
    ]
    if report.get("llm_executive_summary"):
        lines.extend(
            [
                f"## Executive Verdict ({report_badge})",
                "",
                report["llm_executive_summary"],
                "",
            ]
        )

    lines.extend(
        [
            "## Fleet Averages (7 Pillars & Telemetry)",
            "",
            f"- **Entertainment Value:** {subs.get('entertainment_value_score', 0):.1f}/100",
            f"- **Hook Velocity:** {subs.get('hook_velocity_score', 0):.1f}/100 (Avg 1st-word delay: `{tel.get('avg_first_word_delay_sec', 0.0):.2f}s`)",
            f"- **Pacing & Cadence:** {subs.get('pacing_cadence_score', 0):.1f}/100 (Avg WPM: `{tel.get('avg_wpm', 0.0):.1f}`, Dead Air: `{tel.get('avg_dead_air_pct', 0.0):.1f}%`)",
            f"- **Visual Engagement:** {subs.get('visual_engagement_score', 0):.1f}/100 (Motion delta: `{tel.get('avg_motion_energy', 0.0):.2f}`)",
            f"- **Audio Dynamics:** {subs.get('audio_dynamics_score', 0):.1f}/100 (Mean loudness: `{tel.get('avg_mean_volume_db')}` dB)",
            f"- **Bounty Compliance:** {subs.get('bounty_compliance_score', 0):.1f}/100",
            f"- **Loop & Payoff:** {subs.get('loop_payoff_score', 0):.1f}/100",
            "",
            "## Recommended System Tweaks After Run",
            "",
        ]
    )
    for rec in report["system_tuning_recommendations"]:
        lines.append(f"### `{rec['parameter']}`")
        if rec.get("current_behavior"):
            lines.append(f"- **Observed:** {rec['current_behavior']}")
        lines.append(f"- **Change:** {rec['recommended_change']}")
        if rec.get("reason"):
            lines.append(f"- **Why:** {rec['reason']}")
        lines.append("")

    if report["top_weaknesses"]:
        lines.append("## Most Frequent Clip Weaknesses")
        lines.append("")
        for w in report["top_weaknesses"]:
            lines.append(f"- {w}")
        lines.append("")

    lines.append("## Per-Clip Scorecard")
    lines.append("")
    lines.append("| ID | Title | Grade | Score | Ent. | WPM | Dead Air | Judge Verdict / Top Fix |")
    lines.append("|---:|---|---|---:|---:|---:|---:|---|")
    for item in report["per_clip_grades"]:
        ent_s = item["subscores"].get("entertainment_value_score", 0)
        note = item.get("llm_verdict") or (item["actionable_fixes"][0] if item["actionable_fixes"] else "Ready to post")
        note = note.replace("\n", " ")[:100]
        lines.append(
            f"| {item['clip_id']} | {item['title'][:36]} | **{item['letter_grade']}** | {item['overall_grade_score']} | {ent_s} | {item['telemetry']['wpm']:.0f} | {item['telemetry']['dead_air_pct']:.0f}% | {note} |"
        )
    lines.append("")
    return "\n".join(lines)


async def generate_batch_improvement_report(
    db_path: Path | None = None,
    write_markdown: bool = True,
    refresh_all: bool = False,
) -> dict[str, Any]:
    """Grade clips with Agent 1 (VideoCriticAgent) & write final report via Agent 2 (PipelineStrategistAgent)."""
    clips = await list_clips(db_path=db_path)
    campaigns = {int(c["id"]): c for c in await list_campaigns(db_path=db_path)}
    llm_keys_available = bool(settings.gemini_api_key or settings.groq_api_key)

    per_clip_grades: list[dict[str, Any]] = []
    letter_counts: dict[str, int] = {"S": 0, "A": 0, "B": 0, "C": 0, "D": 0}
    weakness_counter: Counter[str] = Counter()
    total_tokens = 0
    clip_providers: list[str] = []

    api_requests_used = 0
    allow_llm_calls = bool(refresh_all or not settings.llm_quota_saver_mode)
    sem = asyncio.Semaphore(4)
    pending_baselines: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], bool, dict[str, Any] | None]] = []
    computed_baselines: dict[
        int, tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], bool, dict[str, Any] | None]
    ] = {}
    resolved_grades: dict[int, dict[str, Any]] = {}

    for clip in clips:
        breakdown = _safe_json(clip.get("score_breakdown_json"), {})
        if not isinstance(breakdown, dict):
            breakdown = {}
        existing_grade = breakdown.get("grader")
        has_mp4 = bool(clip.get("rendered_mp4_path"))
        missing_ent = (
            isinstance(existing_grade, dict)
            and "entertainment_value_score" not in (existing_grade.get("subscores") or {})
        )
        old_tel = existing_grade.get("telemetry") if isinstance(existing_grade, dict) else {}
        existing_worth_llm = isinstance(old_tel, dict) and _is_worth_llm_request({"telemetry": old_tel})
        needs_upgrade = (
            isinstance(existing_grade, dict)
            and (
                (
                    allow_llm_calls
                    and llm_keys_available
                    and has_mp4
                    and existing_worth_llm
                    and not existing_grade.get("llm_powered")
                )
                or missing_ent
            )
        )
        if isinstance(existing_grade, dict) and not refresh_all and not needs_upgrade:
            resolved_grades[int(clip["id"])] = existing_grade
        else:
            camp = campaigns.get(int(clip["campaign_id"])) or {}
            pending_baselines.append(
                (clip, breakdown, camp, has_mp4, existing_grade if isinstance(existing_grade, dict) else None)
            )

    async def _compute_one(
        clip: dict[str, Any],
        breakdown: dict[str, Any],
        camp: dict[str, Any],
        has_mp4: bool,
        existing_grade: dict[str, Any] | None,
    ) -> tuple[int, dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], bool, dict[str, Any] | None]:
        old_tel = existing_grade.get("telemetry") if isinstance(existing_grade, dict) else None
        if isinstance(old_tel, dict) and "wpm" in old_tel and "dead_air_pct" in old_tel:
            baseline = _reconstruct_baseline_from_cached_grade(clip, existing_grade, camp or None)
        else:
            async with sem:
                baseline = await asyncio.to_thread(_compute_local_baseline, clip, camp or None, False)
        worth_llm = has_mp4 and _is_worth_llm_request(baseline)
        return int(clip["id"]), clip, breakdown, camp, baseline, worth_llm, existing_grade

    if pending_baselines:
        computed = await asyncio.gather(
            *(_compute_one(c, b, m, h, eg) for c, b, m, h, eg in pending_baselines)
        )
        eligible_candidates: list[tuple[tuple[int, int, int], dict[str, Any]]] = []
        for cid, clip, breakdown, camp, baseline, worth_llm, existing_grade in computed:
            computed_baselines[cid] = (clip, breakdown, camp, baseline, worth_llm, existing_grade)
            if allow_llm_calls and llm_keys_available and worth_llm:
                prev_llm = 1 if (isinstance(existing_grade, dict) and existing_grade.get("llm_powered")) else 0
                sort_key = (prev_llm, -int(baseline["overall"]), -cid)
                eligible_candidates.append(
                    (sort_key, {"clip": clip, "campaign": camp or None, "baseline": baseline})
                )

        eligible_candidates.sort(key=lambda pair: pair[0])
        eligible_batch = [item for _, item in eligible_candidates[:8]]
        if eligible_batch:
            kf_count = 3 if len(eligible_batch) == 1 else 1
            for entry in eligible_batch:
                mp4_raw = entry["clip"].get("rendered_mp4_path")
                mp4_path = Path(str(mp4_raw)) if mp4_raw else Path("__nonexistent__.mp4")
                if mp4_path.is_file():
                    entry["baseline"]["keyframes_b64"] = await asyncio.to_thread(
                        _extract_base64_keyframes, mp4_path, kf_count
                    )

        batch_llm_results: dict[int, dict[str, Any]] = {}
        if eligible_batch:
            if len(eligible_batch) == 1:
                one = eligible_batch[0]
                res_one = await _call_llm_clip_judge(one["clip"], one["campaign"], one["baseline"])
                if res_one:
                    batch_llm_results[int(one["clip"]["id"])] = res_one
                    api_requests_used += 1
            else:
                batch_llm_results, _batch_tokens = await _call_llm_batch_clip_judge(eligible_batch)
                if batch_llm_results:
                    api_requests_used += 1

        for cid, (_clip, breakdown, _camp, baseline, worth_llm, existing_grade) in computed_baselines.items():
            llm_res = batch_llm_results.get(cid)
            if (
                llm_res is None
                and isinstance(existing_grade, dict)
                and existing_grade.get("llm_powered")
                and all(k in (existing_grade.get("subscores") or {}) for k in PILLAR_WEIGHTS)
            ):
                final_grade = existing_grade
            else:
                final_grade = _assemble_final_grade(baseline, llm_res)
                if llm_res is None and allow_llm_calls and llm_keys_available and not worth_llm:
                    final_grade["llm_verdict"] = (
                        f"Filtered locally ({final_grade['letter_grade']}, {final_grade['overall_grade_score']}/100): "
                        "silent/dead-air clip skipped before LLM call to save API quota."
                    )
                elif llm_res is None and not allow_llm_calls and worth_llm:
                    final_grade["llm_verdict"] = (
                        f"Cached locally ({final_grade['letter_grade']}, {final_grade['overall_grade_score']}/100): "
                        "click 'Grade All Clips & Build Report' when ready for batch LLM judging."
                    )
            breakdown["grader"] = final_grade
            resolved_grades[cid] = final_grade
            await update_clip_metadata(cid, {"score_breakdown_json": breakdown}, db_path=db_path)

    for clip in clips:
        grade = resolved_grades[int(clip["id"])]

        total_tokens += int(grade.get("tokens_used") or 0)
        if grade.get("llm_powered") and grade.get("llm_provider"):
            clip_providers.append(str(grade["llm_provider"]))

        letter = str(grade.get("letter_grade") or "C")
        letter_counts[letter] = letter_counts.get(letter, 0) + 1
        for w in grade.get("weaknesses") or []:
            weakness_counter[str(w)] += 1

        words = _safe_json(clip.get("transcript_json"), [])
        transcript_excerpt = " ".join(str(w.get("word") or "").strip() for w in words[:45])
        per_clip_grades.append(
            {
                "clip_id": int(clip["id"]),
                "title": str(clip["title"]),
                "status": str(clip["status"]),
                "campaign_id": int(clip["campaign_id"]),
                "overall_grade_score": int(grade["overall_grade_score"]),
                "letter_grade": letter,
                "judge_agent": str(grade.get("judge_agent") or "VideoCriticAgent"),
                "llm_powered": bool(grade.get("llm_powered")),
                "llm_verdict": str(grade.get("llm_verdict") or ""),
                "subscores": grade["subscores"],
                "telemetry": grade["telemetry"],
                "strengths": grade["strengths"],
                "weaknesses": grade["weaknesses"],
                "actionable_fixes": grade["actionable_fixes"],
                "transcript_excerpt": transcript_excerpt,
            }
        )

    total = len(per_clip_grades)
    llm_powered_report = False
    llm_provider = clip_providers[0] if clip_providers else "NONE"
    report_agent = "PipelineStrategistAgent (local_fallback)"
    llm_summary = ""

    if total > 0:
        avg_overall = round(sum(x["overall_grade_score"] for x in per_clip_grades) / total, 1)
        avg_subscores = {
            k: round(sum(x["subscores"].get(k, 65) for x in per_clip_grades) / total, 1)
            for k in PILLAR_WEIGHTS
        }
        dbs = [x["telemetry"]["mean_volume_db"] for x in per_clip_grades if x["telemetry"]["mean_volume_db"] is not None]
        avg_tel = {
            "avg_wpm": round(sum(x["telemetry"]["wpm"] for x in per_clip_grades) / total, 1),
            "avg_dead_air_pct": round(sum(x["telemetry"]["dead_air_pct"] for x in per_clip_grades) / total, 1),
            "avg_first_word_delay_sec": round(sum(x["telemetry"]["first_word_delay_sec"] for x in per_clip_grades) / total, 2),
            "avg_mean_volume_db": round(sum(dbs) / len(dbs), 1) if dbs else None,
            "avg_motion_energy": round(sum(x["telemetry"]["motion_energy"] for x in per_clip_grades) / total, 2),
            "avg_duration_sec": round(sum(x["telemetry"]["duration_sec"] for x in per_clip_grades) / total, 1),
        }
        top_weaknesses = [f"{msg} ({cnt}x)" for msg, cnt in weakness_counter.most_common(5)]
        recs = _build_system_tuning_recommendations(avg_subscores, avg_tel)

        summary_payload = {
            "total_graded": total,
            "avg_overall_score": avg_overall,
            "letter_counts": letter_counts,
            "avg_subscores": avg_subscores,
            "avg_telemetry": avg_tel,
            "clips": [
                {
                    "clip_id": x["clip_id"],
                    "title": x["title"],
                    "score": x["overall_grade_score"],
                    "entertainment_score": x["subscores"].get("entertainment_value_score", 65),
                    "grade": x["letter_grade"],
                    "judge_agent": x["judge_agent"],
                    "verdict": x["llm_verdict"],
                    "weaknesses": x["weaknesses"],
                    "telemetry": x["telemetry"],
                    "transcript_excerpt": x["transcript_excerpt"],
                }
                for x in per_clip_grades[:20]
            ],
        }
        reports_dir = settings.data_dir / "reports"
        cache_path = reports_dir / "clip_grader_report_cache.json"
        db_key = str(db_path or getattr(settings, "db_path", settings.data_dir / "autoclipper.db"))

        llm_report = await _call_llm_batch_report_writer(summary_payload) if allow_llm_calls else None
        if llm_report:
            api_requests_used += 1
            llm_powered_report = True
            llm_provider = llm_report["provider"]
            report_agent = llm_report["report_agent"]
            total_tokens += int(llm_report.get("tokens_used") or 0)
            if llm_report["llm_executive_summary"]:
                llm_summary = llm_report["llm_executive_summary"]
            if llm_report["top_weaknesses"]:
                top_weaknesses = llm_report["top_weaknesses"]
            if llm_report["system_tuning_recommendations"]:
                recs = llm_report["system_tuning_recommendations"]
            try:
                reports_dir.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps(
                        {
                            "db_path": db_key,
                            "total_graded": total,
                            "llm_powered": True,
                            "llm_provider": llm_provider,
                            "report_agent": report_agent,
                            "llm_executive_summary": llm_summary,
                            "top_weaknesses": top_weaknesses,
                            "system_tuning_recommendations": recs,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except Exception:
                pass
        else:
            loaded_cached = False
            if not allow_llm_calls and cache_path.is_file():
                cached_rep = _safe_json(cache_path.read_text(encoding="utf-8"), {})
                if isinstance(cached_rep, dict) and cached_rep.get("db_path") == db_key and cached_rep.get("llm_executive_summary"):
                    llm_powered_report = bool(cached_rep.get("llm_powered"))
                    llm_provider = str(cached_rep.get("llm_provider") or llm_provider)
                    report_agent = str(cached_rep.get("report_agent") or report_agent)
                    llm_summary = str(cached_rep["llm_executive_summary"])
                    if cached_rep.get("system_tuning_recommendations"):
                        recs = list(cached_rep["system_tuning_recommendations"])
                    if cached_rep.get("top_weaknesses") and int(cached_rep.get("total_graded") or 0) == total:
                        top_weaknesses = list(cached_rep["top_weaknesses"])
                    loaded_cached = True
            if not loaded_cached:
                if not allow_llm_calls:
                    llm_summary = (
                        f"Quota-Saver Mode cached {total} clip(s) locally (fleet avg {avg_overall}/100, 0 API requests used). "
                        "Click 'Grade All Clips & Build Report' to send up to 8 worthy non-silent clips + the executive report "
                        "in at most 2 free API requests."
                    )
                else:
                    llm_summary = (
                        f"Local fallback evaluated {total} clip(s) (fleet avg {avg_overall}/100). "
                        "Add a free Gemini or Groq API key in Clip Studio to let PipelineStrategistAgent author the full "
                        "executive critique and tuning plan."
                    )
    else:
        avg_overall = 0.0
        avg_subscores = {k: 0.0 for k in PILLAR_WEIGHTS}
        avg_tel = {
            "avg_wpm": 0.0,
            "avg_dead_air_pct": 0.0,
            "avg_first_word_delay_sec": 0.0,
            "avg_mean_volume_db": None,
            "avg_motion_energy": 0.0,
            "avg_duration_sec": 0.0,
        }
        top_weaknesses = []
        llm_summary = (
            "No rendered clips yet. Once AutoClipper renders GTA 6 clips over the next couple of hours, "
            "click 'Grade All Clips & Build Report' to have VideoCriticAgent & PipelineStrategistAgent evaluate every video."
        )
        recs = [
            {
                "parameter": "Waiting for first clips",
                "current_behavior": "No rendered clips in database yet.",
                "recommended_change": "Let Live Radar run for a couple hours or click Force Clip 60s to collect samples.",
                "reason": "The LLM report needs rendered clips to critique.",
            }
        ]

    for item in per_clip_grades:
        item.pop("transcript_excerpt", None)

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "engine": ENGINE_BY_PROVIDER.get(llm_provider, "local_multimodal_fallback") if llm_powered_report else "local_multimodal_fallback",
        "llm_powered": llm_powered_report,
        "llm_provider": llm_provider,
        "report_agent": report_agent,
        "llm_executive_summary": llm_summary,
        "api_requests_used": api_requests_used,
        "token_cost_usd": 0.0,
        "tokens_used": total_tokens,
        "total_graded": total,
        "avg_overall_score": avg_overall,
        "letter_counts": letter_counts,
        "avg_subscores": avg_subscores,
        "avg_telemetry": avg_tel,
        "top_weaknesses": top_weaknesses,
        "system_tuning_recommendations": recs,
        "per_clip_grades": per_clip_grades,
        "report_markdown_path": None,
    }

    if write_markdown:
        reports_dir = settings.data_dir / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        md_path = reports_dir / "clip_grader_report.md"
        md_path.write_text(_render_markdown_report(report), encoding="utf-8")
        report["report_markdown_path"] = str(md_path)

    return report
