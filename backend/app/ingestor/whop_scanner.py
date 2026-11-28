"""Live Whop Content Rewards scraper, channel resolver & niche-bucket importer."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.config import settings
from app.db.repositories import (
    create_campaign,
    create_social_account,
    create_source,
    get_source,
    list_campaigns,
    list_social_accounts,
    list_sources,
    update_source,
)

logger = logging.getLogger(__name__)

WHOP_REWARDS_URL = "https://whop.com/contentrewards/"
CONTENT_REWARDS_DISCOVER_URL = "https://contentrewards.com/c/discover"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

KNOWN_CREATOR_CHANNELS: dict[str, tuple[str, str]] = {
    "dylan page": ("YOUTUBE", "https://www.youtube.com/@Dylan_Page"),
    "bendadonnn": ("TWITCH", "https://www.twitch.tv/bendadonnn"),
    "yourrage": ("TWITCH", "https://www.twitch.tv/yourragegaming"),
    "asianjeff": ("TWITCH", "https://www.twitch.tv/asianjeff"),
    "kai cenat": ("TWITCH", "https://www.twitch.tv/kaicenat"),
    "lacy": ("TWITCH", "https://www.twitch.tv/lacy"),
    "clix": ("TWITCH", "https://www.twitch.tv/clix"),
    "kreekcraft": ("TWITCH", "https://www.twitch.tv/kreekcraft"),
    "bichou": ("KICK", "https://kick.com/bichouu"),
    "gattouz": ("KICK", "https://kick.com/gattouz0"),
    "dasgasd3m": ("TWITCH", "https://www.twitch.tv/dasgasd3m"),
    "boeshi": ("TWITCH", "https://www.twitch.tv/darealboeshi"),
    "jasontheween": ("TWITCH", "https://www.twitch.tv/jasontheween"),
    "ishowspeed": ("YOUTUBE", "https://www.youtube.com/@IShowSpeed"),
}

KNOWN_CREATOR_DISPLAY_NAMES: dict[str, str] = {
    "dylan page": "Dylan Page",
    "bendadonnn": "BenDaDonnn",
    "yourrage": "YourRAGE",
    "asianjeff": "AsianJeff",
    "kai cenat": "Kai Cenat",
    "lacy": "Lacy",
    "clix": "Clix",
    "kreekcraft": "KreekCraft",
    "bichou": "Bichouu",
    "gattouz": "Gattouz0",
    "dasgasd3m": "Dasgasd3m",
    "boeshi": "Boeshi",
    "jasontheween": "JasonTheWeen",
    "ishowspeed": "IShowSpeed",
}

_GTA_KNOWN_STREAMER_KEYS = {"boeshi", "bendadonnn", "yourrage"}

BUCKET_ACCOUNTS: dict[str, dict[str, Any]] = {
    "STREAMERS": {
        "platform": "TIKTOK",
        "handle": "@streamer_clips_hq",
        "daily_post_limit": 5,
        "min_interval_minutes": 120,
        "warmup_stage": 2,
    },
    "PODCASTS_BUSINESS": {
        "platform": "TIKTOK",
        "handle": "@founder_alpha_clips",
        "daily_post_limit": 4,
        "min_interval_minutes": 150,
        "warmup_stage": 1,
    },
    "MUSIC_CULTURE": {
        "platform": "TIKTOK",
        "handle": "@culture_radar_clips",
        "daily_post_limit": 4,
        "min_interval_minutes": 150,
        "warmup_stage": 1,
    },
}

_CACHE_TTL_SEC = 300.0
_cached_scrape: tuple[float, list[dict[str, Any]]] | None = None
_live_status_cache: dict[str, tuple[float, dict[str, Any]]] = {}


_FULL_UUID_RE = re.compile(
    r"/campaigns/([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})",
    re.IGNORECASE,
)


def extract_campaign_uuid(url: str | None) -> str | None:
    """Extract normalized lowercase UUID from a contentrewards.com campaign URL."""
    if not url:
        return None
    m = re.search(r"/campaigns/([a-f0-9-]{8,})", str(url).strip(), re.IGNORECASE)
    return m.group(1).lower() if m else None


def is_real_campaign_url(url: str | None) -> bool:
    """Return True if url points to a real Content Rewards campaign UUID (not a test stub)."""
    if not url:
        return False
    cleaned = str(url).strip().lower()
    return "contentrewards.com/c/campaigns/" in cleaned and _FULL_UUID_RE.search(cleaned) is not None


def extract_next_flight_stream(html_text: str) -> str:
    """Decode Next.js self.__next_f Flight payload chunks into a searchable stream."""
    chunks = re.findall(
        r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html_text or "", flags=re.DOTALL
    )
    if not chunks:
        return html_text or ""
    return "".join(_unescape_js_string(ch) for ch in chunks)


def _compute_roi_score(
    rpm_rate: float,
    remaining_pct: float,
    is_gta: bool = False,
    creator_count: int | None = None,
    is_new: bool = False,
    campaign_type: str = "cpm",
) -> int:
    rpm_component = min(65.0, rpm_rate * 26.0)
    pool_component = min(35.0, remaining_pct * 0.35)
    gta_bonus = 18.0 if is_gta else 0.0
    low_comp_bonus = 12.0 if (creator_count is not None and creator_count <= 25) else 0.0
    freshness_bonus = 8.0 if is_new else 0.0
    cpm_bonus = 6.0 if str(campaign_type or "").lower() == "cpm" else 0.0
    saturation_penalty = -18.0 if (creator_count is not None and creator_count >= 500) else 0.0
    raw = (
        rpm_component
        + pool_component
        + gta_bonus
        + low_comp_bonus
        + freshness_bonus
        + cpm_bonus
        + saturation_penalty
    )
    return int(round(min(99.0, max(10.0, raw))))


def _unescape_js_string(raw: str) -> str:
    """Safely unescape a JS string literal while preserving UTF-8 characters."""
    try:
        return str(json.loads(f'"{raw}"'))
    except Exception:
        return raw.replace("\\n", "\n").replace('\\"', '"')


def _extract_creator_name(title: str) -> str:
    """Derive a clean creator/brand name from a Whop Content Rewards campaign title."""
    cleaned = re.sub(r"^\$+\s*[\d,.]+\s+", "", title.strip())
    cleaned = re.split(r"\s+[–—|-]\s+|\s+\$[\d,.]+", cleaned, maxsplit=1)[0]
    cleaned = re.sub(
        r"\b(?:Kick\s+Stream\s+Clipping|Stream\s+Clips|Clipping\s+Campaign|Sound\s+Campaign|High\s+Volume|Clipping|Campaign)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|:'\"")
    return cleaned[:60] or title.strip()[:40]


def _classify_bucket(categories: list[str], title: str, description: str) -> str:
    cat_set = {c.lower() for c in categories if c}
    blob = f"{title} {description}".lower()
    if (
        ("music" in cat_set or any(k in blob for k in ("sound campaign", "freestyle", "song ", "tour")))
        and not any(k in blob for k in ("twitch", "kick", "stream", "marathon", "playthrough"))
    ):
        return "MUSIC_CULTURE"
    if (
        "streamer" in cat_set
        or "gta" in cat_set
        or "kick" in cat_set
        or "twitch" in cat_set
        or any(
            k in blob
            for k in (
                "stream clips",
                "stream clipping",
                "kick stream",
                "twitch",
                "vod",
                "marathon",
                "playthrough",
                "playing gta",
                "gta 6",
                "gta vi",
            )
        )
    ):
        return "STREAMERS"
    return "PODCASTS_BUSINESS"


def _match_known_creator(text: str) -> str | None:
    lower = text.lower()
    for key in KNOWN_CREATOR_CHANNELS:
        if key in lower:
            return key
    return None


def _detect_source_platform_and_url(
    creator_name: str, title: str, description: str
) -> tuple[str, str]:
    blob = f"{creator_name} {title} {description}"
    known_key = _match_known_creator(blob)
    if known_key:
        return KNOWN_CREATOR_CHANNELS[known_key]

    explicit = re.search(
        r"https?://(?:www\.)?(twitch\.tv/[a-zA-Z0-9_]+|kick\.com/[a-zA-Z0-9_-]+|youtube\.com/@[a-zA-Z0-9_.-]+)",
        blob,
        re.IGNORECASE,
    )
    if explicit:
        url = explicit.group(0)
        if not url.lower().startswith("http"):
            url = f"https://{url}"
        lower = url.lower()
        if "twitch.tv" in lower:
            return "TWITCH", url
        if "kick.com" in lower:
            return "KICK", url
        return "YOUTUBE", url

    bare = re.search(r"\b(twitch\.tv/[a-zA-Z0-9_]+|kick\.com/[a-zA-Z0-9_-]+)\b", blob, re.IGNORECASE)
    if bare:
        path = bare.group(1)
        return ("TWITCH" if "twitch.tv" in path.lower() else "KICK"), f"https://{path}"

    lower_blob = blob.lower()
    slug = re.sub(r"[^a-zA-Z0-9_]+", "", creator_name.lower()) or "creator"
    if "kick" in lower_blob:
        return "KICK", f"https://kick.com/{slug}"
    if "twitch" in lower_blob:
        return "TWITCH", f"https://www.twitch.tv/{slug}"
    return "YOUTUBE", f"https://www.youtube.com/@{slug}"


def resolve_creator_channel(
    creator_name: str,
    preferred_platform: str = "TWITCH",
    probe_latest_vod: bool = False,
) -> dict[str, str | None]:
    """Resolve a creator's stream URL and optionally their latest clippable YouTube video."""
    slug = re.sub(r"[^a-zA-Z0-9_]+", "", creator_name.lower())
    platform = preferred_platform.upper()
    if platform == "TWITCH":
        channel_url = f"https://www.twitch.tv/{slug}"
    elif platform == "KICK":
        channel_url = f"https://kick.com/{slug}"
    else:
        channel_url = f"https://www.youtube.com/@{slug}"

    latest_vod_url: str | None = None
    if probe_latest_vod:
        exe = shutil.which("yt-dlp")
        cmd = [exe] if exe else [sys.executable, "-m", "yt_dlp"]
        try:
            proc = subprocess.run(
                [
                    *cmd,
                    "--dump-single-json",
                    "--flat-playlist",
                    "--no-download",
                    f"ytsearch1:{creator_name} stream highlights",
                ],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                meta = json.loads(proc.stdout)
                entries = meta.get("entries") or []
                if entries and entries[0].get("url"):
                    latest_vod_url = str(entries[0]["url"])
                elif entries and entries[0].get("id"):
                    latest_vod_url = f"https://www.youtube.com/watch?v={entries[0]['id']}"
        except Exception as exc:
            logger.debug("Latest VOD probe skipped for %s: %s", creator_name, exc)

    return {
        "channel_url": channel_url,
        "latest_vod_url": latest_vod_url,
    }


def parse_whop_forum_posts(html_text: str) -> list[dict[str, Any]]:
    """Parse live FeedForumPostUniversalPost campaign cards from whop.com/contentrewards/ HTML."""
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html_text, re.S)
    if not scripts:
        return []
    target_script = max(scripts, key=len)
    posts = re.findall(
        r'forumPost:\$R\[\d+\]=\{id:"([^"]+)",createdAt:"([^"]+)",title:"((?:[^"\\]|\\.)*)",content:"((?:[^"\\]|\\.)*)"',
        target_script,
    )

    parsed: list[dict[str, Any]] = []
    for post_id, _created, raw_title, raw_content in posts:
        title = _unescape_js_string(raw_title).strip()
        content = _unescape_js_string(raw_content)

        link_m = re.search(r"https://contentrewards\.com/c/campaigns/([a-f0-9-]+)", content)
        if not link_m:
            continue

        budget_m = re.search(r"Budget:\s*\$([\d,]+(?:\.\d+)?)", content, re.IGNORECASE)
        cpm_m = re.search(r"CPM:\s*\$([\d,]+(?:\.\d+)?)", content, re.IGNORECASE)
        platforms_m = re.search(r"Platforms:\s*([^\n]+)", content, re.IGNORECASE)

        parsed.append(
            {
                "bounty_id": link_m.group(1),
                "post_id": post_id,
                "title": title,
                "whop_campaign_url": link_m.group(0),
                "total_budget_usd": float(budget_m.group(1).replace(",", "")) if budget_m else 0.0,
                "rpm_rate": float(cpm_m.group(1).replace(",", "")) if cpm_m else 1.0,
                "platforms_text": platforms_m.group(1).strip() if platforms_m else "TikTok",
            }
        )
    return parsed


