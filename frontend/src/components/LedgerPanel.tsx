import { useState } from "react";
import type { DailySummary, LedgerEntry, Metrics, Party, PendingOverride } from "../types";
import { api, inr } from "../api";
import { Badge, Card, statusTone, timeIST } from "./ui";

function OverrideBanner({ o, buyer, busy, onDecide }: { o: PendingOverride; buyer?: Party; busy: boolean; onDecide: (approve: boolean) => void }) {
  const e = o.entry;
  return (
    <div className="relative overflow-hidden rounded-xl border-2 border-amber-400 bg-gradient-to-r from-amber-50 to-red-50 p-3 shadow-md">
      <span className="absolute right-3 top-3 flex h-3 w-3">
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-red-400 opacity-75" />
        <span className="relative inline-flex h-3 w-3 rounded-full bg-red-500" />
      </span>
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="red">HITL · Credit Override Pending</Badge>
        <span className="text-[12px] font-semibold text-slate-500">{e?.patti_id ?? o.entry_id}</span>
      </div>
      <p className="mt-1.5 text-[14px] font-semibold text-navy">
        {o.warning.buyer_name ?? e?.buyer_name ?? o.buyer_id}
        {e && <span className="font-normal text-slate-600"> · {e.crop} {e.quantity_quintals} qtl from {e.farmer_name} · Net {inr(e.net_amount)}</span>}
      </p>
      <div className="mt-2 grid grid-cols-3 gap-2 text-center">
        {[
          ["Current balance", buyer ? inr(buyer.current_balance) : "—", "text-navy"],
          ["Projected", inr(o.projected_balance), "text-red-700"],
          ["Credit limit", inr(o.credit_limit), "text-navy"],
        ].map(([k, v, c]) => (
          <div key={k} className="rounded-lg bg-white/80 px-2 py-1 ring-1 ring-amber-200">
            <div className="text-[10px] font-bold uppercase text-slate-400">{k}</div>
            <div className={`text-[14px] font-extrabold tabular-nums ${c}`}>{v}</div>
          </div>
        ))}
      </div>
      {o.warning.message && <p className="mt-1.5 text-[12px] text-red-700">{o.warning.message}</p>}
      <div className="mt-2.5 flex gap-2">
        <button disabled={busy} onClick={() => onDecide(true)} className="flex-1 rounded-lg bg-emerald-600 py-2 text-sm font-bold text-white shadow hover:bg-emerald-700 disabled:opacity-50">✓ Approve Override</button>
        <button disabled={busy} onClick={() => onDecide(false)} className="flex-1 rounded-lg bg-red-600 py-2 text-sm font-bold text-white shadow hover:bg-red-700 disabled:opacity-50">✕ Reject</button>
      </div>
    </div>
  );
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="min-w-0 flex-1 px-3 py-2">
      <div className="truncate text-[10px] font-bold uppercase tracking-wide text-white/60">{label}</div>
      <div className="truncate text-lg font-extrabold tabular-nums text-white">{value}</div>
      {sub && <div className="truncate text-[10px] text-white/50">{sub}</div>}
    </div>
  );
}

