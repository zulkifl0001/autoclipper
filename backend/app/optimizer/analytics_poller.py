"""Real live analytics poller (+24h/+72h metrics, Content Rewards sync & snapshots)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings
from app.db.repositories import (
    create_metric_snapshot,
    get_campaign,
    get_clip,
    get_publication,
    list_publications,
    list_social_accounts,
    update_publication,
)
from app.publisher.profile_manager import open_persistent_context, run_with_proactor_fallback

logger = logging.getLogger(__name__)

_LIVE_SOURCES = {"CONTENT_REWARDS", "YOUTUBE_LIVE", "YTDLP"}
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def extract_platform_post_key(post_url: str) -> tuple[str, str] | None:
    """Normalize a social post URL to (platform, canonical_post_id) for cross-source matching."""
    url = (post_url or "").strip()
    if not url:
        return None
    lower = url.lower()
    if "youtube.com" in lower or "youtu.be" in lower:
        for pat in (
            r"/shorts/([A-Za-z0-9_-]{6,})",
            r"[?&]v=([A-Za-z0-9_-]{6,})",
            r"youtu\.be/([A-Za-z0-9_-]{6,})",
        ):
            m = re.search(pat, url)
            if m:
                return ("youtube", m.group(1))
    if "instagram.com" in lower:
        m = re.search(r"/(?:reel|reels|p)/([A-Za-z0-9_-]+)", url)
        if m:
            return ("instagram", m.group(1))
    if "tiktok.com" in lower:
        m = re.search(r"/video/(\d+)", url)
        if m:
            return ("tiktok", m.group(1))
    return None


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


def _fetch_youtube_html_metrics(post_url: str) -> dict[str, Any] | None:
    """Lightweight public HTML fetch for YouTube Shorts/watch view & like counts."""
    try:
        req = urllib.request.Request(
            post_url,
            headers={
                "User-Agent": _BROWSER_UA,
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return None

    vc_match = re.search(r'\\?"viewCount\\?"\s*:\s*\\?"(\d+)\\?"', html)
    if not vc_match:
        return None
    lc_match = re.search(r'\\?"likeCount\\?"\s*:\s*\\?"(\d+)\\?"', html)
    return {
        "views": int(vc_match.group(1)),
        "likes": int(lc_match.group(1)) if lc_match else 0,
        "comments": 0,
        "shares": 0,
        "views_available": True,
        "source": "YOUTUBE_LIVE",
    }


def _fetch_remote_metrics(post_url: str) -> dict[str, Any] | None:
    """Attempt live public metadata scrape via yt-dlp or direct YouTube HTML fallback."""
    url = (post_url or "").strip()
    if not url:
        return None
    key = extract_platform_post_key(url)
    is_youtube = key is not None and key[0] == "youtube"

    exe = shutil.which("yt-dlp")
    cmd = [exe] if exe else [sys.executable, "-m", "yt_dlp"]
    ytdlp_meta: dict[str, Any] | None = None
    try:
        proc = subprocess.run(
            [*cmd, "--dump-single-json", "--no-download", "--no-warnings", url],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            meta = json.loads(proc.stdout)
            raw_views = meta.get("view_count")
            ytdlp_meta = {
                "views": int(raw_views or 0),
                "likes": int(meta.get("like_count") or 0),
                "comments": int(meta.get("comment_count") or 0),
                "shares": int(meta.get("repost_count") or 0),
                "views_available": raw_views is not None,
                "source": "YTDLP",
            }
    except Exception:
        ytdlp_meta = None

    if ytdlp_meta and ytdlp_meta["views_available"]:
        return ytdlp_meta

    if is_youtube:
        html_meta = _fetch_youtube_html_metrics(url)
        if html_meta:
            if ytdlp_meta:
                html_meta["likes"] = max(html_meta["likes"], ytdlp_meta["likes"])
                html_meta["comments"] = max(html_meta["comments"], ytdlp_meta["comments"])
            return html_meta

    return ytdlp_meta


async def _playwright_fetch_cr_metrics(whop_account: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Query authenticated Content Rewards submission/pool/payout APIs inside persisted browser profile."""
    results: dict[tuple[str, str], dict[str, Any]] = {}
    async with open_persistent_context(whop_account, headless=True) as context:
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://contentrewards.com/c/submissions", wait_until="domcontentloaded", timeout=35_000)
        await page.wait_for_timeout(2_000)
        if "/login" in (page.url or "").lower():
            logger.warning("Content Rewards WHOP profile is not signed in; skipping CR metrics sync")
            return {}

        payload = await page.evaluate(
            """async () => {
                const submissions = {};
                const campaignIds = new Set();
                const submissionIds = [];
                for (const st of ['pending', 'approved', 'rejected']) {
                    const r = await fetch(`/api/submission/submissions?limit=100&creatorView=true&retainer=false&status=${st}`);
                    if (!r.ok) continue;
                    const body = await r.json();
                    const rows = body.data || [];
                    submissions[st] = rows;
                    for (const row of rows) {
                        if (row.campaignId) campaignIds.add(row.campaignId);
                        if (row.id) submissionIds.push(row.id);
                    }
                }
                const pools = {};
                for (const cid of campaignIds) {
                    try {
                        const pr = await fetch(`/api/submission/pools/${cid}/me`);
                        if (pr.ok) pools[cid] = (await pr.json()).data || null;
                    } catch (_) {}
                }
                let payouts = [];
                if (submissionIds.length > 0) {
                    try {
                        const qs = encodeURIComponent(submissionIds.join(','));
                        const pyr = await fetch(`/api/submission/payouts?limit=100&submissionIds=${qs}`);
                        if (pyr.ok) payouts = (await pyr.json()).data || [];
                    } catch (_) {}
                }
                return { submissions, pools, payouts };
            }"""
        )

    pool_clip_map: dict[str, dict[str, Any]] = {}
    for pool in (payload.get("pools") or {}).values():
        if not isinstance(pool, dict):
            continue
        me = pool.get("me") or {}
        for clip_item in me.get("clips") or []:
            sid = str(clip_item.get("submissionId") or "")
            if sid:
                pool_clip_map[sid] = clip_item

    payout_cents_map: dict[str, float] = {}
    for py in payload.get("payouts") or []:
        if not isinstance(py, dict):
            continue
        sid = str(py.get("submissionId") or "")
        if not sid:
            continue
        cents = float(py.get("netCents") or py.get("amountCents") or 0.0)
        payout_cents_map[sid] = payout_cents_map.get(sid, 0.0) + cents

    for status_bucket, rows in (payload.get("submissions") or {}).items():
        for it in rows or []:
            if not isinstance(it, dict):
                continue
            smp = it.get("socialMediaPost") or {}
            sub_id = str(it.get("id") or "")
            post_url = str(smp.get("postUrl") or "")
            plat = str(smp.get("platform") or "").lower()
            post_id = str(smp.get("postId") or "")
            pool_clip = pool_clip_map.get(sub_id) or {}
            smp_views = int(float(smp.get("views") or 0))
            pool_views = int(float(pool_clip.get("countedViews") or 0))
            entry = {
                "submission_id": sub_id,
                "campaign_id": it.get("campaignId"),
                "campaign_name": it.get("campaignName"),
                "status": str(it.get("status") or status_bucket).lower(),
                "review_status": it.get("reviewStatus"),
                "views": max(smp_views, pool_views),
                "likes": int(float(smp.get("likes") or 0)),
                "comments": int(float(smp.get("comments") or 0)),
                "shares": int(float(smp.get("shares") or 0)),
                "min_clip_views": int(pool_clip.get("minClipViews") or 0),
                "eligible": bool(pool_clip.get("eligible") or False),
                "verified_earnings_usd": round(payout_cents_map.get(sub_id, 0.0) / 100.0, 2),
                "source": "CONTENT_REWARDS",
            }
            url_key = extract_platform_post_key(post_url)
            if url_key:
                results[url_key] = entry
            if plat and post_id:
                results[(plat, post_id)] = entry
    return results


