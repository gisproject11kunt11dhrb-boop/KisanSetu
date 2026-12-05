import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { VoiceClient, type ConnState, type VoiceActivity } from "./audio/voiceClient";
import { Header } from "./components/Header";
import { LedgerPanel } from "./components/LedgerPanel";
import { RightPanel, type TraceItem } from "./components/RightPanel";
import { VoiceConsole, type DraftState, type Turn } from "./components/VoiceConsole";
import type { AuditLog, DailySummary, Health, LedgerEntry, Metrics, Party, PendingOverride, ServerEvent, WhatsAppMessage } from "./types";

const DEFAULT_BUDGET = 180;
const POLL_MS = 5000;
const MAX_TURNS = 80;
const MAX_TRACE = 150;
const REFRESH_EVENTS = new Set(["ledger_committed", "credit_alert", "ledger_reversed", "override_resolved", "whatsapp_preview", "guardrail_blocked"]);

const short = (o: unknown, n = 140) => {
  const s = typeof o === "string" ? o : JSON.stringify(o);
  return s && s.length > n ? s.slice(0, n) + "…" : s ?? "";
};

function auditToTrace(a: AuditLog): TraceItem {
  const blocked = /BLOCK|OVERRIDE_REQUESTED|PENDING|REJECT|DUPLICATE/i.test(a.action);
  return {
    id: `audit:${a.id}`,
    ts: Date.parse(a.ts),
    source: "audit",
    kind: "audit",
    name: a.action,
    detail: `${a.actor} · ${a.entity_id} · ${short(a.details, 120)}`,
    verdict: blocked ? "BLOCKED" : /ERROR|FAIL/i.test(a.action) ? "ERROR" : "PASS",
  };
}

let seq = 0;