export function LedgerPanel({ ledger, overrides, buyers, metrics, summary, onChanged, onError }: {
  ledger: LedgerEntry[];
  overrides: PendingOverride[];
  buyers: Party[];
  metrics: Metrics | null;
  summary: DailySummary | null;
  onChanged: () => void;
  onError: (msg: string) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const run = async (key: string, fn: () => Promise<unknown>) => {
    setBusy(key);
    try {
      await fn();
      onChanged();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const buyerById = new Map(buyers.map((b) => [b.id, b]));

  return (
    <Card
      title="Live Arhatiya Ledger & HITL Governance"
      right={<Badge tone="navy">Append-only · {ledger.length} rows</Badge>}
      className="h-full"
    >
      <div className="flex min-h-0 flex-1 flex-col gap-3 p-4">
        {overrides.length > 0 ? (
          <div className="space-y-2">
            {overrides.map((o) => (
              <OverrideBanner
                key={o.id}
                o={o}
                buyer={buyerById.get(o.buyer_id)}
                busy={busy === o.id}
                onDecide={(ok) => run(o.id, () => (ok ? api.approve(o.id, "Approved from dashboard") : api.reject(o.id, "Rejected from dashboard")))}
              />
            ))}
          </div>
        ) : (
          <div className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-[13px] font-semibold text-emerald-700">
            <span>✓</span> No pending credit overrides — every committed trade is within buyer limits.
          </div>
        )}

        <div className="min-h-[220px] flex-1 overflow-auto rounded-xl border border-slate-200">
          <table className="w-full min-w-[640px] text-left text-[13px]">
            <thead className="sticky top-0 z-10 bg-navy-50 text-[10px] font-bold uppercase tracking-wide text-navy">
              <tr>
                <th className="px-2 py-2">Time</th>
                <th className="px-2 py-2">Type</th>
                <th className="px-2 py-2">Patti ID</th>
                <th className="px-2 py-2">Party</th>
                <th className="px-2 py-2">Crop</th>
                <th className="px-2 py-2 text-right">Net ₹</th>
                <th className="px-2 py-2">Status</th>
                <th className="px-2 py-2" />
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {ledger.length === 0 && (
                <tr><td colSpan={8} className="py-10 text-center text-slate-400">Ledger empty — waiting for first voice trade.</td></tr>
              )}
              {ledger.map((e) => {
                const rev = e.entry_type === "REVERSAL";
                const canUndo = e.entry_type === "SALE" && e.status === "COMMITTED" && !e.reversed_by_entry_id;
                return (
                  <tr key={e.id} className={`${rev ? "bg-slate-50 text-slate-500" : e.status === "PENDING_OVERRIDE" ? "bg-amber-50/60" : "hover:bg-gblue-light/40"}`}>
                    <td className="whitespace-nowrap px-2 py-1.5 tabular-nums text-slate-500">{timeIST(e.created_at)}</td>
                    <td className="px-2 py-1.5"><Badge tone={rev ? "red" : "blue"}>{e.entry_type}</Badge></td>
                    <td className="whitespace-nowrap px-2 py-1.5 font-mono text-[12px]" title={e.idempotency_key}>
                      {e.patti_id}
                      {e.reverses_entry_id && <div className="text-[10px] text-slate-400">↳ reverses {e.reverses_entry_id.slice(0, 10)}</div>}
                    </td>
                    <td className="px-2 py-1.5">
                      <div className="font-semibold text-navy">{e.farmer_name}</div>
                      <div className="text-[11px] text-slate-500">→ {e.buyer_name}</div>
                    </td>
                    <td className="px-2 py-1.5">{e.crop} <span className="text-[11px] text-slate-400">{e.quantity_quintals} qtl @ {inr(e.rate_per_quintal)}</span></td>
                    <td className={`whitespace-nowrap px-2 py-1.5 text-right font-bold tabular-nums ${rev ? "text-red-600" : "text-navy"}`}>{inr(e.net_amount)}</td>
                    <td className="px-2 py-1.5"><Badge tone={statusTone(e.status)}>{e.status.replace("_", " ")}</Badge></td>
                    <td className="px-2 py-1.5 text-right">
                      {canUndo && (
                        <button
                          disabled={busy === e.id}
                          onClick={() => window.confirm(`Reverse ${e.patti_id}? A linked REVERSAL entry will be appended.`) && run(e.id, () => api.reverse(e.id, "Undo from Arhatiya dashboard"))}
                          className="rounded-md border border-slate-300 px-2 py-0.5 text-[11px] font-semibold text-slate-600 hover:border-red-400 hover:text-red-600 disabled:opacity-50"
                        >
                          ↺ Undo (Reverse)
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        <div className="flex flex-wrap items-stretch divide-x divide-white/10 overflow-hidden rounded-xl bg-navy">
          <Stat label="Transactions Completed" value={metrics ? String(metrics.committed_transactions) : "—"} sub={summary ? `Today net ${inr(summary.net_amount)}` : undefined} />
          <Stat label="Automation Rate" value={metrics?.automation_rate_pct ? `${metrics.automation_rate_pct}%` : "—"} sub={metrics ? `${metrics.reversals} reversals · ${metrics.pending_overrides} HITL` : undefined} />
          <Stat label="Avg TTFA" value={metrics?.avg_ttfa_ms != null ? `${Math.round(metrics.avg_ttfa_ms)} ms` : "—"} sub={metrics ? `${metrics.ttfa_samples} samples` : undefined} />
          <Stat label="Est. Cost / Trade" value={metrics ? inr(metrics.estimated_cost_per_trade_inr) : "—"} sub={metrics?.cost_basis === "observed_live_audio" ? "observed live audio" : "modelled 45s+15s"} />
          <div className="flex items-center px-3 py-2">
            <a href={api.csvUrl} download className="whitespace-nowrap rounded-lg bg-gblue px-3 py-2 text-[12px] font-bold text-white shadow hover:bg-gblue-dark">⬇ Export e-NAM / GST CSV</a>
          </div>
        </div>
      </div>
    </Card>
  );
}
