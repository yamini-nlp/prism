import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

vi.mock("@/lib/auth", () => ({
  getAccessToken: vi.fn(() => "token"),
  refreshAccessToken: vi.fn(),
  getLastRefreshFailureReason: vi.fn(() => null),
}));

import { ApiError } from "@/lib/api";
import {
  deleteQuestionSet,
  describeRowError,
  extractRowErrors,
  fetchEvalRunReport,
  fetchEvalRuns,
  fetchQuestionSets,
  runQuestionSet,
  uploadQuestionSet,
} from "@/lib/evalRuns";

function jsonResponse(body: unknown, init: ResponseInit = {}) {
  return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" }, ...init });
}

describe("evalRuns client", () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    fetchSpy = vi.spyOn(globalThis, "fetch");
  });

  afterEach(() => {
    fetchSpy.mockRestore();
  });

  it("lists runs with only the filters that were given", async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse({ items: [], total: 0, limit: 60, offset: 0 }));
    await fetchEvalRuns({ dataset: "default", status: "complete", limit: 60 });
    const url = String(fetchSpy.mock.calls[0][0]);
    expect(url).toContain("/api/v1/eval-runs/?");
    expect(url).toContain("dataset=default");
    expect(url).toContain("status=complete");
    expect(url).toContain("limit=60");
    expect(url).not.toContain("question_set_id");
  });

  it("filters by question set and calls the bare list when no filters are given", async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse({ items: [], total: 0, limit: 50, offset: 0 }));
    await fetchEvalRuns({ questionSetId: "abc" });
    expect(String(fetchSpy.mock.calls[0][0])).toContain("question_set_id=abc");
    fetchSpy.mockResolvedValueOnce(jsonResponse({ items: [], total: 0, limit: 50, offset: 0 }));
    await fetchEvalRuns();
    expect(String(fetchSpy.mock.calls[1][0]).endsWith("/api/v1/eval-runs/")).toBe(true);
  });

  it("reads a run report and the question set list", async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse({ content: "# r", metrics: {}, cases: [], generated_at: "x" }));
    expect((await fetchEvalRunReport("r1")).content).toBe("# r");
    expect(String(fetchSpy.mock.calls[0][0])).toContain("/api/v1/eval-runs/r1/report");
    fetchSpy.mockResolvedValueOnce(jsonResponse([{ id: "s1" }]));
    expect(await fetchQuestionSets()).toEqual([{ id: "s1" }]);
  });

  it("uploads a question set as multipart form data without forcing a JSON content type", async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse({ id: "s1" }, { status: 201 }));
    const file = new File(["[]"], "set.json", { type: "application/json" });
    await uploadQuestionSet("My set", file);
    const [url, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(String(url)).toContain("/api/v1/question-sets/");
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
    const body = init.body as FormData;
    expect(body.get("name")).toBe("My set");
    expect((body.get("file") as File).name).toBe("set.json");
    expect(new Headers(init.headers).get("Content-Type")).toBeNull();
  });

  it("runs and deletes a question set", async () => {
    fetchSpy.mockResolvedValueOnce(jsonResponse({ job_id: "j", run_id: "r" }, { status: 202 }));
    expect(await runQuestionSet("s 1")).toEqual({ job_id: "j", run_id: "r" });
    expect(String(fetchSpy.mock.calls[0][0])).toContain("/api/v1/question-sets/s%201/run");
    fetchSpy.mockResolvedValueOnce(jsonResponse({ status: "deleted", id: "s1" }));
    await deleteQuestionSet("s1");
    expect((fetchSpy.mock.calls[1][1] as RequestInit).method).toBe("DELETE");
  });

  it("extracts per-row errors from an API validation error", () => {
    const error = new ApiError(422, "validation_error", "bad", null, {
      errors: [{ row: 3, field: "expected_source", message: "nope" }, { row: null, field: null, message: "file problem" }, "junk"],
    });
    const rows = extractRowErrors(error);
    expect(rows).toEqual([
      { row: 3, field: "expected_source", message: "nope" },
      { row: null, field: null, message: "file problem" },
    ]);
    expect(describeRowError(rows[0])).toBe("Row 3 · expected_source: nope");
    expect(describeRowError(rows[1])).toBe("File: file problem");
    expect(extractRowErrors(new Error("x"))).toEqual([]);
    expect(extractRowErrors(new ApiError(500, "x", "y", null, null))).toEqual([]);
  });
});