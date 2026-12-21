"use client";

import { AlertTriangle, RotateCcw } from "lucide-react";
import Badge, { type BadgeProps } from "@/components/ui/Badge";
import Button from "@/components/ui/Button";
import Card from "@/components/ui/Card";
import Skeleton from "@/components/ui/Skeleton";
import DatasetBadge from "@/components/eval/DatasetBadge";
import { useEvalRuns } from "@/lib/queries/evalRuns";
import type { EvalRunSummary } from "@/lib/evalRuns";

export const HISTORY_LIMIT = 20;

const STATUS_TONE: Record<string, NonNullable<BadgeProps["tone"]>> = {
  complete: "success",
  failed: "danger",
  running: "brand",
  pending: "brand",
  cancelled: "neutral",
};

const TRIGGER_TEXT: Record<string, string> = {
  manual: "Manual",
  scheduled: "Scheduled",
  external: "External trigger",
};

function percent(value: number | null): string {
  return value === null || value === undefined ? "—" : `${value}%`;
}

function when(run: EvalRunSummary): string {
  const stamp = run.finished_at ?? run.started_at ?? run.created_at;
  return stamp ? new Date(stamp).toLocaleString() : "—";
}

export default function EvalRunHistory({ selectedRunId, onSelectRun }: { selectedRunId: string | null; onSelectRun: (run: EvalRunSummary) => void }) {
  const runs = useEvalRuns({ limit: HISTORY_LIMIT }, { pollWhileActive: true });
  const items = runs.data?.items ?? [];

  return (
    <Card className="mb-7" aria-labelledby="eval-history-title">
      <div className="mb-4">
        <h2 id="eval-history-title" className="font-display text-xl text-[var(--text-primary)]">Run history</h2>
        <p className="text-xs text-[var(--text-muted)]">
          Every run is stored, including failed ones. Runs of the default dataset and of your own custom question sets are listed.
        </p>
      </div>

      {runs.isLoading && (
        <div data-testid="history-loading" className="flex flex-col gap-2">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-5/6" />
        </div>
      )}

      {!runs.isLoading && runs.isError && (
        <div role="alert" className="flex items-start gap-3 rounded-lg border border-[rgba(212,98,42,0.15)] bg-[rgba(212,98,42,0.06)] p-4">
          <AlertTriangle size={16} color="var(--accent-orange)" className="mt-0.5 shrink-0" />
          <div className="flex-1">
            <div className="text-sm font-bold text-[var(--text-primary)]">Couldn&apos;t load the run history</div>
            <p className="mb-3 text-[13px] text-[var(--text-secondary)]">{runs.error instanceof Error ? runs.error.message : "The stored runs could not be loaded."}</p>
            <Button size="sm" variant="secondary" onClick={() => runs.refetch()} leftIcon={<RotateCcw size={12} />}>
              Retry
            </Button>
          </div>
        </div>
      )}

      {!runs.isLoading && !runs.isError && items.length === 0 && (
        <p data-testid="history-empty" className="rounded-lg border border-dashed border-[var(--border-strong)] p-6 text-center text-[13px] text-[var(--text-muted)]">
          No evaluation runs have been stored yet.
        </p>
      )}

      {!runs.isLoading && !runs.isError && items.length > 0 && (
        <div style={{ overflowX: "auto" }}>
          <table className="w-full min-w-[760px] border-collapse text-[12.5px]">
            <caption className="sr-only">Stored evaluation runs, newest first</caption>
            <thead>
              <tr className="text-left text-[10.5px] font-semibold uppercase tracking-wide text-[var(--text-muted)]">
                <th scope="col" className="px-3 py-2">When</th>
                <th scope="col" className="px-3 py-2">Question set</th>
                <th scope="col" className="px-3 py-2">Trigger</th>
                <th scope="col" className="px-3 py-2">Status</th>
                <th scope="col" className="px-3 py-2">Recall@5</th>
                <th scope="col" className="px-3 py-2">Groundedness</th>
                <th scope="col" className="px-3 py-2"><span className="sr-only">Report</span></th>
              </tr>
            </thead>
            <tbody>
              {items.map((run) => (
                <tr key={run.id} className="border-t border-[var(--border)] align-top" aria-current={run.id === selectedRunId || undefined}>
                  <td className="px-3 py-2.5 text-[var(--text-secondary)]">{when(run)}</td>
                  <td className="px-3 py-2.5"><DatasetBadge dataset={run.dataset} /></td>
                  <td className="px-3 py-2.5 text-[var(--text-secondary)]">{TRIGGER_TEXT[run.trigger] ?? run.trigger}</td>
                  <td className="px-3 py-2.5">
                    <Badge tone={STATUS_TONE[run.status] ?? "neutral"}>{run.status}</Badge>
                    {run.status === "failed" && run.error && <div className="mt-1 max-w-[260px] text-[11.5px] text-[var(--text-muted)]">{run.error}</div>}
                  </td>
                  <td className="px-3 py-2.5 text-[var(--text-secondary)]">{percent(run.recall_at_5)}</td>
                  <td className="px-3 py-2.5 text-[var(--text-secondary)]">{percent(run.groundedness)}</td>
                  <td className="px-3 py-2.5 text-right">
                    {run.status === "complete" && (
                      <Button size="sm" variant="ghost" onClick={() => onSelectRun(run)} aria-label={`View report for run from ${when(run)}`}>
                        {run.id === selectedRunId ? "Viewing" : "View report"}
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}