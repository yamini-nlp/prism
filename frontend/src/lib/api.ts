import { getAccessToken, refreshAccessToken, getLastRefreshFailureReason } from "./auth";

export const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const API_VERSION_PREFIX = "/api/v1";
const UNVERSIONED_PATHS = new Set(["/health", "/metrics", "/eval-report", "/eval-report/run", "/eval-report/status"]);

export class ApiError extends Error {
  status: number;
  code: string;
  requestId: string | null;
  details: unknown;

  constructor(status: number, code: string, message: string, requestId: string | null, details: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

export function buildHeaders(extra?: Record<string, string>): Record<string, string> {
  const token = getAccessToken();
  const headers: Record<string, string> = { ...extra };
  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }
  return headers;
}

function versionedPath(path: string): string {
  if (UNVERSIONED_PATHS.has(path)) {
    return path;
  }
  return `${API_VERSION_PREFIX}${path}`;
}

export function apiUrl(path: string): string {
  return `${API_BASE_URL}${versionedPath(path)}`;
}

interface ErrorEnvelopeBody {
  error?: {
    code?: string;
    message?: string;
    request_id?: string;
    details?: unknown;
  };
}

async function toApiError(response: Response): Promise<ApiError> {
  let code = "unknown_error";
  let message = `Request failed with status ${response.status}`;
  let requestId: string | null = response.headers.get("X-Request-ID");
  let details: unknown = null;

  try {
    const data = (await response.clone().json()) as ErrorEnvelopeBody;
    if (data && data.error) {
      code = data.error.code || code;
      message = data.error.message || message;
      requestId = data.error.request_id || requestId;
      details = data.error.details ?? null;
    }
  } catch {}

  return new ApiError(response.status, code, message, requestId, details);
}

function refreshFailureError(): ApiError {
  return new ApiError(
    0,
    "session_check_failed",
    "Could not verify your session with the Prism server. It may be waking up from sleep — wait a moment and try again.",
    null,
    null
  );
}

function networkError(cause: unknown): ApiError {
  if (cause instanceof DOMException && cause.name === "AbortError") {
    return new ApiError(0, "cancelled", "Request cancelled.", null, null);
  }
  return new ApiError(
    0,
    "network_unreachable",
    "Could not reach the Prism server. It may be waking up from sleep — wait a moment and try again.",
    null,
    cause instanceof Error ? cause.message : null
  );
}

export interface DocumentRecord {
  id: string;
  title: string;
  source_type: string;
  chunk_count: number;
  chunk_start_index: number;
  ingested_at: string;
  status: string;
  size_bytes: number;
  updated_at: string;
}

export type DocumentSortBy = "title" | "ingested_at" | "updated_at" | "chunk_count" | "size_bytes";
export type SortDir = "asc" | "desc";

export interface DocumentListParams {
  q?: string;
  source_type?: string;
  status?: string;
  date_from?: string;
  date_to?: string;
  sort_by?: DocumentSortBy;
  sort_dir?: SortDir;
  limit?: number;
  offset?: number;
  cursor?: string;
}

export interface DocumentListResult {
  items: DocumentRecord[];
  total: number;
  hasMore: boolean;
  nextCursor: string | null;
}

export interface JobStatus {
  status: "pending" | "processing" | "complete" | "failed" | "cancelled" | string;
  stage?: "uploading" | "parsing" | "chunking" | "embedding" | "ready" | "error" | "cancelled" | string;
  result?: any;
  error?: string | null;
}

export interface UploadJobResponse {
  job_id: string;
}

export interface SummaryResult {
  tldr: string;
  key_concepts: string[];
  methodology: string;
  results: string;
  limitations: string;
}

export interface EvalRatio {
  count: number;
  total: number;
  pct: number;
  ci_low: number;
  ci_high: number;
}

export interface EvalConfidenceStats {
  mean: number | null;
  when_correct: number | null;
  when_not_correct: number | null;
}

export interface EvalMetrics {
  questions_total: number;
  questions_evaluated: number;
  questions_failed: number;
  recall_at_1: EvalRatio | null;
  recall_at_3: EvalRatio | null;
  recall_at_5: EvalRatio | null;
  mrr: number | null;
  answer_accuracy: EvalRatio | null;
  groundedness: EvalRatio | null;
  hallucination_rate: EvalRatio | null;
  abstention_accuracy: EvalRatio | null;
  confidence: EvalConfidenceStats;
}

export interface EvalCase {
  index: number;
  status: "evaluated" | "failed" | string;
  total_claims: number;
  supported_claims: number;
  [key: string]: unknown;
}

export interface EvalReportResponse {
  content: string;
  generated_at: string;
  metrics: EvalMetrics;
  cases: EvalCase[];
}

export interface EvalJobProgress {
  completed: number;
  total: number;
}

export interface EvalJobStatus {
  job_id: string;
  status: "pending" | "processing" | "complete" | "failed" | "cancelled" | string;
  error: string | null;
  progress: EvalJobProgress | null;
}

export interface EvalStatusResponse {
  job: EvalJobStatus | null;
}

export interface GenerateRequestBody {
  query: string;
  top_k: number;
  model?: string;
  regenerate?: boolean;
}

export async function apiFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const extraHeaders = (options.headers as Record<string, string> | undefined) || {};

