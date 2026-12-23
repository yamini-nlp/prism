"use client";

import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, PlayCircle, RefreshCw } from "lucide-react";
import { S, C } from "@/lib/styles";
import Skeleton from "@/components/ui/Skeleton";
import { getCurrentUser } from "@/lib/auth";
import { loadNotificationPrefs } from "@/lib/preferences";
import { toast } from "@/lib/toast";
import {
  fetchAnswerQuality,
  runRetrievalBenchmark,
  type BenchmarkProgress,
  type RetrievalResult,
} from "@/lib/liveEvaluation";

const resultKey = ["retrieval-benchmark"] as const;
const qualityKey = ["answer-quality"] as const;

const titleStyle = { fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 20, color: C.text, marginBottom: 3 } as const;
const noteStyle = { fontSize: 12, color: C.textMuted, lineHeight: 1.6 } as const;
const cellStyle = { padding: "10px 14px", borderBottom: `1px solid ${C.border}`, textAlign: "left" as const, fontSize: 12.5, color: C.textSec, verticalAlign: "top" as const };
const headStyle = { ...cellStyle, color: C.textMuted, fontSize: 10.5, fontWeight: 600, textTransform: "uppercase" as const, letterSpacing: "0.04em" };

function percent(value: number | null | undefined) {
  return value === null || value === undefined ? "—" : `${value}%`;
}

function Stat({ label, value, sub }: { label: string; value: string; sub: string }) {
  return (
    <div style={{ ...S.card, padding: 22 }}>
      <div style={{ ...S.label, marginBottom: 10 }}>{label}</div>
      <div style={{ fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 32, color: C.text, marginBottom: 5 }}>{value}</div>
      <div style={{ fontSize: 11, color: C.textMuted }}>{sub}</div>
    </div>
  );
}

function ErrorNote({ message }: { message: string }) {
  return (
    <div role="alert" style={{ display: "flex", gap: 10, padding: "14px 18px", borderRadius: 12, background: C.orangeBg, marginTop: 16 }}>
      <AlertTriangle size={16} color={C.orange} style={{ flexShrink: 0, marginTop: 2 }} />
      <p style={{ fontSize: 13.5, color: C.textSec }}>{message}</p>
    </div>
  );
}

