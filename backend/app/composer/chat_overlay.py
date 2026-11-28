"""Live chat replay overlay renderer appending scrolling chat lines to ASS tracks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pysubs2


def append_chat_events_to_ass(
    ass_path: str | Path,
    chat_messages: list[dict[str, Any]],
    clip_start_epoch: float,
    cold_open_offset_sec: float = 0.0,
) -> str:
    """Append synchronized streamer chat messages onto an existing .ass file."""
    path = Path(ass_path)
    if not path.exists() or not chat_messages:
        return str(path)

    subs = pysubs2.load(str(path))
    for idx, msg in enumerate(chat_messages[:40]):
        rel_sec = max(0.0, float(msg.get("ts", clip_start_epoch)) - clip_start_epoch) + cold_open_offset_sec
        user = str(msg.get("user", "chat"))[:18]
        text = str(msg.get("text", "")).replace("{", "(").replace("}", ")")[:60]
        if not text:
            continue
        start_ms = int(rel_sec * 1000)
        end_ms = int((rel_sec + 3.0) * 1000)
        slot_offset = (idx % 3) * 42
        formatted = f"{{\\pos(48,{680 + slot_offset})}}{{\\c&H66FF99&}}{user}: {{\\c&HFFFFFF&}}{text}"
        subs.events.append(
            pysubs2.SSAEvent(
                start=start_ms,
                end=end_ms,
                text=formatted,
                style="ChatOverlay",
            )
        )
    subs.save(str(path))
    return str(path)
