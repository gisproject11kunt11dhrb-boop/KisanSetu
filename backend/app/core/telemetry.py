"""Per-session telemetry fan-out (tool traces, guardrails, draft trades) + live cost/latency metrics.

Thread-safe: ADK may execute sync tools off the event loop, so `emit` hops back via
`call_soon_threadsafe`. Events for sessions without a live socket are dropped silently.
"""
from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

# Gemini Live native-audio list pricing (USD / 1M tokens) and audio tokenisation (tokens / second).
AUDIO_TOKENS_PER_SECOND = Decimal("32")
USD_PER_M_INPUT_AUDIO = Decimal("3.00")
USD_PER_M_OUTPUT_AUDIO = Decimal("12.00")
USD_TO_INR = Decimal("88.00")
INPUT_PCM_BYTES_PER_SECOND = 16000 * 2   # 16 kHz, 16-bit mono
OUTPUT_PCM_BYTES_PER_SECOND = 24000 * 2  # 24 kHz, 16-bit mono


@dataclass
class _Sink:
    queue: asyncio.Queue
    loop: asyncio.AbstractEventLoop


@dataclass
class LiveMetrics:
    sessions: int = 0
    ttfa_samples_ms: list[float] = field(default_factory=list)
    input_audio_bytes: int = 0
    output_audio_bytes: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    guardrail_blocks: int = 0

    def audio_cost_inr(self) -> Decimal:
        in_tok = Decimal(self.input_audio_bytes) / INPUT_PCM_BYTES_PER_SECOND * AUDIO_TOKENS_PER_SECOND
        out_tok = Decimal(self.output_audio_bytes) / OUTPUT_PCM_BYTES_PER_SECOND * AUDIO_TOKENS_PER_SECOND
        usd = (in_tok * USD_PER_M_INPUT_AUDIO + out_tok * USD_PER_M_OUTPUT_AUDIO) / Decimal(1_000_000)
        return (usd * USD_TO_INR).quantize(Decimal("0.0001"), ROUND_HALF_UP)


class TelemetryHub:
    def __init__(self) -> None:
        self._sinks: dict[str, _Sink] = {}
        self._lock = threading.Lock()
        self.metrics = LiveMetrics()

    def register(self, session_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._sinks[session_id] = _Sink(q, asyncio.get_running_loop())
            self.metrics.sessions += 1
        return q

    def unregister(self, session_id: str) -> None:
        with self._lock:
            self._sinks.pop(session_id, None)

    def active_sessions(self) -> list[str]:
        with self._lock:
            return list(self._sinks)

    def emit(self, session_id: str | None, event: dict[str, Any]) -> None:
        if not session_id:
            return
        with self._lock:
            sink = self._sinks.get(session_id)
        if sink is None:
            return
        event = {"ts": time.time(), **event}

        def _put() -> None:
            try:
                sink.queue.put_nowait(event)
            except asyncio.QueueFull:
                pass  # never let a slow browser stall the agent

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is sink.loop:
            _put()
        elif not sink.loop.is_closed():
            sink.loop.call_soon_threadsafe(_put)

    def broadcast(self, event: dict[str, Any]) -> None:
        for sid in self.active_sessions():
            self.emit(sid, event)

    # ---- metrics
    def record_tool(self, ok: bool) -> None:
        with self._lock:
            self.metrics.tool_calls += 1
            self.metrics.tool_errors += 0 if ok else 1

    def record_ttfa(self, ms: float) -> None:
        with self._lock:
            self.metrics.ttfa_samples_ms.append(ms)
            del self.metrics.ttfa_samples_ms[:-500]

    def record_audio(self, *, input_bytes: int = 0, output_bytes: int = 0) -> None:
        with self._lock:
            self.metrics.input_audio_bytes += input_bytes
            self.metrics.output_audio_bytes += output_bytes

    def record_guardrail_block(self) -> None:
        with self._lock:
            self.metrics.guardrail_blocks += 1

    def reset(self) -> None:
        with self._lock:
            self.metrics = LiveMetrics()


hub = TelemetryHub()
