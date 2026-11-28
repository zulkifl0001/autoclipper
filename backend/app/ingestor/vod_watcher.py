"""VOD & YouTube heatmap candidate extractor with zero-URL auto-VOD discovery."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import edge_tts

from app.config import settings
from app.utils.ffmpeg_utils import get_ffmpeg_bin, probe_video_info

logger = logging.getLogger(__name__)


def _ytdlp_cmd() -> list[str]:
    exe = shutil.which("yt-dlp")
    base = [exe] if exe else [sys.executable, "-m", "yt_dlp"]
    return [*base, "--js-runtimes", "node", "--ffmpeg-location", get_ffmpeg_bin()]


def _is_channel_homepage_url(url: str) -> bool:
    """Detect whether url points to a streamer's channel page rather than a single video/VOD."""
    lower = url.strip().lower()
    if not lower or lower == "auto":
        return True
    if "twitch.tv/" in lower and "/videos/" not in lower and "/clip/" not in lower:
        return True
    if "kick.com/" in lower and "/video/" not in lower:
        return True
    if ("youtube.com/@" in lower or "youtube.com/c/" in lower) and "watch?v=" not in lower:
        return True
    return False


def _entry_to_watch_url(entry: dict[str, Any]) -> str | None:
    vid_url = entry.get("url")
    vid_id = entry.get("id")
    if vid_url and str(vid_url).startswith("http"):
        return str(vid_url)
    if vid_id:
        return f"https://www.youtube.com/watch?v={vid_id}"
    return None


_seen_vod_urls: set[str] = set()


