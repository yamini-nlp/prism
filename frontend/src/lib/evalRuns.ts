import { ApiError, apiFetch, type EvalReportResponse } from "./api";

export type EvalRunStatus = "pending" | "running" | "complete" | "failed" | "cancelled";
export type EvalRunTrigger = "manual" | "scheduled" | "external";

export interface EvalDatasetLabel {
  kind: "default" | "custom";
  name: string;
  question_set_id: string | null;
  deleted?: boolean;
}

export interface EvalRunSummary {
  id: string;
  trigger: EvalRunTrigger | string;
  status: EvalRunStatus | string;
  dataset: EvalDatasetLabel;
  scheduled_for: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  recall_at_1: number | null;
  recall_at_3: number | null;
  recall_at_5: number | null;
  groundedness: number | null;
  questions_total: number | null;
  questions_evaluated: number | null;
  error: string | null;
}

export interface EvalRunList {
  items: EvalRunSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface EvalRunListParams {
  dataset?: "all" | "default" | "custom";
  questionSetId?: string;
  status?: EvalRunStatus;
  limit?: number;
  offset?: number;
}

export interface EvalRunReport extends EvalReportResponse {
  dataset?: EvalDatasetLabel;
  run_id?: string;
}

export interface QuestionSetSummary {
  id: string;
  name: string;
  source_format: "json" | "csv" | string;
  question_count: number;
  unanswerable_count: number;
  created_at: string;
  updated_at: string;
}

export interface RowError {
  row: number | null;
  field: string | null;
  message: string;
}

export interface StartedQuestionSetRun {
  job_id: string;
  run_id: string | null;
}

export function extractRowErrors(error: unknown): RowError[] {
  if (!(error instanceof ApiError)) return [];
  const details = error.details as { errors?: unknown } | null;
  if (!details || !Array.isArray(details.errors)) return [];
  return details.errors
    .filter((entry): entry is Record<string, unknown> => typeof entry === "object" && entry !== null)
    .map((entry) => ({
      row: typeof entry.row === "number" ? entry.row : null,
      field: typeof entry.field === "string" ? entry.field : null,
      message: typeof entry.message === "string" ? entry.message : "Invalid value.",
    }));
}

export function describeRowError(error: RowError): string {
  const where = error.row !== null ? `Row ${error.row}` : "File";
  const field = error.field ? ` · ${error.field}` : "";
  return `${where}${field}: ${error.message}`;
}

export async function fetchEvalRuns(params: EvalRunListParams = {}): Promise<EvalRunList> {
  const search = new URLSearchParams();
  if (params.dataset) search.set("dataset", params.dataset);
  if (params.questionSetId) search.set("question_set_id", params.questionSetId);
  if (params.status) search.set("status", params.status);
  if (typeof params.limit === "number") search.set("limit", String(params.limit));
  if (typeof params.offset === "number") search.set("offset", String(params.offset));
  const qs = search.toString();
  const res = await apiFetch(`/eval-runs/${qs ? `?${qs}` : ""}`);
  return res.json();
}

export async function fetchEvalRunReport(runId: string): Promise<EvalRunReport> {
  const res = await apiFetch(`/eval-runs/${encodeURIComponent(runId)}/report`);
  return res.json();
}

export async function fetchQuestionSets(): Promise<QuestionSetSummary[]> {
  const res = await apiFetch("/question-sets/");
  return res.json();
}

export async function uploadQuestionSet(name: string, file: File): Promise<QuestionSetSummary> {
  const body = new FormData();
  body.append("name", name);
  body.append("file", file);
  const res = await apiFetch("/question-sets/", { method: "POST", body });
  return res.json();
}

export async function deleteQuestionSet(setId: string): Promise<{ status: string; id: string }> {
  const res = await apiFetch(`/question-sets/${encodeURIComponent(setId)}`, { method: "DELETE" });
  return res.json();
}

export async function runQuestionSet(setId: string): Promise<StartedQuestionSetRun> {
  const res = await apiFetch(`/question-sets/${encodeURIComponent(setId)}/run`, { method: "POST" });
  return res.json();
}