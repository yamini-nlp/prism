import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { EvalRunSummary } from "@/lib/evalRuns";

const useEvalRuns = vi.fn();
const useQuestionSets = vi.fn();

vi.mock("@/lib/queries/evalRuns", () => ({
  useEvalRuns: (...args: unknown[]) => useEvalRuns(...args),
  useQuestionSets: () => useQuestionSets(),
}));

import EvalTrends, { buildTrendPoints } from "@/components/eval/EvalTrends";

function run(overrides: Partial<EvalRunSummary>): EvalRunSummary {
  return {
    id: "r",
    trigger: "scheduled",
    status: "complete",
    dataset: { kind: "default", name: "Default dataset", question_set_id: null },
    scheduled_for: null,
    created_at: "2026-12-01T00:00:00Z",
    started_at: null,
    finished_at: "2026-12-01T00:10:00Z",
    recall_at_1: 40,
    recall_at_3: 60,
    recall_at_5: 70,
    groundedness: 90,
    questions_total: 45,
    questions_evaluated: 45,
    error: null,
    ...overrides,
  };
}

function ok(items: EvalRunSummary[]) {
  return { isLoading: false, isError: false, error: null, data: { items, total: items.length, limit: 60, offset: 0 }, refetch: vi.fn() };
}

describe("EvalTrends", () => {
  beforeEach(() => {
    useEvalRuns.mockReset();
    useQuestionSets.mockReset();
    useQuestionSets.mockReturnValue({ data: [{ id: "set-1", name: "My set" }] });
  });

  it("shows a loading state", () => {
    useEvalRuns.mockReturnValue({ isLoading: true, isError: false, data: undefined, refetch: vi.fn() });
    render(<EvalTrends />);
    expect(screen.getByTestId("trends-loading")).toBeInTheDocument();
  });

  it("shows the error and retries on request", async () => {
    const refetch = vi.fn();
    useEvalRuns.mockReturnValue({ isLoading: false, isError: true, error: new Error("Server unreachable"), data: undefined, refetch });
    render(<EvalTrends />);
    expect(screen.getByRole("alert")).toHaveTextContent("Server unreachable");
    await userEvent.setup().click(screen.getByRole("button", { name: /retry/i }));
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it("shows an empty state when there are no completed runs", () => {
    useEvalRuns.mockReturnValue(ok([]));
    const { unmount } = render(<EvalTrends />);
    expect(screen.getByTestId("trends-empty")).toBeInTheDocument();
    unmount();
    useEvalRuns.mockReturnValue(ok([run({ status: "failed", recall_at_5: null, groundedness: null })]));
    render(<EvalTrends />);
    expect(screen.getByTestId("trends-empty")).toBeInTheDocument();
  });

  it("draws both charts from stored completed runs only", () => {
    useEvalRuns.mockReturnValue(
      ok([
        run({ id: "b", finished_at: "2026-12-02T00:10:00Z", recall_at_5: 80, groundedness: 95 }),
        run({ id: "x", status: "failed", recall_at_5: null, groundedness: null }),
        run({ id: "a" }),
      ])
    );
    render(<EvalTrends />);
    expect(screen.getByTestId("trends-charts")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Recall@1, Recall@3 and Recall@5 across 2 completed runs, latest 80%/ })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: /Groundedness across 2 completed runs, latest 95%/ })).toBeInTheDocument();
  });

  it("requests the default dataset first and a chosen custom set after selection", async () => {
    useEvalRuns.mockReturnValue(ok([]));
    render(<EvalTrends />);
    expect(useEvalRuns).toHaveBeenLastCalledWith({ dataset: "default", status: "complete", limit: 60 });
    await userEvent.setup().selectOptions(screen.getByLabelText(/question set/i), "set-1");
    expect(useEvalRuns).toHaveBeenLastCalledWith({ questionSetId: "set-1", status: "complete", limit: 60 });
  });

  it("orders points by time, skips failed runs and keeps missing values as null", () => {
    const points = buildTrendPoints([
      run({ id: "late", finished_at: "2026-12-03T00:00:00Z", recall_at_1: null }),
      run({ id: "bad", status: "failed" }),
      run({ id: "early", finished_at: "2026-12-01T00:00:00Z" }),
    ]);
    expect(points.map((p) => p.runId)).toEqual(["early", "late"]);
    expect(points[1].recall1).toBeNull();
  });
});