def _parse_iso_datetime(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_campaign_detail_status(
    html_text: str,
    campaign_url: str,
    *,
    status_code: int = 200,
) -> dict[str, Any]:
    """Parse live open/closed status, budget progress, and rules from a Content Rewards detail page."""
    cid = extract_campaign_uuid(campaign_url) or ""
    base: dict[str, Any] = {
        "campaign_id": cid,
        "whop_campaign_url": campaign_url,
        "is_open": True,
        "status": "unknown",
        "closed_reason": None,
        "submissions_closed_at": None,
        "status_reason": None,
        "campaign_type": None,
        "budget_total_usd": None,
        "budget_spent_usd": None,
        "budget_remaining_usd": None,
        "budget_remaining_pct": None,
        "budget_progress_bps": None,
        "creator_count": None,
        "min_creator_views": None,
        "max_submissions_per_user": None,
        "allowed_platforms": [],
        "requires_application": False,
        "name": None,
        "description": None,
        "created_at": None,
        "is_gta": False,
        "is_logo_campaign": False,
    }

    if int(status_code) >= 500:
        base["error"] = f"HTTP {status_code}"
        return base

    visible_html = re.sub(r"<script[^>]*>.*?</script>", " ", html_text or "", flags=re.S | re.I)
    visible_html = re.sub(r"<style[^>]*>.*?</style>", " ", visible_html, flags=re.S | re.I)
    visible_text = re.sub(r"<[^>]+>", " ", visible_html)
    visible_low = re.sub(r"\s+", " ", visible_text).strip().lower()

    if "just a moment" in visible_low or "cf-browser-verification" in visible_low:
        base["error"] = "anti_bot_interstitial"
        return base

    if (
        int(status_code) == 404
        or "this page needs" in visible_low
        or ("404" in visible_low and "back home" in visible_low)
    ):
        base["is_open"] = False
        base["status"] = "not_found"
        base["closed_reason"] = "not_found"
        return base

    visible_closed = any(
        marker in visible_low
        for marker in ("submissions closed", "campaign ended", "out of budget")
    )

    stream = extract_next_flight_stream(html_text or "")
    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []

    search_pats: list[str] = []
    if cid:
        search_pats.append(rf'"id"\s*:\s*"{re.escape(cid)}"')
    search_pats.extend([r'"configuration"\s*:\s*\{', r'"budgetCents"\s*:\s*'])

    for pat in search_pats:
        for m in re.finditer(pat, stream):
            start = stream.rfind("{", max(0, m.start() - 8000), m.start() + 1)
            steps = 0
            while start != -1 and steps < 40:
                steps += 1
                try:
                    obj, _ = decoder.raw_decode(stream, start)
                    if isinstance(obj, dict) and (
                        "status" in obj
                        or "configuration" in obj
                        or "metrics" in obj
                        or "budgetCents" in obj
                    ):
                        if not cid or obj.get("id") in (None, cid):
                            candidates.append(obj)
                            break
                except Exception:
                    pass
                start = stream.rfind("{", max(0, m.start() - 8000), start)
        if candidates:
            break

    def _score_candidate(obj: dict[str, Any]) -> tuple[int, int]:
        has_cfg = 1 if isinstance(obj.get("configuration"), dict) else 0
        has_met = 1 if isinstance(obj.get("metrics"), dict) else 0
        return (has_cfg + has_met, len(obj))

    best_obj = max(candidates, key=_score_candidate) if candidates else None

    if best_obj is None:
        if visible_closed:
            base["is_open"] = False
            base["status"] = "ended"
            base["closed_reason"] = "submissions_closed"
        else:
            base["is_open"] = False
            base["status"] = "not_found"
            base["closed_reason"] = "not_found"
        return base

    cfg = best_obj.get("configuration") if isinstance(best_obj.get("configuration"), dict) else {}
    met = best_obj.get("metrics") if isinstance(best_obj.get("metrics"), dict) else {}

    status = str(best_obj.get("status") or "active").strip().lower()
    status_reason = str(best_obj.get("statusReason") or "").strip().lower() or None
    closed_at = best_obj.get("submissionsClosedAt")
    camp_type = str(best_obj.get("type") or "").strip().lower() or None

    budget_cents = best_obj.get("budgetCents") or cfg.get("budget") or 0
    spent_cents = (
        best_obj.get("budgetSpentCents")
        if best_obj.get("budgetSpentCents") is not None
        else met.get("budgetSpentCents")
    )
    bps = (
        best_obj.get("budgetProgressBps")
        if best_obj.get("budgetProgressBps") is not None
        else met.get("budgetProgressBps")
    )

    total_usd = round(float(budget_cents) / 100.0, 2) if budget_cents else None
    spent_usd = round(float(spent_cents) / 100.0, 2) if spent_cents is not None else None
    rem_usd = (
        max(0.0, round(total_usd - (spent_usd or 0.0), 2))
        if total_usd is not None
        else None
    )
    if bps is not None and (camp_type != "pool" or int(bps) > 0):
        rem_pct = round(max(0.0, min(100.0, (10000 - int(bps)) / 100.0)), 1)
    elif total_usd is not None:
        rem_pct = round(max(0.0, min(100.0, ((rem_usd or 0.0) / max(1.0, total_usd)) * 100.0)), 1)
    else:
        rem_pct = None

    payout_models = cfg.get("payoutModel") if isinstance(cfg.get("payoutModel"), list) else []
    allowed_platforms: list[str] = []
    for pm in payout_models:
        if isinstance(pm, dict) and pm.get("platform"):
            rate = pm.get("rate")
            # Zero rate for paid CPM tiers usually indicates geo-restricted or disabled platform unless pool
            if camp_type != "pool" and rate is not None and float(rate) <= 0.0:
                continue
            plat = str(pm["platform"]).strip().upper()
            if plat not in allowed_platforms:
                allowed_platforms.append(plat)
    if not allowed_platforms and isinstance(best_obj.get("platforms"), list):
        allowed_platforms = [str(p).strip().upper() for p in best_obj["platforms"] if p]

    creator_count = met.get("creatorCount")
    if creator_count is None:
        creator_count = best_obj.get("creatorCount")
    min_creator_views = cfg.get("minCreatorViews")
    max_subs = cfg.get("maxSubmissionsPerUser")

    name = str(best_obj.get("name") or best_obj.get("title") or "").strip() or None
    if name:
        name = re.sub(r"^\$\$", "$", name)
    desc = str(best_obj.get("description") or "").strip() or None
    content_obj = cfg.get("content") if isinstance(cfg.get("content"), dict) else {}
    cat_ids = [
        str(x.get("id") or x.get("name") or "").lower()
        for x in (content_obj.get("contentCategories") or [])
        if isinstance(x, dict)
    ]
    ctype_ids = [
        str(x.get("id") or x.get("name") or "").lower()
        for x in (content_obj.get("contentTypes") or [])
        if isinstance(x, dict)
    ]

    blob = f"{name or ''} {desc or ''} {' '.join(cat_ids)}".lower()
    known_key = _match_known_creator(blob)
    is_gta = (
        any(tok in blob for tok in ("gta", "gta 6", "gta vi", "grand theft", "vice city", "lucia"))
        or (known_key in _GTA_KNOWN_STREAMER_KEYS)
    )
    is_logo = ("logo" in ctype_ids) or ("logo" in (name or "").lower()) or (
        "logo" in (desc or "").lower()
    )

    is_open = True
    closed_reason: str | None = None
    if visible_closed:
        is_open = False
        closed_reason = "submissions_closed"
    elif closed_at:
        closed_dt = _parse_iso_datetime(closed_at)
        if closed_dt is None or closed_dt <= datetime.now(timezone.utc):
            is_open = False
            closed_reason = "submissions_closed"
    elif status not in ("active", "unknown"):
        is_open = False
        closed_reason = status_reason or status
    elif status_reason == "budget_exhausted" or (bps is not None and int(bps) >= 9800):
        is_open = False
        closed_reason = "budget_exhausted"

    base.update(
        {
            "is_open": is_open,
            "status": status,
            "closed_reason": closed_reason,
            "submissions_closed_at": closed_at,
            "status_reason": status_reason,
            "campaign_type": camp_type,
            "budget_total_usd": total_usd,
            "budget_spent_usd": spent_usd,
            "budget_remaining_usd": rem_usd,
            "budget_remaining_pct": rem_pct,
            "budget_progress_bps": int(bps) if bps is not None else None,
            "creator_count": int(creator_count) if creator_count is not None else None,
            "min_creator_views": int(min_creator_views) if min_creator_views is not None else None,
            "max_submissions_per_user": int(max_subs) if max_subs is not None else None,
            "allowed_platforms": allowed_platforms,
            "requires_application": bool(best_obj.get("requiresApplication", False)),
            "name": name,
            "description": desc,
            "created_at": best_obj.get("createdAt") or best_obj.get("launchDate"),
            "is_gta": is_gta,
            "is_logo_campaign": is_logo,
        }
    )
    return base


def fetch_campaign_live_status(
    whop_campaign_url: str,
    *,
    use_cache: bool = True,
    ttl_sec: float = 300.0,
) -> dict[str, Any]:
    """Fetch and parse live Content Rewards campaign status with safe TTL caching."""
    url = (whop_campaign_url or "").strip()
    if not url:
        return {
            "campaign_id": "",
            "whop_campaign_url": "",
            "is_open": True,
            "status": "unknown",
            "closed_reason": None,
        }
    now = time.time()
    if use_cache:
        cached = _live_status_cache.get(url)
        if cached and (now - cached[0]) < ttl_sec:
            return dict(cached[1])
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=12.0,
        )
        parsed = parse_campaign_detail_status(resp.text, url, status_code=int(resp.status_code))
        if not parsed.get("error"):
            _live_status_cache[url] = (now, parsed)
        return dict(parsed)
    except Exception as exc:
        logger.debug("Live status check skipped for %s: %s", url, exc)
        return {
            "campaign_id": extract_campaign_uuid(url) or "",
            "whop_campaign_url": url,
            "is_open": True,
            "status": "unknown",
            "closed_reason": None,
            "error": str(exc),
        }


