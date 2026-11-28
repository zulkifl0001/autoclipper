"""Automated ended-campaign retirement and niche-focused bounty auto-rotation."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.db.repositories import (
    create_campaign,
    create_source,
    get_campaign,
    list_campaigns,
    list_sources,
    update_campaign,
    update_source,
)
from app.ingestor import whop_scanner
from app.ingestor.stream_monitor import stream_manager
from app.ingestor.whop_scanner import extract_campaign_uuid

logger = logging.getLogger(__name__)

_GTA_KEYWORDS = (
    "gta",
    "gta 6",
    "gta vi",
    "grand theft",
    "vice city",
    "lucia",
    "boeshi",
    "bendadonnn",
    "yourrage",
)
_GENERIC_PLACEHOLDER_SLUGS = {
    "@gtavi",
    "@gta6",
    "@gta6movieedits",
    "@gta6xgtaclipperlogo",
    "@gtaviclipuplogo",
    "@clips",
    "@creator",
    "@clipper",
}


def _safe_preset_dict(campaign: dict[str, Any] | None) -> dict[str, Any]:
    if not campaign:
        return {}
    raw = campaign.get("editing_preset_json")
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw or "{}"))
        return dict(parsed) if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def is_gta_campaign(campaign: dict[str, Any] | None) -> bool:
    """Return True if a campaign is focused on GTA 6 or a core GTA 6 streamer."""
    if not campaign:
        return False
    preset = _safe_preset_dict(campaign)
    live_status = preset.get("live_status")
    if isinstance(live_status, dict) and isinstance(live_status.get("is_gta"), bool):
        if live_status["is_gta"]:
            return True
    comp = preset.get("compliance")
    creator_hint = str(comp.get("creator_name") or "") if isinstance(comp, dict) else ""
    blob = f"{campaign.get('name') or ''} {campaign.get('required_tags') or ''} {creator_hint}".lower()
    return any(tok in blob for tok in _GTA_KEYWORDS)


def _is_generic_channel_url(channel_url: str | None) -> bool:
    low = (channel_url or "").strip().lower().rstrip("/")
    if not low:
        return True
    slug = low.rsplit("/", 1)[-1]
    return slug in _GENERIC_PLACEHOLDER_SLUGS


class CampaignLifecycleManager:
    """Monitors live Content Rewards campaign status, retires closed ones, and rotates in new ones."""

    def __init__(self) -> None:
        self.enabled: bool = bool(settings.campaign_lifecycle_enabled)
        self.poll_interval_sec: int = max(60, int(settings.campaign_lifecycle_interval_sec))
        self.focus_niche: str = str(settings.campaign_focus_niche or "GTA6").upper()
        self.auto_rotate_new: bool = bool(settings.campaign_auto_rotate_new)
        self.target_active_campaigns: int = max(1, min(10, int(settings.campaign_target_active_count)))
        self.include_logo_campaigns: bool = bool(settings.campaign_include_logo_campaigns)
        self.running: bool = False
        self.last_sync_at: str | None = None
        self.last_summary: dict[str, Any] | None = None
        self.last_error: str | None = None
        self.recent_events: list[dict[str, str]] = []
        self._initial_delay_sec: float = 45.0
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    def _record_event(self, level: str, message: str) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "message": message,
        }
        self.recent_events.insert(0, entry)
        self.recent_events = self.recent_events[:30]

    def configure(
        self,
        *,
        enabled: bool | None = None,
        poll_interval_sec: int | None = None,
        focus_niche: str | None = None,
        auto_rotate_new: bool | None = None,
        target_active_campaigns: int | None = None,
        include_logo_campaigns: bool | None = None,
    ) -> None:
        if enabled is not None:
            self.enabled = bool(enabled)
        if poll_interval_sec is not None:
            self.poll_interval_sec = max(60, min(86400, int(poll_interval_sec)))
        if focus_niche is not None:
            norm = str(focus_niche).strip().upper()
            if norm in ("GTA6", "STREAMERS", "ALL"):
                self.focus_niche = norm
        if auto_rotate_new is not None:
            self.auto_rotate_new = bool(auto_rotate_new)
        if target_active_campaigns is not None:
            self.target_active_campaigns = max(1, min(10, int(target_active_campaigns)))
        if include_logo_campaigns is not None:
            self.include_logo_campaigns = bool(include_logo_campaigns)
        self._record_event(
            "info",
            f"Configured lifecycle: enabled={self.enabled}, focus={self.focus_niche}, "
            f"auto_rotate={self.auto_rotate_new}, target={self.target_active_campaigns}, "
            f"include_logo={self.include_logo_campaigns}",
        )

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._loop(), name="autoclipper-campaign-lifecycle")

    async def stop(self) -> None:
        self.running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        # Defer first remote sync after boot so fast startup/unit tests never hit network unnecessarily.
        await asyncio.sleep(self._initial_delay_sec)
        while self.running:
            if self.enabled:
                try:
                    await self.sync_and_rotate(
                        force_refresh=True,
                        rotate_new=self.auto_rotate_new,
                        start_monitors=True,
                    )
                except Exception as exc:
                    self.last_error = str(exc)
                    self._record_event("error", f"Lifecycle sync error: {exc}")
                    logger.exception("Campaign lifecycle loop error")
            await asyncio.sleep(max(60, int(self.poll_interval_sec)))

    async def retire_campaign(
        self,
        campaign_id: int,
        *,
        status: str = "COMPLETED",
        reason: str = "",
        live_data: dict[str, Any] | None = None,
        db_path: Path | None = None,
    ) -> dict[str, Any] | None:
        """Mark an ended/paused campaign inactive, store live metadata, and stop its stream monitors."""
        camp = await get_campaign(campaign_id, db_path=db_path)
        if not camp:
            return None

        target_status = status if status in ("COMPLETED", "PAUSED") else "COMPLETED"
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        preset = _safe_preset_dict(camp)
        prev_live = preset.get("live_status") if isinstance(preset.get("live_status"), dict) else {}
        merged_live = {
            **prev_live,
            **(live_data or {}),
            "is_open": False,
            "closed_reason": reason or prev_live.get("closed_reason") or target_status.lower(),
            "checked_at": now_str,
        }
        preset["live_status"] = merged_live

        updated = await update_campaign(
            campaign_id,
            {"status": target_status, "editing_preset_json": preset},
            db_path=db_path,
        )
        try:
            await stream_manager.stop_sources_for_campaign(
                campaign_id,
                purge_buffers=(db_path is None),
                db_path=db_path,
            )
        except Exception as exc:
            logger.debug("Monitor shutdown during retire skipped for camp #%s: %s", campaign_id, exc)

        self._record_event(
            "warning",
            f"Retired campaign #{campaign_id} ({camp['name']}) -> {target_status} ({merged_live['closed_reason']})",
        )
        return updated

    async def sync_and_rotate(
        self,
        db_path: Path | None = None,
        *,
        force_refresh: bool = False,
        rotate_new: bool | None = None,
        start_monitors: bool = True,
    ) -> dict[str, Any]:
        """Verify all ACTIVE bounty campaigns on Content Rewards and rotate in open niche campaigns."""
        async with self._lock:
            now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            self.last_sync_at = now_str
            self.last_error = None
            do_rotate = self.auto_rotate_new if rotate_new is None else bool(rotate_new)

            campaigns = await list_campaigns(db_path=db_path)
            retired: list[dict[str, Any]] = []
            checked_count = 0

            for camp in campaigns:
                if str(camp.get("status") or "").upper() != "ACTIVE":
                    continue
                if str(camp.get("type") or "").upper() != "BOUNTY":
                    continue
                whop_url = str(camp.get("whop_campaign_url") or "").strip()
                if not whop_url:
                    continue

                checked_count += 1
                live = await asyncio.to_thread(
                    whop_scanner.fetch_campaign_live_status,
                    whop_url,
                    use_cache=not force_refresh,
                )
                if live.get("error"):
                    continue

                camp_id = int(camp["id"])
                if live.get("is_open") is False:
                    live_status = str(live.get("status") or "").lower()
                    closed_reason = str(live.get("closed_reason") or live_status or "closed").lower()
                    rem_pct = live.get("budget_remaining_pct")
                    if (
                        live_status == "paused"
                        and closed_reason != "budget_exhausted"
                        and (rem_pct is None or float(rem_pct) >= 5.0)
                    ):
                        new_status = "PAUSED"
                    else:
                        new_status = "COMPLETED"
                    await self.retire_campaign(
                        camp_id,
                        status=new_status,
                        reason=closed_reason,
                        live_data=live,
                        db_path=db_path,
                    )
                    retired.append(
                        {
                            "campaign_id": camp_id,
                            "name": camp["name"],
                            "new_status": new_status,
                            "reason": closed_reason,
                        }
                    )
                else:
                    preset = _safe_preset_dict(camp)
                    prev_live = (
                        preset.get("live_status")
                        if isinstance(preset.get("live_status"), dict)
                        else {}
                    )
                    preset["live_status"] = {
                        **prev_live,
                        **{
                            k: v
                            for k, v in live.items()
                            if v is not None
                            and k
                            in (
                                "is_open",
                                "status",
                                "closed_reason",
                                "campaign_type",
                                "budget_total_usd",
                                "budget_spent_usd",
                                "budget_remaining_usd",
                                "budget_remaining_pct",
                                "creator_count",
                                "min_creator_views",
                                "allowed_platforms",
                                "is_gta",
                                "requires_application",
                            )
                        },
                        "checked_at": now_str,
                    }
                    await update_campaign(
                        camp_id,
                        {"editing_preset_json": preset},
                        db_path=db_path,
                    )

            # Refresh inventory after retirements
            campaigns = await list_campaigns(db_path=db_path)
            sources = await list_sources(db_path=db_path)
            campaigns_by_id = {int(c["id"]): c for c in campaigns}

            active_bounties = [
                c
                for c in campaigns
                if str(c.get("status") or "").upper() == "ACTIVE"
                and str(c.get("type") or "").upper() == "BOUNTY"
            ]
            if self.focus_niche == "GTA6":
                active_focus = [c for c in active_bounties if is_gta_campaign(c)]
            else:
                active_focus = active_bounties
            active_focus_count = len(active_focus)

            rotated: list[dict[str, Any]] = []
            if do_rotate and active_focus_count < self.target_active_campaigns:
                needed = self.target_active_campaigns - active_focus_count
                known_uuids = {
                    u
                    for c in campaigns
                    if (u := extract_campaign_uuid(c.get("whop_campaign_url")))
                }
                known_urls = {
                    str(c.get("whop_campaign_url") or "").strip().lower()
                    for c in campaigns
                    if c.get("whop_campaign_url")
                }
                known_names = {
                    re.sub(r"^\$\$", "$", str(c.get("name") or "").strip()).lower()
                    for c in campaigns
                    if c.get("name")
                }
                sources_by_url = {str(s["channel_url"]).strip().lower(): s for s in sources}

                candidates = await asyncio.to_thread(
                    whop_scanner.scan_whop_bounties,
                    category=self.focus_niche,
                    resolve_vods=False,
                    force_refresh=force_refresh,
                )

                for cand in candidates:
                    if len(rotated) >= needed:
                        break
                    url = str(cand.get("whop_campaign_url") or "").strip()
                    uuid = extract_campaign_uuid(url) or str(cand.get("bounty_id") or "").lower()
                    title_clean = re.sub(r"^\$\$", "$", str(cand.get("title") or "").strip())
                    if (
                        (uuid and uuid in known_uuids)
                        or (url and url.lower() in known_urls)
                        or (title_clean.lower() in known_names)
                    ):
                        continue
                    if not cand.get("is_english", True):
                        continue
                    if cand.get("requires_application", False):
                        continue
                    if cand.get("is_audio_campaign", False):
                        continue
                    if cand.get("is_logo_campaign", False) and not self.include_logo_campaigns:
                        continue
                    if float(cand.get("budget_remaining_pct", 0.0)) < 25.0:
                        continue
                    c_count = cand.get("creator_count")
                    if c_count is not None and int(c_count) >= 1000:
                        continue
                    if not cand.get("is_logo_campaign", False) and _is_generic_channel_url(
                        cand.get("channel_url")
                    ):
                        continue

                    live = await asyncio.to_thread(
                        whop_scanner.fetch_campaign_live_status,
                        url,
                        use_cache=not force_refresh,
                    )
                    if live.get("is_open") is False:
                        continue
                    if live.get("requires_application", False):
                        continue
                    min_views = live.get("min_creator_views")
                    if min_views is not None and int(min_views) >= 1_000_000:
                        continue
                    max_subs = live.get("max_submissions_per_user")
                    if max_subs is not None and int(max_subs) <= 1:
                        continue

                    raw_allowed = live.get("allowed_platforms") or cand.get("platforms") or [
                        "TIKTOK",
                        "YOUTUBE",
                        "INSTAGRAM",
                    ]
                    allowed_platforms = [
                        str(p).upper()
                        for p in raw_allowed
                        if str(p).upper() in ("TIKTOK", "YOUTUBE", "INSTAGRAM")
                    ] or ["TIKTOK", "YOUTUBE", "INSTAGRAM"]

                    req_hashtags = [
                        t for t in str(cand.get("required_tags") or "").split() if t.startswith("#")
                    ]
                    creator_name = str(cand.get("creator_name") or "").strip()
                    preset = {
                        "captions_style": "hormozi_yellow",
                        "enable_cold_open": True,
                        "enable_ai_intro": False,
                        "enable_broll": False,
                        "enable_chat_overlay": True,
                        "hash_randomize": True,
                        "bucket_category": cand.get("category") or "STREAMERS",
                        "compliance": {
                            "allowed_platforms": allowed_platforms,
                            "creator_name": creator_name,
                            "required_creator_mentions": [creator_name] if creator_name else [],
                            "required_hashtags": req_hashtags,
                            "forbid_ai_voice": True,
                            "english_only": True,
                        },
                        "live_status": {
                            **live,
                            "is_open": True,
                            "is_gta": bool(cand.get("is_gta", False)),
                            "budget_remaining_usd": live.get("budget_remaining_usd")
                            if live.get("budget_remaining_usd") is not None
                            else cand.get("remaining_budget_usd"),
                            "budget_total_usd": live.get("budget_total_usd")
                            if live.get("budget_total_usd") is not None
                            else cand.get("total_budget_usd"),
                            "budget_remaining_pct": live.get("budget_remaining_pct")
                            if live.get("budget_remaining_pct") is not None
                            else cand.get("budget_remaining_pct"),
                            "creator_count": live.get("creator_count")
                            if live.get("creator_count") is not None
                            else cand.get("creator_count"),
                            "campaign_type": live.get("campaign_type") or cand.get("campaign_type"),
                            "checked_at": now_str,
                        },
                    }
                    new_camp = await create_campaign(
                        {
                            "name": title_clean or cand["title"],
                            "type": "BOUNTY",
                            "autonomy_mode": "AUTOPILOT",
                            "score_threshold": 75,
                            "min_duration_sec": int(cand.get("min_duration_sec") or 18),
                            "max_duration_sec": int(cand.get("max_duration_sec") or 55),
                            "required_tags": cand.get("required_tags") or "#gta6 #clips",
                            "whop_campaign_url": url,
                            "rpm_rate": float(cand.get("rpm_rate") or 1.0),
                            "editing_preset_json": preset,
                            "status": "ACTIVE",
                        },
                        db_path=db_path,
                    )
                    campaigns_by_id[int(new_camp["id"])] = new_camp
                    if uuid:
                        known_uuids.add(uuid)
                    if url:
                        known_urls.add(url.lower())
                    known_names.add(str(new_camp["name"]).lower())

                    chan_url = str(cand.get("channel_url") or "").strip()
                    src = sources_by_url.get(chan_url.lower())
                    if src is not None:
                        prev_camp = campaigns_by_id.get(int(src["campaign_id"]))
                        prev_status = str((prev_camp or {}).get("status") or "").upper()
                        if prev_status in ("COMPLETED", "PAUSED"):
                            updated_src = await update_source(
                                int(src["id"]),
                                {"campaign_id": int(new_camp["id"])},
                                db_path=db_path,
                            )
                            if updated_src:
                                src = updated_src
                                sources_by_url[chan_url.lower()] = src
                    elif chan_url:
                        src = await create_source(
                            {
                                "campaign_id": int(new_camp["id"]),
                                "platform": str(cand.get("platform") or "TWITCH").upper(),
                                "channel_url": chan_url,
                                "streamer_name": creator_name or "Streamer",
                                "spike_z_threshold": 2.6,
                            },
                            db_path=db_path,
                        )
                        sources_by_url[chan_url.lower()] = src

                    if start_monitors and db_path is None and src is not None:
                        try:
                            await stream_manager.start_source(
                                int(src["id"]), start_subprocess=True
                            )
                        except Exception as exc:
                            logger.warning(
                                "Could not start watcher for rotated source %s: %s", src["id"], exc
                            )

                    active_focus_count += 1
                    rotated.append(
                        {
                            "campaign_id": int(new_camp["id"]),
                            "name": new_camp["name"],
                            "rpm_rate": new_camp["rpm_rate"],
                            "whop_campaign_url": url,
                            "source_id": int(src["id"]) if src else None,
                            "channel_url": chan_url,
                        }
                    )
                    self._record_event(
                        "info",
                        f"Auto-rotated into {self.focus_niche} campaign #{new_camp['id']} ({new_camp['name']})",
                    )

            summary = {
                "synced_at": now_str,
                "checked_count": checked_count,
                "retired": retired,
                "rotated": rotated,
                "active_focus_count": active_focus_count,
                "target_active_campaigns": self.target_active_campaigns,
                "focus_niche": self.focus_niche,
            }
            self.last_summary = summary
            return summary

    def quick_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "poll_interval_sec": self.poll_interval_sec,
            "focus_niche": self.focus_niche,
            "auto_rotate_new": self.auto_rotate_new,
            "target_active_campaigns": self.target_active_campaigns,
            "include_logo_campaigns": self.include_logo_campaigns,
            "running": self.running,
            "last_sync_at": self.last_sync_at,
            "last_error": self.last_error,
        }

    def status(self) -> dict[str, Any]:
        return {
            **self.quick_status(),
            "last_summary": self.last_summary,
            "recent_events": list(self.recent_events),
        }


campaign_lifecycle = CampaignLifecycleManager()
