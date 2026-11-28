"""Few-shot prompt memory pulling top-performing clips per campaign from SQLite."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.db.repositories import get_top_winning_clips


async def build_winning_examples_prompt(
    campaign_id: int, limit: int = 3, db_path: Path | None = None
) -> str:
    """Format top published clips into few-shot guidance for the Viral Director."""
    winners = await get_top_winning_clips(campaign_id, limit=limit, db_path=db_path)
    if not winners:
        return "No prior published winners yet for this campaign."

    lines = ["Top performing historical clips for this campaign:"]
    for idx, w in enumerate(winners, start=1):
        cold = w.get("cold_open_json")
        cold_text = ""
        if isinstance(cold, str) and cold not in ("", "null"):
            try:
                cold_text = json.loads(cold).get("text", "")
            except Exception:
                cold_text = ""
        lines.append(
            f"{idx}. Title: {w['title']} | Views: {w['views']} | "
            f"Duration: {w['duration_sec']}s | Cold-Open: '{cold_text}'"
        )
    return "\n".join(lines)