def _build_bounty_item(
    *,
    bounty_id: str,
    title: str,
    total_b: float,
    remaining_b: float,
    rpm: float,
    categories: list[str],
    description: str,
    creator_name: str | None = None,
    creator_count: int | None = None,
    required_tags: str | None = None,
    whop_campaign_url: str | None = None,
    platform: str | None = None,
    channel_url: str | None = None,
    campaign_type: str = "cpm",
    created_at: str | None = None,
    age_days: float | None = None,
    requires_application: bool = False,
    platforms: list[str] | None = None,
    content_types: list[str] | None = None,
) -> dict[str, Any]:
    """Normalize a scraped campaign record into the AutoClipper bounty schema."""
    clean_title = re.sub(r"^\$\$", "$", title.strip())
    total_val = max(1.0, float(total_b))
    rem_val = max(0.0, round(float(remaining_b), 2))
    rem_pct = round(min(100.0, (rem_val / total_val) * 100.0), 1)
    rpm_val = round(float(rpm), 2)

    blob_lower = f"{creator_name or ''} {clean_title} {description} {' '.join(categories)}".lower()
    known_key = _match_known_creator(blob_lower)
    if creator_name:
        resolved_creator = creator_name
    elif known_key:
        resolved_creator = KNOWN_CREATOR_DISPLAY_NAMES[known_key]
    else:
        resolved_creator = _extract_creator_name(clean_title)

    bucket = _classify_bucket(categories, clean_title, description)
    det_platform, det_channel_url = _detect_source_platform_and_url(
        resolved_creator, clean_title, description
    )
    final_platform = platform or det_platform
    final_channel_url = channel_url or det_channel_url

    slug_tag = re.sub(r"[^a-zA-Z0-9]+", "", resolved_creator.lower())
    is_gta = (
        any(
            tok in blob_lower
            for tok in ("gta", "gta 6", "gta vi", "grand theft", "vice city", "lucia")
        )
        or (known_key in _GTA_KNOWN_STREAMER_KEYS)
    )
    if required_tags is None:
        tags = f"#{slug_tag} #gta6 #gtavi #clips" if (slug_tag and is_gta) else (f"#{slug_tag} #clips" if slug_tag else "#clips")
    else:
        tags = required_tags

    ct_lower = {str(x).lower() for x in (content_types or [])}
    is_logo_campaign = (
        ("logo" in ct_lower)
        or ("logo" in clean_title.lower())
        or any(
            k in blob_lower
            for k in ("add our logo", "logo on your", "logo bottom-right", "clipup logo", "clipper logo")
        )
    )
    is_audio_campaign = any(
        k in blob_lower
        for k in ("audio campaign", "sound campaign", "using tokyo girl", "with the official")
    ) or ("sound" in blob_lower and "audible" in blob_lower)
    is_english = not (
        clean_title.upper().startswith("FR ")
        or any(
            k in blob_lower
            for k in ("en français", "en francais", "عربي", "(de)", "hablando de", "non-english", "kampagne", "campagne")
        )
    )

    resolved_age_days = age_days
    if resolved_age_days is None and created_at:
        parsed_dt = _parse_iso_datetime(created_at)
        if parsed_dt is not None:
            resolved_age_days = max(0.0, round((datetime.now(timezone.utc) - parsed_dt).total_seconds() / 86400.0, 2))

    is_new = bool(
        (resolved_age_days is not None and resolved_age_days <= 7.0)
        or (creator_count is not None and creator_count <= 25 and rem_pct >= 70.0)
    )
    norm_type = (campaign_type or "cpm").strip().lower()
    campaign_url = whop_campaign_url or f"https://contentrewards.com/c/campaigns/{bounty_id}"

    return {
        "bounty_id": bounty_id,
        "creator_name": resolved_creator,
        "title": clean_title,
        "category": bucket,
        "platform": final_platform,
        "channel_url": final_channel_url,
        "latest_vod_url": None,
        "whop_campaign_url": campaign_url,
        "rpm_rate": rpm_val,
        "total_budget_usd": round(total_val, 2),
        "remaining_budget_usd": rem_val,
        "budget_remaining_pct": rem_pct,
        "required_tags": tags,
        "min_duration_sec": 18,
        "max_duration_sec": 55,
        "description": description[:220],
        "creator_count": creator_count,
        "is_gta": is_gta,
        "is_new": is_new,
        "is_logo_campaign": is_logo_campaign,
        "is_audio_campaign": is_audio_campaign,
        "is_english": is_english,
        "requires_application": bool(requires_application),
        "campaign_type": norm_type,
        "age_days": resolved_age_days,
        "created_at": created_at,
        "platforms": [str(p).strip().upper() for p in (platforms or []) if str(p).strip()],
        "roi_score": _compute_roi_score(
            rpm_val,
            rem_pct,
            is_gta=is_gta,
            creator_count=creator_count,
            is_new=is_new,
            campaign_type=norm_type,
        ),
    }


