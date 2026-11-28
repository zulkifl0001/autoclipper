"""Optional AI Context Intro TTS generator using edge-tts with offline FFmpeg fallback."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import edge_tts

from app.utils.ffmpeg_utils import probe_audio_duration, run_ffmpeg

logger = logging.getLogger(__name__)


def get_audio_duration_sec(audio_path: str | Path) -> float:
    """Return duration of an audio file in seconds."""
    return probe_audio_duration(audio_path)


async def synthesize_context_intro(
    text: str,
    output_audio_path: str | Path,
    voice: str = "en-US-ChristopherNeural",
    rate: str = "+12%",
) -> str:
    """Generate a crisp 4-5s voiceover intro file via edge-tts, with offline fallback."""
    out_path = Path(output_audio_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        communicate = edge_tts.Communicate(text=text.strip(), voice=voice, rate=rate)
        await asyncio.wait_for(communicate.save(str(out_path)), timeout=10.0)
        if out_path.exists() and out_path.stat().st_size > 1000:
            return str(out_path)
    except Exception as exc:
        logger.warning("edge-tts intro synthesis failed (%s); generating offline tone fallback.", exc)

    run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=320:duration=3.2",
            "-af",
            "volume=0.35",
            "-c:a",
            "libmp3lame" if out_path.suffix.lower() == ".mp3" else "pcm_s16le",
            str(out_path),
        ],
        timeout=30,
    )
    return str(out_path)
