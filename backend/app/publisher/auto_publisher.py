"""Background Auto-Publisher worker respecting warmup caps, pacing cooldowns, and Whop claims."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.analyzer.hype_factor import compute_clip_hype_factor
from app.db.repositories import (
    has_account_published_clip,
    list_campaigns,
    list_clips,
    list_due_scheduled_publications,
    list_publications,
    list_social_accounts,
    update_clip_metadata,
    update_social_account,
)
from app.ingestor.campaign_lifecycle import is_gta_campaign
from app.publisher.campaign_compliance import evaluate_clip_compliance
from app.publisher.scheduler import (
    is_account_ready_to_publish,
    publish_or_schedule_clip,
    retry_whop_claim,
)
from app.publisher.whop_claimer import is_real_post_url

logger = logging.getLogger(__name__)


def _parse_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class AutoPublisherManager:
    """Manages periodic automatic clip publishing across warmed-up social accounts."""

    def __init__(self) -> None:
        self.enabled: bool = False
        self.dry_run: bool = False
        self.poll_interval_sec: int = 60
        self.include_review_high_score: bool = False
        self.running: bool = False
        self.last_cycle_at: str | None = None
        self.last_action: str | None = None
        self.last_error: str | None = None
        self.recent_events: list[dict[str, str]] = []
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._last_whop_retry_ts: dict[int, float] = {}
        self.whop_retry_min_age_sec: int = 180
        self.whop_retry_max_age_sec: int = 1710
        self.whop_retry_cooldown_sec: int = 180
        self._failed_clip_cooldown: dict[tuple[int, int], float] = {}
        self._account_cooldown_until: dict[int, float] = {}
        self.clip_failure_cooldown_sec: int = 1800

    def _record_event(self, level: str, message: str) -> None:
        entry = {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "message": message,
        }
        self.recent_events.insert(0, entry)
        self.recent_events = self.recent_events[:25]

    def configure(
        self,
        *,
        enabled: bool | None = None,
        dry_run: bool | None = None,
        poll_interval_sec: int | None = None,
        include_review_high_score: bool | None = None,
    ) -> None:
        if enabled is not None:
            self.enabled = bool(enabled)
        if dry_run is not None:
            self.dry_run = bool(dry_run)
        if poll_interval_sec is not None:
            self.poll_interval_sec = max(10, min(3600, int(poll_interval_sec)))
        if include_review_high_score is not None:
            self.include_review_high_score = bool(include_review_high_score)
        self._record_event(
            "info",
            f"Configured auto-publisher: enabled={self.enabled}, dry_run={self.dry_run}, "
            f"poll={self.poll_interval_sec}s, include_review={self.include_review_high_score}",
        )

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._loop(), name="autoclipper-autopublisher")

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
        while self.running:
            if self.enabled:
                try:
                    await self.run_cycle_once()
                except Exception as exc:
                    self.last_error = str(exc)
                    self._record_event("error", f"Auto-publisher cycle error: {exc}")
                    logger.exception("Auto-publisher loop error")
            await asyncio.sleep(max(10, int(self.poll_interval_sec)))

    def _is_clip_eligible(
        self,
        clip: dict[str, Any],
        campaign: dict[str, Any] | None,
        platform: str | None = None,
    ) -> bool:
        if not campaign or str(campaign.get("status") or "ACTIVE") != "ACTIVE":
            return False
        if not bool(clip.get("qc_passed")):
            return False
        mp4_path = clip.get("rendered_mp4_path")
        if not mp4_path or not Path(str(mp4_path)).exists():
            return False

        status = str(clip.get("status") or "").upper()
        if status in ("APPROVED", "SCHEDULED"):
            return evaluate_clip_compliance(clip, campaign, platform=platform)["compliant"]

        autonomy = str(campaign.get("autonomy_mode") or "COPILOT").upper()
        if status == "REVIEW" and (
            autonomy in ("AUTOPILOT", "BLITZ") or self.include_review_high_score
        ):
            score = int(clip.get("virality_score") or 0)
            threshold = int(campaign.get("score_threshold") or 75)
            if score < threshold:
                return False
            return evaluate_clip_compliance(clip, campaign, platform=platform)["compliant"]

        return False

    async def retry_recent_failed_whop_claims(
        self, db_path: Path | None = None
    ) -> list[dict[str, Any]]:
        """Retry Content Rewards claims for recently published clips inside the 30m window."""
        now_utc = datetime.now(timezone.utc)
        pubs = await list_publications(db_path=db_path)
        campaigns = {int(c["id"]): c for c in await list_campaigns(db_path=db_path)}
        retried: list[dict[str, Any]] = []

        for pub in pubs:
            pub_id = int(pub["id"])
            whop_st = str(pub.get("whop_submission_status") or "").upper()
            if whop_st not in ("FAILED", "PENDING"):
                continue

            pub_dt = _parse_utc(pub.get("published_at"))
            if pub_dt is None:
                continue
            age_sec = (now_utc - pub_dt).total_seconds()
            if age_sec < self.whop_retry_min_age_sec or age_sec > self.whop_retry_max_age_sec:
                continue

            post_url = str(pub.get("post_url") or "").strip()
            if not post_url or (not self.dry_run and not is_real_post_url(post_url)):
                continue

            camp_id = pub.get("campaign_id")
            camp = campaigns.get(int(camp_id)) if camp_id is not None else None
            if (
                not camp
                or str(camp.get("status") or "").upper() != "ACTIVE"
                or str(camp.get("type") or "").upper() != "BOUNTY"
                or not camp.get("whop_campaign_url")
            ):
                continue

            last_try = self._last_whop_retry_ts.get(pub_id)
            if last_try is not None and (time.monotonic() - last_try) < self.whop_retry_cooldown_sec:
                continue

            self._last_whop_retry_ts[pub_id] = time.monotonic()
            try:
                updated = await retry_whop_claim(pub_id, dry_run=self.dry_run, db_path=db_path)
                new_status = str(updated.get("whop_submission_status") or whop_st).upper()
                if new_status == "SUBMITTED":
                    msg = f"Auto-claimed delayed Whop bounty for pub #{pub_id} ({post_url}) -> SUBMITTED"
                    self.last_action = msg
                    self._record_event("info", msg)
                    retried.append(
                        {
                            "publication_id": pub_id,
                            "clip_id": pub.get("clip_id"),
                            "platform": pub.get("account_platform"),
                            "whop_submission_status": "SUBMITTED",
                        }
                    )
                else:
                    msg = f"Delayed Whop retry for pub #{pub_id} still pending: status={new_status}"
                    self._record_event("warning", msg)
                    retried.append(
                        {
                            "publication_id": pub_id,
                            "clip_id": pub.get("clip_id"),
                            "platform": pub.get("account_platform"),
                            "whop_submission_status": new_status,
                            "error": msg,
                        }
                    )
            except Exception as exc:
                msg = f"Delayed Whop retry for pub #{pub_id} still pending: {exc}"
                self._record_event("warning", msg)
                retried.append(
                    {
                        "publication_id": pub_id,
                        "clip_id": pub.get("clip_id"),
                        "platform": pub.get("account_platform"),
                        "whop_submission_status": "FAILED",
                        "error": str(exc),
                    }
                )

        return retried

    async def run_cycle_once(self, db_path: Path | None = None) -> dict[str, Any]:
        """Run one safe publishing pass across all ACTIVE social accounts."""
        async with self._lock:
            now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            self.last_cycle_at = now_str
            self.last_error = None

            whop_retried = await self.retry_recent_failed_whop_claims(db_path=db_path)

            accounts = await list_social_accounts(db_path=db_path)
            publishable_accounts = [
                a
                for a in accounts
                if str(a.get("platform") or "").upper() != "WHOP"
                and str(a.get("status") or "").upper() == "ACTIVE"
            ]
            campaigns = {int(c["id"]): c for c in await list_campaigns(db_path=db_path)}
            raw_clips = await list_clips(db_path=db_path)

            # Backfill missing hype_factor on eligible clips with existing MP4s on disk
            for clip in raw_clips:
                camp = campaigns.get(int(clip["campaign_id"]))
                if not self._is_clip_eligible(clip, camp):
                    continue
                if float(clip.get("hype_factor") or 0.0) > 0.0:
                    continue
                mp4_path = str(clip.get("rendered_mp4_path") or "")
                try:
                    words = json.loads(clip.get("transcript_json") or "[]")
                except Exception:
                    words = []
                hype = await asyncio.to_thread(
                    compute_clip_hype_factor,
                    mp4_path,
                    words if isinstance(words, list) else [],
                    clip.get("duration_sec"),
                )
                clip["hype_factor"] = float(hype["total_hype_factor"])
                try:
                    sb = json.loads(clip.get("score_breakdown_json") or "{}")
                    if not isinstance(sb, dict):
                        sb = {}
                except Exception:
                    sb = {}
                sb["hype_factor"] = hype
                await update_clip_metadata(
                    int(clip["id"]),
                    {"hype_factor": clip["hype_factor"], "score_breakdown_json": sb},
                    db_path=db_path,
                )

            clips = sorted(
                raw_clips,
                key=lambda c: (
                    1 if is_gta_campaign(campaigns.get(int(c["campaign_id"]))) else 0,
                    float(c.get("hype_factor") or 0.0),
                    int(c.get("virality_score") or 0),
                    int(c.get("id") or 0),
                ),
                reverse=True,
            )

            published: list[dict[str, Any]] = []
            skipped: list[dict[str, Any]] = []
            errors: list[dict[str, Any]] = []

            for acct in publishable_accounts:
                acct_id = int(acct["id"])
                platform = str(acct["platform"]).upper()
                now_mono = time.monotonic()
                acct_cd_until = self._account_cooldown_until.get(acct_id, 0.0)
                if now_mono < acct_cd_until:
                    rem_min = max(1, int((acct_cd_until - now_mono) // 60))
                    skipped.append(
                        {
                            "account_id": acct_id,
                            "platform": platform,
                            "handle": acct["handle"],
                            "reason": f"Failure backoff active ({rem_min}m remaining)",
                        }
                    )
                    continue

                readiness = await is_account_ready_to_publish(acct, db_path=db_path)
                if not readiness["ready"]:
                    skipped.append(
                        {
                            "account_id": acct_id,
                            "platform": platform,
                            "handle": acct["handle"],
                            "reason": readiness["reason"],
                        }
                    )
                    continue

                due_items = await list_due_scheduled_publications(
                    account_id=acct_id, db_path=db_path
                )
                chosen_clip_id: int | None = None
                chosen_pub_id: int | None = None

                for due in due_items:
                    mp4 = due.get("rendered_mp4_path")
                    if mp4 and Path(str(mp4)).exists():
                        due_cid = int(due["clip_id"])
                        if now_mono < self._failed_clip_cooldown.get((acct_id, due_cid), 0.0):
                            continue
                        chosen_clip_id = due_cid
                        chosen_pub_id = int(due["id"])
                        break

                if chosen_clip_id is None:
                    for clip in clips:
                        clip_id = int(clip["id"])
                        if now_mono < self._failed_clip_cooldown.get((acct_id, clip_id), 0.0):
                            continue
                        camp = campaigns.get(int(clip["campaign_id"]))
                        if not self._is_clip_eligible(clip, camp, platform=platform):
                            continue
                        if await has_account_published_clip(clip_id, acct_id, db_path=db_path):
                            continue
                        chosen_clip_id = clip_id
                        break

                if chosen_clip_id is None:
                    skipped.append(
                        {
                            "account_id": acct_id,
                            "platform": platform,
                            "handle": acct["handle"],
                            "reason": "No eligible QC-passed clips",
                        }
                    )
                    continue

                try:
                    pub = await publish_or_schedule_clip(
                        clip_id=chosen_clip_id,
                        account_id=acct_id,
                        immediate=True,
                        dry_run=self.dry_run,
                        publication_id=chosen_pub_id,
                        db_path=db_path,
                    )
                    self._failed_clip_cooldown.pop((acct_id, chosen_clip_id), None)
                    msg = (
                        f"Published clip #{chosen_clip_id} to {platform} ({acct['handle']}): "
                        f"{pub.get('post_url')} [Whop: {pub.get('whop_submission_status')}]"
                    )
                    self.last_action = msg
                    self._record_event("info", msg)
                    published.append(
                        {
                            "account_id": acct_id,
                            "platform": platform,
                            "clip_id": chosen_clip_id,
                            "publication_id": pub.get("id"),
                            "post_url": pub.get("post_url"),
                            "whop_submission_status": pub.get("whop_submission_status"),
                        }
                    )
                except Exception as exc:
                    err_str = str(exc)
                    err_low = err_str.lower()
                    if "campaign_ended" in err_low:
                        chosen_camp = campaigns.get(
                            int(next((c["campaign_id"] for c in clips if int(c["id"]) == chosen_clip_id), 0))
                        )
                        if chosen_camp is not None:
                            chosen_camp["status"] = "COMPLETED"
                        warn_msg = f"Skipped {platform} upload: {err_str}"
                        self.last_action = warn_msg
                        self._record_event("warning", warn_msg)
                        skipped.append(
                            {
                                "account_id": acct_id,
                                "platform": platform,
                                "handle": acct["handle"],
                                "reason": err_str,
                            }
                        )
                        continue
                    self._failed_clip_cooldown[(acct_id, chosen_clip_id)] = (
                        time.monotonic() + self.clip_failure_cooldown_sec
                    )
                    if "instagram_human_verification" in err_low or "session expired" in err_low:
                        await update_social_account(
                            acct_id, {"status": "NEEDS_LOGIN"}, db_path=db_path
                        )
                    elif "youtube_upload_limit" in err_low:
                        self._account_cooldown_until[acct_id] = time.monotonic() + 3600
                    err_msg = f"{platform} ({acct['handle']}) clip #{chosen_clip_id} failed: {err_str}"
                    self.last_error = err_msg
                    self._record_event("error", err_msg)
                    errors.append(
                        {
                            "account_id": acct_id,
                            "platform": platform,
                            "clip_id": chosen_clip_id,
                            "error": err_str,
                        }
                    )

            return {
                "cycle_at": now_str,
                "published": published,
                "skipped": skipped,
                "errors": errors,
                "whop_retried": whop_retried,
            }

    def quick_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "poll_interval_sec": self.poll_interval_sec,
            "include_review_high_score": self.include_review_high_score,
            "running": self.running,
            "last_cycle_at": self.last_cycle_at,
            "last_action": self.last_action,
            "last_error": self.last_error,
        }

    async def status(self, db_path: Path | None = None) -> dict[str, Any]:
        accounts = await list_social_accounts(db_path=db_path)
        pacing: list[dict[str, Any]] = []
        for acct in accounts:
            if str(acct.get("platform") or "").upper() == "WHOP":
                continue
            readiness = await is_account_ready_to_publish(acct, db_path=db_path)
            pacing.append(
                {
                    "account_id": int(acct["id"]),
                    "platform": acct["platform"],
                    "handle": acct["handle"],
                    "warmup_stage": int(acct.get("warmup_stage") or 1),
                    "status": acct["status"],
                    **readiness,
                }
            )
        return {
            **self.quick_status(),
            "recent_events": list(self.recent_events),
            "accounts_pacing": pacing,
        }


auto_publisher = AutoPublisherManager()
