import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import { isValidGenerateOptions, type GenerateOptions } from "@/lib/generationSettings";

export const generateOptionsQueryKey = ["generate-options"] as const;

export async function fetchGenerateOptions(): Promise<GenerateOptions> {
  const res = await apiFetch("/generate/options");
  const data: unknown = await res.json();
  if (!isValidGenerateOptions(data)) {
    throw new Error("The server returned unexpected model settings.");
  }
  return data;
}

export function useGenerateOptions() {
  return useQuery<GenerateOptions>({
    queryKey: generateOptionsQueryKey,
    queryFn: fetchGenerateOptions,
    staleTime: 5 * 60_000,
  });
}
