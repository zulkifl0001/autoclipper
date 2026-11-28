"""Automated disk usage monitoring, dead-media pruning, and storage cap enforcement."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import persist_env_keys, settings
from app.db.database import get_db
from app.manager.gpu_queue import gpu_queue

logger = logging.getLogger(__name__)

_BROWSER_CACHE_SUBDIRS = (
    "Cache",
    "Code Cache",
    "GPUCache",
    "GrShaderCache",
    "GraphiteDawnCache",
    "ShaderCache",
    "Service Worker/CacheStorage",
)
_QUICK_STATUS_TTL_SEC = 10.0


def _is_within_dir(path: Path, parent: Path) -> bool:
    """Return True if path resolves inside parent directory (never outside)."""
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _dir_usage(path: Path) -> dict[str, Any]:
    total_bytes = 0
    file_count = 0
    if path.is_file():
        sz = path.stat().st_size
        return {"bytes": sz, "mb": round(sz / (1024 * 1024), 2), "files": 1}
    if path.exists():
        for root_dir, _, filenames in os.walk(path):
            for fname in filenames:
                fp = Path(root_dir) / fname
                try:
                    total_bytes += fp.stat().st_size
                    file_count += 1
                except OSError:
                    pass
    return {
        "bytes": total_bytes,
        "mb": round(total_bytes / (1024 * 1024), 2),
        "files": file_count,
    }


def _db_usage(db_path: Path) -> dict[str, Any]:
    total_bytes = 0
    file_count = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.is_file():
            try:
                total_bytes += candidate.stat().st_size
                file_count += 1
            except OSError:
                pass
    return {
        "bytes": total_bytes,
        "mb": round(total_bytes / (1024 * 1024), 2),
        "files": file_count,
    }


def _parse_utc_timestamp(raw: Any) -> datetime | None:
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


def _safe_unlink(path: Path) -> int:
    """Attempt to unlink a file, returning freed bytes or 0 if skipped/locked."""
    try:
        if not path.is_file():
            return 0
        size = path.stat().st_size
        path.unlink()
        return size
    except OSError:
        return 0


class StorageJanitor:
    """Manages local media lifecycle, disk caps, and periodic background cleanup."""

    def __init__(self) -> None:
        self.running: bool = False
        self._task: asyncio.Task[Any] | None = None
        self._lock = asyncio.Lock()
        self.last_cleanup: dict[str, Any] | None = None
        self._cached_quick: tuple[float, dict[str, Any]] | None = None

    def invalidate_cache(self) -> None:
        self._cached_quick = None

    def cleanup_raw_file(self, path: str | Path | None) -> bool:
        """Delete a raw intermediate file inside raw_clips_dir when enabled."""
        if not settings.storage_delete_raw_after_render or not path:
            return False
        target = Path(path)
        if not _is_within_dir(target, settings.raw_clips_dir):
            return False
        freed = _safe_unlink(target)
        if freed > 0 or not target.exists():
            self.invalidate_cache()
        return freed > 0

    def purge_source_ring_buffer(self, source_id: int) -> dict[str, int]:
        """Remove HLS segment and manifest files for a stopped source ring buffer."""
        buf_dir = settings.ring_buffer_dir / f"source_{int(source_id)}"
        deleted_files = 0
        freed_bytes = 0
        if not buf_dir.exists() or not _is_within_dir(buf_dir, settings.ring_buffer_dir):
            return {"deleted_files": 0, "freed_bytes": 0}
        for item in list(buf_dir.iterdir()):
            if item.is_file() and item.suffix.lower() in (".ts", ".txt", ".mp4", ".m3u8"):
                freed = _safe_unlink(item)
                if freed > 0 or not item.exists():
                    freed_bytes += freed
                    deleted_files += 1
        try:
            if buf_dir.exists() and not any(buf_dir.iterdir()):
                buf_dir.rmdir()
        except OSError:
            pass
        if deleted_files:
            self.invalidate_cache()
        return {"deleted_files": deleted_files, "freed_bytes": freed_bytes}

    async def count_active_queued_clips(
        self, campaign_id: int, db_path: Path | None = None
    ) -> int:
        """Count QC-passed unposted clips on disk currently queued for an active campaign."""
        async with get_db(db_path) as db:
            cursor = await db.execute(
                """
                SELECT rendered_mp4_path FROM clips
                WHERE campaign_id = ?
                  AND qc_passed = 1
                  AND status IN ('REVIEW', 'APPROVED', 'SCHEDULED')
                  AND rendered_mp4_path IS NOT NULL
                """,
                (int(campaign_id),),
            )
            rows = await cursor.fetchall()
        return sum(1 for r in rows if r["rendered_mp4_path"] and Path(r["rendered_mp4_path"]).is_file())

    def current_config(self) -> dict[str, Any]:
        return {
            "enabled": bool(settings.storage_janitor_enabled),
            "max_gb": float(settings.storage_max_gb),
            "interval_sec": int(settings.storage_janitor_interval_sec),
            "keep_published_hours": float(settings.storage_keep_published_hours),
            "max_queued_per_campaign": int(settings.storage_max_queued_clips_per_campaign),
            "delete_raw_after_render": bool(settings.storage_delete_raw_after_render),
            "render_video_crf": int(settings.render_video_crf),
        }

    def configure(
        self,
        *,
        enabled: bool | None = None,
        max_gb: float | None = None,
        interval_sec: int | None = None,
        keep_published_hours: float | None = None,
        max_queued_per_campaign: int | None = None,
        delete_raw_after_render: bool | None = None,
        render_video_crf: int | None = None,
        persist: bool = True,
    ) -> dict[str, Any]:
        env_updates: dict[str, str] = {}
        if enabled is not None:
            settings.storage_janitor_enabled = bool(enabled)
            env_updates["STORAGE_JANITOR_ENABLED"] = str(settings.storage_janitor_enabled).lower()
        if max_gb is not None:
            settings.storage_max_gb = max(0.25, min(200.0, float(max_gb)))
            env_updates["STORAGE_MAX_GB"] = str(settings.storage_max_gb)
        if interval_sec is not None:
            settings.storage_janitor_interval_sec = max(60, min(86400, int(interval_sec)))
            env_updates["STORAGE_JANITOR_INTERVAL_SEC"] = str(settings.storage_janitor_interval_sec)
        if keep_published_hours is not None:
            settings.storage_keep_published_hours = max(0.0, min(720.0, float(keep_published_hours)))
            env_updates["STORAGE_KEEP_PUBLISHED_HOURS"] = str(settings.storage_keep_published_hours)
        if max_queued_per_campaign is not None:
            settings.storage_max_queued_clips_per_campaign = max(1, min(200, int(max_queued_per_campaign)))
            env_updates["STORAGE_MAX_QUEUED_CLIPS_PER_CAMPAIGN"] = str(
                settings.storage_max_queued_clips_per_campaign
            )
        if delete_raw_after_render is not None:
            settings.storage_delete_raw_after_render = bool(delete_raw_after_render)
            env_updates["STORAGE_DELETE_RAW_AFTER_RENDER"] = str(
                settings.storage_delete_raw_after_render
            ).lower()
        if render_video_crf is not None:
            settings.render_video_crf = max(16, min(32, int(render_video_crf)))
            env_updates["RENDER_VIDEO_CRF"] = str(settings.render_video_crf)

        if persist and env_updates:
            try:
                persist_env_keys(env_updates)
            except Exception as exc:
                logger.warning("Failed persisting storage config to .env: %s", exc)
        self.invalidate_cache()
        return self.current_config()

    def get_storage_breakdown(self, db_path: Path | None = None) -> dict[str, Any]:
        """Compute live folder sizes, managed media usage vs cap, and free disk space."""
        target_db = db_path or settings.db_path
        categories = {
            "raw_clips": _dir_usage(settings.raw_clips_dir),
            "rendered_clips": _dir_usage(settings.rendered_clips_dir),
            "ring_buffers": _dir_usage(settings.ring_buffer_dir),
            "browser_profiles": _dir_usage(settings.browser_profiles_dir),
            "tmp": _dir_usage(settings.temp_dir),
            "db": _db_usage(target_db),
        }
        total_bytes = sum(cat["bytes"] for cat in categories.values())
        managed_bytes = sum(
            categories[k]["bytes"]
            for k in ("raw_clips", "rendered_clips", "ring_buffers", "tmp")
        )
        max_gb = max(0.25, float(settings.storage_max_gb))
        max_bytes = max_gb * 1024 * 1024 * 1024
        try:
            free_bytes = shutil.disk_usage(settings.data_dir).free
        except OSError:
            free_bytes = 0

        breakdown = {
            "categories": categories,
            "total_mb": round(total_bytes / (1024 * 1024), 2),
            "total_gb": round(total_bytes / (1024 * 1024 * 1024), 3),
            "managed_media_mb": round(managed_bytes / (1024 * 1024), 2),
            "managed_media_gb": round(managed_bytes / (1024 * 1024 * 1024), 3),
            "max_gb": round(max_gb, 2),
            "usage_pct": round((managed_bytes / max_bytes) * 100.0, 1) if max_bytes > 0 else 0.0,
            "free_disk_gb": round(free_bytes / (1024 * 1024 * 1024), 2),
            "config": self.current_config(),
            "last_cleanup": self.last_cleanup,
        }
        self._cached_quick = (
            time.monotonic(),
            self._extract_quick_status(breakdown),
        )
        return breakdown

    def _extract_quick_status(self, breakdown: dict[str, Any]) -> dict[str, Any]:
        cats = breakdown["categories"]
        return {
            "enabled": bool(settings.storage_janitor_enabled),
            "total_mb": breakdown["total_mb"],
            "total_gb": breakdown["total_gb"],
            "managed_media_mb": breakdown["managed_media_mb"],
            "managed_media_gb": breakdown["managed_media_gb"],
            "raw_clips_mb": cats["raw_clips"]["mb"],
            "rendered_clips_mb": cats["rendered_clips"]["mb"],
            "ring_buffers_mb": cats["ring_buffers"]["mb"],
            "browser_profiles_mb": cats["browser_profiles"]["mb"],
            "max_gb": breakdown["max_gb"],
            "usage_pct": breakdown["usage_pct"],
            "free_disk_gb": breakdown["free_disk_gb"],
            "last_cleanup": breakdown["last_cleanup"],
        }

    def quick_status(self) -> dict[str, Any]:
        """Return lightweight cached storage summary for /api/health telemetry."""
        now = time.monotonic()
        if self._cached_quick and (now - self._cached_quick[0]) < _QUICK_STATUS_TTL_SEC:
            return self._cached_quick[1]
        breakdown = self.get_storage_breakdown()
        return self._extract_quick_status(breakdown)

    def _prune_stale_dir(
        self,
        directory: Path,
        max_age_sec: float,
        aggressive: bool,
        busy: bool,
    ) -> tuple[int, int]:
        deleted_files = 0
        freed_bytes = 0
        if not directory.exists():
            return 0, 0
        now_epoch = time.time()
        wipe_all = aggressive and not busy
        for item in list(directory.iterdir()):
            if not item.is_file():
                continue
            try:
                age_sec = now_epoch - item.stat().st_mtime
            except OSError:
                continue
            if wipe_all or age_sec >= max_age_sec:
                freed = _safe_unlink(item)
                if freed > 0 or not item.exists():
                    freed_bytes += freed
                    deleted_files += 1
        return deleted_files, freed_bytes

    def _prune_browser_caches(self) -> tuple[int, int]:
        deleted_files = 0
        freed_bytes = 0
        root = settings.browser_profiles_dir
        if not root.exists():
            return 0, 0
        for profile_dir in list(root.iterdir()):
            if not profile_dir.is_dir():
                continue
            bases = [profile_dir]
            default_sub = profile_dir / "Default"
            if default_sub.is_dir():
                bases.append(default_sub)
            for base in bases:
                for rel_cache in _BROWSER_CACHE_SUBDIRS:
                    cache_dir = base / rel_cache
                    if not cache_dir.is_dir():
                        continue
                    for walk_root, dirnames, filenames in os.walk(cache_dir, topdown=False):
                        for fn in filenames:
                            freed = _safe_unlink(Path(walk_root) / fn)
                            if freed > 0:
                                freed_bytes += freed
                                deleted_files += 1
                        for dn in dirnames:
                            try:
                                Path(walk_root, dn).rmdir()
                            except OSError:
                                pass
        return deleted_files, freed_bytes

    def _delete_clip_mp4(self, mp4_path_str: str | None) -> int:
        if not mp4_path_str:
            return 0
        target = Path(mp4_path_str)
        if not (_is_within_dir(target, settings.rendered_clips_dir) or _is_within_dir(target, settings.data_dir)):
            return 0
        return _safe_unlink(target)

    async def run_cleanup(
        self,
        db_path: Path | None = None,
        aggressive: bool = False,
        prune_browser_caches: bool = True,
        delete_published_immediately: bool = False,
    ) -> dict[str, Any]:
        """Reclaim stale raw dumps, dead campaign media, excess queue clips, and cap overages."""
        async with self._lock:
            target_db = (db_path or settings.db_path).resolve()
            if target_db.parent != settings.rendered_clips_dir.parent.resolve():
                logger.warning(
                    "Skipping cleanup: db_path parent (%s) does not match media dir parent (%s)",
                    target_db.parent,
                    settings.rendered_clips_dir.parent.resolve(),
                )
                breakdown = self.get_storage_breakdown(db_path=db_path)
                return {
                    "ran_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                    "freed_mb": 0.0,
                    "deleted_files": 0,
                    "deleted_by_category": {},
                    "before_mb": breakdown["total_mb"],
                    "after_mb": breakdown["total_mb"],
                    "breakdown": breakdown,
                }
            before_breakdown = self.get_storage_breakdown(db_path=db_path)
            before_mb = before_breakdown["total_mb"]
            busy = bool(gpu_queue.status().get("busy"))

            by_cat: dict[str, dict[str, Any]] = {
                "raw_clips": {"files": 0, "mb": 0.0},
                "tmp": {"files": 0, "mb": 0.0},
                "ring_buffers": {"files": 0, "mb": 0.0},
                "rendered_clips": {"files": 0, "mb": 0.0},
                "browser_profiles": {"files": 0, "mb": 0.0},
            }

            def _record(cat: str, files: int, freed_bytes: int) -> None:
                by_cat[cat]["files"] += files
                by_cat[cat]["mb"] = round(by_cat[cat]["mb"] + freed_bytes / (1024 * 1024), 2)

            # 1) Stale raw dumps and temporary artifacts
            rf, rb = self._prune_stale_dir(settings.raw_clips_dir, 600.0, aggressive, busy)
            _record("raw_clips", rf, rb)
            tf, tb = self._prune_stale_dir(settings.temp_dir, 900.0, aggressive, busy)
            _record("tmp", tf, tb)

            # 2) Non-ACTIVE / orphan source ring buffers
            async with get_db(db_path) as db:
                src_cur = await db.execute(
                    """
                    SELECT s.id AS source_id, COALESCE(c.status, 'MISSING') AS campaign_status
                    FROM sources s
                    LEFT JOIN campaigns c ON c.id = s.campaign_id
                    """
                )
                source_rows = [dict(r) for r in await src_cur.fetchall()]

            active_source_ids = {
                int(r["source_id"]) for r in source_rows if str(r["campaign_status"]).upper() == "ACTIVE"
            }
            if settings.ring_buffer_dir.exists():
                for child in list(settings.ring_buffer_dir.iterdir()):
                    if not child.is_dir() or not child.name.startswith("source_"):
                        continue
                    try:
                        sid = int(child.name.split("_", 1)[1])
                    except ValueError:
                        continue
                    if sid not in active_source_ids:
                        res = self.purge_source_ring_buffer(sid)
                        _record("ring_buffers", res["deleted_files"], res["freed_bytes"])

            # 3) Clip-level pruning (keep DB rows; clear rendered_mp4_path when file removed)
            now_utc = datetime.now(timezone.utc)
            keep_pub_sec = max(0.0, float(settings.storage_keep_published_hours)) * 3600.0

            async with get_db(db_path) as db:
                clip_cur = await db.execute(
                    """
                    SELECT
                        cl.id, cl.campaign_id, cl.virality_score, cl.qc_passed, cl.status,
                        cl.rendered_mp4_path, cl.created_at,
                        COALESCE(c.status, 'COMPLETED') AS campaign_status,
                        COALESCE(c.type, 'BOUNTY') AS campaign_type,
                        c.whop_campaign_url,
                        (SELECT MAX(p.published_at) FROM publications p WHERE p.clip_id = cl.id AND p.published_at IS NOT NULL) AS last_pub_at,
                        (SELECT COUNT(*) FROM publications p WHERE p.clip_id = cl.id AND p.whop_submission_status IN ('FAILED', 'PENDING')) AS pending_whop_claims
                    FROM clips cl
                    LEFT JOIN campaigns c ON c.id = cl.campaign_id
                    """
                )
                clip_rows = [dict(r) for r in await clip_cur.fetchall()]

            nullify_ids: set[int] = set()
            protected_pub_clips: list[dict[str, Any]] = []
            active_queue_by_camp: dict[int, list[dict[str, Any]]] = {}

            for row in clip_rows:
                clip_id = int(row["id"])
                mp4_str = row.get("rendered_mp4_path")
                if not mp4_str:
                    continue
                mp4_path = Path(str(mp4_str))
                if not mp4_path.is_file():
                    if aggressive:
                        nullify_ids.add(clip_id)
                    continue

                clip_status = str(row.get("status") or "").upper()
                camp_status = str(row.get("campaign_status") or "").upper()
                qc_ok = bool(row.get("qc_passed"))

                if clip_status == "RENDERING":
                    continue

                ref_dt = _parse_utc_timestamp(row.get("last_pub_at") or row.get("created_at"))
                age_sec = (now_utc - ref_dt).total_seconds() if ref_dt else 0.0
                recent_unclaimed_bounty = (
                    str(row.get("campaign_type") or "") == "BOUNTY"
                    and bool(row.get("whop_campaign_url"))
                    and int(row.get("pending_whop_claims") or 0) > 0
                    and age_sec < 2700.0
                )

                should_delete = False
                if camp_status in ("PAUSED", "COMPLETED"):
                    should_delete = True
                elif clip_status == "REJECTED" or not qc_ok:
                    should_delete = True
                elif clip_status == "PUBLISHED":
                    if not recent_unclaimed_bounty and (
                        delete_published_immediately or age_sec >= keep_pub_sec
                    ):
                        should_delete = True
                    elif not recent_unclaimed_bounty:
                        protected_pub_clips.append({**row, "_sort_ts": age_sec})

                if should_delete:
                    freed = self._delete_clip_mp4(mp4_str)
                    if freed > 0 or not mp4_path.is_file():
                        _record("rendered_clips", 1 if freed > 0 else 0, freed)
                        nullify_ids.add(clip_id)
                elif camp_status == "ACTIVE" and clip_status in ("REVIEW", "APPROVED", "SCHEDULED") and qc_ok:
                    active_queue_by_camp.setdefault(int(row["campaign_id"]), []).append(row)

            # 4) Enforce per-campaign queued clip limit
            queue_limit = max(1, int(settings.storage_max_queued_clips_per_campaign))
            surviving_review_by_camp: dict[int, list[dict[str, Any]]] = {}
            for camp_id, q_rows in active_queue_by_camp.items():
                ordered = sorted(
                    q_rows,
                    key=lambda r: (
                        1 if str(r.get("status") or "").upper() in ("APPROVED", "SCHEDULED") else 0,
                        int(r.get("virality_score") or 0),
                        int(r["id"]),
                    ),
                    reverse=True,
                )
                kept = ordered[:queue_limit]
                excess = ordered[queue_limit:]
                for ex in excess:
                    freed = self._delete_clip_mp4(ex.get("rendered_mp4_path"))
                    if freed > 0 or not Path(str(ex.get("rendered_mp4_path") or "")).is_file():
                        _record("rendered_clips", 1 if freed > 0 else 0, freed)
                        nullify_ids.add(int(ex["id"]))
                surviving_review_by_camp[camp_id] = [
                    r for r in kept if str(r.get("status") or "").upper() == "REVIEW"
                ]

            if nullify_ids:
                async with get_db(db_path) as db:
                    for cid in nullify_ids:
                        await db.execute("UPDATE clips SET rendered_mp4_path = NULL WHERE id = ?", (cid,))
                    await db.commit()

            # Delete orphan files in rendered_clips_dir not referenced by remaining DB rows
            async with get_db(db_path) as db:
                ref_cur = await db.execute(
                    "SELECT rendered_mp4_path FROM clips WHERE rendered_mp4_path IS NOT NULL"
                )
                referenced = {
                    Path(r["rendered_mp4_path"]).resolve()
                    for r in await ref_cur.fetchall()
                    if r["rendered_mp4_path"]
                }

            if settings.rendered_clips_dir.exists():
                now_epoch = time.time()
                for item in list(settings.rendered_clips_dir.iterdir()):
                    if not item.is_file() or item.suffix.lower() != ".mp4":
                        continue
                    try:
                        resolved = item.resolve()
                        age_sec = now_epoch - item.stat().st_mtime
                    except OSError:
                        continue
                    if resolved not in referenced and ((aggressive and not busy) or age_sec >= 600.0):
                        freed = _safe_unlink(item)
                        if freed > 0:
                            _record("rendered_clips", 1, freed)

            # 5) Prune Chrome disposable cache directories (preserve cookies & session state)
            if prune_browser_caches:
                cf, cb = self._prune_browser_caches()
                _record("browser_profiles", cf, cb)

            # 6) Hard cap enforcement on managed media
            cap_bytes = max(0.25, float(settings.storage_max_gb)) * 1024 * 1024 * 1024
            mid_breakdown = self.get_storage_breakdown(db_path=db_path)
            managed_bytes = int(
                sum(
                    mid_breakdown["categories"][k]["bytes"]
                    for k in ("raw_clips", "rendered_clips", "ring_buffers", "tmp")
                )
            )

            cap_nullify: set[int] = set()
            if managed_bytes > cap_bytes:
                # First evict oldest remaining PUBLISHED clips
                for pub_row in sorted(protected_pub_clips, key=lambda r: float(r["_sort_ts"]), reverse=True):
                    if managed_bytes <= cap_bytes:
                        break
                    freed = self._delete_clip_mp4(pub_row.get("rendered_mp4_path"))
                    if freed > 0:
                        managed_bytes -= freed
                        _record("rendered_clips", 1, freed)
                        cap_nullify.add(int(pub_row["id"]))

                # Then evict lowest-score/oldest REVIEW clips while keeping top 3 per active campaign
                evict_candidates: list[dict[str, Any]] = []
                for camp_id, rev_rows in surviving_review_by_camp.items():
                    sorted_rev = sorted(
                        rev_rows,
                        key=lambda r: (int(r.get("virality_score") or 0), int(r["id"])),
                        reverse=True,
                    )
                    evict_candidates.extend(sorted_rev[3:])
                evict_candidates.sort(key=lambda r: (int(r.get("virality_score") or 0), int(r["id"])))
                for rev_row in evict_candidates:
                    if managed_bytes <= cap_bytes:
                        break
                    freed = self._delete_clip_mp4(rev_row.get("rendered_mp4_path"))
                    if freed > 0:
                        managed_bytes -= freed
                        _record("rendered_clips", 1, freed)
                        cap_nullify.add(int(rev_row["id"]))

            if cap_nullify:
                async with get_db(db_path) as db:
                    for cid in cap_nullify:
                        await db.execute("UPDATE clips SET rendered_mp4_path = NULL WHERE id = ?", (cid,))
                    await db.commit()

            self.invalidate_cache()
            after_breakdown = self.get_storage_breakdown(db_path=db_path)
            after_mb = after_breakdown["total_mb"]
            deleted_files = sum(v["files"] for v in by_cat.values())
            freed_mb = round(max(0.0, before_mb - after_mb), 2)

            summary = {
                "ran_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "freed_mb": freed_mb,
                "deleted_files": deleted_files,
                "deleted_by_category": by_cat,
                "before_mb": before_mb,
                "after_mb": after_mb,
            }
            self.last_cleanup = summary
            after_breakdown["last_cleanup"] = summary
            self._cached_quick = (time.monotonic(), self._extract_quick_status(after_breakdown))
            return {**summary, "breakdown": after_breakdown}

    async def _loop(self) -> None:
        while self.running:
            await asyncio.sleep(max(60, int(settings.storage_janitor_interval_sec)))
            if not self.running:
                break
            if settings.storage_janitor_enabled:
                try:
                    await self.run_cleanup(aggressive=False, prune_browser_caches=True)
                except Exception as exc:
                    logger.warning("Storage janitor cycle failed: %s", exc)

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._task = asyncio.create_task(self._loop(), name="autoclipper-storage-janitor")

    async def stop(self) -> None:
        self.running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


storage_janitor = StorageJanitor()
