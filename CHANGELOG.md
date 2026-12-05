# Changelog — Kisan-Setu Voice Ledger

All notable changes by any teammate. **Newest entries go at the top of `## [Unreleased]`.**
Rules: see [`TEAMMATE_GUIDE.md` → Section 7](TEAMMATE_GUIDE.md#section-7--how-to-edit-code--push-changes-safely-version-tracking).

## [Unreleased]

<!--
Copy-paste this template directly below the "## [Unreleased]" line for EVERY commit:

### YYYY-MM-DD — <your name>
- **Files Changed:** path/one.py, path/two.tsx
- **What Changed & Why:** <one sentence: what you changed and the reason>
- **Tests Run:** STORAGE_BACKEND=sqlite pytest → 58 passed; npm run build → OK (or "frontend unchanged")
-->

### 2026-12-05 — Project owner (pre-travel handoff)
- **Files Changed:** TEAMMATE_GUIDE.md (new), CHANGELOG.md (new), README.md, CLAUDE.md, .gitignore
- **What Changed & Why:** Added teammate handoff guide, changelog, README callout and Claude Code sync protocol; ignored nested GitHub Desktop clone folder. No application logic changed.
- **Tests Run:** STORAGE_BACKEND=sqlite pytest → 58 passed

## [v1.0.0 — Pre-Travel Baseline]

Stable, verified baseline — git tag **`v1.0-baseline`**. Roll back to this if anything breaks.

### Sprint 1 — Deterministic core
- `core/pricing.py`: `decimal.Decimal` INR math (2 dp, ROUND_HALF_UP) — `gross = qty × rate`, `net = gross − freight − hammali`.
- `core/policy.py`: Credit Interlock (`balance + net > credit_limit` → hard block, `PENDING_OVERRIDE`) and duplicate-trade detection.
- `storage/repository.py`: append-only ledger (`SALE` / `REVERSAL`, statuses `COMMITTED` | `PENDING_OVERRIDE` | `REVERSED`), idempotency keys, audit log, HITL approve/reject, EOD summary, e-NAM/GST CSV export; Cloud Firestore with automatic local SQLite fallback; idempotent demo seed.
- `core/patti_gen.py`: bilingual Patti PNG receipts (GCS or `backend/static/pattis/`); `core/whatsapp.py` outbox / WhatsApp Cloud API.

### Sprint 2 — Gemini Live + Google ADK
- `agents/adk_agents.py`: 3 ADK agents (`mandi_intake_agent`, `ledger_policy_agent`, `eod_copilot_agent`) with typed tools `preview_and_validate_trade`, `commit_confirmed_trade`, `reverse_last_trade`, `get_eod_summary`, `get_pending_dues`.
- `agents/live_bridge.py`: FastAPI WebSocket ↔ `LiveRequestQueue` bridge — barge-in/`interrupted`, TTFA telemetry, per-tool structured events, 180 s session / 30 s idle auto-close with `close()` in `finally:`.
- `core/model_armor.py`: Model Armor prompt/response screening (`BLOCKED` events).
- `main.py`: REST routes — ledger, parties, reverse, overrides approve/reject, e-NAM CSV, summary, metrics, audit, WhatsApp outbox, guardrail screen, `/health`.

### Sprint 3 — Frontend PWA
- Vite + React + Tailwind PWA: AudioWorklet 16 kHz PCM mic capture + 24 kHz playback.
- 3-panel dashboard: Voice Console (draft trade, session budget), Arhatiya Ledger & HITL Governance (override banner, KPIs, CSV export), WhatsApp Patti + ADK Tool-Call & Guardrail Trace.
- One-click launchers `Start_KisanSetu.bat` / `Start_KisanSetu.command`.

### Verification
- **58/58** offline pytest passing (`STORAGE_BACKEND=sqlite`, zero Gemini calls).