  const firstAttemptHeaders = { ...buildHeaders(), ...extraHeaders };
  let response: Response;
  try {
    response = await fetch(apiUrl(path), { ...options, headers: firstAttemptHeaders });
  } catch (cause) {
    throw networkError(cause);
  }

  if (response.status !== 401) {
    if (!response.ok) {
      throw await toApiError(response);
    }
    return response;
  }

  const refreshed = await refreshAccessToken();
  if (!refreshed) {
    if (getLastRefreshFailureReason() === "unreachable") {
      throw refreshFailureError();
    }
    if (!response.ok) {
      throw await toApiError(response);
    }
    return response;
  }

  const retryHeaders = { ...buildHeaders(), ...extraHeaders };
  let retryResponse: Response;
  try {
    retryResponse = await fetch(apiUrl(path), { ...options, headers: retryHeaders });
  } catch (cause) {
    throw networkError(cause);
  }
  if (!retryResponse.ok) {
    throw await toApiError(retryResponse);
  }
  return retryResponse;
}

export interface AnalyticsSeriesPoint {
  date: string;
  count: number;
}

export interface AnalyticsScorePoint extends AnalyticsSeriesPoint {
  average_score: number;
}

export interface AnalyticsRouteLatency {
  route: string;
  request_count: number;
  error_count: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  p99_latency_ms: number;
}

export interface AnalyticsSummary {
  documents: {
    total: number;
    over_time: AnalyticsSeriesPoint[];
  };
  generations: {
    total: number;
    average_confidence: number | null;
    over_time: AnalyticsSeriesPoint[];
  };
  verifications: {
    total: number;
    average_grounding_score: number | null;
    over_time: AnalyticsScorePoint[];
  };
  active_jobs: number;
  requests: {
    total_requests: number;
    average_latency_ms: number;
    by_route: AnalyticsRouteLatency[];
  };
}

export async function fetchAnalyticsSummary(): Promise<AnalyticsSummary> {
  const res = await apiFetch("/analytics/summary");
  return res.json();
}

export async function fetchDocuments(): Promise<DocumentRecord[]> {
  const res = await apiFetch("/documents/");
  return res.json();
}