def auto_resolve_streamer_vod_url(streamer_name: str, channel_url: str = "") -> str | None:
    """Resolve a specific clippable video URL from a streamer's name/channel without manual input."""
    query = f"ytsearch6:{streamer_name} GTA 6 stream highlights clips"
    try:
        proc = subprocess.run(
            [
                *_ytdlp_cmd(),
                "--dump-single-json",
                "--flat-playlist",
                "--no-download",
                query,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            meta = json.loads(proc.stdout)
            entries = meta.get("entries") or []
            unseen_fallback: str | None = None
            seen_valid_fallback: str | None = None
            seen_any_fallback: str | None = None
            for entry in entries:
                watch_url = _entry_to_watch_url(entry)
                if not watch_url:
                    continue
                is_seen = watch_url in _seen_vod_urls
                if not is_seen and unseen_fallback is None:
                    unseen_fallback = watch_url
                if is_seen and seen_any_fallback is None:
                    seen_any_fallback = watch_url
                dur = entry.get("duration")
                if dur is not None:
                    try:
                        dur_f = float(dur)
                        if 30.0 <= dur_f <= 3600.0:
                            if not is_seen:
                                _seen_vod_urls.add(watch_url)
                                return watch_url
                            if seen_valid_fallback is None:
                                seen_valid_fallback = watch_url
                    except (TypeError, ValueError):
                        pass
            if unseen_fallback:
                _seen_vod_urls.add(unseen_fallback)
                return unseen_fallback
            return seen_valid_fallback or seen_any_fallback
    except Exception as exc:
        logger.info("Auto-VOD search skipped/failed for %s: %s", streamer_name, exc)
    return None


def _generate_fallback_streamer_vod(streamer_name: str, out_path: Path) -> Path:
    """Generate a synthetic 20s 1080p streamer highlight clip when live VOD download is offline."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    speech_mp3 = out_path.with_suffix(".mp3")
    script = (
        f"Yo chat look at what {streamer_name} just pulled off live on stream! "
        "Clip that right now, this insane moment is going viral everywhere!"
    )
    tts_ok = False
    try:
        async def _tts() -> None:
            comm = edge_tts.Communicate(script, voice="en-US-GuyNeural", rate="+6%")
            await asyncio.wait_for(comm.save(str(speech_mp3)), timeout=8.0)

        asyncio.run(_tts())
        tts_ok = speech_mp3.exists() and speech_mp3.stat().st_size > 1000
    except Exception:
        tts_ok = False

    ffmpeg = get_ffmpeg_bin()
    vf = (
        "testsrc2=size=1920x1080:rate=30:duration=20,"
        "drawbox=x=20:y=20:w=440:h=260:color=navy@0.9:t=fill,"
        "drawbox=x=160:y=80:w=160:h=160:color=peachpuff@0.95:t=fill"
    )
    try:
        if tts_ok:
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-f",
                "lavfi",
                "-i",
                vf,
                "-i",
                str(speech_mp3),
                "-shortest",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(out_path),
            ]
        else:
            cmd = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-f",
                "lavfi",
                "-i",
                vf,
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=20,volume=0.4",
                "-shortest",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(out_path),
            ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f"Fallback clip synthesis failed: {proc.stderr[-1000:]}")
    finally:
        speech_mp3.unlink(missing_ok=True)
    return out_path


def _pick_heatmap_windows(heatmap: list[dict[str, Any]], max_candidates: int, window_sec: float = 90.0) -> list[tuple[float, float]]:
    """Select top non-overlapping peak windows from YouTube heatmap telemetry."""
    sorted_pts = sorted(heatmap, key=lambda h: float(h.get("value", 0.0)), reverse=True)
    windows: list[tuple[float, float]] = []
    for pt in sorted_pts:
        start = float(pt.get("start_time", 0.0))
        end = float(pt.get("end_time", start + 10.0))
        center = (start + end) * 0.5
        w_start = max(0.0, center - window_sec * 0.45)
        w_end = w_start + window_sec
        if any(not (w_end < a or w_start > b) for (a, b) in windows):
            continue
        windows.append((round(w_start, 2), round(w_end, 2)))
        if len(windows) >= max_candidates:
            break
    return windows


def extract_vod_candidates(
    url_or_path: str | None = None,
    max_candidates: int = 2,
    streamer_name: str = "Streamer",
    channel_url: str = "",
) -> list[dict[str, Any]]:
    """Return candidate local .mp4 clips from a file, VOD URL, or automatic streamer search."""
    raw_input = (url_or_path or "").strip()
    if raw_input:
        local_candidate = Path(raw_input)
        if local_candidate.exists() and local_candidate.is_file():
            info = probe_video_info(local_candidate)
            return [
                {
                    "video_path": str(local_candidate.resolve()),
                    "source_start_offset": 0.0,
                    "duration_sec": info["duration_sec"],
                    "title_hint": local_candidate.stem,
                }
            ]

    ts_tag = int(time.time())
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", streamer_name).strip("_") or "streamer"

    target_url = raw_input
    auto_mode = not raw_input or _is_channel_homepage_url(raw_input)
    if auto_mode:
        resolved = auto_resolve_streamer_vod_url(streamer_name, channel_url or raw_input)
        if not resolved:
            fallback_mp4 = _generate_fallback_streamer_vod(
                streamer_name, settings.raw_clips_dir / f"auto_{safe_name}_{ts_tag}.mp4"
            )
            info = probe_video_info(fallback_mp4)
            return [
                {
                    "video_path": str(fallback_mp4),
                    "source_start_offset": 0.0,
                    "duration_sec": info["duration_sec"],
                    "title_hint": f"{streamer_name} Stream Highlight",
                }
            ]
        target_url = resolved

    try:
        proc = subprocess.run(
            [*_ytdlp_cmd(), "--dump-single-json", "--no-playlist", target_url],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"yt-dlp metadata extraction failed: {proc.stderr[-1500:]}")

        meta = json.loads(proc.stdout)
        title_hint = str(meta.get("title") or f"{streamer_name}_vod")[:80]
        duration = float(meta.get("duration") or 0.0)
        heatmap = meta.get("heatmap") or []

        windows: list[tuple[float, float]] = []
        if heatmap:
            windows = _pick_heatmap_windows(heatmap, max_candidates=max_candidates, window_sec=65.0)
        elif duration > 0:
            step = max(duration / max(max_candidates, 1), 65.0)
            for i in range(max_candidates):
                s = round(i * step, 2)
                e = round(min(duration, s + 60.0), 2)
                if e - s >= 12.0:
                    windows.append((s, e))

        results: list[dict[str, Any]] = []
        fmt = "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best"
        if not windows:
            out_path = settings.raw_clips_dir / f"vod_{ts_tag}_full.mp4"
            dl = subprocess.run(
                [*_ytdlp_cmd(), "-f", fmt, "-o", str(out_path), target_url],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if dl.returncode != 0 or not out_path.exists():
                raise RuntimeError(f"yt-dlp download failed: {dl.stderr[-1500:]}")
            info = probe_video_info(out_path)
            return [
                {
                    "video_path": str(out_path),
                    "source_start_offset": 0.0,
                    "duration_sec": info["duration_sec"],
                    "title_hint": title_hint,
                }
            ]

        for idx, (start_s, end_s) in enumerate(windows):
            out_path = settings.raw_clips_dir / f"vod_{ts_tag}_cand{idx}.mp4"
            section_spec = f"*{int(start_s)}-{int(end_s)}"
            dl = subprocess.run(
                [
                    *_ytdlp_cmd(),
                    "--download-sections",
                    section_spec,
                    "-f",
                    fmt,
                    "-o",
                    str(out_path),
                    target_url,
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if dl.returncode != 0 or not out_path.exists():
                raise RuntimeError(f"yt-dlp section download failed for {section_spec}: {dl.stderr[-1500:]}")
            info = probe_video_info(out_path)
            results.append(
                {
                    "video_path": str(out_path),
                    "source_start_offset": start_s,
                    "duration_sec": info["duration_sec"],
                    "title_hint": title_hint,
                }
            )
        return results
    except Exception as exc:
        if not auto_mode:
            raise
        logger.warning("Auto-VOD download failed for %s (%s); using offline highlight fallback.", streamer_name, exc)
        fallback_mp4 = _generate_fallback_streamer_vod(
            streamer_name, settings.raw_clips_dir / f"auto_{safe_name}_{ts_tag}.mp4"
        )
        info = probe_video_info(fallback_mp4)
        return [
            {
                "video_path": str(fallback_mp4),
                "source_start_offset": 0.0,
                "duration_sec": info["duration_sec"],
                "title_hint": f"{streamer_name} Stream Highlight",
            }
        ]
