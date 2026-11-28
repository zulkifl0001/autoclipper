# AutoClipper

An automated, local-first AI stream clipping and short-form video creation platform built with **FastAPI**, **SQLite**, **React + Vite**, and **FFmpeg (NVENC)**.

## Architecture

- **Ingestor (`backend/app/ingestor/`):** Live stream & VOD watchers (`stream_monitor.py`, `vod_watcher.py`, `chat_listeners.py`) with multi-signal spike detection (`spike_detector.py` — chat velocity, audio RMS, visual energy), rolling HLS ring-buffer, and campaign onboarding (`whop_scanner.py`).
- **Analyzer (`backend/app/analyzer/`):** Word-level transcription (`transcriber.py` via Whisper), multi-provider LLM viral director (`viral_director.py` — **Gemini → Groq/Llama → local Ollama → deterministic offline fallback**), multimodal Vision QC & grading (`clip_grader.py`), and SQLite few-shot prompt memory (`prompt_memory.py`).
- **Composer (`backend/app/composer/`):** Automated 16:9 → 9:16 layout classification (`layout_detector.py` via MediaPipe/OpenCV), kinetic `.ass` subtitle generation (`ass_generator.py`), TTS intros (`tts_intro.py`), B-roll fetching, and GPU-accelerated FFmpeg rendering (`nvenc_pipeline.py`).
- **Manager & Publisher (`backend/app/manager/`, `backend/app/publisher/`):** Single-concurrency GPU mutex queue (`gpu_queue.py`), pre-render quality control (`clip_qc.py`), compliance checks, and automated Playwright/API publishing (`auto_publisher.py`).
- **Frontend (`frontend/`):** React + Vite Web Command Center (`http://localhost:5173`) backed by FastAPI (`http://127.0.0.1:8000`).

## Quick Start

### Prerequisites
- Python 3.11+
- Node.js 18+
- `ffmpeg` on `PATH`

### Backend & Frontend
```powershell
copy .env.example .env
# Add your GEMINI_API_KEY / GROQ_API_KEY in .env

cd backend
pip install -e .
uvicorn app.main:app --reload --port 8000
```

```powershell
cd frontend
npm install
npm run dev
```

Or on Windows, run `.\start_dev.ps1`.

### Run Tests
```powershell
cd backend
python -m pytest
```