async def fetch_content_rewards_metrics(
    whop_account: dict[str, Any],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Safely fetch live Content Rewards submission metrics without colliding with AutoPublisher."""
    profile_dir = Path(str(whop_account.get("profile_dir") or ""))
    if not profile_dir.exists():
        return {}

    from app.publisher.auto_publisher import auto_publisher

    acquired = False
    try:
        await asyncio.wait_for(auto_publisher._lock.acquire(), timeout=5.0)
        acquired = True
    except asyncio.TimeoutError:
        logger.info("Auto-publisher lock busy; skipping Content Rewards Playwright sync this cycle")
        return {}

    try:
        return await run_with_proactor_fallback(_playwright_fetch_cr_metrics(whop_account))
    except Exception as exc:
        logger.warning("Content Rewards metrics sync failed: %s", exc)
        return {}
    finally:
        if acquired and auto_publisher._lock.locked():
            auto_publisher._lock.release()


async def poll_publication_metrics(
    pub_id: int,
    simulated_views: int | None = None,
    db_path: Path | None = None,
    cr_metrics_map: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Refresh real views, likes, comments, shares, CR status & earnings and log a snapshot."""
    pub = await get_publication(pub_id, db_path=db_path)
    if not pub:
        raise ValueError(f"Publication {pub_id} not found")

    clip = await get_clip(pub["clip_id"], db_path=db_path)
    if not clip:
        raise ValueError(f"Clip {pub['clip_id']} not found")

    campaign = await get_campaign(clip["campaign_id"], db_path=db_path)
    rpm_rate = float((campaign or {}).get("rpm_rate") or 0.0)
    campaign_type = str((campaign or {}).get("type") or "BOUNTY").upper()

    whop_status = str(pub.get("whop_submission_status") or "N/A")
    prev_source = str(pub.get("metrics_source") or "NONE")
    cr_submission_id = pub.get("cr_submission_id")
    cr_review_status = pub.get("cr_review_status")
    cr_min_clip_views = int(pub.get("cr_min_clip_views") or 0)
    cr_eligible = bool(pub.get("cr_eligible") or False)
    verified_earnings = float(pub.get("verified_earnings_usd") or 0.0)

    if simulated_views is not None:
        views = int(simulated_views)
        likes = int(round(views * 0.08))
        comments = int(round(views * 0.006))
        shares = 0
        metrics_source = "SIMULATED"
        earnings = round((views / 1000.0) * rpm_rate, 2)
    else:
        post_url = str(pub.get("post_url") or "")
        key = extract_platform_post_key(post_url) if post_url else None
        cr_entry = (cr_metrics_map or {}).get(key) if key else None

        should_scrape_public = bool(post_url) and (
            cr_entry is None
            or (key is not None and key[0] == "youtube")
            or (key is not None and key[0] == "instagram" and int(cr_entry.get("likes") or 0) == 0)
        )
        remote = await asyncio.to_thread(_fetch_remote_metrics, post_url) if should_scrape_public else None

        if cr_entry is not None:
            whop_status = {
                "approved": "VERIFIED",
                "pending": "SUBMITTED",
                "rejected": "FAILED",
            }.get(str(cr_entry.get("status") or "").lower(), whop_status)
            cr_submission_id = cr_entry.get("submission_id") or cr_submission_id
            cr_review_status = cr_entry.get("review_status") or cr_entry.get("status") or cr_review_status
            cr_min_clip_views = int(cr_entry.get("min_clip_views") or cr_min_clip_views or 0)
            cr_eligible = bool(cr_entry.get("eligible") or False)
            verified_earnings = float(cr_entry.get("verified_earnings_usd") or verified_earnings or 0.0)
            shares = int(cr_entry.get("shares") or 0)

            cr_views = int(cr_entry.get("views") or 0)
            if remote and remote.get("views_available"):
                rem_views = int(remote.get("views") or 0)
                views = max(cr_views, rem_views)
                likes = max(int(cr_entry.get("likes") or 0), int(remote.get("likes") or 0))
                comments = max(int(cr_entry.get("comments") or 0), int(remote.get("comments") or 0))
                metrics_source = (
                    str(remote.get("source") or "YTDLP")
                    if rem_views > cr_views
                    else "CONTENT_REWARDS"
                )
            else:
                views = cr_views
                likes = max(int(cr_entry.get("likes") or 0), int((remote or {}).get("likes") or 0))
                comments = max(int(cr_entry.get("comments") or 0), int((remote or {}).get("comments") or 0))
                metrics_source = "CONTENT_REWARDS"
        elif remote and remote.get("views_available"):
            views = int(remote.get("views") or 0)
            likes = int(remote.get("likes") or 0)
            comments = int(remote.get("comments") or 0)
            shares = int(remote.get("shares") or 0)
            metrics_source = str(remote.get("source") or "YTDLP")
        elif remote:
            # Partial scrape (e.g., likes visible on IG without public view count)
            views = int(pub.get("views_72h") or 0) if prev_source in _LIVE_SOURCES else 0
            likes = int(remote.get("likes") or 0)
            comments = int(remote.get("comments") or 0)
            shares = int(remote.get("shares") or 0)
            metrics_source = "UNAVAILABLE"
        else:
            views = int(pub.get("views_72h") or 0) if prev_source in _LIVE_SOURCES else 0
            likes = int(pub.get("likes") or 0) if prev_source in _LIVE_SOURCES else 0
            comments = int(pub.get("comments") or 0) if prev_source in _LIVE_SOURCES else 0
            shares = int(pub.get("shares") or 0) if prev_source in _LIVE_SOURCES else 0
            metrics_source = "UNAVAILABLE"

        # Honest earnings calculation: zero for failed/unclaimed bounties or below-threshold pool clips
        if campaign_type == "BOUNTY" and whop_status in ("FAILED", "N/A"):
            earnings = 0.0
        elif cr_min_clip_views > 0 and views < cr_min_clip_views and not cr_eligible and verified_earnings <= 0.0:
            earnings = 0.0
        else:
            earnings = verified_earnings if verified_earnings > 0.0 else round((views / 1000.0) * rpm_rate, 2)

    now_dt = datetime.now(timezone.utc)
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    pub_dt = _parse_utc(pub.get("published_at"))
    within_24h = pub_dt is None or (now_dt - pub_dt).total_seconds() <= 86_400
    if simulated_views is not None or within_24h or prev_source not in _LIVE_SOURCES:
        views_24h = views
    else:
        views_24h = int(pub.get("views_24h") or 0)

    patch_data: dict[str, Any] = {
        "whop_submission_status": whop_status,
        "views_24h": views_24h,
        "views_72h": views,
        "likes": likes,
        "comments": comments,
        "shares": shares,
        "estimated_earnings_usd": earnings,
        "verified_earnings_usd": verified_earnings,
        "metrics_source": metrics_source,
        "cr_min_clip_views": cr_min_clip_views,
        "cr_eligible": int(cr_eligible),
        "last_polled_at": now_str,
    }
    if cr_submission_id is not None:
        patch_data["cr_submission_id"] = cr_submission_id
    if cr_review_status is not None:
        patch_data["cr_review_status"] = cr_review_status

    updated = await update_publication(pub_id, patch_data, db_path=db_path)

    await create_metric_snapshot(
        {
            "publication_id": pub_id,
            "polled_at": now_str,
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "estimated_earnings_usd": earnings,
            "verified_earnings_usd": verified_earnings,
            "whop_submission_status": whop_status,
            "metrics_source": metrics_source,
        },
        db_path=db_path,
    )
    return updated or pub


async def poll_all_published_clips(
    simulated_views: int | None = None,
    db_path: Path | None = None,
    include_content_rewards: bool = True,
) -> list[dict[str, Any]]:
    """Poll real metrics for all published rows in publications table."""
    pubs = await list_publications(db_path=db_path)
    cr_metrics_map: dict[tuple[str, str], dict[str, Any]] = {}
    if simulated_views is None and include_content_rewards:
        whop_accounts = await list_social_accounts(platform="WHOP", db_path=db_path)
        active_whop = next(
            (a for a in whop_accounts if a.get("status") == "ACTIVE" and Path(str(a.get("profile_dir") or "")).exists()),
            None,
        )
        if active_whop:
            cr_metrics_map = await fetch_content_rewards_metrics(active_whop)

    results: list[dict[str, Any]] = []
    for p in pubs:
        if not p.get("published_at") and not p.get("post_url"):
            continue
        results.append(
            await poll_publication_metrics(
                p["id"],
                simulated_views=simulated_views,
                db_path=db_path,
                cr_metrics_map=cr_metrics_map,
            )
        )
    return results


class AnalyticsPollerWorker:
    """Periodic background analytics sync worker (every 30m by default)."""

    def __init__(self, interval_sec: int = 1800) -> None:
        self.enabled: bool = True
        self.interval_sec: int = interval_sec
        self.running: bool = False
        self.last_run_at: str | None = None
        self.last_polled_count: int = 0
        self.last_cr_matched: int = 0
        self.last_error: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._run_lock = asyncio.Lock()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "running": self.running,
            "interval_sec": self.interval_sec,
            "last_run_at": self.last_run_at,
            "last_polled_count": self.last_polled_count,
            "last_cr_matched": self.last_cr_matched,
            "last_error": self.last_error,
        }

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._loop(), name="autoclipper-analytics-poller")

    async def stop(self) -> None:
        self.running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def run_once(self, include_content_rewards: bool = True) -> list[dict[str, Any]]:
        async with self._run_lock:
            polled = await poll_all_published_clips(
                simulated_views=None,
                include_content_rewards=include_content_rewards,
            )
            self.last_run_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            self.last_polled_count = len(polled)
            self.last_cr_matched = sum(
                1
                for r in polled
                if r.get("metrics_source") == "CONTENT_REWARDS" or r.get("cr_submission_id")
            )
            self.last_error = None
            return polled

    async def _loop(self) -> None:
        while self.running:
            # Sleep first so app startup & TestClient test runs stay completely fast & isolated
            await asyncio.sleep(self.interval_sec)
            if not self.running or not self.enabled:
                continue
            if settings.db_path.parent.resolve() != settings.data_dir.resolve():
                continue
            try:
                await self.run_once(include_content_rewards=True)
            except Exception as exc:
                self.last_error = str(exc)
                logger.warning("Periodic analytics sync failed: %s", exc)


analytics_poller_worker = AnalyticsPollerWorker()
