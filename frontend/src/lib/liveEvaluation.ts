import { apiFetch, type EvalRatio } from "@/lib/api";

export interface RetrievalMethod {
  key: string;
  label: string;
  recall: Record<"1" | "3" | "5", EvalRatio | null>;
  mrr: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
}

export interface RetrievalCase {
  question: string;
  expected_source: string;
  ranks: Record<string, number | null>;
}

export interface RetrievalResult {
  type: "result";
  generated_at: string;
  duration_seconds: number;
  questions: number;
  documents: number;
  chunks: number;
  embedding_model: string;
  reranker_model: string | null;
  random_baseline: Record<"1" | "3" | "5", number>;
  methods: RetrievalMethod[];
  cases: RetrievalCase[];
}

export interface BenchmarkProgress {
  stage: "indexing" | "querying";
  completed: number;
  total: number;
}

export interface AnswerQuality {
  answers: number;
  answers_with_claims: number;
  answers_with_unsupported_claim: number;
  unsupported_answer_rate: number | null;
  abstained: number;
  abstention_rate: number | null;
  answers_with_citations: number;
  citation_rate: number | null;
  mean_confidence: number | null;
  claims: {
    total: number;
    supported: number;
    uncertain: number;
    unsupported: number;
    contradicted: number;
    model_checked: number;
  };
  supported_rate: number | null;
  last_answer_at: string | null;
}

export async function fetchAnswerQuality(): Promise<AnswerQuality> {
  const res = await apiFetch("/analytics/quality");
  return res.json();
}

export async function runRetrievalBenchmark(
  onProgress: (progress: BenchmarkProgress) => void,
  signal?: AbortSignal
): Promise<RetrievalResult> {
  const res = await apiFetch("/analytics/retrieval-benchmark", { method: "POST", signal });
  if (!res.body) throw new Error("The server sent an empty response.");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let result: RetrievalResult | null = null;

  const handle = (line: string) => {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (event.type === "progress") onProgress(event);
    else if (event.type === "result") result = event;
    else if (event.type === "error") throw new Error(event.message);
  };

  for (;;) {
    const { done, value } = await reader.read();
    buffer += decoder.decode(value, { stream: !done });
    const lines = buffer.split("\n");
    buffer = lines.pop() ?? "";
    lines.forEach(handle);
    if (done) break;
  }
  handle(buffer);

  if (!result) {
    throw new Error("The connection closed before the benchmark finished. The server may have restarted. Run it again.");
  }
  return result;
}
