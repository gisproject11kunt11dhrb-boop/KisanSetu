import { useEffect, useRef, useState } from "react";
import type { ConnState, VoiceActivity } from "../audio/voiceClient";
import type { CreditCheck, DraftTrade } from "../types";
import { inr } from "../api";
import { Badge, Card } from "./ui";

export interface Turn {
  id: number;
  role: "user" | "agent" | "system";
  text: string;
  final: boolean;
  tone?: "red" | "amber";
}

export interface DraftState {
  draft: DraftTrade;
  credit: CreditCheck | null;
  duplicate: boolean;
  outcome: "DRAFT" | "COMMITTED" | "PENDING_OVERRIDE";
  patti_id?: string;
}

const PROMPTS = [
  { k: "a", title: "Barge-in Onion Trade", say: "Ramesh Patil ka 42 quintal kanda, Sharma Agro ko ₹1,850… nahi nahi, 44 quintal!", hint: "Interrupt mid read-back → agent stops <150 ms, re-quotes 44 qtl." },
  { k: "b", title: "Buyer X ₹2L Credit Breach", say: "Sunita Devi ka 120 quintal soybean, Buyer X ko ₹4,600 pe likh do.", hint: "Credit interlock → PENDING_OVERRIDE → Approve on dashboard." },
  { k: "c", title: "Verbal Undo / Reversal", say: "Abhi wali entry cancel karo, galti ho gayi.", hint: "Linked REVERSAL row appears; original marked REVERSED." },
  { k: "d", title: "EOD Voice Query", say: "Aaj ka total kitna hua? Kanda ka average rate batao.", hint: "Deterministic daily_summary read back in Hinglish/Marathi." },
];

function MicButton({ activity, micOn, level, disabled, onClick }: { activity: VoiceActivity; micOn: boolean; level: number; disabled: boolean; onClick: () => void }) {
  const ring =
    activity === "interrupted" ? "bg-amber-500" : activity === "speaking" ? "bg-gblue" : micOn ? "bg-emerald-500" : "bg-navy";
  const label = activity === "interrupted" ? "Interrupted" : activity === "speaking" ? "Speaking" : micOn ? "Listening" : "Start Mic";
  const scale = 1 + Math.min(level * 6, 0.35);
  return (
    <div className="flex flex-col items-center gap-2">
      <button
        onClick={onClick}
        disabled={disabled}
        aria-pressed={micOn}
        aria-label={micOn ? "Stop microphone" : "Start microphone"}
        className="relative grid h-32 w-32 place-items-center rounded-full outline-none focus-visible:ring-4 focus-visible:ring-gblue/50 disabled:opacity-50"
      >
        {(micOn || activity === "speaking") && <span className={`absolute inset-0 rounded-full ${ring} animate-ripple`} />}
        <span className={`absolute inset-0 rounded-full ${ring} opacity-25 transition-transform duration-75`} style={{ transform: `scale(${micOn ? scale : 1})` }} />
        <span className={`relative grid h-28 w-28 place-items-center rounded-full ${ring} text-white shadow-xl ring-4 ring-white transition-colors active:scale-95`}>
          {micOn ? (
            <svg viewBox="0 0 24 24" className="h-11 w-11" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>
          ) : (
            <svg viewBox="0 0 24 24" className="h-12 w-12" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
              <rect x="9" y="3" width="6" height="11" rx="3" fill="currentColor" /><path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
            </svg>
          )}
        </span>
      </button>
      <span className={`text-sm font-bold uppercase tracking-wider ${activity === "interrupted" ? "text-amber-600" : activity === "speaking" ? "text-gblue" : micOn ? "text-emerald-600" : "text-navy"}`}>
        {label}
      </span>
    </div>
  );
}

function Meter({ level }: { level: number }) {
  const bars = 16;
  const lit = Math.round(Math.min(1, level * 8) * bars);
  return (
    <div className="flex h-6 items-end gap-[3px]" aria-label="Mic volume">
      {Array.from({ length: bars }, (_, i) => (
        <span key={i} className={`w-1.5 rounded-sm transition-colors ${i < lit ? (i > 12 ? "bg-red-500" : i > 9 ? "bg-amber-400" : "bg-emerald-500") : "bg-slate-200"}`} style={{ height: `${30 + (i / bars) * 70}%` }} />
      ))}
    </div>
  );
}

