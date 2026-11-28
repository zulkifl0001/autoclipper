"""Content Rewards campaign brief compliance rules and compliant copy builder."""

from __future__ import annotations

import json
import re
from typing import Any

_DEFAULT_ALLOWED_PLATFORMS = ["TIKTOK", "YOUTUBE", "INSTAGRAM"]
_NON_ENGLISH_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+")


def _safe_preset(campaign: dict[str, Any] | None) -> dict[str, Any]:
    if not campaign:
        return {}
    raw = campaign.get("editing_preset_json")
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw or "{}"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def get_campaign_compliance_rules(campaign: dict[str, Any] | None) -> dict[str, Any]:
    """Extract normalized brief compliance rules from campaign.editing_preset_json['compliance']."""
    preset = _safe_preset(campaign)
    comp = preset.get("compliance") if isinstance(preset.get("compliance"), dict) else {}
    req_tags = [t.strip() for t in str((campaign or {}).get("required_tags") or "").split() if t.strip()]

    allowed = comp.get("allowed_platforms") or _DEFAULT_ALLOWED_PLATFORMS
    allowed_upper = [str(p).strip().upper() for p in allowed if str(p).strip()]

    req_hashtags = comp.get("required_hashtags")
    if isinstance(req_hashtags, list):
        clean_hashtags = [str(t).strip() for t in req_hashtags if str(t).strip()]
    else:
        clean_hashtags = [t for t in req_tags if t.startswith("#")]

    req_mentions = comp.get("required_creator_mentions")
    if isinstance(req_mentions, list):
        clean_mentions = [str(m).strip() for m in req_mentions if str(m).strip()]
    else:
        clean_mentions = []

    return {
        "allowed_platforms": allowed_upper or list(_DEFAULT_ALLOWED_PLATFORMS),
        "creator_name": str(comp.get("creator_name") or "").strip(),
        "required_creator_mentions": clean_mentions,
        "required_hashtags": clean_hashtags,
        "required_credit_text": str(comp.get("required_credit_text") or "").strip(),
        "forbid_logos": bool(comp.get("forbid_logos", False)),
        "forbid_ai_voice": bool(comp.get("forbid_ai_voice", False)),
        "english_only": bool(comp.get("english_only", False)),
        "required_content_keywords": [
            str(k).strip().lower() for k in (comp.get("required_content_keywords") or []) if str(k).strip()
        ],
        "banned_keywords": [
            str(k).strip().lower() for k in (comp.get("banned_keywords") or []) if str(k).strip()
        ],
        "require_manual_source_approval": bool(comp.get("require_manual_source_approval", False)),
        "submit_within_minutes": int(comp.get("submit_within_minutes") or 0),
        "has_explicit_brief": bool(comp),
    }


