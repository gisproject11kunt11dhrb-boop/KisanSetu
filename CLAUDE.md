# Kisan-Setu Voice Ledger — Architecture Contract (Team Unraveled KD)

## Environment (IMPORTANT)
- Always use the pre-created Python 3.12 venv at `backend/.venv` (e.g. `uv pip install --python backend/.venv/bin/python -r backend/requirements.txt` and `backend/.venv/bin/pytest`). NEVER use system `/usr/bin/python3` (it is Python 3.9).

## Core Principle
Language & intent live in Gemini Live API + Google ADK.
Arithmetic, credit-limit locks, idempotency, and append-only ledger integrity live strictly in deterministic Python code. NEVER let the LLM compute money totals or silently mutate ledger entries.

## Folder Layout
- backend/app/core/       -> config.py, pricing.py, policy.py, patti_gen.py, whatsapp.py, model_armor.py
- backend/app/storage/    -> repository.py (Firestore + automatic local SQLite fallback for offline tests)
- backend/app/agents/     -> adk_agents.py (3 ADK agents + typed tools), live_bridge.py (FastAPI WS <-> LiveRequestQueue)
- backend/app/main.py     -> FastAPI routes, WS /ws/voice/{session_id}, REST audit/HITL override/CSV export
- backend/tests/          -> pytest suite (100% offline, zero Gemini calls)
- frontend/               -> Vite + React + Tailwind PWA (AudioWorklet 16kHz PCM mic + 24kHz playback + live dashboard)

## Non-Negotiable Engineering Guardrails
1. Money math uses `decimal.Decimal` (INR, 2 decimal places). Formula: `gross = qty * rate`, `net = gross - freight - hammali`.
2. Append-only ledger: every entry has `idempotency_key`, `status` (`COMMITTED` | `PENDING_OVERRIDE` | `REVERSED`), `entry_type` (`SALE` | `REVERSAL`). Corrections MUST create a linked reversal entry + new sale entry.
3. Credit Interlock: if `buyer.current_balance + net > buyer.credit_limit`, HARD BLOCK commit (`status=PENDING_OVERRIDE`), return structured warning, and require explicit Human-in-the-Loop (HITL) Arhatiya approval.
4. Cost & Downtime Safety: Live WebSocket sessions auto-close after `MAX_SESSION_SECONDS` (180s) or 30s idle; `live_request_queue.close()` MUST execute in `finally:`.
5. Observability: Emit structured events over WebSocket for every tool call (`tool_name`, `args`, `result`, `duration_ms`, `status`), `ttfa_ms` (Time-to-First-Audio), and `interrupted` state.
6. Coding style: Concise, production-grade Python 3.12 (FastAPI + Pydantic v2 + `google-adk`) and TypeScript React. Zero mock placeholders in core math/policy code. Keep chat replies under 10 lines—just create/edit files and run verification commands.

## Team Collaboration & Sync Protocol
- At the start of ANY new session, ALWAYS first read `CHANGELOG.md` and run `git log -n 10 --stat` so you know every change made by either teammate before touching code.
- After completing ANY coding task, ALWAYS append a concise 4-line entry under `## [Unreleased]` in `CHANGELOG.md` (Date, Files Changed, What Changed & Why, Tests Run) and verify `STORAGE_BACKEND=sqlite backend/.venv/bin/pytest -q backend/tests/` passes (plus `npm run build` if `frontend/` changed) before finishing.
- NEVER weaken `MAX_SESSION_SECONDS` / idle timeout, the credit-limit interlock / HITL guardrails, or the `.gitignore` secret exclusions (`.env`, `credentials/`, `*.json` keys).
- Teammate onboarding lives in `TEAMMATE_GUIDE.md`; stable rollback point is git tag `v1.0-baseline`.
