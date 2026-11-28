"""Unified FFmpeg h264_nvenc 9:16 video composer, AI intro, B-roll, audio mastering & hash randomization."""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from app.config import settings
from app.utils.ffmpeg_utils import check_nvenc_available, probe_audio_duration, probe_video_info, run_ffmpeg


def _crop_pixels(box: dict[str, float], src_w: int, src_h: int) -> tuple[int, int, int, int]:
    """Convert normalized {x, y, w, h} box into valid even-aligned FFmpeg crop pixels."""
    cw = max(64, int(box["w"] * src_w) & ~1)
    ch = max(64, int(box["h"] * src_h) & ~1)
    cw = min(cw, src_w & ~1)
    ch = min(ch, src_h & ~1)
    cx = max(0, min(src_w - cw, int(box["x"] * src_w) & ~1))
    cy = max(0, min(src_h - ch, int(box["y"] * src_h) & ~1))
    return cx, cy, cw, ch


def _build_layout_filter(layout_info: dict[str, Any], input_label: str, output_label: str) -> str:
    """Build FFmpeg filter steps converting 16:9 [input_label] into 1080x1920 [output_label]."""
    mode = layout_info["layout_mode"]
    src_w = int(layout_info["src_width"])
    src_h = int(layout_info["src_height"])

    if mode == "SPLIT_GAMEPLAY_FACECAM":
        fx, fy, fw, fh = _crop_pixels(layout_info["facecam_box"], src_w, src_h)
        gx, gy, gw, gh = _crop_pixels(layout_info["gameplay_box"], src_w, src_h)
        return (
            f"{input_label}split=2[v_cam_src][v_game_src];"
            f"[v_cam_src]crop={fw}:{fh}:{fx}:{fy},"
            f"scale=1080:672:force_original_aspect_ratio=increase,crop=1080:672,setsar=1[v_top];"
            f"[v_game_src]crop={gw}:{gh}:{gx}:{gy},"
            f"scale=1080:1248:force_original_aspect_ratio=increase,crop=1080:1248,setsar=1[v_bot];"
            f"[v_top][v_bot]vstack=inputs=2{output_label}"
        )

    if mode == "DUAL_SPEAKER_VERTICAL_SPLIT":
        ax, ay, aw, ah = _crop_pixels(layout_info["speaker_a_box"], src_w, src_h)
        bx, by, bw, bh = _crop_pixels(layout_info["speaker_b_box"], src_w, src_h)
        return (
            f"{input_label}split=2[v_a_src][v_b_src];"
            f"[v_a_src]crop={aw}:{ah}:{ax}:{ay},"
            f"scale=1080:960:force_original_aspect_ratio=increase,crop=1080:960,setsar=1[v_top];"
            f"[v_b_src]crop={bw}:{bh}:{bx}:{by},"
            f"scale=1080:960:force_original_aspect_ratio=increase,crop=1080:960,setsar=1[v_bot];"
            f"[v_top][v_bot]vstack=inputs=2{output_label}"
        )

    center_x = float(layout_info.get("crop_x_center", 0.5))
    target_w = min(src_w, int(src_h * 9 / 16)) & ~1
    target_h = src_h & ~1
    if target_w < 64:
        target_w = src_w & ~1
    crop_x = max(0, min(src_w - target_w, int(center_x * src_w - target_w * 0.5) & ~1))
    return (
        f"{input_label}crop={target_w}:{target_h}:{crop_x}:0,"
        f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1{output_label}"
    )


