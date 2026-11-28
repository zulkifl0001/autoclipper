"""End-to-end clipping pipeline orchestrator connecting Ingestor -> Analyzer -> Composer -> QC."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from app.analyzer.clip_grader import grade_rendered_clip
from app.analyzer.hype_factor import compute_clip_hype_factor
from app.analyzer.prompt_memory import build_winning_examples_prompt
from app.analyzer.transcriber import transcribe_video
from app.analyzer.viral_director import analyze_candidate
from app.composer.ass_generator import generate_kinetic_ass
from app.composer.broll_fetcher import prepare_broll_overlays
from app.composer.chat_overlay import append_chat_events_to_ass
from app.composer.layout_detector import detect_layout_and_crops
from app.composer.nvenc_pipeline import render_vertical_short
from app.composer.tts_intro import get_audio_duration_sec, synthesize_context_intro
from app.config import settings
from app.db.repositories import (
    create_clip,
    get_campaign,
    get_source,
    update_clip_metadata,
    update_clip_status,
)
from app.ingestor.vod_watcher import extract_vod_candidates
from app.manager.clip_qc import run_clip_qc
from app.manager.gpu_queue import GPUPriority, gpu_queue
from app.manager.storage_janitor import storage_janitor

logger = logging.getLogger(__name__)


def _priority_for_mode(autonomy_mode: str) -> GPUPriority:
    if autonomy_mode == "BLITZ":
        return GPUPriority.BLITZ
    if autonomy_mode == "AUTOPILOT":
        return GPUPriority.AUTOPILOT
    return GPUPriority.COPILOT


def _route_initial_status(autonomy_mode: str, virality_score: int, score_threshold: int, qc_passed: bool) -> str:
    if not qc_passed:
        return "REVIEW"
    if autonomy_mode == "BLITZ" and virality_score >= score_threshold:
        return "APPROVED"
    if autonomy_mode == "AUTOPILOT" and virality_score >= score_threshold:
        return "SCHEDULED"
    return "REVIEW"


async def process_video_to_clips(
    source_id: int,
    video_path_or_url: str | None = None,
    max_clips: int = 2,
    chat_slice: list[dict[str, Any]] | None = None,
    spike_event_id: int | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Run the full clipping pipeline for a video file, URL, or auto-discovered streamer VOD."""
    source = await get_source(source_id, db_path=db_path)
    if not source:
        raise ValueError(f"Source {source_id} not found")

    campaign = await get_campaign(source["campaign_id"], db_path=db_path)
    if not campaign:
        raise ValueError(f"Campaign {source['campaign_id']} not found")

    priority = _priority_for_mode(campaign["autonomy_mode"])
    preset = json.loads(campaign.get("editing_preset_json") or "{}")
    roi_override = (
        json.loads(source["webcam_roi_override_json"])
        if source.get("webcam_roi_override_json")
        else None
    )

    candidates = await asyncio.to_thread(
        extract_vod_candidates,
        video_path_or_url,
        max_clips,
        source["streamer_name"],
        source["channel_url"],
    )
    winning_examples = await build_winning_examples_prompt(campaign["id"], db_path=db_path)

    produced_clips: list[dict[str, Any]] = []
    for cand in candidates:
        cand_video = cand["video_path"]
        try:
            transcript = await gpu_queue.run_gpu_task(
                priority,
                f"transcribe:{Path(cand_video).name}",
                transcribe_video,
                cand_video,
            )

            words = transcript.get("words") or []
            cand_dur = max(1.0, float(transcript.get("duration_sec") or 20.0))
            cand_wpm = len(words) / (cand_dur / 60.0)
            is_live_spike = (
                spike_event_id is not None
                and "teststreamer" not in str(source.get("channel_url", "")).lower()
            )
            if is_live_spike and (len(words) < 10 or cand_wpm < 14.0):
                logger.warning(
                    "Skipping low-speech/AFK live candidate on %s (%d words, %.1f WPM)",
                    source["streamer_name"],
                    len(words),
                    cand_wpm,
                )
                continue

            plan = await analyze_candidate(
                transcript,
                campaign,
                chat_slice=chat_slice,
                winning_examples=winning_examples,
            )

            layout_info = await gpu_queue.run_gpu_task(
                priority,
                f"layout:{Path(cand_video).name}",
                detect_layout_and_crops,
                cand_video,
                plan["clip_start"],
                plan["clip_end"],
                roi_override,
            )

            enable_cold_open = bool(preset.get("enable_cold_open", True))
            co_start = plan["cold_open_start"] if enable_cold_open else None
            co_end = plan["cold_open_end"] if enable_cold_open else None
            co_dur = (co_end - co_start) if (co_start is not None and co_end is not None) else 0.0

            intro_audio_file: Path | None = None
            intro_dur = 0.0
            intro_script = str(plan.get("context_intro_script") or "").strip()
            if preset.get("enable_ai_intro", False) and intro_script:
                intro_audio_file = settings.temp_dir / f"intro_{uuid.uuid4().hex}.mp3"
                await synthesize_context_intro(intro_script, intro_audio_file)
                intro_dur = min(6.5, max(1.5, get_audio_duration_sec(intro_audio_file)))

            enable_broll = bool(
                preset.get("enable_broll", campaign.get("type") == "THEME_PAGE")
            )
            broll_overlays: list[dict[str, Any]] = []
            if enable_broll and (plan.get("broll_cues") or []):
                raw_brolls = await asyncio.to_thread(
                    prepare_broll_overlays,
                    plan.get("broll_cues") or [],
                    plan["clip_end"] - plan["clip_start"],
                )
                time_offset = co_dur + intro_dur
                for b in raw_brolls:
                    broll_overlays.append(
                        {
                            **b,
                            "start_sec": round(b["start_sec"] + time_offset, 2),
                            "end_sec": round(b["end_sec"] + time_offset, 2),
                        }
                    )

            ass_file = settings.temp_dir / f"subs_{uuid.uuid4().hex}.ass"
            generate_kinetic_ass(
                words=transcript.get("words") or [],
                output_ass_path=ass_file,
                clip_start_sec=plan["clip_start"],
                clip_end_sec=plan["clip_end"],
                cold_open_start_sec=co_start,
                cold_open_end_sec=co_end,
                hook_banner_text=plan["captions_metadata"].get("hook_banner_text", ""),
                captions_style=preset.get("captions_style", "hormozi_yellow"),
                intro_duration_sec=intro_dur,
                context_intro_script=intro_script if intro_dur > 0 else "",
            )

            if chat_slice and preset.get("enable_chat_overlay", True):
                base_epoch = float(chat_slice[0].get("ts", 0.0))
                append_chat_events_to_ass(
                    ass_file,
                    chat_slice,
                    clip_start_epoch=base_epoch,
                    cold_open_offset_sec=co_dur + intro_dur,
                )

            total_duration = round(co_dur + intro_dur + (plan["clip_end"] - plan["clip_start"]), 2)
            clip_row = await create_clip(
                {
                    "campaign_id": campaign["id"],
                    "source_id": source["id"],
                    "spike_event_id": spike_event_id,
                    "title": plan["captions_metadata"]["title"],
                    "virality_score": plan["virality_score"],
                    "score_breakdown_json": plan["score_breakdown"],
                    "layout_mode": layout_info["layout_mode"],
                    "duration_sec": total_duration,
                    "raw_start_sec": plan["clip_start"],
                    "raw_end_sec": plan["clip_end"],
                    "cold_open_json": (
                        {"start_sec": co_start, "end_sec": co_end, "text": plan["cold_open_text"]}
                        if enable_cold_open
                        else None
                    ),
                    "transcript_json": transcript.get("words") or [],
                    "copy_metadata_json": plan["captions_metadata"],
                    "status": "RENDERING",
                },
                db_path=db_path,
            )

            out_mp4 = settings.rendered_clips_dir / f"clip_{clip_row['id']}_{uuid.uuid4().hex[:8]}.mp4"
            try:
                await gpu_queue.run_gpu_task(
                    priority,
                    f"render:clip_{clip_row['id']}",
                    render_vertical_short,
                    cand_video,
                    out_mp4,
                    plan["clip_start"],
                    plan["clip_end"],
                    layout_info,
                    ass_file,
                    co_start,
                    co_end,
                    campaign.get("watermark_path"),
                    bool(preset.get("hash_randomize", True)),
                    intro_audio_file,
                    broll_overlays,
                )
                qc = await asyncio.to_thread(run_clip_qc, out_mp4)
                final_status = _route_initial_status(
                    campaign["autonomy_mode"],
                    plan["virality_score"],
                    int(campaign["score_threshold"]),
                    qc["qc_passed"],
                )
                updated = await update_clip_status(
                    clip_row["id"],
                    status=final_status,
                    qc_passed=qc["qc_passed"],
                    qc_notes=qc["qc_notes"],
                    rendered_mp4_path=str(out_mp4),
                    db_path=db_path,
                )
                clip_for_grade = updated or {**clip_row, "rendered_mp4_path": str(out_mp4)}
                grade = await asyncio.to_thread(grade_rendered_clip, clip_for_grade, campaign)
                hype = await asyncio.to_thread(
                    compute_clip_hype_factor,
                    out_mp4,
                    transcript.get("words") or [],
                    total_duration,
                )
                updated_breakdown = {
                    **plan["score_breakdown"],
                    "grader": grade,
                    "hype_factor": hype,
                }
                graded_row = await update_clip_metadata(
                    clip_row["id"],
                    {
                        "hype_factor": float(hype["total_hype_factor"]),
                        "score_breakdown_json": updated_breakdown,
                    },
                    db_path=db_path,
                )
                produced_clips.append(graded_row or updated or clip_row)
            except Exception as exc:
                logger.exception("Failed rendering clip %s: %s", clip_row["id"], exc)
                await update_clip_status(
                    clip_row["id"],
                    status="REVIEW",
                    qc_passed=False,
                    qc_notes=f"Render error: {exc}",
                    db_path=db_path,
                )
                raise
            finally:
                ass_file.unlink(missing_ok=True)
                if intro_audio_file:
                    intro_audio_file.unlink(missing_ok=True)
        finally:
            storage_janitor.cleanup_raw_file(cand_video)

    return produced_clips