def _enrich_campaign_detail(base: dict[str, Any]) -> dict[str, Any]:
    """Fetch public contentrewards.com campaign detail to read real spent budget, categories & desc."""
    title = base["title"]
    total_b = float(base["total_budget_usd"])
    spent_b = 0.0
    rpm = float(base["rpm_rate"])
    categories: list[str] = []
    description = ""

    try:
        resp = httpx.get(
            base["whop_campaign_url"],
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=10.0,
        )
        if resp.status_code == 200:
            idx = resp.text.find("budgetCents")
            if idx != -1:
                snip = resp.text[max(0, idx - 250) : idx + 2200].replace('\\"', '"')
                cats = re.findall(r'\{"id":"([^"]+)","name":"([^"]+)"\}', snip)
                categories = [c[0] for c in cats]
                b_m = re.search(r'"budgetCents":(\d+)', snip)
                s_m = re.search(r'"budgetSpentCents":(\d+)', snip)
                cpm_m = re.search(r'"cpmMinRateCents":(\d+)', snip)
                desc_m = re.search(r'"description":"((?:[^"\\]|\\.)*)"', snip)
                if b_m:
                    total_b = int(b_m.group(1)) / 100.0
                if s_m:
                    spent_b = int(s_m.group(1)) / 100.0
                if cpm_m and int(cpm_m.group(1)) > 0:
                    rpm = int(cpm_m.group(1)) / 100.0
                if desc_m:
                    description = _unescape_js_string(desc_m.group(1))
    except Exception as exc:
        logger.debug("Detail fetch skipped for %s: %s", base["bounty_id"], exc)

    remaining_b = max(0.0, round(max(1.0, total_b) - spent_b, 2))
    return _build_bounty_item(
        bounty_id=base["bounty_id"],
        title=title,
        total_b=total_b,
        remaining_b=remaining_b,
        rpm=rpm,
        categories=categories,
        description=description,
        whop_campaign_url=base["whop_campaign_url"],
    )