export default function App() {
  // ---------------------------------------------------------------- REST state
  const [health, setHealth] = useState<Health | null>(null);
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [overrides, setOverrides] = useState<PendingOverride[]>([]);
  const [buyers, setBuyers] = useState<Party[]>([]);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [summary, setSummary] = useState<DailySummary | null>(null);
  const [outbox, setOutbox] = useState<WhatsAppMessage[]>([]);
  const [audit, setAudit] = useState<TraceItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  // ---------------------------------------------------------------- live state
  const [conn, setConn] = useState<ConnState>("idle");
  const [activity, setActivity] = useState<VoiceActivity>("idle");
  const [micOn, setMicOn] = useState(false);
  const [level, setLevel] = useState(0);
  const [model, setModel] = useState<string | null>(null);
  const [ttfa, setTtfa] = useState<number | null>(null);
  const [budget, setBudget] = useState(DEFAULT_BUDGET);
  const [deadline, setDeadline] = useState<number | null>(null);
  const [now, setNow] = useState(Date.now());
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState<DraftState | null>(null);
  const [live, setLive] = useState<TraceItem[]>([]);
  const [ambient, setAmbient] = useState(false);

  const refresh = useCallback(async () => {
    const results = await Promise.allSettled([
      api.health(), api.ledger(), api.overrides(), api.buyers(), api.metrics(), api.summary(), api.outbox(), api.audit(),
    ]);
    const [h, l, o, b, m, s, w, a] = results;
    if (h.status === "fulfilled") setHealth(h.value);
    if (l.status === "fulfilled") setLedger(l.value.entries);
    if (o.status === "fulfilled") setOverrides(o.value.overrides);
    if (b.status === "fulfilled") setBuyers(b.value.parties);
    if (m.status === "fulfilled") setMetrics(m.value);
    if (s.status === "fulfilled") setSummary(s.value);
    if (w.status === "fulfilled") setOutbox(w.value.messages);
    if (a.status === "fulfilled") setAudit(a.value.logs.map(auditToTrace));
    setError(results.every((r) => r.status === "rejected") ? "Backend unreachable on :8000" : null);
  }, []);

  const refreshTimer = useRef<number | undefined>(undefined);
  const scheduleRefresh = useCallback(() => {
    window.clearTimeout(refreshTimer.current);
    refreshTimer.current = window.setTimeout(() => void refresh(), 250);
  }, [refresh]);

  useEffect(() => {
    void refresh();
    const t = window.setInterval(() => void refresh(), POLL_MS);
    return () => window.clearInterval(t);
  }, [refresh]);

  useEffect(() => {
    if (deadline === null) return;
    const t = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(t);
  }, [deadline]);

  // ---------------------------------------------------------------- transcript helpers
  const pushTurn = useCallback((role: Turn["role"], text: string, final: boolean, tone?: Turn["tone"]) => {
    setTurns((prev) => {
      const last = prev[prev.length - 1];
      if (role !== "system" && last && last.role === role && !last.final) {
        // ADK streams partial chunks; finished=true carries the full utterance.
        const merged = final ? text : text.startsWith(last.text) ? text : last.text + text;
        return [...prev.slice(0, -1), { ...last, text: merged, final }];
      }
      return [...prev.slice(-MAX_TURNS), { id: ++seq, role, text, final, tone }];
    });
  }, []);

  const pushTrace = useCallback((t: Omit<TraceItem, "id" | "source">) => {
    setLive((prev) => [{ ...t, id: `live:${++seq}`, source: "live" as const }, ...prev].slice(0, MAX_TRACE));
  }, []);

  // ---------------------------------------------------------------- WebSocket event router
  const onEvent = useCallback((e: ServerEvent) => {
    const ts = "ts" in e && typeof e.ts === "number" ? e.ts * 1000 : Date.now();
    switch (e.type) {
      case "session_start":
        setBudget(e.max_session_seconds);
        setDeadline(Date.now() + e.max_session_seconds * 1000);
        setNow(Date.now());
        pushTrace({ ts, kind: "event", name: "session_start", detail: `${e.session_id} · cap ${e.max_session_seconds}s · idle ${e.idle_timeout_seconds}s`, verdict: "INFO" });
        break;
      case "model":
        setModel(e.model);
        break;
      case "model_fallback":
        setModel(e.to);
        pushTrace({ ts, kind: "event", name: "model_fallback", detail: `${e.from} → ${e.to}: ${e.reason}`, verdict: "ERROR" });
        break;
      case "transcript":
        pushTurn(e.role, e.text, e.finished);
        break;
      case "agent_text":
        pushTurn("agent", e.text, !e.partial);
        break;
      case "turn_complete":
        setTurns((prev) => prev.map((t) => (t.final ? t : { ...t, final: true })));
        break;
      case "interrupted":
        setTurns((prev) => prev.map((t) => (t.final ? t : { ...t, final: true, text: t.text + " —" })));
        pushTrace({ ts, kind: "event", name: "barge_in.interrupted", detail: "Playback queue flushed client-side", verdict: "INFO" });
        break;
      case "ttfa":
        setTtfa(e.ttfa_ms);
        break;
      case "tool_call":
        pushTrace({
          ts, kind: "tool", name: e.tool_name, duration_ms: e.duration_ms,
          detail: `args ${short(e.args, 90)} → ${short(e.result.status ?? e.result, 60)}`,
          verdict: e.status === "ok" ? "PASS" : e.status === "blocked" ? "BLOCKED" : "ERROR",
        });
        break;
      case "draft_trade":
        setDraft({ draft: e.draft, credit: e.credit, duplicate: !!e.duplicate?.is_duplicate, outcome: "DRAFT" });
        break;
      case "ledger_committed":
        setDraft((d) => (d ? { ...d, outcome: "COMMITTED", patti_id: e.entry.patti_id } : d));
        break;
      case "credit_alert":
        setDraft((d) => (d ? { ...d, outcome: "PENDING_OVERRIDE", patti_id: e.entry.patti_id } : d));
        pushTurn("system", `⚠ Credit interlock: ${e.warning?.message ?? "buyer limit exceeded"} — held for Arhatiya approval.`, true, "amber");
        break;
      case "guardrail":
        pushTrace({
          ts, kind: "guardrail", name: `model_armor.${e.stage}`, duration_ms: e.duration_ms,
          detail: `${e.action}${e.categories.length ? " · " + e.categories.join(", ") : ""}${e.excerpt ? " · " + short(e.excerpt, 70) : ""}`,
          verdict: e.allowed ? "PASS" : "BLOCKED",
        });
        break;
      case "guardrail_blocked":
        pushTurn("system", `🛡 Model Armor blocked ${e.stage}: ${e.message ?? e.categories.join(", ")}`, true, "red");
        break;
      case "session_timeout":
        pushTurn("system", `Session closed: ${e.reason === "idle_timeout" ? "30 s idle" : "180 s budget reached"} (cost guard).`, true, "amber");
        break;
      case "session_end":
        setDeadline(null);
        pushTrace({ ts, kind: "event", name: "session_end", detail: `${e.reason} · ${e.duration_s}s · ${e.model ?? ""}`, verdict: "INFO" });
        break;
      case "error":
        pushTrace({ ts, kind: "event", name: `error.${e.where ?? e.code ?? "live"}`, detail: e.message, verdict: "ERROR" });
        break;
    }
    if (REFRESH_EVENTS.has(e.type)) scheduleRefresh();
  }, [pushTrace, pushTurn, scheduleRefresh]);

  // ---------------------------------------------------------------- voice client lifecycle
  const clientRef = useRef<VoiceClient | null>(null);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const client = () => {
    if (!clientRef.current) {
      clientRef.current = new VoiceClient({
        onEvent: (e) => onEventRef.current(e),
        onConn: (s) => {
          setConn(s);
          if (s === "closed") setDeadline(null);
        },
        onActivity: setActivity,
        onMicLevel: setLevel,
        onMic: setMicOn,
      });
    }
    return clientRef.current;
  };
  useEffect(() => () => clientRef.current?.dispose(), []);

  const toggleMic = async () => {
    const c = client();
    try {
      if (c.micOn) c.stopMic();
      else {
        c.setAmbient(ambient);
        await c.startMic();
      }
    } catch (err) {
      setError(`Mic/WebSocket: ${(err as Error).message}`);
    }
  };
  const sendText = async (t: string) => {
    try {
      await client().sendText(t);
    } catch (err) {
      setError(`WebSocket: ${(err as Error).message}`);
    }
  };
  const toggleAmbient = (v: boolean) => {
    setAmbient(v);
    clientRef.current?.setAmbient(v);
  };

  const secondsLeft = deadline === null ? null : Math.max(0, Math.ceil((deadline - now) / 1000));
  const trace = [...live, ...audit].sort((a, b) => b.ts - a.ts).slice(0, MAX_TRACE);

  return (
    <div className="flex min-h-screen flex-col bg-slate-100 font-sans text-slate-800">
      <Header health={health} model={model} ttfa={ttfa ?? metrics?.avg_ttfa_ms ?? null} conn={conn} />
      {error && (
        <div className="mx-auto mt-2 flex w-full max-w-[1800px] items-center justify-between gap-2 px-4">
          <div className="flex-1 rounded-lg bg-red-600 px-3 py-1.5 text-sm font-semibold text-white">{error}</div>
          <button onClick={() => setError(null)} className="text-sm font-bold text-red-600">Dismiss</button>
        </div>
      )}
      <main className="mx-auto grid w-full max-w-[1800px] flex-1 grid-cols-1 gap-4 p-4 lg:grid-cols-2 xl:h-[calc(100vh-72px)] xl:grid-cols-[minmax(360px,1fr)_minmax(520px,1.45fr)_minmax(340px,1fr)] xl:overflow-hidden">
        <div className="min-h-0">
          <VoiceConsole
            conn={conn} activity={activity} micOn={micOn} level={level}
            secondsLeft={secondsLeft} budget={budget} turns={turns} draft={draft}
            ambient={ambient} onAmbient={toggleAmbient}
            onToggleMic={() => void toggleMic()} onEnd={() => clientRef.current?.disconnect()} onText={(t) => void sendText(t)}
          />
        </div>
        <div className="min-h-0 lg:col-span-1">
          <LedgerPanel ledger={ledger} overrides={overrides} buyers={buyers} metrics={metrics} summary={summary} onChanged={scheduleRefresh} onError={setError} />
        </div>
        <div className="min-h-0 lg:col-span-2 xl:col-span-1">
          <RightPanel outbox={outbox} trace={trace} />
        </div>
      </main>
    </div>
  );
}