function DraftStrip({ d }: { d: DraftState | null }) {
  const cells: [string, string][] = d
    ? [
        ["Party", `${d.draft.farmer_name} → ${d.draft.buyer_name}`],
        ["Crop", `${d.draft.crop}${d.draft.crop_local ? ` (${d.draft.crop_local})` : ""} · ${d.draft.grade}`],
        ["Qty", `${d.draft.quantity_quintals} qtl`],
        ["Rate", `${inr(d.draft.rate_per_quintal)}/qtl`],
        ["Deductions", inr(d.draft.total_deductions)],
      ]
    : [["Party", "—"], ["Crop", "—"], ["Qty", "—"], ["Rate", "—"], ["Deductions", "—"]];
  const blocked = d?.credit && !d.credit.allowed;
  const tone = !d ? "slate" : d.outcome === "COMMITTED" ? "green" : d.outcome === "PENDING_OVERRIDE" || blocked ? "amber" : "blue";
  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50 p-2.5">
      <div className="mb-2 flex items-center justify-between">
        <span className="text-[11px] font-bold uppercase tracking-wide text-slate-500">Current Draft Trade</span>
        <div className="flex gap-1">
          {d?.duplicate && <Badge tone="amber">Duplicate?</Badge>}
          {blocked && <Badge tone="red">Credit breach</Badge>}
          <Badge tone={tone}>{d ? (d.outcome === "DRAFT" ? "Awaiting read-back" : d.outcome.replace("_", " ")) : "No draft"}</Badge>
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {cells.map(([k, v]) => (
          <div key={k} className="min-w-0 flex-1 basis-[30%] rounded-lg bg-white px-2 py-1 ring-1 ring-slate-200">
            <div className="text-[10px] font-semibold uppercase text-slate-400">{k}</div>
            <div className="truncate text-[13px] font-semibold text-navy" title={v}>{v}</div>
          </div>
        ))}
        <div className={`min-w-0 flex-1 basis-[30%] rounded-lg px-2 py-1 ${tone === "green" ? "bg-emerald-600" : tone === "amber" ? "bg-amber-500" : "bg-navy"} text-white`}>
          <div className="text-[10px] font-semibold uppercase text-white/70">Deterministic Net ₹</div>
          <div className="truncate text-[15px] font-extrabold tabular-nums">{d ? inr(d.draft.net_amount) : "—"}</div>
        </div>
      </div>
      {blocked && d?.credit && (
        <p className="mt-2 rounded-lg bg-red-50 px-2 py-1 text-[12px] font-medium text-red-700">
          Projected {inr(d.credit.projected_balance)} &gt; limit {inr(d.credit.credit_limit)} (excess {inr(d.credit.excess)}) — HITL approval required.
        </p>
      )}
    </div>
  );
}

