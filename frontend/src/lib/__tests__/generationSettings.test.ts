import { describe, it, expect, beforeEach, vi } from "vitest";
import { renderHook, waitFor, act } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api", () => ({ apiFetch: vi.fn() }));
vi.mock("@/lib/auth", () => ({ getCurrentUser: vi.fn(() => ({ id: "user-1", email: "a@b.c", created_at: "" })) }));

import { apiFetch } from "@/lib/api";
import {
  defaultGenerationSettings,
  generationSettingsStorageKey,
  isValidGenerateOptions,
  loadGenerationSettings,
  modelLabel,
  parseTopK,
  sanitizeGenerationSettings,
  saveGenerationSettings,
  validateTopK,
  type GenerateOptions,
} from "@/lib/generationSettings";
import { fetchGenerateOptions } from "@/lib/queries/generateOptions";
import { useGenerationSettings } from "@/lib/useGenerationSettings";

const OPTIONS: GenerateOptions = {
  models: [
    { id: "model-large", label: "Large" },
    { id: "model-small", label: "Small" },
  ],
  default_model: "model-large",
  top_k: { min: 1, max: 20, default: 5 },
};

const mockedApiFetch = vi.mocked(apiFetch);

function respondWith(body: unknown) {
  mockedApiFetch.mockResolvedValue(new Response(JSON.stringify(body), { status: 200 }));
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children);
}

beforeEach(() => {
  localStorage.clear();
  mockedApiFetch.mockReset();
});

describe("validation", () => {
  it("accepts whole numbers inside the backend limits and rejects everything else", () => {
    expect(validateTopK("1", OPTIONS)).toBeNull();
    expect(validateTopK("20", OPTIONS)).toBeNull();
    expect(validateTopK(" 7 ", OPTIONS)).toBeNull();
    for (const bad of ["0", "21", "-3", "2.5", "abc", "", "  ", "1e1", "5 5"]) {
      expect(validateTopK(bad, OPTIONS)).not.toBeNull();
    }
  });

  it("parses only plain integers", () => {
    expect(parseTopK("12")).toBe(12);
    expect(parseTopK("12.0")).toBeNull();
    expect(parseTopK("")).toBeNull();
  });

  it("rejects malformed option payloads", () => {
    expect(isValidGenerateOptions(OPTIONS)).toBe(true);
    expect(isValidGenerateOptions(null)).toBe(false);
    expect(isValidGenerateOptions({ ...OPTIONS, models: [] })).toBe(false);
    expect(isValidGenerateOptions({ ...OPTIONS, default_model: "missing" })).toBe(false);
    expect(isValidGenerateOptions({ ...OPTIONS, top_k: { min: 5, max: 1, default: 3 } })).toBe(false);
  });
});

describe("sanitize, load and save", () => {
  it("falls back to backend defaults for unsupported or out-of-range values", () => {
    expect(sanitizeGenerationSettings({ model: "retired-model", topK: 99 }, OPTIONS)).toEqual(defaultGenerationSettings(OPTIONS));
    expect(sanitizeGenerationSettings({ model: "model-small", topK: 99 }, OPTIONS)).toEqual({ model: "model-small", topK: 5 });
    expect(sanitizeGenerationSettings("garbage", OPTIONS)).toEqual(defaultGenerationSettings(OPTIONS));
  });

  it("persists per user and survives a reload", () => {
    saveGenerationSettings("user-1", { model: "model-small", topK: 9 }, OPTIONS);
    expect(loadGenerationSettings("user-1", OPTIONS)).toEqual({ model: "model-small", topK: 9 });
    expect(loadGenerationSettings("user-2", OPTIONS)).toEqual(defaultGenerationSettings(OPTIONS));
  });

  it("refuses to save unsupported models or invalid top-k", () => {
    expect(() => saveGenerationSettings("user-1", { model: "nope", topK: 5 }, OPTIONS)).toThrow();
    expect(() => saveGenerationSettings("user-1", { model: "model-large", topK: 0 }, OPTIONS)).toThrow();
    expect(() => saveGenerationSettings("user-1", { model: "model-large", topK: 21 }, OPTIONS)).toThrow();
    expect(localStorage.getItem(generationSettingsStorageKey("user-1"))).toBeNull();
  });

  it("ignores corrupted storage and a stored model the backend no longer supports", () => {
    localStorage.setItem(generationSettingsStorageKey("user-1"), "{not json");
    expect(loadGenerationSettings("user-1", OPTIONS)).toEqual(defaultGenerationSettings(OPTIONS));
    localStorage.setItem(generationSettingsStorageKey("user-1"), JSON.stringify({ model: "old", topK: 3 }));
    expect(loadGenerationSettings("user-1", OPTIONS)).toEqual({ model: "model-large", topK: 3 });
  });

  it("labels models from the backend list", () => {
    expect(modelLabel("model-small", OPTIONS)).toBe("Small");
    expect(modelLabel("unknown", OPTIONS)).toBe("unknown");
    expect(modelLabel("unknown", undefined)).toBe("unknown");
  });
});

describe("fetchGenerateOptions", () => {
  it("returns validated backend options", async () => {
    respondWith(OPTIONS);
    await expect(fetchGenerateOptions()).resolves.toEqual(OPTIONS);
    expect(mockedApiFetch).toHaveBeenCalledWith("/generate/options");
  });

  it("rejects an unexpected payload", async () => {
    respondWith({ models: "nope" });
    await expect(fetchGenerateOptions()).rejects.toThrow(/unexpected/i);
  });
});

describe("useGenerationSettings", () => {
  it("loads options, applies saved settings and saves new ones", async () => {
    respondWith(OPTIONS);
    localStorage.setItem(generationSettingsStorageKey("user-1"), JSON.stringify({ model: "model-small", topK: 12 }));
    const { result } = renderHook(() => useGenerationSettings(), { wrapper: wrapper() });
    expect(result.current.status).toBe("loading");
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(result.current.settings).toEqual({ model: "model-small", topK: 12 });

    act(() => {
      result.current.save({ model: "model-large", topK: 3 });
    });
    expect(result.current.settings).toEqual({ model: "model-large", topK: 3 });
    expect(JSON.parse(localStorage.getItem(generationSettingsStorageKey("user-1")) as string)).toEqual({ model: "model-large", topK: 3 });
  });

  it("reports an error state when the options cannot be loaded", async () => {
    mockedApiFetch.mockRejectedValue(new Error("backend down"));
    const { result } = renderHook(() => useGenerationSettings(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.status).toBe("error"));
    expect(result.current.settings).toBeNull();
    expect(result.current.error?.message).toBe("backend down");
  });
});
