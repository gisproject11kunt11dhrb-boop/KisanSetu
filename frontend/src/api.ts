import type { AuditLog, DailySummary, Health, LedgerEntry, Metrics, Party, PendingOverride, WhatsAppMessage } from "./types";

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, { ...init, headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) } });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((body as { message?: string; detail?: string }).message ?? (body as { detail?: string }).detail ?? `HTTP ${r.status}`);
  return body as T;
}

const post = <T>(path: string, data: unknown) => req<T>(path, { method: "POST", body: JSON.stringify(data) });

export const api = {
  health: () => req<Health>("/health"),
  ledger: (limit = 200) => req<{ count: number; entries: LedgerEntry[] }>(`/api/ledger?limit=${limit}`),
  buyers: () => req<{ parties: Party[] }>("/api/parties?role=BUYER"),
  overrides: () => req<{ count: number; overrides: PendingOverride[] }>("/api/overrides?status=OPEN"),
  approve: (id: string, note = "") => post(`/api/overrides/${encodeURIComponent(id)}/approve`, { approver: "arhatiya-dashboard", note }),
  reject: (id: string, note = "") => post(`/api/overrides/${encodeURIComponent(id)}/reject`, { approver: "arhatiya-dashboard", note }),
  reverse: (id: string, reason: string) => post(`/api/ledger/${encodeURIComponent(id)}/reverse`, { reason, actor: "arhatiya-dashboard" }),
  metrics: () => req<Metrics>("/api/metrics"),
  summary: () => req<DailySummary>("/api/summary"),
  audit: (limit = 60) => req<{ logs: AuditLog[] }>(`/api/audit?limit=${limit}`),
  outbox: (limit = 5) => req<{ messages: WhatsAppMessage[] }>(`/api/whatsapp/outbox?limit=${limit}`),
  csvUrl: "/api/export/enam-csv",
};

/** Patti URLs may be absolute (PUBLIC_BASE_URL) — serve same-origin when they point at our /static mount. */
export function pattiSrc(url: string | null | undefined): string | null {
  if (!url) return null;
  const i = url.indexOf("/static/pattis/");
  return i >= 0 ? url.slice(i) : url;
}

const inrFmt = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 });
/** Display-only formatting of server-computed Decimal strings (no arithmetic happens client-side). */
export const inr = (v: string | number | null | undefined) => (v === null || v === undefined || v === "" ? "—" : inrFmt.format(Number(v)));
