import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  streamGenerate,
  fetchEvalReport,
  fetchEvalStatus,
  runEvalReport,
  fetchGenerations,
  type GenerateRequestBody,
  type EvalReportResponse,
  type EvalStatusResponse,
  type PersistedGeneration,
  type UploadJobResponse,
} from "@/lib/api";

export interface GenerateVariables extends GenerateRequestBody {
  onEvent: (event: string, data: any) => void;
  signal?: AbortSignal;
}

export const generationsQueryKey = ["generations"] as const;

export const GENERATIONS_PAGE_LIMIT = 100;

export function useGenerate() {
  const queryClient = useQueryClient();
  return useMutation<void, Error, GenerateVariables>({
    mutationFn: ({ onEvent, signal, ...body }) => streamGenerate(body, onEvent, signal),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: generationsQueryKey });
    },
  });
}

export function useGenerations() {
  return useQuery<PersistedGeneration[]>({
    queryKey: generationsQueryKey,
    queryFn: () => fetchGenerations({ limit: GENERATIONS_PAGE_LIMIT }),
    staleTime: 0,
    refetchOnMount: "always",
  });
}

export const evalReportQueryKey = ["eval-report"] as const;

export function useEvalReport(options?: { refetchInterval?: number | false; refetchIntervalInBackground?: boolean }) {
  return useQuery<EvalReportResponse>({
    queryKey: evalReportQueryKey,
    queryFn: fetchEvalReport,
    staleTime: 15_000,
    refetchInterval: options?.refetchInterval,
    refetchIntervalInBackground: options?.refetchIntervalInBackground,
  });
}

export function useRunEvalReport() {
  return useMutation<UploadJobResponse, Error, void>({
    mutationFn: () => runEvalReport(),
  });
}

export const evalStatusQueryKey = ["eval-status"] as const;

export function useEvalStatus() {
  return useQuery<EvalStatusResponse>({
    queryKey: evalStatusQueryKey,
    queryFn: fetchEvalStatus,
    refetchInterval: (query) => {
      const status = query.state.data?.job?.status;
      return status === "pending" || status === "processing" ? 2000 : false;
    },
    refetchOnWindowFocus: false,
  });
}