def parse_content_rewards_discover(html_text: str) -> list[dict[str, Any]]:
    """Parse all live campaigns embedded in contentrewards.com/c/discover Next.js Flight chunks."""
    full_stream = extract_next_flight_stream(html_text)

    decoder = json.JSONDecoder()
    raw_campaigns: dict[str, dict[str, Any]] = {}
    for match in re.finditer(r'"availableBudgetRaw"\s*:', full_stream):
        start = full_stream.rfind("{", max(0, match.start() - 2500), match.start())
        steps = 0
        while start != -1 and steps < 20:
            steps += 1
            try:
                obj, _end = decoder.raw_decode(full_stream, start)
                if (
                    isinstance(obj, dict)
                    and "availableBudgetRaw" in obj
                    and "id" in obj
                    and "title" in obj
                ):
                    raw_campaigns[str(obj["id"])] = obj
                    break
            except Exception:
                pass
            start = full_stream.rfind("{", max(0, match.start() - 2500), start)

    items_by_id: dict[str, dict[str, Any]] = {}
    now_sec = time.time()

    for cid, c in raw_campaigns.items():
        title = re.sub(r"^\$\$", "$", str(c.get("title") or "").strip())
        desc = str(c.get("description") or "").strip()
        raw_cat = str(c.get("category") or "").strip()

        payout_sort = c.get("payoutSortRaw")
        camp_type = str(c.get("type") or "cpm").lower()
        rpm = float(payout_sort) if payout_sort else 0.0
        if camp_type == "pool" or rpm <= 0.0:
            rpm = 1.50

        creator_override: str | None = None
        desc_lower = desc.lower()
        if title.lower() == "gta 6":
            if "lacy" in desc_lower:
                creator_override = "Lacy"
                title = "Lacy GTA 6 Marathon ($30K Reach Pool)"
                rpm = 1.50
            elif "clix" in desc_lower:
                creator_override = "Clix"
                title = "Clix GTA 6 Marathon ($30K Reach Pool)"
                rpm = 1.50

        total_b = float(c.get("budgetTotalRaw") or 0.0)
        rem_b = float(c.get("availableBudgetRaw") or 0.0)
        creator_count_raw = c.get("creatorCountRaw")
        creator_count = int(creator_count_raw) if creator_count_raw is not None else None

        launched_ms = c.get("launchedAtMs")
        created_at: str | None = None
        age_days: float | None = None
        if launched_ms:
            try:
                sec = float(launched_ms) / 1000.0
                created_at = datetime.fromtimestamp(sec, tz=timezone.utc).isoformat()
                age_days = max(0.0, round((now_sec - sec) / 86400.0, 2))
            except Exception:
                pass

        item = _build_bounty_item(
            bounty_id=cid,
            title=title,
            total_b=total_b,
            remaining_b=rem_b,
            rpm=rpm,
            categories=[raw_cat] if raw_cat else [],
            description=desc,
            creator_name=creator_override,
            creator_count=creator_count,
            campaign_type=camp_type,
            created_at=created_at,
            age_days=age_days,
            requires_application=bool(c.get("requiresApplication", False)),
            platforms=[str(p) for p in (c.get("platforms") or []) if p],
        )
        items_by_id[cid] = item

    return list(items_by_id.values())


