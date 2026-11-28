"""Single-concurrency priority GPU mutex queue for CUDA/NVENC workloads."""

from __future__ import annotations

import asyncio
import gc
import heapq
import logging
import sys
import time
from enum import IntEnum
from typing import Any, Callable, TypeVar

logger = logging.getLogger(__name__)
T = TypeVar("T")


class GPUPriority(IntEnum):
    """Execution priority for GPU-bound tasks (lower number runs first)."""

    BLITZ = 0
    AUTOPILOT = 1
    COPILOT = 2
    VOD_BATCH = 3


class GPUJobQueue:
    """Serializes GPU tasks (Whisper, Vision, NVENC) so 8GB VRAM is never oversubscribed."""

    def __init__(self) -> None:
        self._busy: bool = False
        self._waiters: list[tuple[int, int, asyncio.Future[None]]] = []
        self._seq: int = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self.active_job: dict[str, Any] | None = None
        self.completed_jobs: int = 0
        self.recent_history: list[dict[str, Any]] = []

    def _ensure_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._busy = False
            self._waiters.clear()

    async def _acquire(self, priority: int) -> None:
        self._ensure_loop()
        if not self._busy:
            self._busy = True
            return
        fut: asyncio.Future[None] = self._loop.create_future()  # type: ignore[union-attr]
        self._seq += 1
        heapq.heappush(self._waiters, (int(priority), self._seq, fut))
        await fut

    def _release(self) -> None:
        while self._waiters:
            _, _, fut = heapq.heappop(self._waiters)
            if not fut.done():
                fut.set_result(None)
                return
        self._busy = False

    @staticmethod
    def _cleanup_vram() -> None:
        gc.collect()
        torch_mod = sys.modules.get("torch")
        if torch_mod is not None and getattr(torch_mod, "cuda", None) is not None:
            try:
                if torch_mod.cuda.is_available():
                    torch_mod.cuda.empty_cache()
            except Exception:
                pass

    async def run_gpu_task(
        self,
        priority: GPUPriority | int,
        job_name: str,
        fn: Callable[..., T],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """Acquire the GPU mutex by priority, execute sync or async callable, and free VRAM."""
        await self._acquire(int(priority))
        started = time.perf_counter()
        self.active_job = {
            "job_name": job_name,
            "priority": int(priority),
            "started_at": time.time(),
        }
        try:
            if asyncio.iscoroutinefunction(fn):
                result = await fn(*args, **kwargs)
            else:
                result = await asyncio.to_thread(fn, *args, **kwargs)
            elapsed = round(time.perf_counter() - started, 3)
            self.completed_jobs += 1
            self.recent_history.append(
                {
                    "job_name": job_name,
                    "priority": int(priority),
                    "elapsed_sec": elapsed,
                    "status": "ok",
                }
            )
            self.recent_history = self.recent_history[-25:]
            return result
        except Exception as exc:
            elapsed = round(time.perf_counter() - started, 3)
            self.recent_history.append(
                {
                    "job_name": job_name,
                    "priority": int(priority),
                    "elapsed_sec": elapsed,
                    "status": f"error: {exc}",
                }
            )
            self.recent_history = self.recent_history[-25:]
            raise
        finally:
            self.active_job = None
            self._cleanup_vram()
            self._release()

    def status(self) -> dict[str, Any]:
        """Return live telemetry snapshot for the Web Dashboard."""
        return {
            "busy": self._busy,
            "queued_count": len(self._waiters),
            "active_job": self.active_job,
            "completed_jobs": self.completed_jobs,
            "recent_history": self.recent_history[-10:],
        }


gpu_queue = GPUJobQueue()
