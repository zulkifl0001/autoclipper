"""Auto B-roll stock fetcher (Pexels API) with local PIL topic card fallback."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

from app.config import settings

logger = logging.getLogger(__name__)


def _sanitize_slug(query: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", query.strip().lower()).strip("_")
    return slug[:48] or "highlight"


def _render_fallback_broll_card(search_query: str, out_path: Path) -> Path:
    """Create a sleek 860x480 topic callout card when no Pexels key or network asset is available."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (860, 480), (15, 20, 32, 235))
    draw = ImageDraw.Draw(img)

    # Top cyan/gold accent border & card frame
    draw.rectangle([(0, 0), (859, 479)], outline=(255, 215, 0, 255), width=6)
    draw.rectangle([(0, 0), (859, 76)], fill=(255, 215, 0, 255))

    font_header = ImageFont.load_default(size=34) if hasattr(ImageFont, "load_default") else ImageFont.load_default()
    font_body = ImageFont.load_default(size=42) if hasattr(ImageFont, "load_default") else ImageFont.load_default()

    try:
        draw.text((28, 18), "CONTEXT VISUAL", fill=(12, 16, 24, 255), font=font_header)
        label = search_query.strip().upper()[:38] or "VIRAL HIGHLIGHT"
        draw.text((36, 200), label, fill=(245, 248, 255, 255), font=font_body)
    except TypeError:
        # Older Pillow load_default() without size kwarg
        draw.text((28, 26), "CONTEXT VISUAL", fill=(12, 16, 24, 255))
        draw.text((36, 200), search_query.strip().upper()[:38], fill=(245, 248, 255, 255))

    img.save(str(out_path), format="PNG")
    return out_path


def _fetch_pexels_photo(search_query: str, out_path: Path) -> bool:
    if not settings.pexels_api_key:
        return False
    try:
        resp = httpx.get(
            "https://api.pexels.com/v1/search",
            params={"query": search_query, "orientation": "landscape", "per_page": 1},
            headers={"Authorization": settings.pexels_api_key},
            timeout=15.0,
        )
        resp.raise_for_status()
        photos = resp.json().get("photos") or []
        if not photos:
            return False
        img_url = photos[0]["src"].get("large") or photos[0]["src"].get("medium")
        if not img_url:
            return False
        img_resp = httpx.get(img_url, timeout=20.0)
        img_resp.raise_for_status()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(img_resp.content)
        return out_path.exists() and out_path.stat().st_size > 1000
    except Exception as exc:
        logger.info("Pexels fetch failed for '%s' (%s); using fallback card.", search_query, exc)
        return False


def prepare_broll_overlays(
    broll_cues: list[dict[str, Any]],
    clip_duration_sec: float,
    max_overlays: int = 2,
) -> list[dict[str, Any]]:
    """Resolve up to max_overlays B-roll image overlays from cache, Pexels, or fallback cards."""
    if not broll_cues:
        return []

    cache_dir = settings.assets_dir / "broll_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    overlays: list[dict[str, Any]] = []
    for cue in broll_cues[:max_overlays]:
        query = str(cue.get("search_query") or "viral moment").strip()
        start_s = max(0.2, float(cue.get("timestamp_sec") or 1.0))
        dur_s = min(3.0, max(1.2, float(cue.get("duration_sec") or 1.8)))
        end_s = min(max(start_s + 0.8, clip_duration_sec - 0.3), start_s + dur_s)
        if end_s <= start_s:
            continue

        slug = _sanitize_slug(query)
        jpg_path = cache_dir / f"{slug}.jpg"
        png_path = cache_dir / f"{slug}.png"

        asset_path: Path | None = None
        if jpg_path.exists() and jpg_path.stat().st_size > 1000:
            asset_path = jpg_path
        elif png_path.exists() and png_path.stat().st_size > 1000:
            asset_path = png_path
        elif _fetch_pexels_photo(query, jpg_path):
            asset_path = jpg_path
        else:
            asset_path = _render_fallback_broll_card(query, png_path)

        overlays.append(
            {
                "path": str(asset_path),
                "start_sec": round(start_s, 2),
                "end_sec": round(end_s, 2),
                "query": query,
            }
        )
    return overlays
