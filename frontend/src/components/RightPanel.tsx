import { useEffect, useState } from "react";
import type { WhatsAppMessage } from "../types";
import { pattiSrc } from "../api";
import { Badge, Card, timeIST, type Tone } from "./ui";

export interface TraceItem {
  id: string;
  ts: number; // epoch ms
  source: "live" | "audit";
  kind: "tool" | "guardrail" | "event" | "audit";
  name: string;
  detail: string;
  duration_ms?: number;
  verdict: "PASS" | "BLOCKED" | "ERROR" | "INFO";
}

const LANG: Record<string, string> = { hi: "hi-IN", mr: "mr-IN", gu: "gu-IN", pa: "pa-IN", en: "en-IN", ta: "ta-IN", te: "te-IN", kn: "kn-IN" };
const verdictTone: Record<TraceItem["verdict"], Tone> = { PASS: "green", BLOCKED: "red", ERROR: "red", INFO: "slate" };

function WhatsAppCard({ msg }: { msg: WhatsAppMessage | null }) {
  const [speaking, setSpeaking] = useState(false);
  const [imgOk, setImgOk] = useState(true);
  useEffect(() => setImgOk(true), [msg?.image_url]);
  useEffect(() => () => window.speechSynthesis?.cancel(), []);

  if (!msg)
    return <div className="grid h-40 place-items-center rounded-xl border border-dashed border-slate-300 text-sm text-slate-400">No Patti sent yet</div>;

  const status = (msg.delivery?.status as string | undefined) ?? msg.status;
  const tone: Tone = /fail/i.test(status) ? "red" : /deliver|read|sent|accepted/i.test(status) ? "green" : "blue";
  const src = pattiSrc(msg.image_url);
  const play = () => {
    const synth = window.speechSynthesis;
    if (!synth) return;
    if (speaking) {
      synth.cancel();
      setSpeaking(false);
      return;
    }
    const u = new SpeechSynthesisUtterance(msg.audio_script || msg.summary_local || msg.summary_en);
    const lang = LANG[msg.language] ?? "hi-IN";
    u.lang = lang;
    const voice = synth.getVoices().find((v) => v.lang === lang) ?? synth.getVoices().find((v) => v.lang.startsWith(lang.slice(0, 2)));
    if (voice) u.voice = voice;
    u.rate = 0.95;
    u.onend = u.onerror = () => setSpeaking(false);
    setSpeaking(true);
    synth.speak(u);
  };

  return (
    <div className="overflow-hidden rounded-xl bg-[#ECE5DD] p-2.5 ring-1 ring-slate-200">
      <div className="mb-2 flex items-center justify-between">
        <div className="flex items-center gap-1.5 text-[12px] font-bold text-[#075E54]">
          <svg viewBox="0 0 24 24" className="h-4 w-4" fill="currentColor"><path d="M12 2a10 10 0 0 0-8.6 15.1L2 22l5-1.3A10 10 0 1 0 12 2Zm0 18.2a8.2 8.2 0 0 1-4.2-1.1l-.3-.2-3 .8.8-2.9-.2-.3A8.2 8.2 0 1 1 12 20.2Z" /></svg>
          WhatsApp → {msg.to || "farmer"}
        </div>
        <Badge tone={tone}>{status}</Badge>
      </div>
      <div className="ml-auto max-w-[95%] rounded-lg rounded-tr-none bg-[#DCF8C6] p-1.5 shadow-sm">
        {src && imgOk ? (
          <a href={src} target="_blank" rel="noreferrer">
            <img src={src} alt={`Patti ${msg.patti_id}`} onError={() => setImgOk(false)} className="max-h-72 w-full rounded-md bg-white object-contain" />
          </a>
        ) : (
          <div className="grid h-24 place-items-center rounded-md bg-white text-xs text-slate-400">Patti image unavailable</div>
        )}
        <div className="px-1 pt-1.5 text-[13px] leading-snug text-slate-800">
          <div className="font-mono text-[11px] font-bold text-[#075E54]">{msg.patti_id}</div>
          <p className="mt-0.5 font-medium">{msg.summary_local}</p>
          <p className="mt-0.5 text-[12px] text-slate-600">{msg.summary_en}</p>
        </div>
        <div className="mt-1.5 flex items-center gap-2 rounded-md bg-white/70 px-2 py-1.5">
          <button onClick={play} aria-label="Play voice note" className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-[#075E54] text-white">
            {speaking ? "■" : "▶"}
          </button>
          <div className="flex h-5 flex-1 items-center gap-[2px]">
            {Array.from({ length: 28 }, (_, i) => (
              <span key={i} className={`w-[3px] rounded-full ${speaking ? "animate-pulse bg-[#075E54]" : "bg-slate-400"}`} style={{ height: `${25 + ((i * 37) % 70)}%` }} />
            ))}
          </div>
          <span className="text-[10px] font-semibold uppercase text-slate-500">{msg.language} voice note</span>
        </div>
        <div className="pt-1 text-right text-[10px] text-slate-500">{timeIST(msg.created_at)} ✓✓</div>
      </div>
    </div>
  );
}

export function RightPanel({ outbox, trace }: { outbox: WhatsAppMessage[]; trace: TraceItem[] }) {
  const [filter, setFilter] = useState<"all" | "live" | "audit">("all");
  const rows = filter === "all" ? trace : trace.filter((t) => t.source === filter);
  const blocked = trace.filter((t) => t.verdict === "BLOCKED").length;
  return (
    <div className="flex h-full min-h-0 flex-col gap-4">
      <Card title="WhatsApp Bilingual Patti" right={<Badge tone="green">{outbox.length} in outbox</Badge>}>
        <div className="p-3">
          <WhatsAppCard msg={outbox[0] ?? null} />
        </div>
      </Card>
      <Card
        title="ADK Tool-Call & Guardrail Trace"
        className="min-h-[320px] flex-1"
        right={
          <div className="flex gap-1">
            {(["all", "live", "audit"] as const).map((f) => (
              <button key={f} onClick={() => setFilter(f)} className={`rounded-md px-2 py-0.5 text-[11px] font-semibold capitalize ${filter === f ? "bg-navy text-white" : "text-slate-500 hover:bg-slate-100"}`}>{f}</button>
            ))}
          </div>
        }
      >
        <div className="flex items-center gap-3 border-b border-slate-100 px-4 py-1.5 text-[11px] text-slate-500">
          <span>{trace.length} events</span>
          <span className="text-red-600">{blocked} blocked</span>
          <span className="ml-auto">Gemini Enterprise observability</span>
        </div>
        <ol className="relative min-h-0 flex-1 overflow-y-auto px-4 py-2">
          {rows.length === 0 && <li className="py-8 text-center text-sm text-slate-400">No agent activity yet.</li>}
          {rows.map((t) => (
            <li key={t.id} className="relative border-l-2 border-slate-200 pb-3 pl-4 last:pb-0">
              <span className={`absolute -left-[7px] top-1 h-3 w-3 rounded-full ring-2 ring-white ${t.verdict === "PASS" ? "bg-emerald-500" : t.verdict === "INFO" ? "bg-gblue" : "bg-red-500"}`} />
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-mono text-[12px] font-bold text-navy">{t.name}</span>
                <Badge tone={verdictTone[t.verdict]}>{t.verdict}</Badge>
                {t.duration_ms !== undefined && <span className="rounded bg-slate-100 px-1.5 text-[10px] font-semibold tabular-nums text-slate-600">{t.duration_ms.toFixed(1)} ms</span>}
                <span className="ml-auto text-[10px] tabular-nums text-slate-400">{timeIST(t.ts / 1000)} · {t.source}</span>
              </div>
              {t.detail && <p className="mt-0.5 line-clamp-2 break-all font-mono text-[11px] text-slate-500" title={t.detail}>{t.detail}</p>}
            </li>
          ))}
        </ol>
      </Card>
    </div>
  );
}
