# AutoClipper - Project Handoff & State Summary

**Date:** November 23, 2026  
**Repository Path:** `c:\Users\zulkifl\Downloads\oc\autoclipper`

---

## 1. Project Overview & Architecture
AutoClipper is an automated AI stream clipping and short-form video creation platform targeting high-RPM bounties (e.g., Whop Content Rewards).

* **Backend:** FastAPI + SQLite (`aiosqlite`), FFmpeg, Whisper, OpenCV, edge-tts, MediaPipe/face tracking. Runs on `http://127.0.0.1:8000`.
* **Frontend:** React + Vite Web Command Center. Runs on `http://localhost:5173`.
* **Start Script:** `.\start_dev.ps1` (launches FastAPI uvicorn daemon and Vite dev server).

---

## 2. Completed Phases & Features

### Phase 1: Core Clipping & Video Pipeline (`tests/test_phase1_pipeline.py`)
* **Spike Detection:** `MultiSignalSpikeDetector` (chat velocity, audio loudness, visual energy).
* **Kinetic Subtitles:** `generate_kinetic_ass` generating styled `.ass` subtitles with word-level highlight animation.
* **Orchestrator & Video Processing:** Split-screen streamer format (top: streamer facecam, bottom: gameplay action) rendered via FFmpeg.
* **GPU Queue:** Priority queue (`GPUPriority.HIGH`, `NORMAL`, `LOW`) for rendering jobs.

### Phase 2: Stream & VOD Watching (`tests/test_phase2_live_watcher.py`)
* `stream_monitor.py` & `vod_watcher.py`: Monitoring Twitch/YouTube live streams and VODs.
* Real-time spike harvesting into `data/raw_clips/`.

### Phase 3: Dashboard & API (`tests/test_phase3_dashboard_api.py`)
* Full REST endpoints in `app/main.py` for campaigns, sources, clips, review grading, and metrics.

### Phase 4: Publisher & Distribution Optimizer (`tests/test_phase4_publisher_optimizer.py`)
* Metadata generation (hooks, titles, viral tags, optimal posting schedule per platform: TikTok, YouTube Shorts, Instagram Reels).

### Phase 5: Whop Content Rewards Scanner (`tests/test_phase5_whop_scanner.py`)
* `whop_scanner.py`: Live forum post scraper/parser extracting bounty campaigns, total budget ($7,500, etc.), RPM/CPM rates ($1–$2/1k views), and creator buckets (`STREAMERS`, `PODCASTS`, etc.).
* Automated campaign and source onboarding from Whop bounties (e.g., SypherPK, Cartier2Real).

### Recent Refinements & Fine-Tuning:
* **Layout & Face Detection (`app/composer/layout_detector.py`):**
  * Tuned streamer webcam bounding box coordinates and border padding (e.g., Clix clips and streamer VODs).
* **Viral Director & Quality Control (`app/analyzer/viral_director.py`, `app/manager/clip_qc.py`):**
  * Auto-rejects low-energy or junk clips before final rendering to avoid wasted compute and low quality.
* **Clip Grader (`app/analyzer/clip_grader.py`):**
  * Scores clips on hook strength, pacing, and visual layout.

---

## 3. How to Run the Environment

### Start Both Backend & Frontend
```powershell
cd c:\Users\zulkifl\Downloads\oc\autoclipper
.\start_dev.ps1
```

### Run Tests Manually
```powershell
cd c:\Users\zulkifl\Downloads\oc\autoclipper\backend
python -m pytest tests/test_phase5_whop_scanner.py
python -m pytest tests/test_phase3_dashboard_api.py
```

---

## 4. Current State & Next Steps
* **Database & Storage:** Configured in `app/config.py` pointing to SQLite DB and local media storage (`data/`).
* **Active Tasks:** All background jobs in the previous conversation were successfully terminated; no orphan servers or port collisions are present.
* **Next Steps for Next Agent:**
  1. Inspect any remaining clip edge-cases in `layout_detector.py` if custom crop borders require further tuning.
  2. Verify end-to-end integration with the React UI at `http://localhost:5173`.
  3. Wire up additional automated platform publishers or export features as needed.
