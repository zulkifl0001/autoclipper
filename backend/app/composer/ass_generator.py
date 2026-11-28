"""Kinetic ASS subtitle generator with Hormozi/CapCut active-word pop & color highlights."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pysubs2


def _chunk_words(words: list[dict[str, Any]], max_words: int = 3) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for w in words:
        current.append(w)
        text = w["word"]
        if len(current) >= max_words or text.endswith((".", "!", "?", ",")):
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)
    return chunks


def _emit_kinetic_events(
    subs: pysubs2.SSAFile,
    words: list[dict[str, Any]],
    shift_sec: float,
    highlight_bgr: str = "&H00FFFF&",
    style_name: str = "Kinetic",
) -> None:
    chunks = _chunk_words(words, max_words=3)
    for chunk in chunks:
        if not chunk:
            continue
        for active_idx, active_word in enumerate(chunk):
            start_s = max(0.0, float(active_word["start"]) + shift_sec)
            if active_idx + 1 < len(chunk):
                end_s = max(start_s + 0.05, float(chunk[active_idx + 1]["start"]) + shift_sec)
            else:
                end_s = max(start_s + 0.12, float(active_word["end"]) + shift_sec)

            rendered_tokens: list[str] = []
            for idx, tok in enumerate(chunk):
                word_upper = tok["word"].upper()
                if idx == active_idx:
                    rendered_tokens.append(
                        f"{{\\c{highlight_bgr}\\fscx115\\fscy115\\t(0,110,\\fscx100\\fscy100)}}{word_upper}{{\\c&HFFFFFF&}}"
                    )
                else:
                    rendered_tokens.append(word_upper)

            line_text = " ".join(rendered_tokens)
            subs.events.append(
                pysubs2.SSAEvent(
                    start=int(start_s * 1000),
                    end=int(end_s * 1000),
                    text=line_text,
                    style=style_name,
                )
            )


def generate_kinetic_ass(
    words: list[dict[str, Any]],
    output_ass_path: str | Path,
    clip_start_sec: float,
    clip_end_sec: float,
    cold_open_start_sec: float | None = None,
    cold_open_end_sec: float | None = None,
    hook_banner_text: str = "",
    captions_style: str = "hormozi_yellow",
    intro_duration_sec: float = 0.0,
    context_intro_script: str = "",
) -> str:
    """Create stylized 1080x1920 kinetic .ass subtitles synced to cold-open, intro & main clip."""
    subs = pysubs2.SSAFile()
    subs.info["PlayResX"] = "1080"
    subs.info["PlayResY"] = "1920"
    subs.info["ScaledBorderAndShadow"] = "yes"

    highlight_bgr = "&H00FFFF&" if "yellow" in captions_style else "&HFFFF00&"

    kinetic_style = pysubs2.SSAStyle(
        fontname="Arial Black",
        fontsize=78,
        bold=True,
        primarycolor=pysubs2.Color(255, 255, 255, 0),
        outlinecolor=pysubs2.Color(0, 0, 0, 0),
        backcolor=pysubs2.Color(0, 0, 0, 140),
        outline=5.5,
        shadow=2.5,
        alignment=pysubs2.Alignment.BOTTOM_CENTER,
        marginl=60,
        marginr=60,
        marginv=430,
    )
    subs.styles["Kinetic"] = kinetic_style

    banner_style = pysubs2.SSAStyle(
        fontname="Arial Black",
        fontsize=58,
        bold=True,
        primarycolor=pysubs2.Color(255, 255, 255, 0),
        outlinecolor=pysubs2.Color(0, 0, 0, 0),
        backcolor=pysubs2.Color(20, 20, 20, 200),
        borderstyle=3,
        outline=14.0,
        shadow=0.0,
        alignment=pysubs2.Alignment.TOP_CENTER,
        marginl=70,
        marginr=70,
        marginv=180,
    )
    subs.styles["HookBanner"] = banner_style

    subs.styles["ChatOverlay"] = pysubs2.SSAStyle(
        fontname="Segoe UI",
        fontsize=34,
        bold=True,
        primarycolor=pysubs2.Color(240, 240, 240, 0),
        outlinecolor=pysubs2.Color(0, 0, 0, 0),
        backcolor=pysubs2.Color(0, 0, 0, 140),
        outline=2.5,
        shadow=1.0,
        alignment=pysubs2.Alignment.TOP_LEFT,
        marginl=48,
        marginr=320,
        marginv=690,
    )

    subs.styles["IntroCard"] = pysubs2.SSAStyle(
        fontname="Arial Black",
        fontsize=56,
        bold=True,
        primarycolor=pysubs2.Color(255, 255, 0, 0),
        outlinecolor=pysubs2.Color(0, 0, 0, 0),
        backcolor=pysubs2.Color(0, 0, 0, 180),
        outline=5.0,
        shadow=2.0,
        alignment=pysubs2.Alignment.MIDDLE_CENTER,
        marginl=80,
        marginr=80,
        marginv=200,
    )

    cold_open_dur = 0.0
    if (
        cold_open_start_sec is not None
        and cold_open_end_sec is not None
        and (cold_open_end_sec - cold_open_start_sec) >= 1.2
    ):
        cold_open_dur = cold_open_end_sec - cold_open_start_sec
        co_words = [
            w for w in words if cold_open_start_sec - 0.15 <= w["start"] <= cold_open_end_sec + 0.1
        ]
        _emit_kinetic_events(
            subs,
            co_words,
            shift_sec=-cold_open_start_sec,
            highlight_bgr=highlight_bgr,
        )

    if intro_duration_sec > 0.2 and context_intro_script.strip():
        subs.events.append(
            pysubs2.SSAEvent(
                start=int(cold_open_dur * 1000),
                end=int((cold_open_dur + intro_duration_sec) * 1000),
                text=context_intro_script.strip().upper(),
                style="IntroCard",
            )
        )

    main_words = [w for w in words if clip_start_sec - 0.15 <= w["start"] <= clip_end_sec + 0.1]
    _emit_kinetic_events(
        subs,
        main_words,
        shift_sec=cold_open_dur + intro_duration_sec - clip_start_sec,
        highlight_bgr=highlight_bgr,
    )

    total_rendered_dur = cold_open_dur + intro_duration_sec + max(1.0, clip_end_sec - clip_start_sec)
    if hook_banner_text.strip():
        banner_end = min(total_rendered_dur, 4.5)
        subs.events.append(
            pysubs2.SSAEvent(
                start=0,
                end=int(banner_end * 1000),
                text=hook_banner_text.strip(),
                style="HookBanner",
            )
        )

    out_path = Path(output_ass_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    subs.save(str(out_path))
    return str(out_path)
