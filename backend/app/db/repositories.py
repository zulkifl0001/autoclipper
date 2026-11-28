"""Async CRUD repositories for campaigns, sources, spikes, clips, accounts, and publications."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.db.database import get_db


def _row_to_dict(row: Any) -> dict[str, Any]:
    return dict(row) if row is not None else {}


async def _patch_table_row(
    table: str,
    row_id: int,
    data: dict[str, Any],
    allowed_fields: set[str],
    json_fields: set[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Shared helper to update whitelisted columns on a SQLite row."""
    updates: list[str] = []
    params: list[Any] = []
    j_fields = json_fields or set()
    for key, val in data.items():
        if key not in allowed_fields or val is None:
            continue
        if key in j_fields and not isinstance(val, str):
            val = json.dumps(val)
        updates.append(f"{key} = ?")
        params.append(val)

    async with get_db(db_path) as db:
        if updates:
            params.append(row_id)
            await db.execute(f"UPDATE {table} SET {', '.join(updates)} WHERE id = ?", tuple(params))
            await db.commit()
        cursor = await db.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def list_campaigns(db_path: Path | None = None) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM campaigns ORDER BY id ASC")
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def get_campaign(campaign_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_campaign(data: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    preset_json = data.get("editing_preset_json")
    if isinstance(preset_json, dict):
        preset_json = json.dumps(preset_json)
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO campaigns (
                name, type, autonomy_mode, score_threshold,
                min_duration_sec, max_duration_sec, watermark_path,
                required_tags, whop_campaign_url, rpm_rate,
                editing_preset_json, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["name"],
                data["type"],
                data.get("autonomy_mode", "COPILOT"),
                data.get("score_threshold", 75),
                data.get("min_duration_sec", 20),
                data.get("max_duration_sec", 58),
                data.get("watermark_path"),
                data.get("required_tags"),
                data.get("whop_campaign_url"),
                data.get("rpm_rate", 0.0),
                preset_json or "{}",
                data.get("status", "ACTIVE"),
            ),
        )
        await db.commit()
        new_id = cursor.lastrowid
    return (await get_campaign(new_id, db_path)) or {}


async def update_campaign(
    campaign_id: int, data: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any] | None:
    allowed = {
        "name",
        "autonomy_mode",
        "score_threshold",
        "min_duration_sec",
        "max_duration_sec",
        "watermark_path",
        "required_tags",
        "whop_campaign_url",
        "rpm_rate",
        "editing_preset_json",
        "status",
    }
    return await _patch_table_row(
        "campaigns",
        campaign_id,
        data,
        allowed_fields=allowed,
        json_fields={"editing_preset_json"},
        db_path=db_path,
    )


async def list_sources(db_path: Path | None = None) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM sources ORDER BY id ASC")
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def get_source(source_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM sources WHERE id = ?", (source_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_source(data: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    roi = data.get("webcam_roi_override_json")
    if isinstance(roi, dict):
        roi = json.dumps(roi)
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO sources (
                campaign_id, platform, channel_url, streamer_name,
                is_live, spike_z_threshold, webcam_roi_override_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["campaign_id"],
                data["platform"],
                data["channel_url"],
                data["streamer_name"],
                int(data.get("is_live", 0)),
                data.get("spike_z_threshold", 2.8),
                roi,
            ),
        )
        await db.commit()
        new_id = cursor.lastrowid
    return (await get_source(new_id, db_path)) or {}


async def update_source(
    source_id: int, data: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any] | None:
    """Update allowed fields on a live stream source (e.g. re-pointing campaign_id)."""
    allowed = {
        "campaign_id",
        "platform",
        "channel_url",
        "streamer_name",
        "is_live",
        "spike_z_threshold",
        "webcam_roi_override_json",
    }
    return await _patch_table_row(
        "sources",
        source_id,
        data,
        allowed_fields=allowed,
        json_fields={"webcam_roi_override_json"},
        db_path=db_path,
    )


async def set_source_live_state(
    source_id: int, is_live: bool, db_path: Path | None = None
) -> None:
    async with get_db(db_path) as db:
        await db.execute(
            "UPDATE sources SET is_live = ?, last_checked_at = CURRENT_TIMESTAMP WHERE id = ?",
            (int(is_live), source_id),
        )
        await db.commit()


async def create_spike_event(data: dict[str, Any], db_path: Path | None = None) -> int:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO spike_events (
                source_id, chat_z_score, audio_z_score, composite_score,
                raw_segment_path, chat_slice_path, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["source_id"],
                data["chat_z_score"],
                data["audio_z_score"],
                data["composite_score"],
                data.get("raw_segment_path"),
                data.get("chat_slice_path"),
                data.get("status", "PENDING"),
            ),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def get_spike_event(spike_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM spike_events WHERE id = ?", (spike_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def update_spike_event_status(
    spike_id: int,
    status: str,
    raw_segment_path: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    fields = ["status = ?"]
    params: list[Any] = [status]
    if raw_segment_path is not None:
        fields.append("raw_segment_path = ?")
        params.append(raw_segment_path)
    params.append(spike_id)
    async with get_db(db_path) as db:
        await db.execute(f"UPDATE spike_events SET {', '.join(fields)} WHERE id = ?", tuple(params))
        await db.commit()
    return await get_spike_event(spike_id, db_path)


async def list_spike_events(
    source_id: int | None = None, limit: int = 50, db_path: Path | None = None
) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        if source_id is not None:
            cursor = await db.execute(
                "SELECT * FROM spike_events WHERE source_id = ? ORDER BY detected_at DESC, id DESC LIMIT ?",
                (source_id, limit),
            )
        else:
            cursor = await db.execute(
                "SELECT * FROM spike_events ORDER BY detected_at DESC, id DESC LIMIT ?",
                (limit,),
            )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def create_clip(data: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    def _dump(val: Any, default: str = "{}") -> str:
        if val is None:
            return default
        return val if isinstance(val, str) else json.dumps(val)

    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO clips (
                campaign_id, source_id, spike_event_id, title,
                virality_score, hype_factor, score_breakdown_json, layout_mode,
                duration_sec, raw_start_sec, raw_end_sec,
                cold_open_json, transcript_json, copy_metadata_json,
                rendered_mp4_path, qc_passed, qc_notes, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["campaign_id"],
                data["source_id"],
                data.get("spike_event_id"),
                data["title"],
                int(data["virality_score"]),
                float(data.get("hype_factor", 0.0)),
                _dump(data.get("score_breakdown_json")),
                data["layout_mode"],
                float(data["duration_sec"]),
                float(data["raw_start_sec"]),
                float(data["raw_end_sec"]),
                _dump(data.get("cold_open_json"), "null") if data.get("cold_open_json") else None,
                _dump(data["transcript_json"], "[]"),
                _dump(data.get("copy_metadata_json")),
                data.get("rendered_mp4_path"),
                int(bool(data.get("qc_passed", False))),
                data.get("qc_notes"),
                data.get("status", "RENDERING"),
            ),
        )
        await db.commit()
        new_id = cursor.lastrowid
    return (await get_clip(new_id, db_path)) or {}


async def get_clip(clip_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM clips WHERE id = ?", (clip_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def list_clips(status: str | None = None, db_path: Path | None = None) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        if status:
            cursor = await db.execute(
                "SELECT * FROM clips WHERE status = ? ORDER BY created_at DESC, id DESC",
                (status,),
            )
        else:
            cursor = await db.execute("SELECT * FROM clips ORDER BY created_at DESC, id DESC")
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def update_clip_status(
    clip_id: int,
    status: str,
    qc_passed: bool | None = None,
    qc_notes: str | None = None,
    rendered_mp4_path: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    fields = ["status = ?"]
    params: list[Any] = [status]
    if qc_passed is not None:
        fields.append("qc_passed = ?")
        params.append(int(qc_passed))
    if qc_notes is not None:
        fields.append("qc_notes = ?")
        params.append(qc_notes)
    if rendered_mp4_path is not None:
        fields.append("rendered_mp4_path = ?")
        params.append(rendered_mp4_path)
    params.append(clip_id)

    async with get_db(db_path) as db:
        await db.execute(f"UPDATE clips SET {', '.join(fields)} WHERE id = ?", tuple(params))
        await db.commit()
    return await get_clip(clip_id, db_path)


async def update_clip_metadata(
    clip_id: int, data: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any] | None:
    allowed = {
        "title",
        "hype_factor",
        "copy_metadata_json",
        "score_breakdown_json",
        "raw_start_sec",
        "raw_end_sec",
        "layout_mode",
        "status",
    }
    return await _patch_table_row(
        "clips",
        clip_id,
        data,
        allowed_fields=allowed,
        json_fields={"copy_metadata_json", "score_breakdown_json"},
        db_path=db_path,
    )


async def get_top_winning_clips(
    campaign_id: int, limit: int = 3, db_path: Path | None = None
) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            SELECT c.title, c.virality_score, c.duration_sec, c.cold_open_json,
                   c.copy_metadata_json, COALESCE(p.views_72h, p.views_24h, 0) AS views
            FROM clips c
            LEFT JOIN publications p ON p.clip_id = c.id
            WHERE c.campaign_id = ? AND c.status = 'PUBLISHED'
            ORDER BY views DESC, c.virality_score DESC
            LIMIT ?
            """,
            (campaign_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def list_social_accounts(
    platform: str | None = None, db_path: Path | None = None
) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        if platform:
            cursor = await db.execute(
                "SELECT * FROM social_accounts WHERE UPPER(platform) = UPPER(?) ORDER BY id ASC",
                (platform,),
            )
        else:
            cursor = await db.execute("SELECT * FROM social_accounts ORDER BY id ASC")
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def get_social_account(account_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM social_accounts WHERE id = ?", (account_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def create_social_account(data: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO social_accounts (
                platform, handle, profile_dir, proxy_url,
                daily_post_limit, min_interval_minutes, warmup_stage, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["platform"],
                data["handle"],
                data["profile_dir"],
                data.get("proxy_url"),
                int(data.get("daily_post_limit", 4)),
                int(data.get("min_interval_minutes", 150)),
                int(data.get("warmup_stage", 1)),
                data.get("status", "NEEDS_LOGIN"),
            ),
        )
        await db.commit()
        new_id = cursor.lastrowid
    return (await get_social_account(new_id, db_path)) or {}


async def update_social_account(
    account_id: int, data: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any] | None:
    allowed = {
        "handle",
        "proxy_url",
        "daily_post_limit",
        "min_interval_minutes",
        "warmup_stage",
        "status",
    }
    return await _patch_table_row(
        "social_accounts",
        account_id,
        data,
        allowed_fields=allowed,
        db_path=db_path,
    )


_LIVE_METRICS_SOURCES = {"CONTENT_REWARDS", "YOUTUBE_LIVE", "YTDLP"}


def _row_views(row: dict[str, Any]) -> int:
    return max(int(row.get("views_24h") or 0), int(row.get("views_72h") or 0))


def _engagement_rate(likes: int, comments: int, shares: int, views: int) -> float:
    if views <= 0:
        return 0.0
    return round(((likes + comments + shares) / views) * 100.0, 2)


async def get_analytics_summary(db_path: Path | None = None) -> dict[str, Any]:
    async with get_db(db_path) as db:
        cur = await db.execute(
            """
            SELECT
                COUNT(*) AS total_clips,
                COALESCE(AVG(virality_score), 0.0) AS avg_virality_score,
                COALESCE(SUM(CASE WHEN qc_passed = 1 THEN 1 ELSE 0 END), 0) AS qc_passed_count
            FROM clips
            """
        )
        clip_stats = dict(await cur.fetchone() or {})

        status_cur = await db.execute(
            "SELECT status, COUNT(*) AS cnt FROM clips GROUP BY status"
        )
        clips_by_status = {r["status"]: r["cnt"] for r in await status_cur.fetchall()}

        spike_cur = await db.execute("SELECT COUNT(*) AS total_spikes FROM spike_events")
        total_spikes = int((await spike_cur.fetchone())["total_spikes"])

        # Fetch all campaigns and clip aggregates separately to avoid JOIN fan-out
        campaigns_cur = await db.execute(
            """
            SELECT id, name, type, autonomy_mode, rpm_rate, status
            FROM campaigns
            ORDER BY id ASC
            """
        )
        campaigns = [dict(r) for r in await campaigns_cur.fetchall()]

        clip_agg_cur = await db.execute(
            """
            SELECT
                campaign_id,
                COUNT(*) AS clip_count,
                COALESCE(AVG(virality_score), 0.0) AS avg_score
            FROM clips
            GROUP BY campaign_id
            """
        )
        clip_agg_by_campaign = {
            int(r["campaign_id"]): dict(r) for r in await clip_agg_cur.fetchall()
        }

        pub_rows_cur = await db.execute(
            """
            SELECT
                p.id AS publication_id,
                p.clip_id,
                p.account_id,
                p.scheduled_for,
                p.published_at,
                p.post_url,
                COALESCE(p.whop_submission_status, 'N/A') AS whop_submission_status,
                COALESCE(p.views_24h, 0) AS views_24h,
                COALESCE(p.views_72h, 0) AS views_72h,
                COALESCE(p.likes, 0) AS likes,
                COALESCE(p.comments, 0) AS comments,
                COALESCE(p.shares, 0) AS shares,
                COALESCE(p.estimated_earnings_usd, 0.0) AS estimated_earnings_usd,
                COALESCE(p.verified_earnings_usd, 0.0) AS verified_earnings_usd,
                COALESCE(p.metrics_source, 'NONE') AS metrics_source,
                p.cr_submission_id,
                p.cr_review_status,
                COALESCE(p.cr_min_clip_views, 0) AS cr_min_clip_views,
                COALESCE(p.cr_eligible, 0) AS cr_eligible,
                p.last_polled_at,
                c.title AS clip_title,
                c.campaign_id,
                COALESCE(c.virality_score, 0) AS virality_score,
                c.duration_sec,
                ca.name AS campaign_name,
                ca.type AS campaign_type,
                COALESCE(ca.rpm_rate, 0.0) AS rpm_rate,
                COALESCE(ca.status, 'ACTIVE') AS campaign_status,
                a.platform AS account_platform,
                a.handle AS account_handle
            FROM publications p
            LEFT JOIN clips c ON c.id = p.clip_id
            LEFT JOIN campaigns ca ON ca.id = c.campaign_id
            LEFT JOIN social_accounts a ON a.id = p.account_id
            ORDER BY p.id DESC
            """
        )
        all_pubs = [dict(r) for r in await pub_rows_cur.fetchall()]

        snap_cur = await db.execute(
            """
            SELECT
                s.publication_id,
                s.polled_at,
                s.views,
                s.likes,
                s.comments,
                s.shares,
                s.estimated_earnings_usd,
                s.verified_earnings_usd,
                a.platform AS account_platform
            FROM publication_metric_snapshots s
            LEFT JOIN publications p ON p.id = s.publication_id
            LEFT JOIN social_accounts a ON a.id = p.account_id
            WHERE s.polled_at >= datetime('now', '-30 day')
            ORDER BY s.polled_at ASC, s.id ASC
            """
        )
        snapshots = [dict(r) for r in await snap_cur.fetchall()]

        delta_cur = await db.execute(
            """
            SELECT
                publication_id,
                MIN(polled_at) AS first_ts
            FROM publication_metric_snapshots
            WHERE polled_at >= datetime('now', '-1 day')
            GROUP BY publication_id
            """
        )
        first_ts_by_pub = {int(r["publication_id"]): r["first_ts"] for r in await delta_cur.fetchall()}
        earliest_views_24h: dict[int, int] = {}
        for s in snapshots:
            pid = int(s["publication_id"])
            if pid not in earliest_views_24h and pid in first_ts_by_pub and s["polled_at"] == first_ts_by_pub[pid]:
                earliest_views_24h[pid] = int(s.get("views") or 0)

    total_publications = len(all_pubs)
    total_views_24h = sum(int(p.get("views_24h") or 0) for p in all_pubs)
    total_views_72h = sum(int(p.get("views_72h") or 0) for p in all_pubs)
    total_views = sum(_row_views(p) for p in all_pubs)
    total_likes = sum(int(p.get("likes") or 0) for p in all_pubs)
    total_comments = sum(int(p.get("comments") or 0) for p in all_pubs)
    total_shares = sum(int(p.get("shares") or 0) for p in all_pubs)
    total_earnings_usd = round(sum(float(p.get("estimated_earnings_usd") or 0.0) for p in all_pubs), 2)
    total_verified_earnings_usd = round(
        sum(float(p.get("verified_earnings_usd") or 0.0) for p in all_pubs), 2
    )

    published_only = [p for p in all_pubs if p.get("published_at") or p.get("post_url")]
    live_tracked_publications = sum(
        1 for p in published_only if str(p.get("metrics_source") or "") in _LIVE_METRICS_SOURCES
    )
    unavailable_publications = sum(
        1
        for p in published_only
        if str(p.get("metrics_source") or "NONE") not in (*_LIVE_METRICS_SOURCES, "SIMULATED")
    )
    claimed_publications = sum(
        1 for p in published_only if p.get("whop_submission_status") in ("SUBMITTED", "VERIFIED")
    )
    verified_publications = sum(
        1 for p in published_only if p.get("whop_submission_status") == "VERIFIED"
    )
    failed_claim_publications = sum(
        1 for p in published_only if p.get("whop_submission_status") == "FAILED"
    )
    polled_timestamps = [str(p["last_polled_at"]) for p in published_only if p.get("last_polled_at")]
    last_polled_at = max(polled_timestamps) if polled_timestamps else None

    # Per-campaign aggregation (no join fan-out)
    pubs_by_campaign: dict[int, list[dict[str, Any]]] = {}
    for p in all_pubs:
        cid = p.get("campaign_id")
        if cid is not None:
            pubs_by_campaign.setdefault(int(cid), []).append(p)

    per_campaign: list[dict[str, Any]] = []
    for ca in campaigns:
        cid = int(ca["id"])
        clip_agg = clip_agg_by_campaign.get(cid, {})
        c_pubs = [p for p in pubs_by_campaign.get(cid, []) if p.get("published_at") or p.get("post_url")]
        c_views = sum(_row_views(p) for p in pubs_by_campaign.get(cid, []))
        c_likes = sum(int(p.get("likes") or 0) for p in c_pubs)
        c_comments = sum(int(p.get("comments") or 0) for p in c_pubs)
        c_shares = sum(int(p.get("shares") or 0) for p in c_pubs)
        c_est = round(sum(float(p.get("estimated_earnings_usd") or 0.0) for p in c_pubs), 2)
        c_ver = round(sum(float(p.get("verified_earnings_usd") or 0.0) for p in c_pubs), 2)
        c_claimed = sum(1 for p in c_pubs if p.get("whop_submission_status") in ("SUBMITTED", "VERIFIED"))
        c_verified = sum(1 for p in c_pubs if p.get("whop_submission_status") == "VERIFIED")
        c_failed = sum(1 for p in c_pubs if p.get("whop_submission_status") == "FAILED")
        best_pub = max(c_pubs, key=lambda x: (_row_views(x), int(x.get("likes") or 0)), default=None)
        per_campaign.append(
            {
                "id": cid,
                "name": ca["name"],
                "type": ca["type"],
                "autonomy_mode": ca["autonomy_mode"],
                "status": ca["status"],
                "rpm_rate": float(ca.get("rpm_rate") or 0.0),
                "clip_count": int(clip_agg.get("clip_count") or 0),
                "avg_score": round(float(clip_agg.get("avg_score") or 0.0), 1),
                "published_count": len(c_pubs),
                "claimed_count": c_claimed,
                "verified_count": c_verified,
                "failed_claims": c_failed,
                "views": c_views,
                "likes": c_likes,
                "comments": c_comments,
                "shares": c_shares,
                "avg_views_per_post": round(c_views / len(c_pubs), 1) if c_pubs else 0.0,
                "engagement_rate_pct": _engagement_rate(c_likes, c_comments, c_shares, c_views),
                "earnings_usd": c_est,
                "verified_earnings_usd": c_ver,
                "top_clip_id": best_pub.get("clip_id") if best_pub else None,
                "top_clip_title": best_pub.get("clip_title") if best_pub else None,
                "top_clip_views": _row_views(best_pub) if best_pub else 0,
            }
        )

    # Per-platform aggregation
    pubs_by_platform: dict[str, list[dict[str, Any]]] = {}
    for p in published_only:
        plat = str(p.get("account_platform") or "UNKNOWN").upper()
        pubs_by_platform.setdefault(plat, []).append(p)

    per_platform: list[dict[str, Any]] = []
    for plat, p_list in sorted(
        pubs_by_platform.items(),
        key=lambda kv: (-sum(_row_views(x) for x in kv[1]), kv[0]),
    ):
        p_views = sum(_row_views(x) for x in p_list)
        p_likes = sum(int(x.get("likes") or 0) for x in p_list)
        p_comments = sum(int(x.get("comments") or 0) for x in p_list)
        p_shares = sum(int(x.get("shares") or 0) for x in p_list)
        p_est = round(sum(float(x.get("estimated_earnings_usd") or 0.0) for x in p_list), 2)
        p_ver = round(sum(float(x.get("verified_earnings_usd") or 0.0) for x in p_list), 2)
        p_claimed = sum(1 for x in p_list if x.get("whop_submission_status") in ("SUBMITTED", "VERIFIED"))
        p_verified = sum(1 for x in p_list if x.get("whop_submission_status") == "VERIFIED")
        p_failed = sum(1 for x in p_list if x.get("whop_submission_status") == "FAILED")
        best_p = max(p_list, key=lambda x: (_row_views(x), int(x.get("likes") or 0)), default=None)
        per_platform.append(
            {
                "platform": plat,
                "handle": p_list[0].get("account_handle") or "",
                "published_count": len(p_list),
                "claimed_count": p_claimed,
                "verified_count": p_verified,
                "failed_claims": p_failed,
                "claim_rate_pct": round((p_claimed / len(p_list)) * 100.0, 1) if p_list else 0.0,
                "views": p_views,
                "likes": p_likes,
                "comments": p_comments,
                "shares": p_shares,
                "avg_views_per_post": round(p_views / len(p_list), 1) if p_list else 0.0,
                "engagement_rate_pct": _engagement_rate(p_likes, p_comments, p_shares, p_views),
                "estimated_earnings_usd": p_est,
                "verified_earnings_usd": p_ver,
                "view_share_pct": round((p_views / total_views) * 100.0, 1) if total_views > 0 else 0.0,
                "top_clip_id": best_p.get("clip_id") if best_p else None,
                "top_clip_title": best_p.get("clip_title") if best_p else None,
                "top_clip_views": _row_views(best_p) if best_p else 0,
            }
        )

    # Top performing videos leaderboard
    top_videos: list[dict[str, Any]] = []
    for p in sorted(
        published_only,
        key=lambda x: (
            -_row_views(x),
            -int(x.get("likes") or 0),
            -(int(x.get("publication_id") or 0)),
        ),
    ):
        pid = int(p["publication_id"])
        p_views = _row_views(p)
        p_likes = int(p.get("likes") or 0)
        p_comments = int(p.get("comments") or 0)
        p_shares = int(p.get("shares") or 0)
        base_24h = earliest_views_24h.get(pid, p_views)
        top_videos.append(
            {
                "publication_id": pid,
                "clip_id": int(p["clip_id"]),
                "clip_title": p.get("clip_title") or f"Clip #{p['clip_id']}",
                "campaign_id": p.get("campaign_id"),
                "campaign_name": p.get("campaign_name") or f"Campaign #{p.get('campaign_id')}",
                "campaign_status": p.get("campaign_status") or "ACTIVE",
                "platform": str(p.get("account_platform") or ""),
                "handle": p.get("account_handle") or "",
                "post_url": p.get("post_url"),
                "virality_score": int(p.get("virality_score") or 0),
                "views": p_views,
                "views_delta_24h": max(0, p_views - base_24h),
                "likes": p_likes,
                "comments": p_comments,
                "shares": p_shares,
                "engagement_rate_pct": _engagement_rate(p_likes, p_comments, p_shares, p_views),
                "whop_submission_status": p.get("whop_submission_status") or "N/A",
                "cr_review_status": p.get("cr_review_status"),
                "cr_min_clip_views": int(p.get("cr_min_clip_views") or 0),
                "cr_eligible": bool(p.get("cr_eligible")),
                "estimated_earnings_usd": round(float(p.get("estimated_earnings_usd") or 0.0), 2),
                "verified_earnings_usd": round(float(p.get("verified_earnings_usd") or 0.0), 2),
                "metrics_source": str(p.get("metrics_source") or "NONE"),
                "published_at": p.get("published_at"),
                "last_polled_at": p.get("last_polled_at"),
            }
        )

    # Virality score calibration brackets across published posts
    bracket_defs: list[tuple[str, int, int]] = [
        ("95-100", 95, 100),
        ("90-94", 90, 94),
        ("85-89", 85, 89),
        ("<85", 0, 84),
    ]
    score_brackets: list[dict[str, Any]] = []
    for label, lo, hi in bracket_defs:
        items = [p for p in published_only if lo <= int(p.get("virality_score") or 0) <= hi]
        b_views = sum(_row_views(p) for p in items)
        b_likes = sum(int(p.get("likes") or 0) for p in items)
        b_comments = sum(int(p.get("comments") or 0) for p in items)
        b_shares = sum(int(p.get("shares") or 0) for p in items)
        b_earnings = round(sum(float(p.get("estimated_earnings_usd") or 0.0) for p in items), 2)
        score_brackets.append(
            {
                "bracket": label,
                "published_count": len(items),
                "total_views": b_views,
                "avg_views": round(b_views / len(items), 1) if items else 0.0,
                "avg_engagement_pct": _engagement_rate(b_likes, b_comments, b_shares, b_views),
                "total_earnings_usd": b_earnings,
            }
        )

    # Chronological timeline from publication_metric_snapshots
    timeline: list[dict[str, Any]] = []
    if snapshots:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for s in snapshots:
            bucket_key = str(s["polled_at"])[:16]
            buckets.setdefault(bucket_key, []).append(s)

        latest_state: dict[int, dict[str, Any]] = {}
        for bucket_key in sorted(buckets.keys()):
            for s in buckets[bucket_key]:
                latest_state[int(s["publication_id"])] = s
            vals = list(latest_state.values())
            yt_v = sum(int(x.get("views") or 0) for x in vals if str(x.get("account_platform") or "").upper() == "YOUTUBE")
            tt_v = sum(int(x.get("views") or 0) for x in vals if str(x.get("account_platform") or "").upper() == "TIKTOK")
            ig_v = sum(int(x.get("views") or 0) for x in vals if str(x.get("account_platform") or "").upper() == "INSTAGRAM")
            timeline.append(
                {
                    "timestamp": bucket_key,
                    "label": bucket_key[5:] if len(bucket_key) >= 16 else bucket_key,
                    "total_views": sum(int(x.get("views") or 0) for x in vals),
                    "total_likes": sum(int(x.get("likes") or 0) for x in vals),
                    "total_comments": sum(int(x.get("comments") or 0) for x in vals),
                    "estimated_earnings_usd": round(
                        sum(float(x.get("estimated_earnings_usd") or 0.0) for x in vals), 2
                    ),
                    "verified_earnings_usd": round(
                        sum(float(x.get("verified_earnings_usd") or 0.0) for x in vals), 2
                    ),
                    "tracked_posts": len(vals),
                    "youtube_views": yt_v,
                    "tiktok_views": tt_v,
                    "instagram_views": ig_v,
                }
            )
        timeline = timeline[-30:]

    total_clips = int(clip_stats.get("total_clips") or 0)
    qc_passed_count = int(clip_stats.get("qc_passed_count") or 0)
    qc_pass_rate = round((qc_passed_count / total_clips) * 100.0, 1) if total_clips > 0 else 0.0

    return {
        "total_clips": total_clips,
        "clips_by_status": clips_by_status,
        "qc_pass_rate": qc_pass_rate,
        "avg_virality_score": round(float(clip_stats.get("avg_virality_score") or 0.0), 1),
        "total_spikes": total_spikes,
        "total_publications": total_publications,
        "total_views_24h": total_views_24h,
        "total_views_72h": total_views_72h,
        "total_views": total_views,
        "total_likes": total_likes,
        "total_comments": total_comments,
        "total_shares": total_shares,
        "engagement_rate_pct": _engagement_rate(total_likes, total_comments, total_shares, total_views),
        "total_earnings_usd": total_earnings_usd,
        "total_estimated_earnings_usd": total_earnings_usd,
        "total_verified_earnings_usd": total_verified_earnings_usd,
        "live_tracked_publications": live_tracked_publications,
        "unavailable_publications": unavailable_publications,
        "claimed_publications": claimed_publications,
        "verified_publications": verified_publications,
        "failed_claim_publications": failed_claim_publications,
        "last_polled_at": last_polled_at,
        "per_campaign": per_campaign,
        "per_platform": per_platform,
        "top_videos": top_videos,
        "score_brackets": score_brackets,
        "timeline": timeline,
    }


async def create_publication(data: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO publications (
                clip_id, account_id, scheduled_for, published_at,
                post_url, whop_submission_status, views_24h, views_72h,
                likes, comments, shares, estimated_earnings_usd,
                verified_earnings_usd, metrics_source, cr_submission_id,
                cr_review_status, cr_min_clip_views, cr_eligible
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["clip_id"],
                data["account_id"],
                data.get("scheduled_for"),
                data.get("published_at"),
                data.get("post_url"),
                data.get("whop_submission_status", "N/A"),
                int(data.get("views_24h", 0)),
                int(data.get("views_72h", 0)),
                int(data.get("likes", 0)),
                int(data.get("comments", 0)),
                int(data.get("shares", 0)),
                float(data.get("estimated_earnings_usd", 0.0)),
                float(data.get("verified_earnings_usd", 0.0)),
                str(data.get("metrics_source", "NONE")),
                data.get("cr_submission_id"),
                data.get("cr_review_status"),
                int(data.get("cr_min_clip_views", 0)),
                int(bool(data.get("cr_eligible", False))),
            ),
        )
        await db.commit()
        new_id = cursor.lastrowid
    return (await get_publication(new_id, db_path)) or {}


async def get_publication(pub_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    async with get_db(db_path) as db:
        cursor = await db.execute("SELECT * FROM publications WHERE id = ?", (pub_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None


async def list_publications(
    clip_id: int | None = None,
    account_id: int | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        clauses: list[str] = []
        params: list[Any] = []
        if clip_id is not None:
            clauses.append("p.clip_id = ?")
            params.append(clip_id)
        if account_id is not None:
            clauses.append("p.account_id = ?")
            params.append(account_id)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cursor = await db.execute(
            f"""
            SELECT p.*, c.title AS clip_title, c.campaign_id, c.virality_score,
                   c.duration_sec AS clip_duration_sec, c.layout_mode AS clip_layout_mode,
                   ca.name AS campaign_name, ca.type AS campaign_type,
                   ca.rpm_rate AS campaign_rpm_rate, ca.status AS campaign_status,
                   a.platform AS account_platform, a.handle AS account_handle
            FROM publications p
            LEFT JOIN clips c ON c.id = p.clip_id
            LEFT JOIN campaigns ca ON ca.id = c.campaign_id
            LEFT JOIN social_accounts a ON a.id = p.account_id
            {where_sql}
            ORDER BY COALESCE(p.published_at, p.scheduled_for, p.id) DESC, p.id DESC
            """,
            tuple(params),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]


async def update_publication(
    pub_id: int, data: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any] | None:
    allowed = {
        "scheduled_for",
        "published_at",
        "post_url",
        "whop_submission_status",
        "views_24h",
        "views_72h",
        "likes",
        "comments",
        "shares",
        "estimated_earnings_usd",
        "verified_earnings_usd",
        "metrics_source",
        "cr_submission_id",
        "cr_review_status",
        "cr_min_clip_views",
        "cr_eligible",
        "last_polled_at",
    }
    return await _patch_table_row(
        "publications",
        pub_id,
        data,
        allowed_fields=allowed,
        db_path=db_path,
    )


async def create_metric_snapshot(
    data: dict[str, Any], db_path: Path | None = None
) -> dict[str, Any]:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            INSERT INTO publication_metric_snapshots (
                publication_id, polled_at, views, likes, comments, shares,
                estimated_earnings_usd, verified_earnings_usd,
                whop_submission_status, metrics_source
            ) VALUES (?, COALESCE(?, CURRENT_TIMESTAMP), ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(data["publication_id"]),
                data.get("polled_at"),
                int(data.get("views", 0)),
                int(data.get("likes", 0)),
                int(data.get("comments", 0)),
                int(data.get("shares", 0)),
                float(data.get("estimated_earnings_usd", 0.0)),
                float(data.get("verified_earnings_usd", 0.0)),
                str(data.get("whop_submission_status", "N/A")),
                str(data.get("metrics_source", "NONE")),
            ),
        )
        await db.commit()
        new_id = cursor.lastrowid
        cur = await db.execute(
            "SELECT * FROM publication_metric_snapshots WHERE id = ?", (new_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else {}


async def list_metric_snapshots(
    publication_id: int | None = None,
    days: int = 30,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        clauses = ["s.polled_at >= datetime('now', ?)"]
        params: list[Any] = [f"-{max(1, int(days))} day"]
        if publication_id is not None:
            clauses.append("s.publication_id = ?")
            params.append(int(publication_id))
        where_sql = f"WHERE {' AND '.join(clauses)}"
        cur = await db.execute(
            f"""
            SELECT s.*, p.clip_id, p.post_url, c.title AS clip_title, c.campaign_id,
                   ca.name AS campaign_name, a.platform AS account_platform, a.handle AS account_handle
            FROM publication_metric_snapshots s
            LEFT JOIN publications p ON p.id = s.publication_id
            LEFT JOIN clips c ON c.id = p.clip_id
            LEFT JOIN campaigns ca ON ca.id = c.campaign_id
            LEFT JOIN social_accounts a ON a.id = p.account_id
            {where_sql}
            ORDER BY s.polled_at ASC, s.id ASC
            """,
            tuple(params),
        )
        return [dict(r) for r in await cur.fetchall()]


async def reset_stale_publication_metrics(
    all_rows: bool = False, db_path: Path | None = None
) -> int:
    """Zero out synthetic/stale metrics so real live polls establish accurate baselines."""
    async with get_db(db_path) as db:
        if all_rows:
            cur = await db.execute(
                """
                UPDATE publications
                SET views_24h = 0,
                    views_72h = 0,
                    likes = 0,
                    comments = 0,
                    shares = 0,
                    estimated_earnings_usd = 0.0,
                    verified_earnings_usd = 0.0,
                    metrics_source = 'NONE'
                """
            )
        else:
            cur = await db.execute(
                """
                UPDATE publications
                SET views_24h = 0,
                    views_72h = 0,
                    likes = 0,
                    comments = 0,
                    shares = 0,
                    estimated_earnings_usd = 0.0,
                    verified_earnings_usd = 0.0,
                    metrics_source = 'NONE'
                WHERE COALESCE(metrics_source, 'NONE') NOT IN ('CONTENT_REWARDS', 'YOUTUBE_LIVE', 'YTDLP')
                """
            )
        await db.commit()
        return int(cur.rowcount or 0)


async def count_account_publications_today(account_id: int, db_path: Path | None = None) -> int:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM publications
            WHERE account_id = ?
              AND date(COALESCE(published_at, scheduled_for, CURRENT_TIMESTAMP)) = date('now')
            """,
            (account_id,),
        )
        row = await cursor.fetchone()
        return int(row["cnt"]) if row else 0


async def get_latest_publication_for_account(
    account_id: int, db_path: Path | None = None
) -> dict[str, Any] | None:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            SELECT * FROM publications
            WHERE account_id = ?
            ORDER BY COALESCE(published_at, scheduled_for) DESC, id DESC
            LIMIT 1
            """,
            (account_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def has_account_published_clip(
    clip_id: int, account_id: int, db_path: Path | None = None
) -> bool:
    async with get_db(db_path) as db:
        cursor = await db.execute(
            """
            SELECT 1 FROM publications
            WHERE clip_id = ? AND account_id = ? AND published_at IS NOT NULL
            LIMIT 1
            """,
            (clip_id, account_id),
        )
        return (await cursor.fetchone()) is not None


async def list_due_scheduled_publications(
    account_id: int | None = None, db_path: Path | None = None
) -> list[dict[str, Any]]:
    async with get_db(db_path) as db:
        params: list[Any] = []
        acct_clause = ""
        if account_id is not None:
            acct_clause = "AND p.account_id = ?"
            params.append(account_id)
        cursor = await db.execute(
            f"""
            SELECT p.*, c.status AS clip_status, c.rendered_mp4_path, c.qc_passed
            FROM publications p
            JOIN clips c ON c.id = p.clip_id
            WHERE p.published_at IS NULL
              AND p.scheduled_for IS NOT NULL
              AND datetime(p.scheduled_for) <= datetime('now')
              {acct_clause}
            ORDER BY p.scheduled_for ASC, p.id ASC
            """,
            tuple(params),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]