function BenchmarkResults({ result }: { result: RetrievalResult }) {
  const [missesOnly, setMissesOnly] = useState(false);
  const cases = missesOnly ? result.cases.filter((c) => c.ranks.production !== 1) : result.cases;

  return (
    <>
      <p style={{ ...noteStyle, margin: "16px 0 10px" }}>
        Measured {new Date(result.generated_at).toLocaleString()} in {result.duration_seconds}s · {result.questions} questions ·{" "}
        {result.documents} documents · {result.chunks} chunks · {result.embedding_model}
      </p>
      <div style={{ overflowX: "auto", border: `1px solid ${C.border}`, borderRadius: 12 }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 640 }}>
          <thead>
            <tr>
              {["Method", "Recall@1", "Recall@3", "Recall@5", "MRR", "Latency p50", "Latency p95"].map((h) => (
                <th key={h} style={headStyle}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {result.methods.map((m) => (
              <tr key={m.key}>
                <td style={{ ...cellStyle, color: C.text, fontWeight: 700 }}>{m.label}</td>
                {(["1", "3", "5"] as const).map((k) => {
                  const ratio = m.recall[k];
                  return (
                    <td key={k} style={cellStyle}>
                      <div style={{ color: C.text, fontWeight: 600 }}>{percent(ratio?.pct)}</div>
                      {ratio && <div style={{ fontSize: 10.5, color: C.textMuted }}>{ratio.count}/{ratio.total} · CI {ratio.ci_low}–{ratio.ci_high}%</div>}
                    </td>
                  );
                })}
                <td style={cellStyle}>{m.mrr !== null ? m.mrr.toFixed(3) : "—"}</td>
                <td style={cellStyle}>{m.latency_p50_ms !== null ? `${m.latency_p50_ms} ms` : "—"}</td>
                <td style={cellStyle}>{m.latency_p95_ms !== null ? `${m.latency_p95_ms} ms` : "—"}</td>
              </tr>
            ))}
            <tr>
              <td style={cellStyle}>Random guessing (expected)</td>
              <td style={cellStyle}>{percent(result.random_baseline["1"])}</td>
              <td style={cellStyle}>{percent(result.random_baseline["3"])}</td>
              <td style={cellStyle}>{percent(result.random_baseline["5"])}</td>
              <td style={cellStyle}>—</td>
              <td style={cellStyle}>—</td>
              <td style={cellStyle}>—</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p style={{ ...noteStyle, marginTop: 10 }}>
        A hit means a chunk from the expected document appears in the top k. The sample corpus is small, so compare each score with random guessing; Recall@1 and MRR are the most informative columns.
      </p>

      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", margin: "22px 0 10px" }}>
        <div style={{ fontSize: 14, fontWeight: 700, color: C.text }}>Rank of the expected document per question</div>
        <label style={{ fontSize: 12.5, color: C.textSec, display: "flex", gap: 6, alignItems: "center" }}>
          <input type="checkbox" checked={missesOnly} onChange={(e) => setMissesOnly(e.target.checked)} />
          Only questions the live method did not rank first
        </label>
      </div>
      <div style={{ overflow: "auto", maxHeight: 420, border: `1px solid ${C.border}`, borderRadius: 12 }}>
        <table style={{ width: "100%", borderCollapse: "collapse", minWidth: 640 }}>
          <thead style={{ position: "sticky", top: 0, background: C.surface }}>
            <tr>
              <th style={headStyle}>Question</th>
              <th style={headStyle}>Expected document</th>
              {result.methods.map((m) => <th key={m.key} style={headStyle}>{m.label}</th>)}
            </tr>
          </thead>
          <tbody>
            {cases.map((c) => (
              <tr key={c.question}>
                <td style={cellStyle}>{c.question}</td>
                <td style={cellStyle}>{c.expected_source}</td>
                {result.methods.map((m) => <td key={m.key} style={cellStyle}>{c.ranks[m.key] ?? "miss"}</td>)}
              </tr>
            ))}
            {cases.length === 0 && (
              <tr><td style={cellStyle} colSpan={2 + result.methods.length}>Every question was ranked first.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </>
  );
}

const SAVED_RESULT_KEY = "prism-benchmark-result";

export default function EvaluationPage() {
  const queryClient = useQueryClient();
  const [result, setResult] = useState<RetrievalResult | null>(() => queryClient.getQueryData<RetrievalResult>(resultKey) ?? null);
  const [progress, setProgress] = useState<BenchmarkProgress | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  const quality = useQuery({
    queryKey: qualityKey,
    queryFn: fetchAnswerQuality,
    refetchInterval: 15_000,
    refetchOnMount: "always",
  });

  useEffect(() => () => controllerRef.current?.abort(), []);

  useEffect(() => {
    try {
      const saved = window.sessionStorage.getItem(SAVED_RESULT_KEY);
      if (saved) setResult((current) => current ?? (JSON.parse(saved) as RetrievalResult));
    } catch {
      return;
    }
  }, []);

  async function handleRun() {
    const controller = new AbortController();
    controllerRef.current = controller;
    setRunning(true);
    setError(null);
    setProgress(null);
    try {
      const next = await runRetrievalBenchmark(setProgress, controller.signal);
      queryClient.setQueryDefaults(resultKey, { gcTime: Infinity });
      queryClient.setQueryData(resultKey, next);
      setResult(next);
      try {
        window.sessionStorage.setItem(SAVED_RESULT_KEY, JSON.stringify(next));
      } catch {
        console.warn("The benchmark result could not be saved for refresh.");
      }
      if (loadNotificationPrefs(getCurrentUser()?.id).evaluationComplete) {
        toast.success("Benchmark complete", "Retrieval results are up to date.");
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : "The benchmark could not be run.");
      }
    } finally {
      setRunning(false);
      setProgress(null);
    }
  }

  const q = quality.data;
  const progressPct = progress && progress.total > 0 ? Math.round((progress.completed / progress.total) * 100) : 0;

  return (
    <main className="pr-page" style={{ flex: 1, padding: "38px 46px", overflowY: "auto", background: C.bg }}>
      <style>{`
        .pr-eval-stats { display:grid; grid-template-columns:repeat(4,1fr); gap:16px; }
        @media (max-width: 900px) { .pr-eval-stats { grid-template-columns:repeat(2,1fr); } }
        @media (max-width: 560px) { .pr-eval-stats { grid-template-columns:1fr; } }
      `}</style>

      <div style={{ marginBottom: 24 }}>
        <span style={{ ...S.tagIndigo, marginBottom: 12 }}>Evaluation</span>
        <h1 style={{ ...S.heading, fontSize: 38, marginTop: 10, marginBottom: 6 }}>System Evaluation</h1>
        <p style={{ color: C.textSec, fontSize: 15 }}>Every number here is computed from a measurement run or from your own stored answers.</p>
      </div>

      <section style={{ ...S.card, padding: 26, marginBottom: 28 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 16, flexWrap: "wrap" }}>
          <div>
            <h2 style={titleStyle}>Retrieval benchmark</h2>
            <p style={noteStyle}>Runs the bundled questions through Prism&apos;s retrieval code. No language model is called, so it uses no API quota.</p>
          </div>
          <button onClick={handleRun} disabled={running} style={running ? S.btnPrimaryDisabled : S.btnPrimary}>
            {running ? <Loader2 size={13} style={{ animation: "spin 0.7s linear infinite" }} /> : <PlayCircle size={13} />}
            {running ? "Measuring…" : result ? "Run again" : "Run benchmark"}
          </button>
        </div>

        {running && (
          <div style={{ marginTop: 18 }}>
            <p style={{ fontSize: 13, color: C.textSec }}>
              {progress?.stage === "querying"
                ? `${progress.completed} of ${progress.total} questions measured`
                : "Indexing the sample documents…"}
            </p>
            <div role="progressbar" aria-valuenow={progressPct} aria-valuemin={0} aria-valuemax={100} style={{ height: 6, borderRadius: 99, background: C.border, overflow: "hidden", marginTop: 8 }}>
              <div style={{ height: "100%", width: `${progressPct}%`, background: C.accent, transition: "width 0.3s ease" }} />
            </div>
          </div>
        )}

        {error && <ErrorNote message={error} />}
        {result && <BenchmarkResults result={result} />}
      </section>

      <section>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 16, flexWrap: "wrap", marginBottom: 16 }}>
          <div>
            <h2 style={titleStyle}>Your answers</h2>
            <p style={noteStyle}>
              From the questions you asked in the Workspace. Refreshes every 15 seconds.
              {q?.last_answer_at ? ` Last answer ${new Date(q.last_answer_at).toLocaleString()}.` : ""}
            </p>
          </div>
          <button onClick={() => window.location.reload()} disabled={running} style={S.btnSecondary}>
            <RefreshCw size={13} />
            Refresh
          </button>
        </div>

        {quality.isLoading && <Skeleton className="h-28 w-full" />}
        {quality.isError && <ErrorNote message={quality.error instanceof Error ? quality.error.message : "Your answer figures could not be loaded."} />}
        {q && q.answers === 0 && (
          <div style={{ ...S.card, padding: 26, fontSize: 13.5, color: C.textMuted }}>No answers yet. Ask a question in the Workspace and the figures will appear here.</div>
        )}
        {q && q.answers > 0 && (
          <>
            <div className="pr-eval-stats">
              <Stat label="Answers" value={String(q.answers)} sub={`${q.answers_with_citations} with retrieved sources`} />
              <Stat label="Claims supported" value={percent(q.supported_rate)} sub={`${q.claims.supported}/${q.claims.total} claims`} />
              <Stat label="Unsupported answers" value={percent(q.unsupported_answer_rate)} sub={`${q.answers_with_unsupported_claim}/${q.answers_with_claims} answers with claims`} />
              <Stat label="Mean confidence" value={percent(q.mean_confidence)} sub={`${q.abstained} declined answers excluded`} />
            </div>
            <p style={{ ...noteStyle, marginTop: 12 }}>
              {q.claims.uncertain} uncertain · {q.claims.unsupported} unsupported ({q.claims.contradicted} contradicted) · {q.claims.model_checked} of {q.claims.total} claims settled by the verifier model, the rest by word overlap. These are automated support checks, not a measure of answer accuracy.
            </p>
          </>
        )}
      </section>
    </main>
  );
}