export async function fetchDocumentsList(params: DocumentListParams): Promise<DocumentListResult> {
  const search = new URLSearchParams();
  if (params.q) search.set("q", params.q);
  if (params.source_type) search.set("source_type", params.source_type);
  if (params.status) search.set("status", params.status);
  if (params.date_from) search.set("date_from", params.date_from);
  if (params.date_to) search.set("date_to", params.date_to);
  if (params.sort_by) search.set("sort_by", params.sort_by);
  if (params.sort_dir) search.set("sort_dir", params.sort_dir);
  if (typeof params.limit === "number") search.set("limit", String(params.limit));
  if (typeof params.offset === "number") search.set("offset", String(params.offset));
  if (params.cursor) search.set("cursor", params.cursor);

  const qs = search.toString();
  const res = await apiFetch(`/documents/${qs ? `?${qs}` : ""}`);
  const items: DocumentRecord[] = await res.json();
  const totalHeader = res.headers.get("X-Total-Count");
  const hasMoreHeader = res.headers.get("X-Has-More");
  const nextCursor = res.headers.get("X-Next-Cursor");
  return {
    items,
    total: totalHeader !== null ? Number(totalHeader) : items.length,
    hasMore: hasMoreHeader === "true",
    nextCursor,
  };
}

export async function deleteDocument(documentId: string): Promise<{ status: string; document_id: string }> {
  const res = await apiFetch(`/documents/${documentId}`, { method: "DELETE" });
  return res.json();
}

export interface PersistedCitation {
  id: string;
  text: string;
  source: string;
  score: number;
  chunk_index: number;
}

export type VerificationVerdict = "supported" | "contradicted" | "insufficient" | "conflicting";

export type VerificationMethod = "lexical" | "llm" | "lexical_fallback";

export interface PersistedGroundingClaim {
  claim: string;
  label: "supported" | "uncertain" | "unsupported" | "contradicted" | string;
  confidence?: number;
  supporting_chunk?: string | null;
  source_chunk_index?: number | null;
  verdict?: VerificationVerdict | null;
  verification_method?: VerificationMethod;
  rationale?: string | null;
  overlap_score?: number | null;
  contradicting_chunk?: string | null;
  contradicting_chunk_index?: number | null;
}

export interface PersistedVerificationSummary {
  id: string;
  total_claims: number;
  supported_count: number;
  unsupported_count: number;
  grounding_score: number;
  created_at: string;
}

export interface PersistedGeneration {
  id: string;
  query: string;
  answer: string;
  model: string;
  confidence_score: number;
  citations: PersistedCitation[];
  hallucination_flags: string[];
  grounding: PersistedGroundingClaim[];
  verification: PersistedVerificationSummary | null;
  created_at: string;
}

export interface GenerationListParams {
  limit?: number;
  offset?: number;
}

export async function fetchGenerations(params: GenerationListParams = {}): Promise<PersistedGeneration[]> {
  const search = new URLSearchParams();
  if (typeof params.limit === "number") search.set("limit", String(params.limit));
  if (typeof params.offset === "number") search.set("offset", String(params.offset));
  const qs = search.toString();
  const res = await apiFetch(`/generations/${qs ? `?${qs}` : ""}`);
  return res.json();
}

export async function fetchGeneration(generationId: string): Promise<PersistedGeneration> {
  const res = await apiFetch(`/generations/${encodeURIComponent(generationId)}`);
  return res.json();
}

export async function fetchJobStatus(jobId: string): Promise<JobStatus> {
  const res = await apiFetch(`/jobs/${jobId}`);
  return res.json();
}

export async function uploadFile(file: File): Promise<UploadJobResponse> {
  const fd = new FormData();
  fd.append("file", file);
  const res = await apiFetch("/upload/", { method: "POST", headers: buildHeaders(), body: fd });
  return res.json();
}

function xhrUploadOnce(
  file: File,
  headers: Record<string, string>,
  onProgress: (pct: number) => void,
  signal?: AbortSignal
): Promise<{ status: number; body: any; requestId: string | null }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", apiUrl("/upload/"), true);
    Object.entries(headers).forEach(([key, value]) => xhr.setRequestHeader(key, value));

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress(Math.round((event.loaded / event.total) * 100));
      }
    };

    xhr.onload = () => {
      let body: any = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {}
      resolve({ status: xhr.status, body, requestId: xhr.getResponseHeader("X-Request-ID") });
    };

    xhr.onerror = () => reject(new ApiError(0, "network_unreachable", "Could not reach the Prism server. It may be waking up from sleep — wait a moment and try again.", null, null));
    xhr.onabort = () => reject(new ApiError(0, "cancelled", "Upload cancelled.", null, null));

    if (signal) {
      if (signal.aborted) {
        xhr.abort();
        return;
      }
      signal.addEventListener("abort", () => xhr.abort());
    }

    const fd = new FormData();
    fd.append("file", file);
    xhr.send(fd);
  });
}

