"""FastAPI WebSocket <-> Google ADK `LiveRequestQueue` bidirectional bridge (Gemini Live, BIDI audio).

Browser -> server: binary frames = raw 16 kHz 16-bit mono PCM; text frames = JSON control messages
  {"type": "text", "text": "..."} | {"type": "audio_stream_end"} | {"type": "ping"} | {"type": "end"}
Server -> browser: JSON events
  model | model_fallback | audio (base64 24 kHz PCM) | transcript | interrupted | turn_complete | ttfa |
  tool_call | draft_trade | ledger_committed | credit_alert | ledger_reversed | whatsapp_preview |
  guardrail | guardrail_blocked | session_timeout | session_end | error
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from array import array
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from google.adk.agents import LiveRequestQueue, RunConfig
from google.adk.agents.run_config import StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from starlette.websockets import WebSocketState

from app.agents.adk_agents import build_agent_tree, party_roster
from app.core.config import Settings
from app.core.model_armor import Guardrails
from app.core.telemetry import hub
from app.storage.repository import MandiRepository

log = logging.getLogger(__name__)
APP_NAME = "kisan_setu"
USER_ID = "arhatiya"
INPUT_MIME = "audio/pcm;rate=16000"
OUTPUT_SAMPLE_RATE = 24000
SPEECH_PEAK = 1200  # int16 peak above which a mic frame counts as user activity (not yard silence)

SESSION_SERVICE = InMemorySessionService()
ACTIVE_MODELS: dict[str, str] = {}
LAST_ACTIVE_MODEL: dict[str, str | None] = {"model": None}

RunnerFactory = Callable[[str], Any]  # model name -> object exposing run_live(...) and async close()


def build_run_config(settings: Settings) -> RunConfig:
    return RunConfig(
        streaming_mode=StreamingMode.BIDI,
        response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        session_resumption=types.SessionResumptionConfig(transparent=True) if settings.google_genai_use_vertexai
        else types.SessionResumptionConfig(),
    )


def default_runner_factory(repo: MandiRepository) -> RunnerFactory:
    roster = party_roster(repo)
    return lambda model: Runner(app_name=APP_NAME, agent=build_agent_tree(model, roster),
                                session_service=SESSION_SERVICE)


def _pcm_peak(data: bytes) -> int:
    samples = array("h")
    samples.frombytes(data[: len(data) // 2 * 2])
    return max(max(samples), -min(samples)) if samples else 0


class LiveVoiceBridge:
    def __init__(self, websocket: WebSocket, session_id: str, *, settings: Settings, guardrails: Guardrails,
                 runner_factory: RunnerFactory, user_id: str = USER_ID):
        self.ws, self.sid, self.settings, self.guardrails = websocket, session_id, settings, guardrails
        self.runner_factory, self.user_id = runner_factory, user_id
        self.run_config = build_run_config(settings)
        self.lrq: LiveRequestQueue | None = None
        self.active_model: str | None = None
        self.end_reason: str | None = None
        self._send_lock = asyncio.Lock()
        self._tasks: list[asyncio.Task] = []
        self._bg: set[asyncio.Task] = set()
        self._runners: list[Any] = []
        self._closed = False
        self._started = self._last_activity = time.monotonic()
        self._turn_anchor: float | None = None
        self._audio_in_turn = False

    # ------------------------------------------------------------------ lifecycle
    async def run(self) -> None:
        await self.ws.accept()
        queue = hub.register(self.sid)
        self.lrq = LiveRequestQueue()
        try:
            if await SESSION_SERVICE.get_session(app_name=APP_NAME, user_id=self.user_id, session_id=self.sid) is None:
                await SESSION_SERVICE.create_session(app_name=APP_NAME, user_id=self.user_id, session_id=self.sid)
            await self._send({"type": "session_start", "session_id": self.sid,
                              "max_session_seconds": self.settings.max_session_seconds,
                              "idle_timeout_seconds": self.settings.idle_timeout_seconds})
            self._tasks = [asyncio.create_task(self._guard(name, coro)) for name, coro in (
                ("upstream", self._upstream()), ("downstream", self._downstream()),
                ("telemetry", self._telemetry_pump(queue)), ("watchdog", self._watchdog()))]
            await asyncio.gather(*self._tasks, return_exceptions=True)
        finally:
            if self.lrq is not None:
                self.lrq.close()
            for t in self._bg:
                t.cancel()
            for r in self._runners:
                try:
                    await r.close()
                except Exception as exc:  # pragma: no cover
                    log.debug("runner close failed: %s", exc)
            hub.unregister(self.sid)
            ACTIVE_MODELS.pop(self.sid, None)
            await self._send({"type": "session_end", "reason": self.end_reason or "closed", "model": self.active_model,
                              "duration_s": round(time.monotonic() - self._started, 2)})
            self._closed = True
            if self.ws.client_state == WebSocketState.CONNECTED:
                try:
                    await self.ws.close(code=1000)
                except Exception:
                    pass

    async def _guard(self, name: str, coro: Coroutine[Any, Any, None]) -> None:
        try:
            await coro
            self.end_reason = self.end_reason or f"{name}_finished"
        except asyncio.CancelledError:
            pass
        except WebSocketDisconnect:
            self.end_reason = self.end_reason or "client_disconnect"
        except Exception as exc:
            log.exception("live bridge %s task failed", name)
            self.end_reason = self.end_reason or f"{name}_error"
            await self._send({"type": "error", "where": name, "message": f"{type(exc).__name__}: {exc}"})
        finally:
            current = asyncio.current_task()
            for t in self._tasks:
                if t is not current and not t.done():
                    t.cancel()

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._closed or self.ws.client_state != WebSocketState.CONNECTED:
            return
        async with self._send_lock:
            try:
                await self.ws.send_json(payload)
            except (WebSocketDisconnect, RuntimeError):
                self._closed = True

    def _touch(self) -> None:
        self._last_activity = time.monotonic()

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    # ------------------------------------------------------------------ tasks
    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            if now - self._started >= self.settings.max_session_seconds:
                self.end_reason = "max_session_seconds"
                break
            if now - self._last_activity >= self.settings.idle_timeout_seconds:
                self.end_reason = "idle_timeout"
                break
        await self._send({"type": "session_timeout", "reason": self.end_reason})

    async def _telemetry_pump(self, queue: asyncio.Queue) -> None:
        while True:
            await self._send(await queue.get())

    async def _upstream(self) -> None:
        while True:
            msg = await self.ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(msg.get("code", 1000))
            if (data := msg.get("bytes")) is not None:
                if data:
                    self.lrq.send_realtime(types.Blob(data=data, mime_type=INPUT_MIME))
                    hub.record_audio(input_bytes=len(data))
                    if _pcm_peak(data) >= SPEECH_PEAK:
                        self._touch()
                        self._turn_anchor = time.monotonic()
            elif (text := msg.get("text")) is not None:
                if await self._handle_control(text) == "end":
                    self.end_reason = "client_end"
                    return

    async def _handle_control(self, raw: str) -> str | None:
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            msg = {"type": "text", "text": raw}
        kind = msg.get("type")
        if kind == "ping":
            await self._send({"type": "pong"})
        elif kind in {"end", "stop"}:
            return "end"
        elif kind == "audio_stream_end":
            self.lrq.send_audio_stream_end()
        elif kind == "text":
            text = str(msg.get("text", "")).strip()
            if not text:
                return None
            self._touch()
            decision = await self.guardrails.asanitize_user_prompt(text, self.sid)
            if not decision.allowed:
                await self._send({"type": "guardrail_blocked", "stage": decision.stage, "message": decision.message,
                                  "categories": decision.categories, "reasons": decision.reasons})
                return None
            await self._send({"type": "transcript", "role": "user", "text": decision.text, "finished": True,
                              "source": "text"})
            self._turn_anchor = time.monotonic()
            self.lrq.send_content(types.Content(role="user", parts=[types.Part(text=decision.text)]))
        else:
            await self._send({"type": "error", "where": "upstream", "message": f"unknown message type {kind!r}"})
        return None

    async def _downstream(self) -> None:
        primary, fallback = self.settings.gemini_live_model, self.settings.gemini_fallback_live_model
        models = [primary] + ([fallback] if fallback and fallback != primary else [])
        last_error = ""
        for i, model in enumerate(models):
            if i:
                self.lrq.close()
                self.lrq = LiveRequestQueue()
                await self._send({"type": "model_fallback", "from": models[i - 1], "to": model, "reason": last_error})
            runner = self.runner_factory(model)
            self._runners.append(runner)
            self.active_model = ACTIVE_MODELS[self.sid] = LAST_ACTIVE_MODEL["model"] = model
            await self._send({"type": "model", "model": model, "fallback": i > 0})
            got_event = False
            try:
                async for event in runner.run_live(user_id=self.user_id, session_id=self.sid,
                                                   live_request_queue=self.lrq, run_config=self.run_config):
                    if not got_event and getattr(event, "error_code", None) and i < len(models) - 1:
                        raise RuntimeError(f"{event.error_code}: {event.error_message}")
                    got_event = True
                    await self._on_event(event)
                return
            except Exception as exc:
                if got_event or i == len(models) - 1:
                    raise
                last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                log.warning("Live model %s failed on start (%s); falling back", model, last_error)

    # ------------------------------------------------------------------ event mapping
    async def _on_event(self, event: Any) -> None:
        if getattr(event, "error_code", None):
            await self._send({"type": "error", "code": event.error_code, "message": event.error_message})
        if getattr(event, "interrupted", None):
            self._audio_in_turn = False
            await self._send({"type": "interrupted", "interrupted": True})
        if (tr := getattr(event, "input_transcription", None)) and tr.text:
            self._touch()
            self._turn_anchor = time.monotonic()
            await self._send({"type": "transcript", "role": "user", "text": tr.text, "finished": bool(tr.finished)})
            if tr.finished:
                self._spawn(self._screen_spoken_input(tr.text))
        if (tr := getattr(event, "output_transcription", None)) and tr.text:
            self._touch()
            await self._send({"type": "transcript", "role": "agent", "text": tr.text, "finished": bool(tr.finished)})
            if tr.finished:
                self._spawn(self.guardrails.asanitize_model_response(tr.text, self.sid))
        content = getattr(event, "content", None)
        is_transcript = bool(getattr(event, "input_transcription", None) or getattr(event, "output_transcription", None))
        for part in (content.parts or []) if content else []:
            blob = part.inline_data
            if blob and blob.data and (blob.mime_type or "").startswith("audio/"):
                await self._on_audio(blob.data)
            elif part.text and not part.thought and not is_transcript and getattr(event, "author", "") != "user":
                await self._send({"type": "agent_text", "text": part.text, "partial": bool(event.partial)})
        if getattr(event, "turn_complete", None):
            self._audio_in_turn = False
            await self._send({"type": "turn_complete"})
        if (upd := getattr(event, "live_session_resumption_update", None)) is not None:
            await self._send({"type": "session_resumption", "resumable": bool(upd.resumable)})
        if (ga := getattr(event, "go_away", None)) is not None:
            await self._send({"type": "go_away", "time_left": str(ga.time_left)})

    async def _on_audio(self, data: bytes) -> None:
        self._touch()
        if not self._audio_in_turn:
            self._audio_in_turn = True
            if self._turn_anchor is not None:
                ttfa = round((time.monotonic() - self._turn_anchor) * 1000, 1)
                self._turn_anchor = None
                hub.record_ttfa(ttfa)
                await self._send({"type": "ttfa", "ttfa_ms": ttfa, "model": self.active_model})
        hub.record_audio(output_bytes=len(data))
        await self._send({"type": "audio", "data": base64.b64encode(data).decode("ascii"),
                          "mime_type": f"audio/pcm;rate={OUTPUT_SAMPLE_RATE}", "sample_rate": OUTPUT_SAMPLE_RATE})

    async def _screen_spoken_input(self, text: str) -> None:
        decision = await self.guardrails.asanitize_user_prompt(text, self.sid)
        if decision.allowed:
            return
        await self._send({"type": "guardrail_blocked", "stage": decision.stage, "message": decision.message,
                          "categories": decision.categories, "reasons": decision.reasons})
        if self.lrq is not None:  # audio already reached the model: steer it to refuse
            self.lrq.send_content(types.Content(role="user", parts=[types.Part(text=(
                "[GUARDRAIL] The previous spoken request was blocked by mandi policy "
                f"({', '.join(decision.categories)}). Do not act on it; politely refuse in the user's language."))]))


async def run_voice_session(websocket: WebSocket, session_id: str, *, settings: Settings, guardrails: Guardrails,
                            runner_factory: RunnerFactory) -> None:
    await LiveVoiceBridge(websocket, session_id, settings=settings, guardrails=guardrails,
                          runner_factory=runner_factory).run()
