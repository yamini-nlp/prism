"use client";

import { useState } from "react";
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { AlertTriangle, RotateCcw } from "lucide-react";
import Card from "@/components/ui/Card";
import Button from "@/components/ui/Button";
import Skeleton from "@/components/ui/Skeleton";
import { useEvalRuns, useQuestionSets } from "@/lib/queries/evalRuns";
import type { EvalRunSummary } from "@/lib/evalRuns";

export const TREND_RUN_LIMIT = 60;

export interface TrendPoint {
  runId: string;
  label: string;
  recall1: number | null;
  recall3: number | null;
  recall5: number | null;
  groundedness: number | null;
}

export function buildTrendPoints(runs: EvalRunSummary[]): TrendPoint[] {
  return runs
    .filter((run) => run.status === "complete")
    .map((run) => ({ run, stamp: run.finished_at ?? run.created_at ?? "" }))
    .sort((a, b) => a.stamp.localeCompare(b.stamp))
    .map(({ run, stamp }) => ({
      runId: run.id,
      label: stamp ? new Date(stamp).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : run.id.slice(0, 8),
      recall1: run.recall_at_1,
      recall3: run.recall_at_3,
      recall5: run.recall_at_5,
      groundedness: run.groundedness,
    }));
}

function chartSummary(name: string, points: TrendPoint[], pick: (p: TrendPoint) => number | null): string {
  const last = [...points].reverse().map(pick).find((value) => value !== null);
  return `${name} across ${points.length} completed run${points.length === 1 ? "" : "s"}${last !== undefined && last !== null ? `, latest ${last}%` : ""}`;
}

function TrendChart({ title, points, lines, summary }: { title: string; points: TrendPoint[]; lines: { key: keyof TrendPoint; name: string; color: string }[]; summary: string }) {
  return (
    <div>
      <div className="mb-2 text-[13px] font-semibold text-[var(--text-primary)]">{title}</div>
      <div role="img" aria-label={summary} style={{ width: "100%", height: 220 }}>
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
            <CartesianGrid stroke="rgba(0,0,0,0.06)" vertical={false} />
            <XAxis dataKey="label" tick={{ fontSize: 11, fill: "var(--text-muted)" }} axisLine={false} tickLine={false} minTickGap={24} />
            <YAxis domain={[0, 100]} tick={{ fontSize: 11, fill: "var(--text-muted)" }} axisLine={false} tickLine={false} width={34} />
            <Tooltip formatter={(value) => (typeof value === "number" ? `${value}%` : "no data")} />
            {lines.length > 1 && <Legend wrapperStyle={{ fontSize: 12 }} />}
            {lines.map((line) => (
              <Line key={line.key} type="monotone" dataKey={line.key} name={line.name} stroke={line.color} strokeWidth={2} dot={{ r: 3 }} connectNulls={false} isAnimationActive={false} />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

export default function EvalTrends() {
  const [selection, setSelection] = useState<string>("default");
  const sets = useQuestionSets();
  const runs = useEvalRuns(
    selection === "default" ? { dataset: "default", status: "complete", limit: TREND_RUN_LIMIT } : { questionSetId: selection, status: "complete", limit: TREND_RUN_LIMIT }
  );
  const points = buildTrendPoints(runs.data?.items ?? []);

  return (
    <Card className="mb-7" aria-labelledby="eval-trends-title">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="eval-trends-title" className="font-display text-xl text-[var(--text-primary)]">Trends</h2>
          <p className="text-xs text-[var(--text-muted)]">Built from stored evaluation runs of one question set at a time. Failed runs are not plotted.</p>
        </div>
        <label className="flex items-center gap-2 text-xs font-semibold text-[var(--text-muted)]">
          Question set
          <select
            value={selection}
            onChange={(event) => setSelection(event.target.value)}
            className="rounded-md border border-[var(--border-strong)] bg-[var(--bg-surface)] px-2 py-1.5 text-[13px] text-[var(--text-primary)]"
          >
            <option value="default">Default dataset</option>
            {(sets.data ?? []).map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </label>
      </div>

      {runs.isLoading && (
        <div data-testid="trends-loading" className="grid gap-4 md:grid-cols-2">
          <Skeleton className="h-[220px] w-full" />
          <Skeleton className="h-[220px] w-full" />
        </div>
      )}

      {!runs.isLoading && runs.isError && (
        <div role="alert" className="flex items-start gap-3 rounded-lg border border-[rgba(212,98,42,0.15)] bg-[rgba(212,98,42,0.06)] p-4">
          <AlertTriangle size={16} color="var(--accent-orange)" className="mt-0.5 shrink-0" />
          <div className="flex-1">
            <div className="text-sm font-bold text-[var(--text-primary)]">Couldn&apos;t load the trend data</div>
            <p className="mb-3 text-[13px] text-[var(--text-secondary)]">{runs.error instanceof Error ? runs.error.message : "The stored runs could not be loaded."}</p>
            <Button size="sm" variant="secondary" onClick={() => runs.refetch()} leftIcon={<RotateCcw size={12} />}>
              Retry
            </Button>
          </div>
        </div>
      )}

      {!runs.isLoading && !runs.isError && points.length === 0 && (
        <p data-testid="trends-empty" className="rounded-lg border border-dashed border-[var(--border-strong)] p-6 text-center text-[13px] text-[var(--text-muted)]">
          No completed runs for this question set yet. Trends appear after the first evaluation finishes.
        </p>
      )}

      {!runs.isLoading && !runs.isError && points.length > 0 && (
        <div className="grid gap-6 md:grid-cols-2" data-testid="trends-charts">
          <TrendChart
            title="Recall"
            points={points}
            summary={chartSummary("Recall@1, Recall@3 and Recall@5", points, (p) => p.recall5)}
            lines={[
              { key: "recall1", name: "Recall@1", color: "#94a3b8" },
              { key: "recall3", name: "Recall@3", color: "#818cf8" },
              { key: "recall5", name: "Recall@5", color: "#5b5ef4" },
            ]}
          />
          <TrendChart
            title="Groundedness"
            points={points}
            summary={chartSummary("Groundedness", points, (p) => p.groundedness)}
            lines={[{ key: "groundedness", name: "Groundedness", color: "#16a34a" }]}
          />
        </div>
      )}
    </Card>
  );
}