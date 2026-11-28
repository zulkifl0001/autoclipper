"""LLM Viral Director (Gemini / Groq / Ollama) with deterministic offline heuristic fallback."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

VIRAL_KEYWORDS = {
    "clip": 14,
    "insane": 12,
    "crazy": 10,
    "secret": 14,
    "banned": 15,
    "million": 12,
    "thousand": 10,
    "dollars": 11,
    "money": 10,
    "exposed": 14,
    "never": 8,
    "wait": 8,
    "stop": 8,
    "actually": 6,
    "literally": 7,
    "god": 10,
    "bro": 6,
    "chat": 9,
    "strategy": 9,
    "mistake": 10,
    "hack": 11,
}


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _clean_hook_banner(raw_text: str, max_len: int = 34) -> str:
    """Trim banner text to <= 34 chars on a word boundary so mobile UI never wraps."""
    cleaned = re.sub(r"\s+", " ", str(raw_text or "")).strip(" .,!?\"'")
    if not cleaned:
        return "WAIT FOR THIS MOMENT"
    upper = cleaned.upper()
    if len(upper) <= max_len:
        return upper
    cut = upper[:max_len].rsplit(" ", 1)[0].strip(" .,!?-")
    return cut or upper[:max_len]


def _clamp_clip_plan(plan: dict[str, Any], total_duration: float, campaign: dict[str, Any]) -> dict[str, Any]:
    """Ensure timestamps, cold-open bounds, and metadata conform to campaign constraints."""
    min_d = float(campaign.get("min_duration_sec") or 18)
    max_d = float(campaign.get("max_duration_sec") or 55)
    eff_min = min(min_d, max(3.0, total_duration * 0.6))
    eff_max = min(max_d, total_duration)

    co_budget = 3.0 if total_duration > (eff_min + 4.0) else 0.0
    max_body = max(eff_min, eff_max - co_budget - 0.4)

    c_start = max(0.0, float(plan.get("clip_start", 0.0)))
    c_end = min(total_duration, float(plan.get("clip_end", total_duration)))
    if c_end - c_start < eff_min:
        c_end = min(total_duration, c_start + eff_min)
        if c_end - c_start < eff_min:
            c_start = max(0.0, c_end - eff_min)
    if c_end - c_start > max_body:
        c_end = c_start + max_body

    body_len = c_end - c_start
    min_co_start = min(c_end - 3.2, c_start + max(8.0, body_len * 0.35))
    min_co_start = max(c_start, min_co_start)

    co_start = float(plan.get("cold_open_start", 0.0))
    co_end = float(plan.get("cold_open_end", 0.0))
    if co_end - co_start > 3.0:
        co_end = co_start + 3.0
    if not (min_co_start <= co_start < co_end <= c_end) or (co_end - co_start) < 2.0:
        span = min(2.8, max(1.4, body_len * 0.3)) if body_len < 3.6 else 2.8
        co_start = round(max(min_co_start, min(c_start + body_len * 0.55, c_end - span)), 2)
        co_end = round(min(c_end, co_start + span), 2)

    score = int(max(1, min(100, int(plan.get("virality_score", 76)))))
    breakdown = plan.get("score_breakdown") or {
        "hook_score": min(100, score + 3),
        "emotional_intensity": score,
        "standalone_clarity": max(60, score - 4),
        "controversy_curiosity": score,
    }
    meta = plan.get("captions_metadata") or {}
    req_tags = str(campaign.get("required_tags") or "#clips #viral").strip()
    hashtags = meta.get("hashtags") or req_tags.split()
    if isinstance(hashtags, str):
        hashtags = hashtags.split()

    return {
        "clip_start": round(c_start, 2),
        "clip_end": round(c_end, 2),
        "cold_open_start": round(co_start, 2),
        "cold_open_end": round(co_end, 2),
        "cold_open_text": str(plan.get("cold_open_text") or "").strip(),
        "virality_score": score,
        "score_breakdown": breakdown,
        "context_intro_script": str(plan.get("context_intro_script") or "").strip(),
        "broll_cues": plan.get("broll_cues") or [],
        "captions_metadata": {
            "hook_banner_text": _clean_hook_banner(meta.get("hook_banner_text") or "WAIT FOR THE END", max_len=34),
            "title": str(meta.get("title") or "Viral Stream Moment").strip()[:90],
            "post_caption": str(meta.get("post_caption") or "Watch what just happened live.").strip(),
            "hashtags": hashtags,
            "pinned_comment_bait": str(meta.get("pinned_comment_bait") or "Would you have reacted the same way?").strip(),
        },
    }


def _heuristic_analyze(
    transcript_data: dict[str, Any],
    campaign: dict[str, Any],
    chat_slice: list[dict] | None = None,
) -> dict[str, Any]:
    """Offline deterministic scorer based on hype keywords, speech cadence, and chat bursts."""
    total_dur = max(float(transcript_data.get("duration_sec") or 20.0), 5.0)
    words = transcript_data.get("words") or []
    segments = transcript_data.get("segments") or []
    full_text = transcript_data.get("text") or ""

    min_d = float(campaign.get("min_duration_sec") or 18)
    max_d = float(campaign.get("max_duration_sec") or 55)
    ideal_body_dur = min(total_dur, min(38.0, max(min(min_d, total_dur), max_d - 3.4)))
    eff_min = min(min_d, max(3.0, total_dur * 0.6))

    if len(words) >= 8 and (float(words[-1]["end"]) - float(words[0]["start"])) > ideal_body_dur:
        best_win_score = -1.0
        best_win = (max(0.0, float(words[0]["start"]) - 0.15), min(total_dur, float(words[0]["start"]) + ideal_body_dur))
        n_words = len(words)
        right = 0
        for left, w_left in enumerate(words):
            win_start = max(0.0, float(w_left["start"]) - 0.15)
            win_end = min(total_dur, win_start + ideal_body_dur)
            while right < n_words and float(words[right]["start"]) <= win_end:
                right += 1
            win_words = words[left:right]
            if not win_words:
                continue
            win_txt = " ".join(str(x.get("word") or "") for x in win_words).lower()
            kw_hits = sum(weight for kw, weight in VIRAL_KEYWORDS.items() if kw in win_txt)
            win_score = len(win_words) + 2.5 * kw_hits
            if win_score > best_win_score:
                best_win_score = win_score
                snapped_end = max(
                    min(total_dur, win_start + eff_min),
                    min(win_end, float(win_words[-1]["end"]) + 0.45),
                )
                best_win = (win_start, snapped_end)
        clip_start, clip_end = best_win
    elif words:
        first_t = max(0.0, float(words[0]["start"]) - 0.2)
        last_t = min(total_dur, float(words[-1]["end"]) + 0.45)
        clip_start = first_t
        clip_end = max(min(total_dur, first_t + eff_min), min(last_t, first_t + ideal_body_dur))
    else:
        clip_start, clip_end = 0.0, min(total_dur, ideal_body_dur)

    min_co_start = min(clip_end - 3.0, clip_start + max(8.0, (clip_end - clip_start) * 0.35))
    min_co_start = max(clip_start, min_co_start)

    best_co_seg = None
    best_co_score = -1.0
    for seg in segments:
        seg_start = float(seg["start"])
        seg_end = float(seg["end"])
        seg_dur = seg_end - seg_start
        if seg_dur < 1.2 or seg_start < min_co_start or seg_end > clip_end:
            continue
        seg_txt = seg["text"].lower()
        kw_hits = sum(weight for kw, weight in VIRAL_KEYWORDS.items() if kw in seg_txt)
        density = len(seg.get("words") or []) / max(seg_dur, 0.5)
        sc = kw_hits + density * 4.0
        if sc > best_co_score:
            best_co_score = sc
            best_co_seg = seg

    if best_co_seg:
        co_start = max(min_co_start, float(best_co_seg["start"]))
        co_end = min(clip_end, co_start + min(3.0, max(2.2, float(best_co_seg["end"]) - co_start)))
        co_text = best_co_seg["text"]
    else:
        later_words = [w for w in words if float(w["start"]) >= min_co_start and float(w["end"]) <= clip_end]
        co_start = round(max(min_co_start, min(clip_start + (clip_end - clip_start) * 0.55, clip_end - 2.8)), 2)
        co_end = round(min(clip_end, co_start + 2.8), 2)
        co_text = " ".join(str(w.get("word") or "") for w in later_words[:10]).strip() or full_text[:60]

    lower_text = full_text.lower()
    kw_score = sum(w for kw, w in VIRAL_KEYWORDS.items() if kw in lower_text)
    chat_bonus = min(15, len(chat_slice or []) // 3)
    wpm_bonus = min(14, int((len(words) / max(total_dur / 60.0, 0.1)) / 15))
    virality_score = min(98, max(62, 58 + min(28, kw_score) + chat_bonus + wpm_bonus))

    title_words = [w["word"] for w in words[:7]] if words else ["Unbelievable", "Live", "Stream", "Moment"]
    title = " ".join(title_words).strip(" .,!?")
    banner = _clean_hook_banner(co_text or "WAIT FOR THIS MOMENT", max_len=34)

    plan = {
        "clip_start": clip_start,
        "clip_end": clip_end,
        "cold_open_start": co_start,
        "cold_open_end": co_end,
        "cold_open_text": co_text,
        "virality_score": virality_score,
        "score_breakdown": {
            "hook_score": min(100, virality_score + 4),
            "emotional_intensity": min(100, 65 + min(30, kw_score)),
            "standalone_clarity": 80,
            "controversy_curiosity": min(100, 72 + chat_bonus),
        },
        "context_intro_script": (
            f"Watch closely what happens right here: {title}."
            if campaign.get("type") == "THEME_PAGE"
            else ""
        ),
        "broll_cues": (
            [
                {
                    "timestamp_sec": round((clip_end - clip_start) * 0.35, 2),
                    "duration_sec": 2.0,
                    "search_query": title or "Viral Highlight",
                }
            ]
            if campaign.get("type") == "THEME_PAGE"
            else []
        ),
        "captions_metadata": {
            "hook_banner_text": banner,
            "title": title or "Viral Stream Clip",
            "post_caption": f"{title} — wait until the end.",
            "hashtags": str(campaign.get("required_tags") or "#clips #twitch #viral").split(),
            "pinned_comment_bait": "Wait did they really just say that live?",
        },
    }
    return _clamp_clip_plan(plan, total_dur, campaign)


def _build_llm_prompt(
    transcript_data: dict[str, Any],
    campaign: dict[str, Any],
    winning_examples: str,
) -> str:
    compact_segments = [
        {"start": s["start"], "end": s["end"], "text": s["text"]}
        for s in (transcript_data.get("segments") or [])
    ]
    return (
        "You are an expert short-form Viral Director editing clips for TikTok, Reels, and YT Shorts.\n"
        f"Campaign Type: {campaign.get('type')} | Duration Range: {campaign.get('min_duration_sec')}s-"
        f"{campaign.get('max_duration_sec')}s | Required Tags: {campaign.get('required_tags')}\n"
        f"Total Source Duration: {transcript_data.get('duration_sec')}s\n"
        f"{winning_examples}\n\n"
        "Timestamped Transcript Segments:\n"
        f"{json.dumps(compact_segments, ensure_ascii=False)}\n\n"
        "Return ONLY valid JSON with keys: "
        "clip_start (float), clip_end (float), cold_open_start (float, 2.5-3.5s climax snippet), "
        "cold_open_end (float), cold_open_text (str), virality_score (int 0-100), "
        "score_breakdown ({hook_score, emotional_intensity, standalone_clarity, controversy_curiosity}), "
        "context_intro_script (12-15 word string, or empty if BOUNTY), "
        "broll_cues ([{timestamp_sec, duration_sec, search_query}]), "
        "captions_metadata ({hook_banner_text, title, post_caption, hashtags, pinned_comment_bait})."
    )


async def _call_gemini(prompt: str) -> dict[str, Any]:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent?key={settings.gemini_api_key}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.3},
    }
    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(_strip_json_fences(text))


async def _call_groq(prompt: str) -> dict[str, Any]:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {settings.groq_api_key}"}
    payload = {
        "model": settings.groq_model,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_object"},
        "temperature": 0.3,
    }
    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
        text = data["choices"][0]["message"]["content"]
        return json.loads(_strip_json_fences(text))


async def _call_ollama(prompt: str) -> dict[str, Any]:
    url = f"{settings.ollama_base_url.rstrip('/')}/api/chat"
    payload = {
        "model": settings.ollama_model,
        "messages": [{"role": "user", "content": prompt}],
        "format": "json",
        "stream": False,
    }
    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        text = data["message"]["content"]
        return json.loads(_strip_json_fences(text))


async def analyze_candidate(
    transcript_data: dict[str, Any],
    campaign: dict[str, Any],
    chat_slice: list[dict] | None = None,
    winning_examples: str = "",
) -> dict[str, Any]:
    """Select the highest-virality clip window, cold-open teaser, and platform copy."""
    if settings.llm_quota_saver_mode:
        return _heuristic_analyze(transcript_data, campaign, chat_slice=chat_slice)

    total_dur = float(transcript_data.get("duration_sec") or 20.0)
    prompt = _build_llm_prompt(transcript_data, campaign, winning_examples)

    if settings.gemini_api_key:
        try:
            raw_plan = await _call_gemini(prompt)
            return _clamp_clip_plan(raw_plan, total_dur, campaign)
        except Exception as exc:
            logger.warning("Gemini Viral Director failed (%s); trying next provider.", exc)

    if settings.groq_api_key:
        try:
            raw_plan = await _call_groq(prompt)
            return _clamp_clip_plan(raw_plan, total_dur, campaign)
        except Exception as exc:
            logger.warning("Groq Viral Director failed (%s); trying next provider.", exc)

    if settings.ollama_base_url and not settings.gemini_api_key and not settings.groq_api_key:
        try:
            raw_plan = await _call_ollama(prompt)
            return _clamp_clip_plan(raw_plan, total_dur, campaign)
        except Exception as exc:
            logger.info("Ollama unavailable (%s); using offline deterministic Viral Scorer.", exc)

    return _heuristic_analyze(transcript_data, campaign, chat_slice=chat_slice)