export async function uploadFileWithProgress(
  file: File,
  onProgress: (pct: number) => void,
  signal?: AbortSignal
): Promise<UploadJobResponse> {
  const first = await xhrUploadOnce(file, buildHeaders(), onProgress, signal);

  if (first.status === 401) {
    const refreshed = await refreshAccessToken();
    if (refreshed) {
      onProgress(0);
      const retry = await xhrUploadOnce(file, buildHeaders(), onProgress, signal);
      if (retry.status < 200 || retry.status >= 300) {
        throw apiErrorFromBody(retry.status, retry.body, retry.requestId);
      }
      return retry.body;
    }
    if (getLastRefreshFailureReason() === "unreachable") {
      throw refreshFailureError();
    }
  }

  if (first.status < 200 || first.status >= 300) {
    throw apiErrorFromBody(first.status, first.body, first.requestId);
  }
  return first.body;
}

function apiErrorFromBody(status: number, body: any, requestId: string | null): ApiError {
  const errorInfo = body && body.error ? body.error : null;
  return new ApiError(
    status,
    errorInfo?.code || "unknown_error",
    errorInfo?.message || `Request failed with status ${status}`,
    errorInfo?.request_id || requestId,
    errorInfo?.details ?? null
  );
}

export async function cancelJob(jobId: string): Promise<JobStatus> {
  const res = await apiFetch(`/jobs/${jobId}`, { method: "DELETE" });
  return res.json();
}

export async function ingestUrl(url: string): Promise<UploadJobResponse> {
  const res = await apiFetch("/ingest/url", {
    method: "POST",
    headers: buildHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ url }),
  });
  return res.json();
}

export async function ingestText(text: string, source: string): Promise<UploadJobResponse> {
  const res = await apiFetch("/ingest/text", {
    method: "POST",
    headers: buildHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ text, source }),
  });
  return res.json();
}

export async function fetchSummary(text: string, source: string): Promise<{ summary: SummaryResult }> {
  const res = await apiFetch("/summary/", {
    method: "POST",
    headers: buildHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ text, source }),
  });
  return res.json();
}

export async function fetchEvalReport(): Promise<EvalReportResponse> {
  const res = await apiFetch("/eval-report");
  return res.json();
}

export async function fetchEvalStatus(): Promise<EvalStatusResponse> {
  const res = await apiFetch("/eval-report/status");
  return res.json();
}

export async function runEvalReport(): Promise<UploadJobResponse> {
  const res = await apiFetch("/eval-report/run", {
    method: "POST",
    headers: buildHeaders(),
  });
  return res.json();
}

export interface PasswordUpdateResponse {
  status: string;
}

export async function updatePassword(currentPassword: string, newPassword: string): Promise<PasswordUpdateResponse> {
  const res = await apiFetch("/auth/password", {
    method: "PATCH",
    headers: buildHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
  return res.json();
}

export interface ResetResponse {
  status: string;
}

export async function resetDocuments(): Promise<ResetResponse> {
  const res = await apiFetch("/reset/", { method: "DELETE" });
  return res.json();
}

export type VerificationLabel = "supported" | "uncertain" | "unsupported" | "contradicted";

export interface VerificationClaim {
  claim: string;
  label: VerificationLabel;
  confidence: number;
  supporting_chunk: string | null;
  source_chunk_index: number | null;
  verdict?: VerificationVerdict | null;
  verification_method?: VerificationMethod;
  rationale?: string | null;
  overlap_score?: number | null;
  contradicting_chunk?: string | null;
  contradicting_chunk_index?: number | null;
}

export interface VerificationResponse {
  claims: VerificationClaim[];
  total_claims: number;
  supported_count: number;
  uncertain_count: number;
  unsupported_count: number;
  contradicted_count?: number;
  conflicting_count?: number;
  unverifiable_count?: number;
  grounding_score: number;
}

export async function verifyClaims(answer: string, contextChunks: string[]): Promise<VerificationResponse> {
  const chunks = contextChunks.map((chunk) => chunk.trim()).filter(Boolean);
  if (!answer.trim()) {
    throw new ApiError(422, "validation_error", "Enter an answer to verify.", null, null);
  }
  if (chunks.length === 0) {
    throw new ApiError(422, "validation_error", "Provide at least one context passage to verify the answer against.", null, null);
  }
  const res = await apiFetch("/verify/", {
    method: "POST",
    headers: buildHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ answer, context_chunks: chunks }),
  });
  return res.json();
}

