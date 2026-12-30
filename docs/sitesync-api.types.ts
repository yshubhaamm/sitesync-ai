// SiteSync AI API types - generated from the verified contract (docs/API_CONTRACT.md).
// Every field listed is ALWAYS present in the JSON response; `| null` means the value can be null.

export type MilestoneStatus = "not_started" | "in_progress" | "completed" | "delayed";
export type ReviewKind = "low_confidence" | "not_understood";

export interface ImportTextRequest {
  project_id: string;           // ^[A-Za-z0-9_-]{1,64}$
  chat_text: string;            // pasted WhatsApp chat (non-empty)
  reference_date?: string | null; // 'YYYY-MM-DD', optional
}

export interface HealthResponse {
  status: "ok" | "degraded";
  version: string;
  database: DatabaseHealth;
  llm: LlmHealth;
}

export interface DatabaseHealth {
  ok: boolean;
  schema_version: number;
  expected_schema_version: number;
}

export interface LlmHealth {
  enabled: boolean;
  configured: boolean;
  note: string;
}

export interface ImportMessageCounts {
  parsed: number;
  system: number;
  media_or_deleted: number;
  already_imported: number;
  processed: number;
  no_timestamp: number;
}

export interface ImportEventCounts {
  created: number;
  accepted: number;
  needs_review: number;
  not_understood: number;
  duplicates_ignored: number;
  possible_duplicates: number;
}

export interface LlmImportStatus {
  enabled: boolean;
  used: boolean;
  calls: number;
  failures: number;
  events: number;
  mode: "rules" | "rules+llm";
}

export interface MilestoneChange {
  milestone_id: string;
  name: string;
  old_status: MilestoneStatus;
  new_status: MilestoneStatus;
  old_progress: number;
  new_progress: number;
}

export interface MilestoneOut {
  milestone_id: string;
  name: string;
  status: MilestoneStatus;
  progress_percent: number;
  started_at: string | null;
  completed_at: string | null;
  scopes_completed: string[];
  notes: string[];
  last_event_id: string | null;
}

export interface ProjectSummary {
  total: number;
  completed: number;
  in_progress: number;
  delayed: number;
  not_started: number;
}

export interface MilestoneHistoryRow {
  id: number;
  project_id: string;
  milestone_id: string;
  event_id: string | null;
  changed_at: string | null;
  old_status: MilestoneStatus;
  new_status: MilestoneStatus;
  old_progress: number;
  new_progress: number;
  note: string | null;
}

export interface ProjectState {
  project_id: string;
  overall_progress_percent: number;
  summary: ProjectSummary;
  milestones: MilestoneOut[];
  unmapped_activities: string[];
  general_delay_events: number;
  events_pending_review: number;
  messages_not_understood: number;
  events_total: number;
  progress_note: string;
  history: MilestoneHistoryRow[] | null;
}

export interface ReportItem {
  event_id: string;
  description: string;
  sender: string | null;
  time: string | null;
  confidence: number;
  evidence: string;
  extraction_method: string;
  milestone: string | null;
  milestone_effect: string | null;
}

export interface InProgressItem {
  milestone_id: string;
  name: string;
  progress_percent: number;
  progress_basis: "reported" | "not_reported";
  notes: string[];
}

export interface ReviewItem {
  kind: ReviewKind;
  text: string;
  sender: string | null;
  time: string | null;
  reason: string | null;
  proposed: string | null;
  flags: string[];
}

export interface LabourSummary {
  reports: number;
  max_workers: number | null;
  latest_workers: number | null;
  items: ReportItem[];
}

export interface ReportCounts {
  accepted_events: number;
  needs_review: number;
  messages: number;
}

export interface DailyReport {
  project_id: string;
  report_date: string;
  generated_at: string;
  overall_progress_percent: number;
  counts: ReportCounts;
  work_completed: ReportItem[];
  work_started: ReportItem[];
  work_in_progress: InProgressItem[];
  work_planned: ReportItem[];
  material_received: ReportItem[];
  material_expected: ReportItem[];
  material_delays: ReportItem[];
  material_requested: ReportItem[];
  labour: LabourSummary;
  site_issues: ReportItem[];
  needs_review: ReviewItem[];
  duplicates_ignored: number;
  extraction_method: "rules" | "rules+llm";
  markdown: string;
}

export interface ImportResponse {
  project_id: string;
  batch_id: number;
  source: "paste" | "file";
  filename: string | null;
  date_order: "dmy" | "mdy";
  date_order_ambiguous: boolean;
  messages: ImportMessageCounts;
  events: ImportEventCounts;
  llm: LlmImportStatus;
  warnings: string[];
  dates_affected: string[];
  latest_report: DailyReport | null;
  milestone_changes: MilestoneChange[];
  project_state: ProjectState;
}

export interface RecomputeResponse {
  project_state: ProjectState;
  milestone_changes: MilestoneChange[];
}

export interface ApiErrorDetail {
  code: string;
  message: string;
}

/** Application errors (HTTP 404 / 413 / 422 with a code). */
export interface ApiError { detail: ApiErrorDetail; }
/** FastAPI request-validation errors (HTTP 422 for malformed input): `detail` is an ARRAY. */
export interface ValidationError { detail: { type: string; loc: (string | number)[]; msg: string; input?: unknown; ctx?: unknown }[]; }

export type ReportFormat = "json" | "markdown";
