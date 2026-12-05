"""Kisan-Setu Voice Ledger API: Gemini Live voice WebSocket + Arhatiya dashboard REST."""
from __future__ import annotations

import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from fastapi import Depends, FastAPI, Query, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agents import adk_agents
from app.agents.live_bridge import LAST_ACTIVE_MODEL, RunnerFactory, default_runner_factory, run_voice_session
from app.core import whatsapp
from app.core.config import REPO_ROOT, Settings, get_settings
from app.core.model_armor import Guardrails
from app.core.pricing import PricingValidationError, money
from app.core.telemetry import (
    AUDIO_TOKENS_PER_SECOND,
    USD_PER_M_INPUT_AUDIO,
    USD_PER_M_OUTPUT_AUDIO,
    USD_TO_INR,
    hub,
)
from app.storage.repository import (
    IST,
    IdempotencyConflictError,
    LedgerStateError,
    MandiRepository,
    NotFoundError,
    StorageError,
    build_repository,
)

FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# Modelled single-trade voice exchange (for cost estimates before live traffic exists).
MODEL_TRADE_INPUT_S, MODEL_TRADE_OUTPUT_S = Decimal("45"), Decimal("15")


class OverrideDecision(BaseModel):
    approver: str = Field(min_length=1, max_length=80)
    note: str = Field(default="", max_length=500)


class ReverseRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    actor: str = Field(default="arhatiya-dashboard", min_length=1, max_length=80)
    idempotency_key: str | None = Field(default=None, max_length=200)


class ScreenRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    stage: Literal["user_prompt", "model_response"] = "user_prompt"
    session_id: str | None = None


def _export_genai_env(settings: Settings) -> None:
    """google-genai reads Vertex config from os.environ; mirror .env values without overriding real env."""
    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE" if settings.google_genai_use_vertexai else "FALSE")
    if settings.google_cloud_project:
        os.environ.setdefault("GOOGLE_CLOUD_PROJECT", settings.google_cloud_project)
    if settings.google_cloud_location:
        os.environ.setdefault("GOOGLE_CLOUD_LOCATION", settings.google_cloud_location)


def _ist_bound(d: date | None, end: bool = False) -> datetime | None:
    return None if d is None else datetime.combine(d, time.max if end else time.min, IST)


def modelled_cost_per_trade_inr() -> Decimal:
    tok_in = MODEL_TRADE_INPUT_S * AUDIO_TOKENS_PER_SECOND
    tok_out = MODEL_TRADE_OUTPUT_S * AUDIO_TOKENS_PER_SECOND
    usd = (tok_in * USD_PER_M_INPUT_AUDIO + tok_out * USD_PER_M_OUTPUT_AUDIO) / Decimal(1_000_000)
    return (usd * USD_TO_INR).quantize(Decimal("0.01"), ROUND_HALF_UP)


def compute_metrics(repo: MandiRepository) -> dict[str, Any]:
    entries = repo.list_entries()
    sales = [e for e in entries if e.entry_type == "SALE"]
    live = [e for e in sales if e.source != "SEED"]
    voice = [e for e in live if e.source == "VOICE"]
    straight = [e for e in live if e.override_id is None and e.status == "COMMITTED"]
    m = hub.metrics
    observed_cost = m.audio_cost_inr()
    ttfa = m.ttfa_samples_ms
    return {
        "transactions": len(sales),
        "committed_transactions": sum(e.status == "COMMITTED" for e in sales),
        "voice_transactions": len(voice),
        "reversals": sum(e.entry_type == "REVERSAL" for e in entries),
        "pending_overrides": len(repo.list_pending_overrides("OPEN")),
        "automation_rate_pct": str(money(Decimal(len(straight)) * 100 / len(live))) if live else None,
        "avg_ttfa_ms": round(sum(ttfa) / len(ttfa), 1) if ttfa else None,
        "ttfa_samples": len(ttfa),
        "live_sessions": m.sessions,
        "tool_calls": m.tool_calls,
        "tool_errors": m.tool_errors,
        "guardrail_blocks": m.guardrail_blocks,
        "observed_audio_cost_inr": str(observed_cost),
        "estimated_cost_per_trade_inr": str(money(observed_cost / len(voice))) if voice and observed_cost
        else str(modelled_cost_per_trade_inr()),
        "cost_basis": "observed_live_audio" if voice and observed_cost else "modelled_45s_in_15s_out",
    }