async function openGenerateStream(body: GenerateRequestBody, signal?: AbortSignal): Promise<Response> {
  try {
    return await fetch(apiUrl("/generate/"), {
      method: "POST",
      headers: buildHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(body),
      signal,
    });
  } catch (cause) {
    throw networkError(cause);
  }
}

const GENERATE_FIRST_BYTE_TIMEOUT_MS = 75_000;
const GENERATE_STALL_TIMEOUT_MS = 30_000;

export async function streamGenerate(
  body: GenerateRequestBody,
  onEvent: (event: string, data: any) => void,
  externalSignal?: AbortSignal
): Promise<void> {
  const controller = new AbortController();
  let timedOut = false;
  let timeoutId: ReturnType<typeof setTimeout> | null = null;

  const armTimeout = (ms: number) => {
    if (timeoutId) clearTimeout(timeoutId);
    timeoutId = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, ms);
  };

  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener("abort", onExternalAbort);
  }

  try {
    armTimeout(GENERATE_FIRST_BYTE_TIMEOUT_MS);
    let res = await openGenerateStream(body, controller.signal);

    if (res.status === 401) {
      const refreshed = await refreshAccessToken();
      if (refreshed) {
        armTimeout(GENERATE_FIRST_BYTE_TIMEOUT_MS);
        res = await openGenerateStream(body, controller.signal);
      } else if (getLastRefreshFailureReason() === "unreachable") {
        throw refreshFailureError();
      }
    }

    if (!res.ok || !res.body) {
      throw await toApiError(res);
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let receivedDone = false;

    while (true) {
      armTimeout(GENERATE_STALL_TIMEOUT_MS);
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let sepIndex;
      while ((sepIndex = buffer.indexOf("\n\n")) !== -1) {
        const rawEvent = buffer.slice(0, sepIndex);
        buffer = buffer.slice(sepIndex + 2);
        const parsed = parseSSEEvent(rawEvent);
        if (!parsed) continue;

        let data: any;
        try {
          data = JSON.parse(parsed.data);
        } catch {
          continue;
        }
        if (parsed.event === "done") receivedDone = true;
        onEvent(parsed.event, data);
      }
    }

    if (!receivedDone) {
      throw new ApiError(
        0,
        "stream_incomplete",
        "The response stream ended unexpectedly before completing. Please try again.",
        null,
        null
      );
    }
  } catch (cause) {
    if (timedOut) {
      throw new ApiError(
        0,
        "timeout",
        "The Prism server is taking too long to respond. It may still be waking up from sleep — try again in a moment.",
        null,
        null
      );
    }
    if (cause instanceof ApiError) throw cause;
    throw networkError(cause);
  } finally {
    if (timeoutId) clearTimeout(timeoutId);
    if (externalSignal) externalSignal.removeEventListener("abort", onExternalAbort);
  }
}

function parseSSEEvent(raw: string): { event: string; data: string } | null {
  const lines = raw.split("\n");
  let event = "message";
  const dataLines: string[] = [];
  for (const line of lines) {
    if (line.startsWith("event:")) {
      event = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trim());
    }
  }
  if (dataLines.length === 0) return null;
  return { event, data: dataLines.join("\n") };
}
