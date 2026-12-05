import type { Health } from "../types";
import type { ConnState } from "../audio/voiceClient";
import { Dot } from "./ui";

function Pill({ label, value, tone }: { label: string; value: string; tone: "green" | "amber" | "red" | "slate" | "blue" }) {
  return (
    <div className="flex items-center gap-2 rounded-full border border-white/15 bg-white/10 px-3 py-1 text-xs">
      <Dot tone={tone} />
      <span className="text-white/60">{label}</span>
      <span className="font-semibold text-white">{value}</span>
    </div>
  );
}

export function Header({ health, model, ttfa, conn }: { health: Health | null; model: string | null; ttfa: number | null; conn: ConnState }) {
  const activeModel = model ?? health?.active_live_model ?? "—";
  const armor = health?.model_armor;
  const armorTone = !armor ? "slate" : armor.enabled ? (armor.cloud_healthy === false ? "amber" : "green") : "blue";
  const armorVal = !armor ? "—" : armor.enabled ? (armor.cloud_healthy === false ? "Active (local)" : "Active") : "Active (local)";
  const store = health?.storage_backend ?? "—";
  const ttfaTone = ttfa === null ? "slate" : ttfa < 800 ? "green" : ttfa < 1500 ? "amber" : "red";
  const connTone = conn === "open" ? "green" : conn === "connecting" || conn === "reconnecting" ? "amber" : "slate";
  return (
    <header className="sticky top-0 z-20 bg-navy text-white shadow-lg">
      <div className="mx-auto flex max-w-[1800px] flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="flex items-center gap-3">
          <img src="/icon.svg" alt="" className="h-10 w-10" />
          <div>
            <h1 className="text-lg font-extrabold leading-tight tracking-tight sm:text-xl">
              Kisan-Setu <span className="text-gblue">Voice Ledger</span>
            </h1>
            <p className="text-[11px] font-medium uppercase tracking-[0.18em] text-white/60">Team Unraveled KD</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Pill label="Vertex AI" value={activeModel} tone={health ? "blue" : "slate"} />
          <Pill label="Model Armor:" value={armorVal} tone={armorTone} />
          <Pill label="Storage" value={/fire/i.test(store) ? "Firestore" : /sqlite/i.test(store) ? "SQLite" : store} tone={health ? "green" : "red"} />
          <Pill label="Live" value={conn} tone={connTone} />
          <div className={`flex items-center gap-2 rounded-full px-3 py-1 text-xs font-bold ${ttfaTone === "green" ? "bg-emerald-500" : ttfaTone === "amber" ? "bg-amber-500" : ttfaTone === "red" ? "bg-red-600" : "bg-white/15"}`}>
            TTFA Latency: <span className="tabular-nums">{ttfa === null ? "___" : Math.round(ttfa)} ms</span>
          </div>
        </div>
      </div>
    </header>
  );
}