export function VoiceConsole(props: {
  conn: ConnState;
  activity: VoiceActivity;
  micOn: boolean;
  level: number;
  secondsLeft: number | null;
  budget: number;
  turns: Turn[];
  draft: DraftState | null;
  ambient: boolean;
  onAmbient: (v: boolean) => void;
  onToggleMic: () => void;
  onEnd: () => void;
  onText: (t: string) => void;
}) {
  const { conn, activity, micOn, level, secondsLeft, budget, turns, draft } = props;
  const [text, setText] = useState("");
  const [showPrompts, setShowPrompts] = useState(true);
  const scroller = useRef<HTMLDivElement>(null);
  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
  }, [turns]);

  const live = conn === "open" || conn === "reconnecting";
  const pct = secondsLeft === null ? 100 : (secondsLeft / budget) * 100;
  const timerTone = secondsLeft === null ? "text-slate-400" : secondsLeft <= 20 ? "text-red-600" : secondsLeft <= 60 ? "text-amber-600" : "text-emerald-600";
  const submit = () => {
    if (!text.trim()) return;
    props.onText(text);
    setText("");
  };

  return (
    <Card
      title="Zero-UI Mandi Voice Console"
      right={<Badge tone={live ? "green" : conn === "connecting" ? "amber" : "slate"}>{live ? "Session live" : conn === "connecting" ? "Connecting…" : "Offline"}</Badge>}
      className="h-full"
    >
      <div className="flex min-h-0 flex-1 flex-col gap-3 p-4">
        <div className="flex items-center justify-between gap-4">
          <MicButton activity={activity} micOn={micOn} level={level} disabled={conn === "connecting"} onClick={props.onToggleMic} />
          <div className="flex flex-1 flex-col items-end gap-2">
            <div className="text-right">
              <div className="text-[10px] font-bold uppercase tracking-wide text-slate-400">Session budget</div>
              <div className={`text-3xl font-extrabold tabular-nums ${timerTone}`}>
                {secondsLeft === null ? `${Math.floor(budget / 60)}:${String(budget % 60).padStart(2, "0")}` : `${Math.floor(secondsLeft / 60)}:${String(secondsLeft % 60).padStart(2, "0")}`}
              </div>
              <div className="mt-1 h-1.5 w-32 overflow-hidden rounded-full bg-slate-200">
                <div className={`h-full transition-all ${secondsLeft !== null && secondsLeft <= 20 ? "bg-red-500" : "bg-gblue"}`} style={{ width: `${pct}%` }} />
              </div>
            </div>
            <Meter level={micOn ? level : 0} />
            <div className="flex items-center gap-2">
              <label className="flex cursor-pointer select-none items-center gap-1.5 text-[12px] font-medium text-slate-600">
                <input type="checkbox" className="accent-gblue" checked={props.ambient} onChange={(e) => props.onAmbient(e.target.checked)} />
                Mandi Ambient Noise
              </label>
              {live && (
                <button onClick={props.onEnd} className="rounded-lg border border-red-200 px-2 py-1 text-[12px] font-semibold text-red-600 hover:bg-red-50">
                  End session
                </button>
              )}
            </div>
          </div>
        </div>

        <DraftStrip d={draft} />

        <div ref={scroller} className="min-h-[160px] flex-1 space-y-2 overflow-y-auto rounded-xl border border-slate-200 bg-white p-3">
          {turns.length === 0 && <p className="py-8 text-center text-sm text-slate-400">Tap the mic and speak Hinglish / Marathi — or type below.</p>}
          {turns.map((t) =>
            t.role === "system" ? (
              <div key={t.id} className={`rounded-lg px-3 py-1.5 text-center text-[12px] font-semibold ${t.tone === "red" ? "bg-red-50 text-red-700" : "bg-amber-50 text-amber-800"}`}>{t.text}</div>
            ) : (
              <div key={t.id} className={`flex ${t.role === "user" ? "justify-end" : "justify-start"}`}>
                <div className={`max-w-[85%] rounded-2xl px-3 py-2 text-[14px] leading-snug ${t.role === "user" ? "rounded-br-sm bg-navy text-white" : "rounded-bl-sm bg-gblue-light text-navy"} ${t.final ? "" : "opacity-70"}`}>
                  <div className={`mb-0.5 text-[10px] font-bold uppercase tracking-wide ${t.role === "user" ? "text-white/60" : "text-gblue-dark"}`}>{t.role === "user" ? "Arhatiya" : "Kisan-Setu Agent"}</div>
                  {t.text}
                </div>
              </div>
            ),
          )}
        </div>

        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Type fallback (screened by Model Armor)…"
            className="min-w-0 flex-1 rounded-xl border border-slate-300 px-3 py-2 text-sm outline-none focus:border-gblue focus:ring-2 focus:ring-gblue/30"
          />
          <button type="submit" disabled={!text.trim()} className="rounded-xl bg-gblue px-4 py-2 text-sm font-bold text-white hover:bg-gblue-dark disabled:opacity-40">Send</button>
        </form>

        <div className="rounded-xl border border-dashed border-slate-300">
          <button onClick={() => setShowPrompts((v) => !v)} className="flex w-full items-center justify-between px-3 py-2 text-[12px] font-bold uppercase tracking-wide text-slate-500">
            Demo Quick Prompts <span>{showPrompts ? "▾" : "▸"}</span>
          </button>
          {showPrompts && (
            <div className="grid grid-cols-1 gap-1.5 px-2 pb-2 sm:grid-cols-2">
              {PROMPTS.map((p) => (
                <button key={p.k} onClick={() => setText(p.say)} title="Load into text box" className="rounded-lg bg-slate-50 p-2 text-left ring-1 ring-slate-200 hover:ring-gblue">
                  <div className="text-[12px] font-bold text-navy">({p.k}) {p.title}</div>
                  <div className="text-[11px] italic text-slate-600">“{p.say}”</div>
                  <div className="mt-0.5 text-[10px] text-slate-400">{p.hint}</div>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}
