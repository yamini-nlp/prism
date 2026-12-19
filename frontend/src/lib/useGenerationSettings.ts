"use client";

import { useCallback, useEffect, useState } from "react";
import { getCurrentUser } from "@/lib/auth";
import { useGenerateOptions } from "@/lib/queries/generateOptions";
import {
  loadGenerationSettings,
  saveGenerationSettings,
  type GenerateOptions,
  type GenerationSettings,
} from "@/lib/generationSettings";

export type GenerationSettingsStatus = "loading" | "error" | "ready";

export interface UseGenerationSettingsResult {
  status: GenerationSettingsStatus;
  options: GenerateOptions | undefined;
  settings: GenerationSettings | null;
  error: Error | null;
  isRefetching: boolean;
  refetch: () => void;
  save: (next: GenerationSettings) => GenerationSettings;
}

export function useGenerationSettings(): UseGenerationSettingsResult {
  const query = useGenerateOptions();
  const options = query.data;
  const [settings, setSettings] = useState<GenerationSettings | null>(null);

  useEffect(() => {
    if (!options) return;
    setSettings(loadGenerationSettings(getCurrentUser()?.id, options));
  }, [options]);

  const save = useCallback(
    (next: GenerationSettings) => {
      if (!options) throw new Error("Model settings are not loaded yet.");
      const saved = saveGenerationSettings(getCurrentUser()?.id, next, options);
      setSettings(saved);
      return saved;
    },
    [options],
  );

  const status: GenerationSettingsStatus = query.isError && !options ? "error" : options && settings ? "ready" : "loading";

  return {
    status,
    options,
    settings,
    error: query.error instanceof Error ? query.error : null,
    isRefetching: query.isRefetching,
    refetch: () => {
      void query.refetch();
    },
    save,
  };
}