def _strip_non_english(text: str) -> str:
    cleaned = _NON_ENGLISH_RE.sub(" ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def _clip_searchable_text(clip: dict[str, Any]) -> str:
    parts = [str(clip.get("title") or "")]
    raw_t = clip.get("transcript_json")
    try:
        words = raw_t if isinstance(raw_t, list) else json.loads(str(raw_t or "[]"))
    except Exception:
        words = []
    if isinstance(words, list):
        parts.append(" ".join(str(w.get("word") or w.get("text") or "") for w in words if isinstance(w, dict)))
    co = clip.get("cold_open_json")
    if co:
        parts.append(str(co))
    return " ".join(parts).lower()


def _contains_mention_plain(text: str, mention: str) -> bool:
    """Check if creator mention appears as plain text (not solely attached to a #hashtag)."""
    if not mention:
        return False
    without_hashtags = re.sub(r"#\S+", " ", text or "")
    return mention.lower() in without_hashtags.lower()


def build_compliant_social_copy(
    clip: dict[str, Any], campaign: dict[str, Any] | None
) -> tuple[str, str]:
    """Build (title, caption) guaranteed to satisfy creator name, hashtag, credit, and language rules."""
    rules = get_campaign_compliance_rules(campaign)
    try:
        meta = json.loads(clip.get("copy_metadata_json") or "{}")
        if not isinstance(meta, dict):
            meta = {}
    except Exception:
        meta = {}

    title = str(clip.get("title") or meta.get("title") or "Viral Moment").strip()
    body = str(meta.get("post_caption") or title).strip()
    raw_tags = meta.get("hashtags") or []
    if isinstance(raw_tags, list):
        clip_tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    else:
        clip_tags = [t.strip() for t in str(raw_tags).split() if t.strip()]

    if rules["english_only"]:
        title = _strip_non_english(title) or "Viral Stream Moment"
        body = _strip_non_english(body) or title

    mentions = rules["required_creator_mentions"]
    creator_name = rules["creator_name"] or (mentions[0] if mentions else "")

    if mentions:
        if not any(_contains_mention_plain(title, m) for m in mentions) and creator_name:
            candidate = f"{creator_name}: {title}".strip()
            title = candidate[:90].rstrip()
        if not any(_contains_mention_plain(body, m) for m in mentions) and creator_name:
            body = f"{creator_name} — {body}".strip()

    credit = rules["required_credit_text"]
    if credit and credit.lower() not in body.lower():
        body = f"{body}\n{credit}".strip()

    # Merge exact required hashtags first (preserving brief casing like #KAICENAT, #LACY), then campaign tags, then clip tags
    campaign_tags = [t.strip() for t in str((campaign or {}).get("required_tags") or "").split() if t.strip()]
    merged_tags: list[str] = []
    seen_lower: set[str] = set()
    for tag in [*rules["required_hashtags"], *campaign_tags, *clip_tags]:
        key = tag.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            merged_tags.append(tag)

    tags_str = " ".join(merged_tags).strip()
    caption = " ".join(part for part in (body, tags_str) if part).strip()
    return title, caption


def evaluate_clip_compliance(
    clip: dict[str, Any],
    campaign: dict[str, Any] | None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Evaluate whether a clip meets all active campaign brief requirements."""
    rules = get_campaign_compliance_rules(campaign)
    reasons: list[str] = []
    warnings: list[str] = []

    if not campaign:
        return {"compliant": False, "reasons": ["Missing campaign metadata"], "warnings": [], "rules": rules}

    plat = str(platform or "").strip().upper()
    if plat and plat not in rules["allowed_platforms"]:
        reasons.append(
            f"Platform {plat} is not eligible for this campaign (allowed: {', '.join(rules['allowed_platforms'])})."
        )

    dur = float(clip.get("duration_sec") or 0.0)
    min_d = float(campaign.get("min_duration_sec") or 0.0)
    max_d = float(campaign.get("max_duration_sec") or 999.0)
    if dur > 0 and min_d > 0 and dur < (min_d - 0.5):
        reasons.append(f"Duration {dur:.1f}s is below campaign minimum {min_d:.0f}s.")
    if dur > 0 and max_d > 0 and dur > (max_d + 1.0):
        reasons.append(f"Duration {dur:.1f}s exceeds campaign maximum {max_d:.0f}s.")
    if plat == "YOUTUBE" and dur > 59.5:
        reasons.append(f"YouTube Shorts require <= 59.5s (clip is {dur:.1f}s).")

    preset = _safe_preset(campaign)
    if rules["forbid_logos"] and str(campaign.get("watermark_path") or "").strip():
        reasons.append("Campaign brief forbids logos/watermarks, but watermark_path is set.")
    if rules["forbid_ai_voice"] and bool(preset.get("enable_ai_intro")):
        reasons.append("Campaign brief forbids AI voiceovers/intros.")

    text = _clip_searchable_text(clip)
    for bad in rules["banned_keywords"]:
        if re.search(rf"\b{re.escape(bad)}\b", text):
            reasons.append(f"Transcript/title contains banned keyword '{bad}' (violates campaign rules).")

    clip_status = str(clip.get("status") or "").upper()
    if rules["required_content_keywords"]:
        has_kw = any(kw in text for kw in rules["required_content_keywords"])
        if not has_kw:
            msg = (
                "No sponsor/content keyword detected in transcript ("
                + ", ".join(rules["required_content_keywords"][:5])
                + "); manual review required."
            )
            if clip_status != "APPROVED":
                reasons.append(msg)
            else:
                warnings.append(msg)

    if rules["require_manual_source_approval"] and clip_status not in ("APPROVED", "SCHEDULED", "PUBLISHED"):
        reasons.append("Campaign requires specific VOD footage; manually approve verified clips before publishing.")

    return {
        "compliant": len(reasons) == 0,
        "reasons": reasons,
        "warnings": warnings,
        "rules": rules,
    }
