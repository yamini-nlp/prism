"use client";

import { useRef, useState } from "react";
import { AlertTriangle, FileUp, Loader2, PlayCircle, RotateCcw, Trash2 } from "lucide-react";
import Badge from "@/components/ui/Badge";
import Button from "@/components/ui/Button";
import Card from "@/components/ui/Card";
import Input from "@/components/ui/Input";
import Skeleton from "@/components/ui/Skeleton";
import { ApiError } from "@/lib/api";
import { describeRowError, extractRowErrors, type QuestionSetSummary, type RowError } from "@/lib/evalRuns";
import { useDeleteQuestionSet, useQuestionSets, useRunQuestionSet, useUploadQuestionSet } from "@/lib/queries/evalRuns";
import { toast } from "@/lib/toast";

export interface QuestionSetsProps {
  evalActive: boolean;
  canRun: boolean;
  cannotRunReason?: string | null;
  onRunStarted: (jobId: string) => void;
}

const SHOWN_ERRORS = 15;

export default function QuestionSets({ evalActive, canRun, cannotRunReason, onRunStarted }: QuestionSetsProps) {
  const sets = useQuestionSets();
  const upload = useUploadQuestionSet();
  const remove = useDeleteQuestionSet();
  const run = useRunQuestionSet();
  const fileRef = useRef<HTMLInputElement>(null);
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [rowErrors, setRowErrors] = useState<RowError[]>([]);
  const [totalErrors, setTotalErrors] = useState(0);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);

  async function handleUpload() {
    setFormError(null);
    setRowErrors([]);
    if (!name.trim()) {
      setFormError("Give the question set a name.");
      return;
    }
    if (!file) {
      setFormError("Choose a .json or .csv file.");
      return;
    }
    try {
      const created = await upload.mutateAsync({ name: name.trim(), file });
      toast.success("Question set saved", `${created.name} has ${created.question_count} questions.`);
      setName("");
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
    } catch (err) {
      const rows = extractRowErrors(err);
      setRowErrors(rows);
      const details = err instanceof ApiError ? (err.details as { total_errors?: number } | null) : null;
      setTotalErrors(details?.total_errors ?? rows.length);
      setFormError(err instanceof Error ? err.message : "The question set could not be saved.");
    }
  }

  async function handleRun(item: QuestionSetSummary) {
    try {
      const started = await run.mutateAsync(item.id);
      onRunStarted(started.job_id);
      toast.info("Evaluation started", `Evaluating ${item.name}. Progress appears at the top of this page.`);
    } catch (err) {
      toast.error("Could not start evaluation", err instanceof Error ? err.message : "Please try again.");
    }
  }

  async function handleDelete(item: QuestionSetSummary) {
    try {
      await remove.mutateAsync(item.id);
      toast.success("Question set deleted", "Past runs keep their results.");
    } catch (err) {
      toast.error("Could not delete", err instanceof Error ? err.message : "Please try again.");
    } finally {
      setConfirmingId(null);
    }
  }

  const runDisabled = evalActive || run.isPending || !canRun;
  const runHint = !canRun ? cannotRunReason ?? "You cannot start evaluations." : evalActive ? "An evaluation is already running." : undefined;

  return (
    <Card className="mb-7" aria-labelledby="question-sets-title">
      <div className="mb-4">
        <h2 id="question-sets-title" className="font-display text-xl text-[var(--text-primary)]">Custom question sets</h2>
        <p className="text-xs text-[var(--text-muted)]">
          Upload your own questions and evaluate them against the shared sample corpus. JSON uses the same format as eval/dataset.json; CSV needs the columns
          question, expected_answer and expected_source, plus optional answerable and topic. Only you can see your sets.
        </p>
      </div>

      <div className="mb-5 grid gap-3 md:grid-cols-[1fr_1fr_auto] md:items-end">
        <Input label="Set name" value={name} onChange={(event) => setName(event.target.value)} maxLength={120} placeholder="e.g. Photosynthesis deep-dive" />
        <div className="flex flex-col gap-1.5">
          <label htmlFor="question-set-file" className="text-xs font-bold uppercase tracking-wider text-neutral-500">File</label>
          <input
            id="question-set-file"
            ref={fileRef}
            type="file"
            accept=".json,.csv,application/json,text/csv"
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            className="rounded-md border-[1.5px] border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-2 text-[13px] text-[var(--text-primary)]"
          />
        </div>
        <Button onClick={handleUpload} loading={upload.isPending} leftIcon={<FileUp size={14} />}>
          Validate &amp; save
        </Button>
      </div>

      {formError && (
        <div role="alert" className="mb-5 rounded-lg border border-[rgba(212,98,42,0.15)] bg-[rgba(212,98,42,0.06)] p-4">
          <div className="flex items-center gap-2 text-sm font-bold text-[var(--text-primary)]">
            <AlertTriangle size={15} color="var(--accent-orange)" /> {formError}
          </div>
          {rowErrors.length > 0 && (
            <ul className="mt-2 list-disc pl-5 text-[13px] text-[var(--text-secondary)]">
              {rowErrors.slice(0, SHOWN_ERRORS).map((entry, index) => (
                <li key={index}>{describeRowError(entry)}</li>
              ))}
            </ul>
          )}
          {totalErrors > Math.min(rowErrors.length, SHOWN_ERRORS) && (
            <p className="mt-2 text-xs text-[var(--text-muted)]">Showing {Math.min(rowErrors.length, SHOWN_ERRORS)} of {totalErrors} problems. Fix these and upload again.</p>
          )}
        </div>
      )}

      {sets.isLoading && (
        <div data-testid="sets-loading" className="flex flex-col gap-2">
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
        </div>
      )}

      {!sets.isLoading && sets.isError && (
        <div role="alert" className="flex items-start gap-3 rounded-lg border border-[rgba(212,98,42,0.15)] bg-[rgba(212,98,42,0.06)] p-4">
          <AlertTriangle size={16} color="var(--accent-orange)" className="mt-0.5 shrink-0" />
          <div className="flex-1">
            <div className="text-sm font-bold text-[var(--text-primary)]">Couldn&apos;t load your question sets</div>
            <p className="mb-3 text-[13px] text-[var(--text-secondary)]">{sets.error instanceof Error ? sets.error.message : "Please try again."}</p>
            <Button size="sm" variant="secondary" onClick={() => sets.refetch()} leftIcon={<RotateCcw size={12} />}>
              Retry
            </Button>
          </div>
        </div>
      )}

      {!sets.isLoading && !sets.isError && (sets.data ?? []).length === 0 && (
        <p data-testid="sets-empty" className="rounded-lg border border-dashed border-[var(--border-strong)] p-6 text-center text-[13px] text-[var(--text-muted)]">
          You have no custom question sets yet.
        </p>
      )}

      {!sets.isLoading && !sets.isError && (sets.data ?? []).length > 0 && (
        <ul className="flex flex-col gap-2">
          {(sets.data ?? []).map((item) => (
            <li key={item.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[var(--border)] p-3">
              <div>
                <div className="text-sm font-semibold text-[var(--text-primary)]">{item.name}</div>
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                  <Badge tone="brand">Custom</Badge>
                  <span>{item.question_count} questions</span>
                  <span>· {item.unanswerable_count} unanswerable</span>
                  <span>· {item.source_format.toUpperCase()}</span>
                  <span>· added {new Date(item.created_at).toLocaleDateString()}</span>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  disabled={runDisabled}
                  title={runHint}
                  onClick={() => handleRun(item)}
                  leftIcon={run.isPending && run.variables === item.id ? <Loader2 size={13} className="spin" /> : <PlayCircle size={13} />}
                  aria-label={`Evaluate ${item.name}`}
                >
                  Evaluate
                </Button>
                {confirmingId === item.id ? (
                  <>
                    <Button size="sm" variant="danger" loading={remove.isPending} onClick={() => handleDelete(item)} aria-label={`Confirm delete ${item.name}`}>
                      Confirm delete
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setConfirmingId(null)}>
                      Cancel
                    </Button>
                  </>
                ) : (
                  <Button size="sm" variant="secondary" onClick={() => setConfirmingId(item.id)} leftIcon={<Trash2 size={13} />} aria-label={`Delete ${item.name}`}>
                    Delete
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      {!canRun && cannotRunReason && <p className="mt-3 text-xs text-[var(--text-muted)]">{cannotRunReason}</p>}
    </Card>
  );
}