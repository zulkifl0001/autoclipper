"""Async SQLite WAL connection management and database initialization."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite

from app.config import settings

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


async def configure_connection(conn: aiosqlite.Connection) -> None:
    """Apply WAL mode and foreign key pragmas on every connection."""
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute("PRAGMA synchronous=NORMAL;")
    await conn.execute("PRAGMA foreign_keys=ON;")


@asynccontextmanager
async def get_db(db_path: Path | None = None) -> AsyncIterator[aiosqlite.Connection]:
    """Yield an async SQLite connection configured with WAL mode."""
    target_path = db_path or settings.db_path
    target_path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(str(target_path), timeout=30.0)
    try:
        await configure_connection(conn)
        yield conn
    finally:
        await conn.close()


async def _ensure_publication_columns(db: aiosqlite.Connection) -> None:
    """Safely add analytics/Content Rewards tracking columns on existing SQLite DBs."""
    cur = await db.execute("PRAGMA table_info(publications)")
    existing = {row["name"] for row in await cur.fetchall()}
    migrations: list[tuple[str, str]] = [
        ("shares", "INTEGER DEFAULT 0"),
        ("verified_earnings_usd", "REAL DEFAULT 0.0"),
        ("metrics_source", "TEXT DEFAULT 'NONE'"),
        ("cr_submission_id", "TEXT"),
        ("cr_review_status", "TEXT"),
        ("cr_min_clip_views", "INTEGER DEFAULT 0"),
        ("cr_eligible", "INTEGER DEFAULT 0"),
    ]
    for col, col_def in migrations:
        if col not in existing:
            await db.execute(f"ALTER TABLE publications ADD COLUMN {col} {col_def}")


async def _ensure_clip_columns(db: aiosqlite.Connection) -> None:
    """Safely add hype_factor tracking column and index on existing SQLite DBs."""
    cur = await db.execute("PRAGMA table_info(clips)")
    existing = {row["name"] for row in await cur.fetchall()}
    if "hype_factor" not in existing:
        await db.execute("ALTER TABLE clips ADD COLUMN hype_factor REAL NOT NULL DEFAULT 0.0")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_clips_status_hype ON clips(status, hype_factor DESC, virality_score DESC)"
    )


async def init_db(db_path: Path | None = None) -> None:
    """Create tables/indexes from schema.sql and seed default campaigns if empty."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    async with get_db(db_path) as db:
        await db.executescript(schema_sql)
        await _ensure_publication_columns(db)
        await _ensure_clip_columns(db)
        cursor = await db.execute("SELECT COUNT(*) AS cnt FROM campaigns")
        row = await cursor.fetchone()
        if row and row["cnt"] == 0:
            default_presets_bounty = json.dumps(
                {
                    "captions_style": "hormozi_yellow",
                    "enable_cold_open": True,
                    "enable_ai_intro": False,
                    "enable_chat_overlay": True,
                    "hash_randomize": True,
                }
            )
            default_presets_theme = json.dumps(
                {
                    "captions_style": "hormozi_cyan",
                    "enable_cold_open": True,
                    "enable_ai_intro": True,
                    "enable_chat_overlay": False,
                    "hash_randomize": True,
                }
            )
            await db.execute(
                """
                INSERT INTO campaigns (
                    name, type, autonomy_mode, score_threshold,
                    min_duration_sec, max_duration_sec, required_tags,
                    rpm_rate, editing_preset_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "Whop Streamer Bounty (Fast Cash)",
                    "BOUNTY",
                    "COPILOT",
                    78,
                    18,
                    55,
                    "#gaming #twitch #clips",
                    1.75,
                    default_presets_bounty,
                    "ACTIVE",
                ),
            )
            await db.execute(
                """
                INSERT INTO campaigns (
                    name, type, autonomy_mode, score_threshold,
                    min_duration_sec, max_duration_sec, required_tags,
                    rpm_rate, editing_preset_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "Streamer Lore & Drama Daily (>60s Theme Page)",
                    "THEME_PAGE",
                    "AUTOPILOT",
                    82,
                    61,
                    88,
                    "#storytime #streamerlore #podcastclips",
                    0.85,
                    default_presets_theme,
                    "ACTIVE",
                ),
            )
        await db.commit()
