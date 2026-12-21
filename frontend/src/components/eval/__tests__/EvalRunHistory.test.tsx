import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { EvalRunSummary } from "@/lib/evalRuns";

const useEvalRuns = vi.fn();

vi.mock("@/lib/queries/evalRuns", () => ({
  useEvalRuns: (...args: unknown[]) => useEvalRuns(...args),
}));

import EvalRunHistory from "@/components/eval/EvalRunHistory";

function run(overrides: Partial<EvalRunSummary>): EvalRunSummary {
  return {
    id: "r1",
    trigger: "manual",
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
  return { isLoading: false, isError: false, error: null, data: { items, total: items.length, limit: 20, offset: 0 }, refetch: vi.fn() };
}

describe("EvalRunHistory", () => {
  beforeEach(() => useEvalRuns.mockReset());

  it("shows loading, error and empty states", async () => {
    useEvalRuns.mockReturnValue({ isLoading: true, isError: false, data: undefined, refetch: vi.fn() });
    const first = render(<EvalRunHistory selectedRunId={null} onSelectRun={vi.fn()} />);
    expect(screen.getByTestId("history-loading")).toBeInTheDocument();
    first.unmount();

    const refetch = vi.fn();
    useEvalRuns.mockReturnValue({ isLoading: false, isError: true, error: new Error("nope"), data: undefined, refetch });
    const second = render(<EvalRunHistory selectedRunId={null} onSelectRun={vi.fn()} />);
    expect(screen.getByRole("alert")).toHaveTextContent("nope");
    await userEvent.setup().click(screen.getByRole("button", { name: /retry/i }));
    expect(refetch).toHaveBeenCalled();
    second.unmount();

    useEvalRuns.mockReturnValue(ok([]));
    render(<EvalRunHistory selectedRunId={null} onSelectRun={vi.fn()} />);
    expect(screen.getByTestId("history-empty")).toBeInTheDocument();
  });

  it("labels default and custom runs, including failed runs and deleted sets", () => {
    useEvalRuns.mockReturnValue(
      ok([
        run({ id: "a" }),
        run({ id: "b", trigger: "external", dataset: { kind: "custom", name: "Bio set", question_set_id: "s1" } }),
        run({ id: "c", status: "failed", error: "The judge failed.", recall_at_5: null, groundedness: null, dataset: { kind: "custom", name: "Old set", question_set_id: null, deleted: true } }),
      ])
    );
    render(<EvalRunHistory selectedRunId={null} onSelectRun={vi.fn()} />);
    expect(screen.getByText("Default dataset")).toBeInTheDocument();
    expect(screen.getByText("Bio set")).toBeInTheDocument();
    expect(screen.getByText("Old set (deleted)")).toBeInTheDocument();
    expect(screen.getAllByText("Custom")).toHaveLength(2);
    expect(screen.getByText("External trigger")).toBeInTheDocument();
    expect(screen.getByText("The judge failed.")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /view report/i })).toHaveLength(2);
  });

  it("selects a completed run to view its report", async () => {
    const onSelectRun = vi.fn();
    const target = run({ id: "pick" });
    useEvalRuns.mockReturnValue(ok([target]));
    render(<EvalRunHistory selectedRunId={null} onSelectRun={onSelectRun} />);
    await userEvent.setup().click(screen.getByRole("button", { name: /view report/i }));
    expect(onSelectRun).toHaveBeenCalledWith(target);
  });

  it("polls only while a run is active", () => {
    useEvalRuns.mockReturnValue(ok([run({})]));
    render(<EvalRunHistory selectedRunId={null} onSelectRun={vi.fn()} />);
    expect(useEvalRuns).toHaveBeenCalledWith({ limit: 20 }, { pollWhileActive: true });
  });
});