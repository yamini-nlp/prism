import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  deleteQuestionSet,
  fetchEvalRunReport,
  fetchEvalRuns,
  fetchQuestionSets,
  runQuestionSet,
  uploadQuestionSet,
  type EvalRunList,
  type EvalRunListParams,
  type EvalRunReport,
  type QuestionSetSummary,
  type StartedQuestionSetRun,
} from "@/lib/evalRuns";
import { evalReportQueryKey, evalStatusQueryKey } from "@/lib/queries/generations";

export const evalRunsQueryKey = ["eval-runs"] as const;
export const questionSetsQueryKey = ["question-sets"] as const;

const ACTIVE_STATUSES = new Set(["pending", "running"]);

export function useEvalRuns(params: EvalRunListParams, options: { pollWhileActive?: boolean } = {}) {
  return useQuery<EvalRunList>({
    queryKey: [...evalRunsQueryKey, params],
    queryFn: () => fetchEvalRuns(params),
    staleTime: 10_000,
    refetchInterval: options.pollWhileActive
      ? (query) => (query.state.data?.items.some((run) => ACTIVE_STATUSES.has(run.status)) ? 4000 : false)
      : false,
  });
}

export function useEvalRunReport(runId: string | null) {
  return useQuery<EvalRunReport>({
    queryKey: [...evalRunsQueryKey, "report", runId],
    queryFn: () => fetchEvalRunReport(runId as string),
    enabled: runId !== null,
    staleTime: 60_000,
  });
}

export function useQuestionSets() {
  return useQuery<QuestionSetSummary[]>({
    queryKey: questionSetsQueryKey,
    queryFn: fetchQuestionSets,
    staleTime: 10_000,
  });
}

export function useUploadQuestionSet() {
  const queryClient = useQueryClient();
  return useMutation<QuestionSetSummary, Error, { name: string; file: File }>({
    mutationFn: ({ name, file }) => uploadQuestionSet(name, file),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: questionSetsQueryKey });
    },
  });
}

export function useDeleteQuestionSet() {
  const queryClient = useQueryClient();
  return useMutation<{ status: string; id: string }, Error, string>({
    mutationFn: (setId) => deleteQuestionSet(setId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: questionSetsQueryKey });
      queryClient.invalidateQueries({ queryKey: evalRunsQueryKey });
    },
  });
}

export function useRunQuestionSet() {
  const queryClient = useQueryClient();
  return useMutation<StartedQuestionSetRun, Error, string>({
    mutationFn: (setId) => runQuestionSet(setId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: evalStatusQueryKey });
      queryClient.invalidateQueries({ queryKey: evalRunsQueryKey });
      queryClient.invalidateQueries({ queryKey: evalReportQueryKey });
    },
  });
}