"""Paced publishing scheduler, warmup limiter, and Whop bounty claim orchestrator."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.db.repositories import (
    count_account_publications_today,
    create_publication,
    get_campaign,
    get_clip,
    get_latest_publication_for_account,
    get_publication,
    get_social_account,
    list_social_accounts,
    update_clip_status,
    update_publication,
)
from app.ingestor import whop_scanner
from app.publisher.campaign_compliance import (
    build_compliant_social_copy,
    evaluate_clip_compliance,
)
from app.publisher.instagram_uploader import upload_to_instagram
from app.publisher.tiktok_uploader import upload_to_tiktok
from app.publisher.whop_claimer import submit_whop_bounty_claim
from app.publisher.youtube_uploader import upload_to_youtube

logger = logging.getLogger(__name__)
_account_locks: dict[int, asyncio.Lock] = {}


def _get_account_lock(account_id: int) -> asyncio.Lock:
    lock = _account_locks.get(account_id)
    if lock is None:
        lock = asyncio.Lock()
        _account_locks[account_id] = lock
    return lock


def _warmup_daily_cap(account: dict[str, Any]) -> int:
    stage = int(account.get("warmup_stage") or 1)
    daily_limit = int(account.get("daily_post_limit") or 4)
    if stage <= 1:
        return min(1, daily_limit)
    if stage == 2:
        return min(2, daily_limit)
    return daily_limit


def _parse_utc_ts(raw: Any) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def compute_next_schedule_slot(
    account: dict[str, Any],
    published_today: int,
    last_pub: dict[str, Any] | None,
) -> tuple[bool, str]:
    """Return (within_daily_cap, ISO_UTC_timestamp) with human-like randomized jitter."""
    cap = _warmup_daily_cap(account)
    now = datetime.now(timezone.utc)
    jitter_minutes = random.randint(-10, 20)
    min_gap = int(account.get("min_interval_minutes") or 150)

    if published_today >= cap:
        tomorrow = (now + timedelta(days=1)).replace(hour=14, minute=0, second=0, microsecond=0)
        slot = tomorrow + timedelta(minutes=max(0, jitter_minutes))
        return False, slot.strftime("%Y-%m-%d %H:%M:%S")

    base_dt = now
    if last_pub:
        ref_str = last_pub.get("scheduled_for") or last_pub.get("published_at")
        parsed = _parse_utc_ts(ref_str)
        if parsed is not None:
            candidate = parsed + timedelta(minutes=max(15, min_gap + jitter_minutes))
            if candidate > base_dt:
                base_dt = candidate

    return True, base_dt.strftime("%Y-%m-%d %H:%M:%S")


async def is_account_ready_to_publish(
    account: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Check whether an account is ACTIVE, under its daily warmup cap, and past cooldown."""
    account_id = int(account["id"])
    cap = _warmup_daily_cap(account)
    published_today = await count_account_publications_today(account_id, db_path=db_path)
    last_pub = await get_latest_publication_for_account(account_id, db_path=db_path)
    _, next_slot_ts = compute_next_schedule_slot(account, published_today, last_pub)

    if str(account.get("status") or "").upper() != "ACTIVE":
        return {
            "ready": False,
            "reason": f"Account status is {account.get('status')}",
            "published_today": published_today,
            "daily_cap": cap,
            "next_slot_ts": next_slot_ts,
        }

    if published_today >= cap:
        return {
            "ready": False,
            "reason": f"Daily warmup cap reached ({published_today}/{cap})",
            "published_today": published_today,
            "daily_cap": cap,
            "next_slot_ts": next_slot_ts,
        }

    if last_pub and last_pub.get("published_at"):
        last_dt = _parse_utc_ts(last_pub["published_at"])
        min_gap = int(account.get("min_interval_minutes") or 150)
        if last_dt is not None:
            now = datetime.now(timezone.utc)
            unlock_at = last_dt + timedelta(minutes=min_gap)
            if now < unlock_at:
                remaining = max(1, int((unlock_at - now).total_seconds() // 60))
                return {
                    "ready": False,
                    "reason": f"Cooldown active ({remaining}m remaining)",
                    "published_today": published_today,
                    "daily_cap": cap,
                    "next_slot_ts": unlock_at.strftime("%Y-%m-%d %H:%M:%S"),
                }

    return {
        "ready": True,
        "reason": "Ready",
        "published_today": published_today,
        "daily_cap": cap,
        "next_slot_ts": next_slot_ts,
    }


def _build_social_copy(clip: dict[str, Any], campaign: dict[str, Any]) -> tuple[str, str]:
    return build_compliant_social_copy(clip, campaign)


async def publish_or_schedule_clip(
    clip_id: int,
    account_id: int,
    immediate: bool = True,
    dry_run: bool = True,
    publication_id: int | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Publish a clip immediately or pace-schedule it, then auto-submit Whop bounty claims."""
    clip = await get_clip(clip_id, db_path=db_path)
    if not clip:
        raise ValueError(f"Clip {clip_id} not found")

    campaign = await get_campaign(clip["campaign_id"], db_path=db_path)
    if not campaign:
        raise ValueError(f"Campaign {clip['campaign_id']} not found")

    account = await get_social_account(account_id, db_path=db_path)
    if not account:
        raise ValueError(f"Social account {account_id} not found")

    published_today = await count_account_publications_today(account_id, db_path=db_path)
    last_pub = await get_latest_publication_for_account(account_id, db_path=db_path)
    _, slot_ts = compute_next_schedule_slot(account, published_today, last_pub)

    if not immediate:
        pub = await create_publication(
            {
                "clip_id": clip_id,
                "account_id": account_id,
                "scheduled_for": slot_ts,
                "whop_submission_status": "PENDING"
                if campaign.get("type") == "BOUNTY" and campaign.get("whop_campaign_url")
                else "N/A",
            },
            db_path=db_path,
        )
        await update_clip_status(clip_id, status="SCHEDULED", db_path=db_path)
        return pub

    async with _get_account_lock(account_id):
        platform = str(account["platform"]).upper()
        comp = evaluate_clip_compliance(clip, campaign, platform=platform)
        if not comp["compliant"] and (not dry_run or comp["rules"]["has_explicit_brief"]):
            raise ValueError("; ".join(comp["reasons"]))

        if (
            not dry_run
            and campaign.get("type") == "BOUNTY"
            and whop_scanner.is_real_campaign_url(campaign.get("whop_campaign_url"))
        ):
            live = await asyncio.to_thread(
                whop_scanner.fetch_campaign_live_status,
                str(campaign["whop_campaign_url"]),
                use_cache=True,
            )
            if live.get("is_open") is False:
                from app.ingestor.campaign_lifecycle import campaign_lifecycle

                reason = str(live.get("closed_reason") or live.get("status") or "closed")
                await campaign_lifecycle.retire_campaign(
                    int(campaign["id"]),
                    status="COMPLETED",
                    reason=reason,
                    live_data=live,
                    db_path=db_path,
                )
                raise RuntimeError(
                    f"CAMPAIGN_ENDED: '{campaign['name']}' is closed ({reason}); skipped upload and retired campaign."
                )

        title, caption = _build_social_copy(clip, campaign)
        if platform == "TIKTOK":
            upload_res = await upload_to_tiktok(account, clip, caption, dry_run=dry_run)
        elif platform == "YOUTUBE":
            upload_res = await upload_to_youtube(account, clip, title, caption, dry_run=dry_run)
        elif platform == "INSTAGRAM":
            upload_res = await upload_to_instagram(account, clip, caption, dry_run=dry_run)
        else:
            raise ValueError(f"Platform {platform} cannot publish video posts directly")

        post_url = upload_res["post_url"]
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

        whop_status = "N/A"
        if campaign.get("type") == "BOUNTY" and campaign.get("whop_campaign_url"):
            if upload_res.get("is_draft"):
                whop_status = "PENDING"
            else:
                all_accts = await list_social_accounts(db_path=db_path)
                whop_acct = next((a for a in all_accts if a["platform"] == "WHOP"), None)
                try:
                    claim_res = await submit_whop_bounty_claim(
                        str(campaign["whop_campaign_url"]),
                        post_url,
                        whop_account=whop_acct,
                        dry_run=dry_run,
                    )
                    whop_status = claim_res["whop_submission_status"]
                except Exception as exc:
                    logger.warning("Whop claim failed after upload (%s): %s", post_url, exc)
                    whop_status = "FAILED"
                    err_low = str(exc).lower()
                    if any(
                        tok in err_low
                        for tok in (
                            "submissions are closed",
                            "ended or removed",
                            "out of budget",
                            "button is disabled",
                        )
                    ):
                        from app.ingestor.campaign_lifecycle import campaign_lifecycle

                        await campaign_lifecycle.retire_campaign(
                            int(campaign["id"]),
                            status="COMPLETED",
                            reason="whop_claim_closed",
                            db_path=db_path,
                        )

        if publication_id is not None:
            pub = await update_publication(
                publication_id,
                {
                    "published_at": now_str,
                    "post_url": post_url,
                    "whop_submission_status": whop_status,
                },
                db_path=db_path,
            )
            if not pub:
                raise ValueError(f"Publication {publication_id} not found")
        else:
            pub = await create_publication(
                {
                    "clip_id": clip_id,
                    "account_id": account_id,
                    "scheduled_for": slot_ts,
                    "published_at": now_str,
                    "post_url": post_url,
                    "whop_submission_status": whop_status,
                },
                db_path=db_path,
            )
        await update_clip_status(clip_id, status="PUBLISHED", db_path=db_path)
        return (await update_publication(pub["id"], {"post_url": post_url}, db_path=db_path)) or pub


async def retry_whop_claim(
    publication_id: int,
    dry_run: bool = False,
    post_url_override: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Retry Whop bounty submission for an already-published clip URL."""
    pub = await get_publication(publication_id, db_path=db_path)
    if not pub:
        raise ValueError(f"Publication {publication_id} not found")
    post_url = (post_url_override or str(pub.get("post_url") or "")).strip()
    if not post_url:
        raise ValueError("Publication has no post_url to submit to Whop")

    clip = await get_clip(int(pub["clip_id"]), db_path=db_path)
    if not clip:
        raise ValueError(f"Clip {pub['clip_id']} not found")
    campaign = await get_campaign(int(clip["campaign_id"]), db_path=db_path)
    if not campaign or not campaign.get("whop_campaign_url"):
        raise ValueError("Clip campaign has no whop_campaign_url")

    all_accts = await list_social_accounts(db_path=db_path)
    whop_acct = next((a for a in all_accts if a["platform"] == "WHOP"), None)

    claim_res = await submit_whop_bounty_claim(
        str(campaign["whop_campaign_url"]),
        post_url,
        whop_account=whop_acct,
        dry_run=dry_run,
    )
    patch: dict[str, Any] = {"whop_submission_status": claim_res["whop_submission_status"]}
    if post_url_override and post_url_override.strip():
        patch["post_url"] = post_url
    updated = await update_publication(publication_id, patch, db_path=db_path)
    return updated or pub
