"""Multi-signal chat velocity & audio energy Z-score spike detector."""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field


HYPE_TOKENS = ("CLIP", "OMG", "WTF", "LMAO", "???", "AYO", "INSANE", "BRO", "NO WAY")


def compute_hype_weight(message_text: str) -> float:
    """Return 1.8x weight if message contains high-signal clip/reaction tokens."""
    upper = message_text.upper()
    if any(tok in upper for tok in HYPE_TOKENS) or upper.strip() == "W":
        return 1.8
    return 1.0


def _z_score(value: float, history: list[float]) -> float:
    if len(history) < 3:
        return 0.0
    mean = sum(history) / len(history)
    variance = sum((x - mean) ** 2 for x in history) / len(history)
    std = math.sqrt(variance)
    if std < 1e-6:
        return max(0.0, (value - mean) * 2.0) if value > mean else 0.0
    return (value - mean) / std


@dataclass
class SpikeTrigger:
    """Represents a confirmed viral spike window ready for segment stitching."""

    peak_timestamp: float
    window_start: float
    window_end: float
    chat_z_score: float
    audio_z_score: float
    composite_score: float
    chat_slice: list[dict] = field(default_factory=list)


class MultiSignalSpikeDetector:
    """Tracks 5-minute rolling baselines of chat & audio RMS to trigger stream clips."""

    def __init__(
        self,
        z_threshold: float = 2.8,
        bucket_seconds: float = 2.0,
        baseline_window_sec: float = 300.0,
        pre_roll_sec: float = 90.0,
        post_roll_sec: float = 35.0,
        cooldown_sec: float = 90.0,
    ) -> None:
        self.z_threshold = z_threshold
        self.bucket_seconds = bucket_seconds
        self.baseline_window_sec = baseline_window_sec
        self.pre_roll_sec = pre_roll_sec
        self.post_roll_sec = post_roll_sec
        self.cooldown_sec = cooldown_sec

        self._chat_events: deque[tuple[float, str, str, float]] = deque()
        self._chat_rate_history: deque[tuple[float, float]] = deque()
        self._audio_rms_history: deque[tuple[float, float]] = deque()

        self._pending_peak_ts: float | None = None
        self._pending_best_scores: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self._last_trigger_ts: float = -1e9

    def add_chat_message(self, user: str, text: str, timestamp: float | None = None) -> None:
        ts = timestamp if timestamp is not None else time.time()
        weight = compute_hype_weight(text)
        self._chat_events.append((ts, user, text, weight))
        self._prune_old(ts)

    def add_audio_rms(self, rms_value: float, timestamp: float | None = None) -> None:
        ts = timestamp if timestamp is not None else time.time()
        self._audio_rms_history.append((ts, float(rms_value)))
        self._prune_old(ts)

    def _prune_old(self, now_ts: float) -> None:
        cutoff = now_ts - self.baseline_window_sec
        while self._chat_events and self._chat_events[0][0] < cutoff:
            self._chat_events.popleft()
        while self._chat_rate_history and self._chat_rate_history[0][0] < cutoff:
            self._chat_rate_history.popleft()
        while self._audio_rms_history and self._audio_rms_history[0][0] < cutoff:
            self._audio_rms_history.popleft()

    def evaluate(self, timestamp: float | None = None) -> tuple[dict[str, float], SpikeTrigger | None]:
        """Evaluate current chat & audio Z-scores; emit SpikeTrigger once post-roll finishes."""
        now_ts = timestamp if timestamp is not None else time.time()
        self._prune_old(now_ts)

        bucket_start = now_ts - self.bucket_seconds
        recent_chat_score = sum(w for (ts, _, _, w) in self._chat_events if ts >= bucket_start)
        recent_audio = [v for (ts, v) in self._audio_rms_history if ts >= bucket_start]
        current_audio = (sum(recent_audio) / len(recent_audio)) if recent_audio else 0.0

        chat_hist = [v for (_, v) in self._chat_rate_history]
        audio_hist = [v for (_, v) in self._audio_rms_history if _ < bucket_start]

        chat_z = _z_score(recent_chat_score, chat_hist)
        audio_z = _z_score(current_audio, audio_hist) if current_audio > 0 else 0.0
        latest_audio = self._audio_rms_history[-1][1] if self._audio_rms_history else None
        if latest_audio is not None and latest_audio < 0.0008:
            composite = 0.0
        else:
            composite = 0.65 * chat_z + 0.35 * audio_z

        self._chat_rate_history.append((now_ts, recent_chat_score))

        telemetry = {
            "timestamp": now_ts,
            "chat_rate": round(recent_chat_score, 3),
            "audio_rms": round(current_audio, 4),
            "chat_z_score": round(chat_z, 3),
            "audio_z_score": round(audio_z, 3),
            "composite_score": round(composite, 3),
        }

        in_cooldown = (now_ts - self._last_trigger_ts) < self.cooldown_sec
        if composite >= self.z_threshold and not in_cooldown:
            if self._pending_peak_ts is None or composite > self._pending_best_scores[2]:
                self._pending_peak_ts = now_ts
                self._pending_best_scores = (chat_z, audio_z, composite)

        if self._pending_peak_ts is not None and (now_ts - self._pending_peak_ts) >= self.post_roll_sec:
            peak_ts = self._pending_peak_ts
            c_z, a_z, comp = self._pending_best_scores
            w_start = peak_ts - self.pre_roll_sec
            w_end = peak_ts + self.post_roll_sec + 10.0
            chat_slice = [
                {"ts": ts, "user": u, "text": msg}
                for (ts, u, msg, _) in self._chat_events
                if w_start <= ts <= w_end
            ]
            self._pending_peak_ts = None
            self._pending_best_scores = (0.0, 0.0, 0.0)
            self._last_trigger_ts = now_ts
            return telemetry, SpikeTrigger(
                peak_timestamp=peak_ts,
                window_start=w_start,
                window_end=w_end,
                chat_z_score=round(c_z, 3),
                audio_z_score=round(a_z, 3),
                composite_score=round(comp, 3),
                chat_slice=chat_slice,
            )

        return telemetry, None
