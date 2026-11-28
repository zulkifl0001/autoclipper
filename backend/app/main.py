"""FastAPI application entrypoint, lifespan management, static media serving, and telemetry."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes_accounts import oauth_router, router as accounts_router
from app.api.routes_analytics import router as analytics_router
from app.api.routes_campaigns import router as campaigns_router
from app.api.routes_clips import router as clips_router
from app.api.routes_sources import router as sources_router
from app.api.routes_storage import router as storage_router
from app.config import settings
from app.db.database import get_db, init_db
from app.db.repositories import list_campaigns, list_sources
from app.ingestor.campaign_lifecycle import campaign_lifecycle
from app.ingestor.stream_monitor import stream_manager
from app.manager.gpu_queue import gpu_queue
from app.manager.storage_janitor import storage_janitor
from app.optimizer.analytics_poller import analytics_poller_worker
from app.publisher.auto_publisher import auto_publisher
from app.utils.ffmpeg_utils import check_nvenc_available, get_ffmpeg_bin


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_directories()
    await init_db()
    async with get_db() as db:
        await db.execute("DELETE FROM sources WHERE streamer_name = 'DemoAPIChannel'")
        await db.commit()
    campaigns_by_id = {int(c["id"]): c for c in await list_campaigns()}
    for src in await list_sources():
        camp = campaigns_by_id.get(int(src["campaign_id"]))
        if not camp or str(camp.get("status") or "ACTIVE").upper() != "ACTIVE":
            continue
        try:
            await stream_manager.start_source(src["id"], start_subprocess=True)
        except Exception:
            pass
    await auto_publisher.start()
    await storage_janitor.start()
    await analytics_poller_worker.start()
    await campaign_lifecycle.start()
    yield
    await campaign_lifecycle.stop()
    await analytics_poller_worker.stop()
    await storage_janitor.stop()
    await auto_publisher.stop()
    await stream_manager.stop_all()


app = FastAPI(
    title="AutoClipper Engine API",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin, "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount(
    "/media/clips",
    StaticFiles(directory=str(settings.rendered_clips_dir)),
    name="rendered_clips",
)

app.include_router(campaigns_router)
app.include_router(sources_router)
app.include_router(clips_router)
app.include_router(accounts_router)
app.include_router(oauth_router)
app.include_router(analytics_router)
app.include_router(storage_router)


@app.get("/api/health")
async def health_check() -> dict[str, Any]:
    return {
        "status": "ok",
        "ffmpeg_bin": get_ffmpeg_bin(),
        "nvenc_available": check_nvenc_available(),
        "db_path": str(settings.db_path),
        "gpu_queue": gpu_queue.status(),
        "stream_monitors": stream_manager.get_status_all(),
        "auto_publisher": auto_publisher.quick_status(),
        "storage": storage_janitor.quick_status(),
        "campaign_lifecycle": campaign_lifecycle.quick_status(),
    }


@app.websocket("/ws/telemetry")
async def telemetry_socket(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        while True:
            await websocket.send_json(
                {
                    "gpu_queue": gpu_queue.status(),
                    "stream_monitors": stream_manager.get_status_all(),
                }
            )
            await asyncio.sleep(1.5)
    except WebSocketDisconnect:
        pass
