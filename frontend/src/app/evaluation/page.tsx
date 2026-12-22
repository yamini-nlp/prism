"use client";

import { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Components } from "react-markdown";
import { useQueryClient } from "@tanstack/react-query";
import { S, C } from "@/lib/styles";
import Skeleton from "@/components/ui/Skeleton";
import { ApiError, type EvalRatio, type EvalStatusResponse } from "@/lib/api";
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip } from "recharts";
import { evalReportQueryKey, evalStatusQueryKey, useEvalReport, useEvalStatus, useRunEvalReport } from "@/lib/queries/generations";
import { toast } from "@/lib/toast";
import EvalTrends from "@/components/eval/EvalTrends";
import EvalRunHistory from "@/components/eval/EvalRunHistory";
import QuestionSets from "@/components/eval/QuestionSets";
import DatasetBadge, { datasetText } from "@/components/eval/DatasetBadge";
import { evalRunsQueryKey, useEvalRunReport } from "@/lib/queries/evalRuns";
import type { EvalRunReport, EvalRunSummary } from "@/lib/evalRuns";
import { getCurrentUser } from "@/lib/auth";
import { loadNotificationPrefs } from "@/lib/preferences";
import {
  RefreshCw, Target, CheckCircle2, Hash, TrendingUp,
  PlayCircle, Loader2, AlertTriangle, RotateCcw, ShieldAlert, Gauge,
} from "lucide-react";

