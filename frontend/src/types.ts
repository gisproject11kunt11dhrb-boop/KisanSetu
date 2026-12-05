// Mirrors backend Pydantic models (`model_dump(mode="json")`: Decimals arrive as strings).
export type EntryStatus = "COMMITTED" | "PENDING_OVERRIDE" | "REVERSED";
export type EntryType = "SALE" | "REVERSAL";

export interface LedgerEntry {
  id: string;
  patti_id: string;
  idempotency_key: string;
  entry_type: EntryType;
  status: EntryStatus;
  farmer_id: string;
  farmer_name: string;
  buyer_id: string;
  buyer_name: string;
  crop: string;
  crop_local: string;
  grade: string;
  quantity_quintals: string;
  rate_per_quintal: string;
  gross_amount: string;
  freight_deduction: string;
  hammali_deduction: string;
  net_amount: string;
  created_at: string;
  committed_at: string | null;
  source: string;
  actor: string;
  reason: string;
  reverses_entry_id: string | null;
  reversed_by_entry_id: string | null;
  corrects_entry_id: string | null;
  override_id: string | null;
  approved_by: string | null;
}

export interface Party {
  id: string;
  name: string;
  name_local: string;
  role: "FARMER" | "BUYER";
  language: string;
  credit_limit: string;
  current_balance: string;
}

export interface CreditWarning {
  code?: string;
  severity?: string;
  requires_hitl?: boolean;
  buyer_id?: string;
  buyer_name?: string;
  message?: string;
}

export interface PendingOverride {
  id: string;
  entry_id: string;
  buyer_id: string;
  status: "OPEN" | "APPROVED" | "REJECTED";
  warning: CreditWarning;
  projected_balance: string;
  credit_limit: string;
  created_at: string;
  entry: LedgerEntry | null;
}

export interface AuditLog {
  id: string;
  ts: string;
  action: string;
  entity_id: string;
  actor: string;
  details: Record<string, unknown>;
}

export interface WhatsAppMessage {
  patti_id: string;
  to: string;
  language: string;
  image_url: string;
  summary_en: string;
  summary_local: string;
  caption: string;
  audio_script: string;
  status: string;
  created_at: string;
  delivery: { status?: string; [k: string]: unknown };
}

export interface Metrics {
  transactions: number;
  committed_transactions: number;
  voice_transactions: number;
  reversals: number;
  pending_overrides: number;
  automation_rate_pct: string | null;
  avg_ttfa_ms: number | null;
  ttfa_samples: number;
  live_sessions: number;
  tool_calls: number;
  tool_errors: number;
  guardrail_blocks: number;
  observed_audio_cost_inr: string;
  estimated_cost_per_trade_inr: string;
  cost_basis: string;
}

export interface DailySummary {
  date: string;
  trades: number;
  quantity_quintals: string;
  gross_amount: string;
  net_amount: string;
  pending_overrides: number;
}

export interface Health {
  status: string;
  storage_backend: string;
  active_live_model: string;
  configured_live_model: string;
  fallback_live_model: string | null;
  model_armor: { enabled: boolean; template?: string; local_filter: boolean; cloud_healthy: boolean | null };
  active_sessions: number;
  limits: { max_session_seconds: number; idle_timeout_seconds: number };
}

export interface DraftTrade {
  draft_id: string;
  farmer_name: string;
  buyer_name: string;
  crop: string;
  crop_local: string;
  grade: string;
  quantity_quintals: string;
  rate_per_quintal: string;
  gross_amount: string;
  freight_deduction: string;
  hammali_deduction: string;
  total_deductions: string;
  net_amount: string;
}

export interface CreditCheck {
  allowed: boolean;
  current_balance: string;
  credit_limit: string;
  projected_balance: string;
  excess: string;
  warning: CreditWarning | null;
}

export interface EntryBrief {
  entry_id: string;
  patti_id: string;
  farmer: string;
  buyer: string;
  crop: string;
  quantity_quintals: string;
  rate_per_quintal: string;
  net_amount: string;
  status: EntryStatus;
  entry_type: EntryType;
  patti_url?: string | null;
  whatsapp_status?: string | null;
}

/** Server -> browser WebSocket events (live_bridge.py + telemetry hub + REST broadcasts). */
export type ServerEvent =
  | { type: "session_start"; session_id: string; max_session_seconds: number; idle_timeout_seconds: number }
  | { type: "model"; model: string; fallback: boolean }
  | { type: "model_fallback"; from: string; to: string; reason: string }
  | { type: "audio"; data: string; sample_rate: number; mime_type: string }
  | { type: "transcript"; role: "user" | "agent"; text: string; finished: boolean; source?: string }
  | { type: "agent_text"; text: string; partial: boolean }
  | { type: "interrupted"; interrupted: boolean }
  | { type: "turn_complete" }
  | { type: "ttfa"; ttfa_ms: number; model: string }
  | { type: "tool_call"; ts?: number; tool_name: string; args: Record<string, unknown>; result: Record<string, unknown>; duration_ms: number; status: "ok" | "blocked" | "error" }
  | { type: "draft_trade"; ts?: number; draft: DraftTrade; credit: CreditCheck; duplicate: { is_duplicate: boolean } }
  | { type: "ledger_committed"; ts?: number; entry: EntryBrief }
  | { type: "credit_alert"; ts?: number; override_id: string; entry: EntryBrief; warning: CreditWarning }
  | { type: "ledger_reversed"; ts?: number; entry: EntryBrief | LedgerEntry; original_entry_id: string }
  | { type: "override_resolved"; ts?: number; override_id: string; decision: string; entry: LedgerEntry }
  | { type: "whatsapp_preview"; ts?: number; message: WhatsAppMessage }
  | { type: "guardrail"; ts?: number; stage: string; action: "ALLOW" | "REDACT" | "BLOCK"; allowed: boolean; reasons: string[]; categories: string[]; duration_ms: number; excerpt?: string }
  | { type: "guardrail_blocked"; stage: string; message: string | null; categories: string[]; reasons: string[] }
  | { type: "session_timeout"; reason: string }
  | { type: "session_end"; reason: string; model: string | null; duration_s: number }
  | { type: "session_resumption"; resumable: boolean }
  | { type: "go_away"; time_left: string }
  | { type: "pong" }
  | { type: "error"; where?: string; code?: string; message: string };