def render_vertical_short(
    video_path: str | Path,
    output_mp4_path: str | Path,
    raw_start_sec: float,
    raw_end_sec: float,
    layout_info: dict[str, Any],
    ass_path: str | Path,
    cold_open_start_sec: float | None = None,
    cold_open_end_sec: float | None = None,
    watermark_path: str | Path | None = None,
    hash_randomize: bool = True,
    intro_audio_path: str | Path | None = None,
    broll_overlays: list[dict[str, Any]] | None = None,
) -> str:
    """Render a 1080x1920 9:16 vertical short with cold-open, AI intro, B-roll, ASS captions & NVENC."""
    src_path = Path(video_path).resolve()
    out_path = Path(output_mp4_path).resolve()
    ass_file = Path(ass_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    info = probe_video_info(src_path)
    has_audio = bool(info.get("has_audio", True))
    src_dur = float(info.get("duration_sec") or raw_end_sec)

    use_cold_open = (
        cold_open_start_sec is not None
        and cold_open_end_sec is not None
        and (cold_open_end_sec - cold_open_start_sec) >= 1.2
    )

    intro_file = Path(intro_audio_path).resolve() if intro_audio_path else None
    intro_dur = 0.0
    if intro_file and intro_file.exists():
        intro_dur = min(6.5, max(1.5, probe_audio_duration(intro_file)))
    use_intro = intro_dur > 0.2

    inputs: list[str] = []
    filter_parts: list[str] = []
    seg_v_labels: list[str] = []
    seg_a_labels: list[str] = []
    next_idx = 0

    if use_cold_open:
        inputs.extend(
            [
                "-ss",
                f"{cold_open_start_sec:.3f}",
                "-to",
                f"{cold_open_end_sec:.3f}",
                "-i",
                str(src_path),
            ]
        )
        filter_parts.append(f"[{next_idx}:v]fps=30,setpts=PTS-STARTPTS[v_co];")
        seg_v_labels.append("[v_co]")
        if has_audio:
            filter_parts.append(
                f"[{next_idx}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a_co];"
            )
            seg_a_labels.append("[a_co]")
        next_idx += 1

    if use_intro:
        intro_v_end = min(src_dur, max(raw_start_sec + intro_dur, intro_dur))
        intro_v_start = max(0.0, intro_v_end - intro_dur)
        inputs.extend(
            [
                "-ss",
                f"{intro_v_start:.3f}",
                "-to",
                f"{intro_v_end:.3f}",
                "-i",
                str(src_path),
            ]
        )
        v_intro_idx = next_idx
        next_idx += 1
        filter_parts.append(
            f"[{v_intro_idx}:v]fps=30,boxblur=8:1,trim=duration={intro_dur:.3f},setpts=PTS-STARTPTS[v_intro];"
        )
        seg_v_labels.append("[v_intro]")

        inputs.extend(["-i", str(intro_file)])
        a_intro_idx = next_idx
        next_idx += 1
        if has_audio:
            filter_parts.append(
                f"[{a_intro_idx}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a_intro];"
            )
            seg_a_labels.append("[a_intro]")

    # Main clip segment
    inputs.extend(
        [
            "-ss",
            f"{raw_start_sec:.3f}",
            "-to",
            f"{raw_end_sec:.3f}",
            "-i",
            str(src_path),
        ]
    )
    main_idx = next_idx
    next_idx += 1

    if len(seg_v_labels) == 0:
        filter_parts.append(f"[{main_idx}:v]fps=30,setpts=PTS-STARTPTS[v_base];")
        if has_audio:
            filter_parts.append(
                f"[{main_idx}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a_base];"
            )
    else:
        filter_parts.append(f"[{main_idx}:v]fps=30,setpts=PTS-STARTPTS[v_main];")
        seg_v_labels.append("[v_main]")
        if has_audio:
            filter_parts.append(
                f"[{main_idx}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a_main];"
            )
            seg_a_labels.append("[a_main]")
            interleaved = "".join(f"{v}{a}" for v, a in zip(seg_v_labels, seg_a_labels))
            filter_parts.append(f"{interleaved}concat=n={len(seg_v_labels)}:v=1:a=1[v_base][a_base];")
        else:
            joined_v = "".join(seg_v_labels)
            filter_parts.append(f"{joined_v}concat=n={len(seg_v_labels)}:v=1:a=0[v_base];")

    filter_parts.append(_build_layout_filter(layout_info, "[v_base]", "[v_916]") + ";")

    current_v = "[v_916]"
    if hash_randomize:
        scale_w = random.choice((1094, 1096, 1098))
        scale_h = int(round(scale_w * 16 / 9)) & ~1
        filter_parts.append(f"{current_v}scale={scale_w}:{scale_h},crop=1080:1920[v_rand];")
        current_v = "[v_rand]"

    for b_idx, broll in enumerate(broll_overlays or []):
        b_path = Path(broll["path"]).resolve()
        if not b_path.exists():
            continue
        b_start = float(broll["start_sec"])
        b_end = float(broll["end_sec"])
        inputs.extend(["-loop", "1", "-i", str(b_path)])
        b_in = next_idx
        next_idx += 1
        filter_parts.append(
            f"[{b_in}:v]scale=860:480:force_original_aspect_ratio=decrease,"
            f"pad=860:480:(ow-iw)/2:(oh-ih)/2,format=rgba[br_{b_idx}];"
            f"{current_v}[br_{b_idx}]overlay=(W-w)/2:260:shortest=1:enable='between(t,{b_start:.2f},{b_end:.2f})'[v_br_{b_idx}];"
        )
        current_v = f"[v_br_{b_idx}]"

    # Use relative filename for ass filter with cwd=ass_file.parent to avoid Windows C:\ colon bugs
    filter_parts.append(f"{current_v}ass={ass_file.name}[v_sub]")
    current_v = "[v_sub]"

    wm_path = Path(watermark_path).resolve() if watermark_path else None
    if wm_path and wm_path.exists():
        inputs.extend(["-i", str(wm_path)])
        wm_idx = next_idx
        next_idx += 1
        filter_parts[-1] += ";"
        filter_parts.append(f"[{wm_idx}:v]scale=240:-1[wm];{current_v}[wm]overlay=W-w-36:96[v_out]")
        current_v = "[v_out]"

    if has_audio:
        filter_parts.append(";[a_base]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a_out]")

    filter_complex = "".join(filter_parts)

    crf = str(settings.render_video_crf)
    use_nvenc = settings.use_nvenc and check_nvenc_available()
    if use_nvenc:
        v_codec_args = [
            "-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", crf,
            "-maxrate", "4M", "-bufsize", "8M",
        ]
    else:
        v_codec_args = [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", crf,
            "-maxrate", "4M", "-bufsize", "8M",
        ]

    cmd: list[str] = [
        *inputs,
        "-filter_complex",
        filter_complex,
        "-map",
        current_v,
    ]
    if has_audio:
        cmd.extend(["-map", "[a_out]", "-c:a", "aac", "-b:a", "128k", "-ac", "2"])
    else:
        cmd.extend(["-an"])

    cmd.extend(
        [
            *v_codec_args,
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-map_metadata",
            "-1",
            str(out_path),
        ]
    )

    run_ffmpeg(cmd, cwd=ass_file.parent, timeout=300)
    return str(out_path)