const markdownComponents: Components = {
  h1: ({ children }) => (
    <h1 style={{ fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 24, color: C.text, marginTop: 6, marginBottom: 14 }}>
      {children}
    </h1>
  ),
  h2: ({ children }) => (
    <h2 style={{ fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 19, color: C.text, marginTop: 26, marginBottom: 12, paddingTop: 16, borderTop: `1px solid ${C.border}` }}>
      {children}
    </h2>
  ),
  h3: ({ children }) => (
    <h3 style={{ fontSize: 15, fontWeight: 700, color: C.text, marginTop: 18, marginBottom: 8 }}>{children}</h3>
  ),
  p: ({ children }) => (
    <p style={{ fontSize: 13.5, color: C.textSec, lineHeight: 1.7, marginBottom: 10 }}>{children}</p>
  ),
  ul: ({ children }) => (
    <ul style={{ margin: "6px 0 16px", paddingLeft: 20, display: "flex", flexDirection: "column", gap: 6 }}>{children}</ul>
  ),
  li: ({ children }) => (
    <li style={{ fontSize: 13.5, color: C.textSec, lineHeight: 1.6 }}>{children}</li>
  ),
  strong: ({ children }) => <strong style={{ color: C.text, fontWeight: 700 }}>{children}</strong>,
  a: ({ children, href }) => (
    <a href={href} target="_blank" rel="noopener noreferrer" style={{ color: C.accent, fontWeight: 600, textDecoration: "underline" }}>
      {children}
    </a>
  ),
  hr: () => <div style={{ ...S.divider, margin: "18px 0" }} />,
  code: ({ children }) => (
    <code style={{ fontFamily: "'JetBrains Mono', monospace", fontSize: 12, background: "rgba(0,0,0,0.05)", padding: "2px 6px", borderRadius: 5, color: C.text }}>
      {children}
    </code>
  ),
  table: ({ children }) => (
    <div style={{ overflowX: "auto", border: `1px solid ${C.border}`, borderRadius: 12, marginBottom: 18 }}>
      <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5, minWidth: 640 }}>{children}</table>
    </div>
  ),
  thead: ({ children }) => <thead style={{ position: "sticky", top: 0, background: C.surface, zIndex: 1 }}>{children}</thead>,
  th: ({ children }) => (
    <th style={{ textAlign: "left", padding: "10px 14px", borderBottom: `1px solid ${C.border}`, color: C.textMuted, fontWeight: 600, fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.04em", whiteSpace: "nowrap" }}>
      {children}
    </th>
  ),
  td: ({ children }) => (
    <td style={{ padding: "10px 14px", borderBottom: "1px solid rgba(0,0,0,0.06)", color: C.textSec, verticalAlign: "top" }}>
      {children}
    </td>
  ),
  tr: ({ children }) => <tr>{children}</tr>,
};

interface EvalAccessInfo {
  can_run: boolean;
  reason: string | null;
}

const ACCESS_REASONS: Record<string, string> = {
  not_authorized: "Your account is not approved to start evaluations. Ask the Prism administrator for access.",
  per_user_hourly: "You have reached your hourly limit for starting evaluations.",
  daily_cap: "The daily limit for evaluation runs has been reached.",
};

function ratioValue(r: EvalRatio | null | undefined) {
  return r ? `${r.pct}%` : "—";
}

function ratioSub(r: EvalRatio | null | undefined, unit: string) {
  return r ? `${r.count}/${r.total} ${unit} · CI ${r.ci_low}%–${r.ci_high}%` : "no data";
}

export default function EvaluationPage() {
  const queryClient = useQueryClient();
  const { data, isLoading, isRefetching, isError, error, refetch } = useEvalReport();
  const statusQuery = useEvalStatus();
  const runMutation = useRunEvalReport();
  const [startedJobId, setStartedJobId] = useState<string | null>(null);
  const [selectedRun, setSelectedRun] = useState<EvalRunSummary | null>(null);
  const handledJobRef = useRef<string | null>(null);
  const startedKindRef = useRef<"default" | "custom">("default");
  const selectedReport = useEvalRunReport(selectedRun?.id ?? null);
  const access = (statusQuery.data as (EvalStatusResponse & { access?: EvalAccessInfo }) | undefined)?.access;

  const job = statusQuery.data?.job ?? null;
  const jobActive = job !== null && (job.status === "pending" || job.status === "processing");
  const isRunning = runMutation.isPending || jobActive;
  const progress = job?.progress ?? null;
  const progressPct = progress && progress.total > 0 ? Math.round((progress.completed / progress.total) * 100) : 0;

  const metrics = data?.metrics ?? null;
  const loading = isLoading || isRefetching;
  const isNotFound = isError && error instanceof ApiError && error.status === 404;
  const errorMessage = isError && !isNotFound ? (error instanceof Error ? error.message : "The evaluation report could not be loaded.") : null;
  const failedJob = job !== null && job.status === "failed" ? job : null;

  useEffect(() => {
    if (!job || job.job_id !== startedJobId || handledJobRef.current === job.job_id) return;
    if (job.status === "complete") {
      handledJobRef.current = job.job_id;
      if (loadNotificationPrefs(getCurrentUser()?.id).evaluationComplete) {
        if (startedKindRef.current === "custom") {
          toast.success("Evaluation complete", "The results are in the run history below.");
        } else {
          toast.success("Evaluation complete", "The report has been regenerated with fresh results.");
        }
      }
      queryClient.invalidateQueries({ queryKey: evalReportQueryKey });
      queryClient.invalidateQueries({ queryKey: evalRunsQueryKey });
    } else if (job.status === "failed") {
      handledJobRef.current = job.job_id;
      queryClient.invalidateQueries({ queryKey: evalRunsQueryKey });
      toast.error("Evaluation failed", job.error || "The evaluation run did not complete successfully.");
    } else if (job.status === "cancelled") {
      handledJobRef.current = job.job_id;
      queryClient.invalidateQueries({ queryKey: evalRunsQueryKey });
      toast.info("Evaluation cancelled");
    }
  }, [job, startedJobId, queryClient]);

  useEffect(() => {
    if (job && job.status === "complete" && startedJobId === null) {
      queryClient.invalidateQueries({ queryKey: evalReportQueryKey });
      queryClient.invalidateQueries({ queryKey: evalRunsQueryKey });
    }
  }, [job?.job_id, job?.status]);

  async function handleRerun() {
    try {
      const res = await runMutation.mutateAsync();
      startedKindRef.current = "default";
      setStartedJobId(res.job_id);
      await queryClient.invalidateQueries({ queryKey: evalStatusQueryKey });
      toast.info("Evaluation started", "This ingests the sample dataset and runs the full harness. It can take several minutes.");
    } catch (err) {
      toast.error("Could not start evaluation", err instanceof Error ? err.message : "Please try again.");
    }
  }

  function handleCustomRunStarted(jobId: string) {
    startedKindRef.current = "custom";
    setStartedJobId(jobId);
    queryClient.invalidateQueries({ queryKey: evalStatusQueryKey });
  }

  const reportDataset = (data as EvalRunReport | undefined)?.dataset;
  const selectedErrorMessage = selectedReport.isError ? (selectedReport.error instanceof Error ? selectedReport.error.message : "The report could not be loaded.") : null;

  const statCards = [
    { label: "Recall@1", value: ratioValue(metrics?.recall_at_1), sub: ratioSub(metrics?.recall_at_1, "questions"), icon: Target },
    { label: "Recall@5", value: ratioValue(metrics?.recall_at_5), sub: ratioSub(metrics?.recall_at_5, "questions"), icon: Target },
    { label: "Mean MRR", value: metrics?.mrr != null ? metrics.mrr.toFixed(3) : "—", sub: "reciprocal rank", icon: TrendingUp },
    { label: "Answer Accuracy", value: ratioValue(metrics?.answer_accuracy), sub: ratioSub(metrics?.answer_accuracy, "answers"), icon: CheckCircle2 },
    { label: "Groundedness", value: ratioValue(metrics?.groundedness), sub: ratioSub(metrics?.groundedness, "claims"), icon: CheckCircle2 },
    { label: "Hallucination Rate", value: ratioValue(metrics?.hallucination_rate), sub: ratioSub(metrics?.hallucination_rate, "answers"), icon: ShieldAlert },
    { label: "Abstention Accuracy", value: ratioValue(metrics?.abstention_accuracy), sub: ratioSub(metrics?.abstention_accuracy, "unanswerable"), icon: Hash },
    {
      label: "Mean Confidence",
      value: metrics?.confidence.mean != null ? `${metrics.confidence.mean}%` : "—",
      sub: metrics?.confidence.when_correct != null
        ? `correct ${metrics.confidence.when_correct}% · other ${metrics.confidence.when_not_correct ?? "—"}%`
        : "no data",
      icon: Gauge,
    },
  ];

  const chartData = metrics
    ? [
        { name: "Recall@1", value: metrics.recall_at_1?.pct ?? 0 },
        { name: "Recall@3", value: metrics.recall_at_3?.pct ?? 0 },
        { name: "Recall@5", value: metrics.recall_at_5?.pct ?? 0 },
        { name: "Accuracy", value: metrics.answer_accuracy?.pct ?? 0 },
        { name: "Grounded", value: metrics.groundedness?.pct ?? 0 },
        { name: "Halluc.", value: metrics.hallucination_rate?.pct ?? 0 },
        { name: "Abstain", value: metrics.abstention_accuracy?.pct ?? 0 },
      ]
    : [];

  return (
    <main style={{ flex: 1, padding: "38px 46px", overflowY: "auto", background: C.bg }}>
      <style>{`
        .pr-eval-header { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin-bottom:24px; flex-wrap:wrap; }
        .pr-eval-actions { display:flex; gap:10px; margin-top:8px; flex-wrap:wrap; }
        .pr-eval-stats { display:grid; grid-template-columns:repeat(4,1fr); gap:16px; margin-bottom:28px; }
        @media (max-width: 900px) {
          .pr-eval-stats { grid-template-columns:repeat(2,1fr); }
        }
        @media (max-width: 560px) {
          .pr-eval-header { flex-direction:column; }
          .pr-eval-actions { width:100%; }
          .pr-eval-actions > button { flex:1; justify-content:center; }
          .pr-eval-stats { grid-template-columns:1fr; }
        }
      `}</style>

      <motion.div initial={{ opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.4 }}>

        <div className="pr-eval-header">
          <div>
            <span style={{ ...S.tagIndigo, marginBottom: 12, display: "inline-block" }}>Evaluation</span>
            <h1 style={{ ...S.heading, fontSize: 38, marginTop: 10, marginBottom: 6 }}>System Evaluation</h1>
            <p style={{ color: C.textSec, fontSize: 15 }}>
              Results from the backend evaluation harness{data?.generated_at ? ` · generated ${new Date(data.generated_at).toLocaleString()}` : ""}{data ? ` · ${datasetText(reportDataset)}` : ""}.
            </p>
          </div>
          <div className="pr-eval-actions">
            <motion.button whileHover={{ scale: 1.04 }} whileTap={{ scale: 0.95 }}
              onClick={() => refetch()} disabled={loading || isRunning}
              style={{ ...S.btnSecondary, display: "flex", alignItems: "center", gap: 6 }}>
              <RefreshCw size={13} style={{ animation: loading ? "spin 0.7s linear infinite" : "none" }} />
              Reload Report
            </motion.button>
            <motion.button whileHover={{ scale: isRunning ? 1 : 1.04 }} whileTap={{ scale: isRunning ? 1 : 0.95 }}
              onClick={handleRerun} disabled={isRunning}
              style={isRunning ? S.btnPrimaryDisabled : { ...S.btnPrimary, display: "flex", alignItems: "center", gap: 6 }}>
              {isRunning ? (
                <>
                  <Loader2 size={13} style={{ animation: "spin 0.7s linear infinite" }} />
                  Running evaluation…
                </>
              ) : (
                <>
                  <PlayCircle size={13} />
                  Re-run Evaluation
                </>
              )}
            </motion.button>
          </div>
        </div>

        {isRunning && (
          <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "18px 20px", borderRadius: 12, background: "rgba(91,94,244,0.06)", border: "1px solid rgba(91,94,244,0.15)", marginBottom: 28 }}>
            <Loader2 size={16} color={C.accent} style={{ animation: "spin 0.7s linear infinite" }} />
            <div style={{ flex: 1 }}>
            <p style={{ fontSize: 13.5, color: C.textSec }}>
              {statusQuery.isError
                ? "The server is not responding. It may be asleep or restarting. Still trying…"
                : `Evaluation ${job?.status === "processing" && progress ? `in progress — ${progress.completed} of ${progress.total} questions` : "is starting"}. The report below will refresh automatically once it finishes.`}
            </p>
            <div style={{ height: 6, borderRadius: 99, background: C.border, overflow: "hidden", marginTop: 10 }} role="progressbar" aria-valuenow={progressPct} aria-valuemin={0} aria-valuemax={100}>
              <div style={{ height: "100%", width: `${progressPct}%`, background: C.accent, transition: "width 0.4s ease" }} />
            </div>
            </div>
          </div>
        )}

        {failedJob && !isRunning && (
          <div style={{ display: "flex", alignItems: "flex-start", gap: 10, padding: "18px 20px", borderRadius: 12, background: "rgba(212,98,42,0.06)", border: "1px solid rgba(212,98,42,0.15)", marginBottom: 28 }}>
            <AlertTriangle size={16} color={C.orange} style={{ marginTop: 1, flexShrink: 0 }} />
            <div style={{ flex: 1 }}>
              <div style={{ fontSize: 14, fontWeight: 700, color: C.text, marginBottom: 4 }}>The last evaluation run failed</div>
              <p style={{ fontSize: 13.5, color: C.textSec, marginBottom: 12 }}>{failedJob.error || "The evaluation run did not complete."}</p>
              <button
                onClick={handleRerun}
                style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 700, color: C.orange, background: "rgba(212,98,42,0.1)", border: "none", borderRadius: 8, padding: "7px 13px", cursor: "pointer", fontFamily: "inherit" }}
              >
                <RotateCcw size={12} /> Retry evaluation
              </button>
            </div>
          </div>
        )}

        {loading && (
          <>
            <div className="pr-eval-stats">
              {[0, 1, 2, 3].map(i => (
                <div key={i} style={{ ...S.card, padding: 22 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
                    <Skeleton className="h-3 w-20" />
                    <Skeleton className="h-3.5 w-3.5 rounded-full" />
                  </div>
                  <Skeleton className="mb-2 h-8 w-16" />
                  <Skeleton className="h-3 w-24" />
                </div>
              ))}
            </div>
            <div style={{ ...S.card, padding: 26 }}>
              <Skeleton className="mb-3 h-5 w-40" />
              <Skeleton className="mb-6 h-3 w-72" />
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <Skeleton className="h-4 w-full" />
                <Skeleton className="h-4 w-full" />
                <Skeleton className="h-4 w-5/6" />
                <Skeleton className="h-4 w-full" />
                <Skeleton className="h-4 w-3/4" />
              </div>
            </div>
          </>
        )}

        {!loading && isNotFound && !isRunning && (
          <div style={{ textAlign: "center", padding: "70px 24px", ...S.card }}>
            <div style={{ width: 52, height: 52, borderRadius: 14, background: C.surface, border: `1px solid ${C.border}`, display: "flex", alignItems: "center", justifyContent: "center", margin: "0 auto 16px" }}>
              <Target size={22} color={C.textMuted} />
            </div>
            <div style={{ fontSize: 17, fontWeight: 700, color: C.text, marginBottom: 6 }}>No evaluation report yet</div>
            <p style={{ fontSize: 13.5, color: C.textMuted, maxWidth: 380, margin: "0 auto 20px" }}>
              This benchmark hasn't been run in this environment yet. Run it once to generate retrieval, answer accuracy, groundedness, hallucination, abstention, and confidence metrics against the bundled sample dataset.
            </p>
            <motion.button whileHover={{ scale: isRunning ? 1 : 1.04 }} whileTap={{ scale: isRunning ? 1 : 0.95 }}
              onClick={handleRerun} disabled={isRunning}
              style={isRunning ? S.btnPrimaryDisabled : { ...S.btnPrimary, margin: "0 auto", display: "inline-flex" }}>
              <PlayCircle size={13} />
              Run Evaluation
            </motion.button>
          </div>
        )}

        {!loading && isNotFound && isRunning && (
          <div style={{ display: "flex", alignItems: "flex-start", gap: 10, padding: "18px 20px", borderRadius: 12, background: "rgba(212,98,42,0.06)", border: "1px solid rgba(212,98,42,0.15)", marginBottom: 28 }}>
            <AlertTriangle size={16} color={C.orange} style={{ marginTop: 1, flexShrink: 0 }} />
            <div style={{ flex: 1 }}>
              <p style={{ fontSize: 13.5, color: C.textSec }}>
                No report exists yet, but a run is currently in progress above. This card will be replaced with results as soon as it finishes.
              </p>
            </div>
          </div>
        )}

        {!loading && errorMessage && (
          <div style={{ display: "flex", alignItems: "flex-start", gap: 10, padding: "18px 20px", borderRadius: 12, background: "rgba(212,98,42,0.06)", border: "1px solid rgba(212,98,42,0.15)", marginBottom: 28 }}>
            <AlertTriangle size={16} color={C.orange} style={{ marginTop: 1, flexShrink: 0 }} />
            <div style={{ flex: 1 }}>
              <div style={{ fontSize: 14, fontWeight: 700, color: C.text, marginBottom: 4 }}>Couldn&apos;t load the evaluation report</div>
              <p style={{ fontSize: 13.5, color: C.textSec, marginBottom: 12 }}>{errorMessage}</p>
              <button
                onClick={() => refetch()}
                disabled={loading || isRunning}
                style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 700, color: C.orange, background: "rgba(212,98,42,0.1)", border: "none", borderRadius: 8, padding: "7px 13px", cursor: "pointer", fontFamily: "inherit" }}
              >
                <RotateCcw size={12} /> Retry
              </button>
            </div>
          </div>
        )}

        {!loading && !errorMessage && data && metrics && (
          <>
            <div className="pr-eval-stats">
              {statCards.map((m, i) => (
                <motion.div key={m.label} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.07 }}
                  style={{ ...S.card, padding: 22 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
                    <div style={{ fontSize: 11, color: C.textMuted, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em" }}>{m.label}</div>
                    <m.icon size={13} color={C.textMuted} />
                  </div>
                  <div style={{ fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 32, color: C.text, letterSpacing: "-0.02em", marginBottom: 5 }}>
                    {m.value}
                  </div>
                  <div style={{ fontSize: 11, color: C.textMuted }}>{m.sub}</div>
                </motion.div>
              ))}
            </div>

            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.2 }}
              style={{ ...S.card, padding: 26, marginBottom: 28 }}>
              <div style={{ fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 20, color: C.text, marginBottom: 3 }}>Metric Overview</div>
              <div style={{ fontSize: 12, color: C.textMuted, marginBottom: 16 }}>
                {metrics ? `${metrics.questions_evaluated} of ${metrics.questions_total} questions evaluated${metrics.questions_failed ? ` · ${metrics.questions_failed} failed` : ""}` : ""}
              </div>
              <div style={{ width: "100%", height: 240 }}>
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
                    <CartesianGrid stroke="rgba(0,0,0,0.06)" vertical={false} />
                    <XAxis dataKey="name" tick={{ fontSize: 11, fill: C.textMuted }} axisLine={false} tickLine={false} />
                    <YAxis domain={[0, 100]} tick={{ fontSize: 11, fill: C.textMuted }} axisLine={false} tickLine={false} width={34} />
                    <Tooltip formatter={(v) => `${v}%`} />
                    <Bar dataKey="value" fill="#5b5ef4" radius={[6, 6, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </motion.div>

            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.28 }}
              style={{ ...S.card, padding: 26 }}>
              <div style={{ marginBottom: 18 }}>
                <div style={{ fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 20, color: C.text, marginBottom: 3 }}>Full Report</div>
                <div style={{ fontSize: 12, color: C.textMuted }}>Generated by the backend evaluation harness from the latest completed run</div>
              </div>
              <div style={{ maxWidth: "100%", overflowX: "hidden" }}>
                <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
                  {data.content}
                </ReactMarkdown>
              </div>
            </motion.div>
          </>
        )}

        {selectedRun && (
          <div style={{ ...S.card, padding: 26, marginBottom: 28 }} aria-live="polite">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap", marginBottom: 18 }}>
              <div>
                <div style={{ fontFamily: "'DM Serif Display',Georgia,serif", fontSize: 20, color: C.text, marginBottom: 6 }}>Selected run report</div>
                <DatasetBadge dataset={selectedRun.dataset} />
              </div>
              <button
                onClick={() => setSelectedRun(null)}
                style={{ ...S.btnSecondary, padding: "7px 14px", fontSize: 12.5 }}
              >
                Close report
              </button>
            </div>
            {selectedReport.isLoading && (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                <Skeleton className="h-4 w-full" />
                <Skeleton className="h-4 w-5/6" />
                <Skeleton className="h-4 w-3/4" />
              </div>
            )}
            {selectedErrorMessage && (
              <div role="alert" style={{ fontSize: 13.5, color: C.textSec }}>
                {selectedErrorMessage}{" "}
                <button onClick={() => selectedReport.refetch()} style={{ color: C.accent, fontWeight: 700, background: "none", border: "none", cursor: "pointer", fontFamily: "inherit" }}>
                  Retry
                </button>
              </div>
            )}
            {selectedReport.data && (
              <div style={{ maxWidth: "100%", overflowX: "hidden" }}>
                <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
                  {selectedReport.data.content}
                </ReactMarkdown>
              </div>
            )}
          </div>
        )}

        <EvalTrends />

        <EvalRunHistory selectedRunId={selectedRun?.id ?? null} onSelectRun={setSelectedRun} />

        <QuestionSets
          evalActive={isRunning}
          canRun={access ? access.can_run || access.reason === null : true}
          cannotRunReason={access && !access.can_run && access.reason ? ACCESS_REASONS[access.reason] ?? "You cannot start evaluations right now." : null}
          onRunStarted={handleCustomRunStarted}
        />

      </motion.div>
    </main>
  );
}