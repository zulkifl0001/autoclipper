"""Word-level speech transcription using faster-whisper with automatic CUDA->CPU fallback."""

from __future__ import annotations

import ctypes
import logging
import sys
import uuid
import wave
from pathlib import Path
from typing import Any

import numpy as np
from faster_whisper import WhisperModel

from app.config import settings
from app.utils.ffmpeg_utils import probe_video_info, run_ffmpeg

logger = logging.getLogger(__name__)

_cached_model: tuple[str, str, str, WhisperModel] | None = None
_cuda_unavailable: bool = False


def _has_cublas() -> bool:
    """Check whether CUDA cuBLAS runtime is loadable before initializing a CUDA Whisper context."""
    if sys.platform != "win32":
        return True
    for dll_name in ("cublas64_12.dll", "cublas64_11.dll"):
        try:
            ctypes.WinDLL(dll_name)
            return True
        except OSError:
            continue
    return False


def _get_model(force_cpu: bool = False) -> tuple[WhisperModel, str]:
    global _cached_model, _cuda_unavailable
    size = settings.whisper_model_size

    if _cached_model and _cached_model[0] == size and (not force_cpu or _cached_model[1] == "cpu"):
        return _cached_model[3], _cached_model[1]

    if force_cpu or _cuda_unavailable or settings.whisper_device.lower() == "cpu" or not _has_cublas():
        _cuda_unavailable = _cuda_unavailable or not _has_cublas()
        device, compute_type = "cpu", "int8"
    elif settings.whisper_device.lower() == "cuda":
        device = "cuda"
        compute_type = settings.whisper_compute_type if settings.whisper_compute_type != "auto" else "float16"
    else:
        device = "cuda"
        compute_type = "int8_float16"

    if _cached_model and _cached_model[:3] == (size, device, compute_type):
        return _cached_model[3], device

    try:
        model = WhisperModel(size, device=device, compute_type=compute_type)
        _cached_model = (size, device, compute_type, model)
        return model, device
    except Exception as exc:
        if device == "cuda":
            _cuda_unavailable = True
            logger.warning("CUDA Whisper init failed (%s); falling back to CPU int8.", exc)
            model = WhisperModel(size, device="cpu", compute_type="int8")
            _cached_model = (size, "cpu", "int8", model)
            return model, "cpu"
        raise


def _extract_mono_wav(video_path: Path) -> Path:
    wav_path = settings.temp_dir / f"whisper_{uuid.uuid4().hex}.wav"
    run_ffmpeg(
        [
            "-i",
            str(video_path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(wav_path),
        ],
        timeout=180,
    )
    return wav_path


def _load_wav_float32(wav_path: Path) -> np.ndarray:
    """Read 16kHz mono PCM16 WAV into normalized float32 numpy array for faster-whisper."""
    with wave.open(str(wav_path), "rb") as wf:
        raw_bytes = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw_bytes, dtype=np.int16)
    return (pcm.astype(np.float32) / 32768.0).copy()


def _run_whisper_pass(audio_array: np.ndarray, force_cpu: bool = False) -> dict[str, Any]:
    model, device = _get_model(force_cpu=force_cpu)
    segments_iter, info = model.transcribe(
        audio_array,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
    )

    segments: list[dict[str, Any]] = []
    words: list[dict[str, Any]] = []
    text_parts: list[str] = []

    for seg in segments_iter:
        seg_text = (seg.text or "").strip()
        if seg_text:
            text_parts.append(seg_text)
        seg_words: list[dict[str, Any]] = []
        for w in seg.words or []:
            clean_word = (w.word or "").strip()
            if not clean_word:
                continue
            w_dict = {
                "word": clean_word,
                "start": round(float(w.start), 3),
                "end": round(float(w.end), 3),
                "probability": round(float(getattr(w, "probability", 1.0)), 3),
            }
            words.append(w_dict)
            seg_words.append(w_dict)
        segments.append(
            {
                "start": round(float(seg.start), 3),
                "end": round(float(seg.end), 3),
                "text": seg_text,
                "words": seg_words,
            }
        )

    return {
        "text": " ".join(text_parts).strip(),
        "language": getattr(info, "language", "en"),
        "device_used": device,
        "segments": segments,
        "words": words,
    }


def transcribe_video(video_path: str | Path) -> dict[str, Any]:
    """Extract audio and transcribe word-level timestamps using faster-whisper."""
    path = Path(video_path)
    video_info = probe_video_info(path)
    wav_path = _extract_mono_wav(path)

    try:
        audio_array = _load_wav_float32(wav_path)
        try:
            result = _run_whisper_pass(audio_array, force_cpu=False)
        except Exception as exc:
            msg = str(exc).lower()
            if any(k in msg for k in ("cublas", "cudnn", "cuda", "dll", "library")):
                logger.warning("CUDA Whisper runtime error (%s); retrying on CPU int8.", exc)
                global _cached_model, _cuda_unavailable
                _cuda_unavailable = True
                _cached_model = None
                result = _run_whisper_pass(audio_array, force_cpu=True)
            else:
                raise
        result["duration_sec"] = video_info["duration_sec"]
        return result
    finally:
        wav_path.unlink(missing_ok=True)