def create_app(settings: Settings | None = None, repo: MandiRepository | None = None,
               runner_factory: RunnerFactory | None = None) -> FastAPI:
    settings = settings or get_settings()
    _export_genai_env(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        r = repo or build_repository(settings)
        app.state.seed = r.seed_mandi_data()  # idempotent
        adk_agents.bind(r, settings)
        app.state.repo = r
        app.state.guardrails = Guardrails(settings, r)
        app.state.runner_factory = runner_factory or default_runner_factory(r)
        yield
        if repo is None and hasattr(r, "close"):
            r.close()

    app = FastAPI(title="Kisan-Setu Voice Ledger", version="2.0.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    def get_repo(request: Request) -> MandiRepository:
        return request.app.state.repo

    @app.exception_handler(StorageError)
    async def _storage_error(_: Request, exc: StorageError) -> JSONResponse:
        code = 404 if isinstance(exc, NotFoundError) else 409 if isinstance(
            exc, (LedgerStateError, IdempotencyConflictError)) else 400
        return JSONResponse(exc.to_dict(), status_code=code)

    @app.exception_handler(PricingValidationError)
    async def _pricing_error(_: Request, exc: PricingValidationError) -> JSONResponse:
        return JSONResponse(exc.to_dict(), status_code=422)

    # ------------------------------------------------------------------ health / voice
    @app.get("/health")
    def health(request: Request) -> dict[str, Any]:
        return {"status": "ok", "storage_backend": request.app.state.repo.backend_name,
                "active_live_model": LAST_ACTIVE_MODEL["model"] or settings.gemini_live_model,
                "configured_live_model": settings.gemini_live_model,
                "fallback_live_model": settings.gemini_fallback_live_model,
                "model_armor": request.app.state.guardrails.status(),
                "active_sessions": len(hub.active_sessions()),
                "limits": {"max_session_seconds": settings.max_session_seconds,
                           "idle_timeout_seconds": settings.idle_timeout_seconds},
                "seed": request.app.state.seed}

    @app.websocket("/ws/voice/{session_id}")
    async def ws_voice(websocket: WebSocket, session_id: str) -> None:
        if not SESSION_ID_RE.match(session_id):
            await websocket.close(code=1008)
            return
        st = websocket.app.state
        await run_voice_session(websocket, session_id, settings=settings, guardrails=st.guardrails,
                                runner_factory=st.runner_factory)

    # ------------------------------------------------------------------ ledger / parties
    @app.get("/api/ledger")
    def ledger(repo_: MandiRepository = Depends(get_repo), limit: int = Query(200, ge=1, le=5000),
               status: str | None = None, entry_type: str | None = None) -> dict[str, Any]:
        rows = sorted(repo_.list_entries(), key=lambda e: e.created_at, reverse=True)
        rows = [e for e in rows if (not status or e.status == status) and (not entry_type or e.entry_type == entry_type)]
        return {"count": len(rows), "entries": [e.model_dump(mode="json") for e in rows[:limit]]}

    @app.get("/api/parties")
    def parties(repo_: MandiRepository = Depends(get_repo), role: Literal["FARMER", "BUYER"] | None = None):
        return {"parties": [p.model_dump(mode="json") for p in repo_.list_parties(role)]}

    @app.post("/api/ledger/{entry_id}/reverse")
    def reverse(entry_id: str, body: ReverseRequest, repo_: MandiRepository = Depends(get_repo)) -> dict[str, Any]:
        rev = repo_.reverse_ledger_entry(entry_id, body.reason, body.idempotency_key or f"undo:{entry_id}",
                                         actor=body.actor)
        published = adk_agents.publish_patti(rev)
        hub.broadcast({"type": "ledger_reversed", "entry": rev.model_dump(mode="json"), "original_entry_id": entry_id})
        return {"reversal": rev.model_dump(mode="json"), "original": repo_.get_entry(entry_id).model_dump(mode="json"),
                **published}

    # ------------------------------------------------------------------ HITL overrides
    @app.get("/api/overrides")
    def overrides(repo_: MandiRepository = Depends(get_repo),
                  status: Literal["OPEN", "APPROVED", "REJECTED", "ALL"] = "OPEN") -> dict[str, Any]:
        rows = repo_.list_pending_overrides(None if status == "ALL" else status)
        out = []
        for o in rows:
            e = repo_.get_entry(o.entry_id)
            out.append({**o.model_dump(mode="json"), "entry": e.model_dump(mode="json") if e else None})
        return {"count": len(out), "overrides": out}

    def _resolve(override_id: str, body: OverrideDecision, repo_: MandiRepository, approve: bool) -> dict[str, Any]:
        fn = repo_.approve_override if approve else repo_.reject_override
        entry = fn(override_id, body.approver, body.note)
        published = adk_agents.publish_patti(entry)
        decision = "APPROVED" if approve else "REJECTED"
        hub.broadcast({"type": "override_resolved", "override_id": override_id, "decision": decision,
                       "entry": entry.model_dump(mode="json")})
        return {"override_id": override_id, "decision": decision, "entry": entry.model_dump(mode="json"),
                "buyer": repo_.get_party(entry.buyer_id).model_dump(mode="json"), **published}

    @app.post("/api/overrides/{override_id}/approve")
    def approve(override_id: str, body: OverrideDecision, repo_: MandiRepository = Depends(get_repo)):
        return _resolve(override_id, body, repo_, approve=True)

    @app.post("/api/overrides/{override_id}/reject")
    def reject(override_id: str, body: OverrideDecision, repo_: MandiRepository = Depends(get_repo)):
        return _resolve(override_id, body, repo_, approve=False)

    # ------------------------------------------------------------------ reporting
    @app.get("/api/export/enam-csv")
    def export_csv(repo_: MandiRepository = Depends(get_repo), since: date | None = None,
                   until: date | None = None) -> StreamingResponse:
        text = repo_.export_enam_gst_csv(_ist_bound(since), _ist_bound(until, end=True))
        fname = f"kisansetu_enam_gst_{datetime.now(IST):%Y%m%d_%H%M}.csv"
        lines = text.splitlines(keepends=True)
        return StreamingResponse(iter(lines), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{fname}"'})

    @app.get("/api/summary")
    def summary(repo_: MandiRepository = Depends(get_repo), day: date | None = None):
        return adk_agents._json(repo_.daily_summary(day))

    @app.get("/api/metrics")
    def metrics(repo_: MandiRepository = Depends(get_repo)) -> dict[str, Any]:
        return compute_metrics(repo_)

    @app.get("/api/audit")
    def audit(repo_: MandiRepository = Depends(get_repo), entity_id: str | None = None,
              limit: int = Query(200, ge=1, le=2000)) -> dict[str, Any]:
        return {"logs": [a.model_dump(mode="json") for a in repo_.list_audit_logs(entity_id, limit)]}

    @app.get("/api/whatsapp/outbox")
    def outbox(limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
        return {"messages": [m.model_dump(mode="json") for m in whatsapp.recent_previews(limit)]}

    @app.post("/api/guardrails/screen")
    def screen(body: ScreenRequest, request: Request) -> dict[str, Any]:
        g: Guardrails = request.app.state.guardrails
        fn = g.sanitize_user_prompt if body.stage == "user_prompt" else g.sanitize_model_response
        return fn(body.text, body.session_id).model_dump(mode="json")

    # ------------------------------------------------------------------ static
    pattis = settings.static_dir / "pattis"
    pattis.mkdir(parents=True, exist_ok=True)
    app.mount("/static/pattis", StaticFiles(directory=pattis), name="pattis")
    if FRONTEND_DIST.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
    return app


app = create_app()