def _scrape_whop_live(force_refresh: bool = False) -> list[dict[str, Any]]:
    """Scrape active Content Rewards campaigns from contentrewards.com/c/discover and whop.com/contentrewards/."""
    global _cached_scrape
    now = time.time()
    if not force_refresh and _cached_scrape and (now - _cached_scrape[0]) < _CACHE_TTL_SEC:
        return _cached_scrape[1]

    merged: dict[str, dict[str, Any]] = {}

    try:
        disc_resp = httpx.get(
            CONTENT_REWARDS_DISCOVER_URL,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=18.0,
        )
        if disc_resp.status_code == 200:
            for item in parse_content_rewards_discover(disc_resp.text):
                merged[item["bounty_id"]] = item
        else:
            logger.warning("Content Rewards discover returned HTTP %s", disc_resp.status_code)
    except Exception as exc:
        logger.warning("Content Rewards discover scrape failed: %s", exc)

    try:
        resp = httpx.get(
            WHOP_REWARDS_URL,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=15.0,
        )
        if resp.status_code == 200:
            bases = [b for b in parse_whop_forum_posts(resp.text) if b["bounty_id"] not in merged]
            if bases:
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    for item in pool.map(_enrich_campaign_detail, bases):
                        merged.setdefault(item["bounty_id"], item)
        else:
            logger.warning("Whop Content Rewards returned HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Live Whop forum scrape failed: %s", exc)

    if merged:
        items = list(merged.values())
        _cached_scrape = (now, items)
        return items

    return _cached_scrape[1] if _cached_scrape else []


