export interface ModelOption {
  id: string;
  label: string;
}

export interface TopKLimits {
  min: number;
  max: number;
  default: number;
}

export interface GenerateOptions {
  models: ModelOption[];
  default_model: string;
  top_k: TopKLimits;
}

export interface GenerationSettings {
  model: string;
  topK: number;
}

const GENERATION_SETTINGS_STORAGE_PREFIX = "prism_generation_settings";

export function generationSettingsStorageKey(userId: string | null | undefined): string {
  return `${GENERATION_SETTINGS_STORAGE_PREFIX}:${userId || "anonymous"}`;
}

export function isValidGenerateOptions(value: unknown): value is GenerateOptions {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Partial<GenerateOptions>;
  const limits = candidate.top_k;
  return (
    Array.isArray(candidate.models) &&
    candidate.models.length > 0 &&
    candidate.models.every((m) => !!m && typeof m.id === "string" && m.id.length > 0 && typeof m.label === "string") &&
    typeof candidate.default_model === "string" &&
    candidate.models.some((m) => m.id === candidate.default_model) &&
    !!limits &&
    Number.isInteger(limits.min) &&
    Number.isInteger(limits.max) &&
    Number.isInteger(limits.default) &&
    limits.min <= limits.default &&
    limits.default <= limits.max
  );
}

export function defaultGenerationSettings(options: GenerateOptions): GenerationSettings {
  return { model: options.default_model, topK: options.top_k.default };
}

export function parseTopK(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  return Number(trimmed);
}

export function validateTopK(raw: string, options: GenerateOptions): string | null {
  const { min, max } = options.top_k;
  const parsed = parseTopK(raw);
  if (parsed === null) return `Enter a whole number between ${min} and ${max}.`;
  if (parsed < min || parsed > max) return `Top-k must be between ${min} and ${max}.`;
  return null;
}

export function isModelSupported(model: string, options: GenerateOptions): boolean {
  return options.models.some((m) => m.id === model);
}

export function modelLabel(model: string, options: GenerateOptions | undefined): string {
  return options?.models.find((m) => m.id === model)?.label ?? model;
}

export function sanitizeGenerationSettings(raw: unknown, options: GenerateOptions): GenerationSettings {
  const fallback = defaultGenerationSettings(options);
  if (!raw || typeof raw !== "object") return fallback;
  const candidate = raw as { model?: unknown; topK?: unknown };
  const model = typeof candidate.model === "string" && isModelSupported(candidate.model, options) ? candidate.model : fallback.model;
  const topK =
    typeof candidate.topK === "number" &&
    Number.isInteger(candidate.topK) &&
    candidate.topK >= options.top_k.min &&
    candidate.topK <= options.top_k.max
      ? candidate.topK
      : fallback.topK;
  return { model, topK };
}

export function loadGenerationSettings(userId: string | null | undefined, options: GenerateOptions): GenerationSettings {
  if (typeof window === "undefined") return defaultGenerationSettings(options);
  try {
    const raw = localStorage.getItem(generationSettingsStorageKey(userId));
    if (!raw) return defaultGenerationSettings(options);
    return sanitizeGenerationSettings(JSON.parse(raw), options);
  } catch {
    return defaultGenerationSettings(options);
  }
}

export function saveGenerationSettings(
  userId: string | null | undefined,
  settings: GenerationSettings,
  options: GenerateOptions,
): GenerationSettings {
  if (!isModelSupported(settings.model, options)) {
    throw new Error("That model is not supported by the server.");
  }
  const topKError = validateTopK(String(settings.topK), options);
  if (topKError) {
    throw new Error(topKError);
  }
  const clean: GenerationSettings = { model: settings.model, topK: settings.topK };
  localStorage.setItem(generationSettingsStorageKey(userId), JSON.stringify(clean));
  return clean;
}
