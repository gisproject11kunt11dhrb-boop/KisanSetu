import type { ReactNode } from "react";

export function Card({ title, right, children, className = "" }: { title?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`flex min-h-0 flex-col rounded-2xl border border-slate-200 bg-white shadow-sm ${className}`}>
      {title !== undefined && (
        <header className="flex items-center justify-between gap-2 border-b border-slate-100 px-4 py-2.5">
          <h2 className="text-[13px] font-bold uppercase tracking-wide text-navy">{title}</h2>
          {right}
        </header>
      )}
      {children}
    </section>
  );
}

const TONES = {
  navy: "bg-navy text-white",
  blue: "bg-gblue-light text-gblue-dark ring-1 ring-gblue/30",
  green: "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-600/30",
  amber: "bg-amber-50 text-amber-800 ring-1 ring-amber-500/40",
  red: "bg-red-50 text-red-700 ring-1 ring-red-600/30",
  slate: "bg-slate-100 text-slate-600 ring-1 ring-slate-300",
} as const;
export type Tone = keyof typeof TONES;

export function Badge({ tone = "slate", children, className = "" }: { tone?: Tone; children: ReactNode; className?: string }) {
  return (
    <span className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${TONES[tone]} ${className}`}>
      {children}
    </span>
  );
}

export function Dot({ tone }: { tone: "green" | "amber" | "red" | "slate" | "blue" }) {
  const c = { green: "bg-emerald-400", amber: "bg-amber-400", red: "bg-red-500", slate: "bg-slate-400", blue: "bg-gblue" }[tone];
  return <span className={`inline-block h-2 w-2 rounded-full ${c}`} />;
}

export const statusTone = (s: string): Tone =>
  s === "COMMITTED" ? "green" : s === "PENDING_OVERRIDE" ? "amber" : s === "REVERSED" ? "slate" : s === "REJECTED" ? "red" : "blue";

export const timeIST = (iso: string | number) =>
  new Date(typeof iso === "number" ? iso * 1000 : iso).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, timeZone: "Asia/Kolkata" });