def scan_whop_bounties(
    category: str = "STREAMERS",
    resolve_vods: bool = False,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    """Return active live Whop Content Rewards bounties ranked by ROI for the chosen bucket."""
    cat_upper = category.upper()
    pool = _scrape_whop_live(force_refresh=force_refresh)

    results: list[dict[str, Any]] = []
    for item in pool:
        if cat_upper == "GTA6":
            is_gta = bool(item.get("is_gta")) or any(
                tok in f"{item.get('title', '')} {item.get('description', '')} {item.get('required_tags', '')}".lower()
                for tok in ("gta", "grand theft", "vice city", "lucia")
            )
            if not is_gta:
                continue
        elif cat_upper != "ALL" and item.get("category") != cat_upper:
            continue
        if float(item.get("budget_remaining_pct", 0.0)) < 15.0:
            continue
        row = dict(item)
        if resolve_vods:
            resolved = resolve_creator_channel(row["creator_name"], row["platform"], probe_latest_vod=True)
            row["latest_vod_url"] = resolved["latest_vod_url"]
        results.append(row)

    if cat_upper == "GTA6":
        results.sort(
            key=lambda b: (
                bool(b.get("is_english", True)),
                not bool(b.get("is_logo_campaign", False)),
                not bool(b.get("is_audio_campaign", False)),
                str(b.get("platform") or "").upper() in ("TWITCH", "KICK"),
                not bool(b.get("requires_application", False)),
                bool(b.get("is_new", False)),
                int(b.get("roi_score", 0)),
                float(b.get("remaining_budget_usd", 0.0)),
            ),
            reverse=True,
        )
    else:
        results.sort(
            key=lambda b: (int(b.get("roi_score", 0)), float(b.get("remaining_budget_usd", 0.0))),
            reverse=True,
        )
    return results


async def ensure_niche_bucket_account(
    category: str = "STREAMERS",
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Ensure a single reusable niche-bucket social account exists (not 1 account per creator)."""
    key = "STREAMERS" if category.upper() == "GTA6" else category.upper()
    cfg = BUCKET_ACCOUNTS.get(key, BUCKET_ACCOUNTS["STREAMERS"])
    existing = await list_social_accounts(db_path=db_path)
    for acct in existing:
        if acct["handle"].lower() == cfg["handle"].lower() and acct["platform"] == cfg["platform"]:
            return acct

    safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", cfg["handle"].lstrip("@"))
    profile_dir = settings.browser_profiles_dir / f"{cfg['platform'].lower()}_{safe_slug}"
    profile_dir.mkdir(parents=True, exist_ok=True)
    return await create_social_account(
        {
            "platform": cfg["platform"],
            "handle": cfg["handle"],
            "profile_dir": str(profile_dir),
            "daily_post_limit": cfg["daily_post_limit"],
            "min_interval_minutes": cfg["min_interval_minutes"],
            "warmup_stage": cfg["warmup_stage"],
            "status": "NEEDS_LOGIN",
        },
        db_path=db_path,
    )


async def auto_import_bounties(
    category: str = "STREAMERS",
    max_count: int = 4,
    bounty_ids: list[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Auto-import live Whop bounties into Campaigns + Live Radar sources under 1 bucket account."""
    bucket_account = await ensure_niche_bucket_account(category=category, db_path=db_path)
    candidates = scan_whop_bounties(category=category, resolve_vods=False)
    if bounty_ids:
        selected = [c for c in candidates if c["bounty_id"] in set(bounty_ids)]
    else:
        selected = candidates[:max_count]

    existing_campaigns = await list_campaigns(db_path=db_path)
    existing_sources = await list_sources(db_path=db_path)
    existing_camp_by_id = {int(c["id"]): c for c in existing_campaigns}
    existing_camp_names = {c["name"].lower(): c for c in existing_campaigns}
    existing_camp_uuids = {
        u: c
        for c in existing_campaigns
        if (u := extract_campaign_uuid(c.get("whop_campaign_url")))
    }
    existing_src_urls = {s["channel_url"].lower(): s for s in existing_sources}

    imported_campaigns: list[dict[str, Any]] = []
    imported_sources: list[dict[str, Any]] = []

    for b in selected:
        b_uuid = extract_campaign_uuid(b.get("whop_campaign_url")) or str(b.get("bounty_id") or "").lower()
        camp = existing_camp_uuids.get(b_uuid) or existing_camp_names.get(b["title"].lower())
        if camp is None:
            camp = await create_campaign(
                {
                    "name": b["title"],
                    "type": "BOUNTY",
                    "autonomy_mode": "COPILOT",
                    "score_threshold": 75,
                    "min_duration_sec": b["min_duration_sec"],
                    "max_duration_sec": b["max_duration_sec"],
                    "required_tags": b["required_tags"],
                    "whop_campaign_url": b["whop_campaign_url"],
                    "rpm_rate": b["rpm_rate"],
                    "editing_preset_json": {
                        "captions_style": "hormozi_yellow",
                        "enable_cold_open": True,
                        "enable_ai_intro": False,
                        "enable_broll": False,
                        "enable_chat_overlay": True,
                        "hash_randomize": True,
                        "bucket_category": b["category"],
                        "bucket_handle": bucket_account["handle"],
                        "live_status": {
                            "is_open": True,
                            "is_gta": bool(b.get("is_gta", False)),
                            "budget_remaining_usd": b.get("remaining_budget_usd"),
                            "budget_total_usd": b.get("total_budget_usd"),
                            "budget_remaining_pct": b.get("budget_remaining_pct"),
                            "creator_count": b.get("creator_count"),
                            "campaign_type": b.get("campaign_type"),
                        },
                    },
                    "status": "ACTIVE",
                },
                db_path=db_path,
            )
            existing_camp_by_id[int(camp["id"])] = camp
            existing_camp_names[camp["name"].lower()] = camp
            if b_uuid:
                existing_camp_uuids[b_uuid] = camp
            imported_campaigns.append(camp)

        src = existing_src_urls.get(b["channel_url"].lower())
        if src is None:
            src = await create_source(
                {
                    "campaign_id": camp["id"],
                    "platform": b["platform"],
                    "channel_url": b["channel_url"],
                    "streamer_name": b["creator_name"],
                    "spike_z_threshold": 2.6,
                },
                db_path=db_path,
            )
            existing_src_urls[src["channel_url"].lower()] = src
            imported_sources.append(src)
        else:
            prev_camp = existing_camp_by_id.get(int(src["campaign_id"]))
            prev_status = str((prev_camp or {}).get("status") or "").upper()
            if (
                int(src["campaign_id"]) != int(camp["id"])
                and prev_status in ("COMPLETED", "PAUSED")
                and str(camp.get("status") or "ACTIVE").upper() == "ACTIVE"
            ):
                updated_src = await update_source(
                    int(src["id"]),
                    {"campaign_id": int(camp["id"])},
                    db_path=db_path,
                )
                if updated_src:
                    src = updated_src
                    existing_src_urls[src["channel_url"].lower()] = src
                    imported_sources.append(src)

        if db_path is None:
            from app.ingestor.stream_monitor import stream_manager

            try:
                await stream_manager.start_source(src["id"], start_subprocess=True, db_path=db_path)
                refreshed = await get_source(src["id"], db_path=db_path)
                if refreshed:
                    src["is_live"] = refreshed["is_live"]
            except Exception as exc:
                logger.warning("Could not auto-start watcher for source %s: %s", src["id"], exc)

    return {
        "category": category.upper(),
        "bucket_account": bucket_account,
        "imported_campaigns": imported_campaigns,
        "imported_sources": imported_sources,
        "total_selected": len(selected),
    }
