import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "@/lib/api";

const hooks = {
  sets: vi.fn(),
  upload: vi.fn(),
  remove: vi.fn(),
  run: vi.fn(),
};

vi.mock("@/lib/queries/evalRuns", () => ({
  useQuestionSets: () => hooks.sets(),
  useUploadQuestionSet: () => hooks.upload(),
  useDeleteQuestionSet: () => hooks.remove(),
  useRunQuestionSet: () => hooks.run(),
}));

const toastMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));
vi.mock("@/lib/toast", () => ({ toast: toastMock }));

import QuestionSets from "@/components/eval/QuestionSets";

const SET = { id: "s1", name: "Bio set", source_format: "csv", question_count: 12, unanswerable_count: 2, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" };

function ready(data: unknown[] = [SET]) {
  return { isLoading: false, isError: false, error: null, data, refetch: vi.fn() };
}

function mutation(overrides: Record<string, unknown> = {}) {
  return { mutateAsync: vi.fn(), isPending: false, variables: undefined, ...overrides };
}

function setup(props: Partial<React.ComponentProps<typeof QuestionSets>> = {}) {
  const onRunStarted = vi.fn();
  render(<QuestionSets evalActive={false} canRun onRunStarted={onRunStarted} {...props} />);
  return { onRunStarted, user: userEvent.setup() };
}

describe("QuestionSets", () => {
  beforeEach(() => {
    Object.values(toastMock).forEach((fn) => fn.mockReset());
    hooks.sets.mockReturnValue(ready());
    hooks.upload.mockReturnValue(mutation());
    hooks.remove.mockReturnValue(mutation());
    hooks.run.mockReturnValue(mutation());
  });

  it("shows loading, error and empty states", async () => {
    hooks.sets.mockReturnValue({ isLoading: true, isError: false, data: undefined, refetch: vi.fn() });
    const first = render(<QuestionSets evalActive={false} canRun onRunStarted={vi.fn()} />);
    expect(screen.getByTestId("sets-loading")).toBeInTheDocument();
    first.unmount();
    const refetch = vi.fn();
    hooks.sets.mockReturnValue({ isLoading: false, isError: true, error: new Error("offline"), data: undefined, refetch });
    const second = render(<QuestionSets evalActive={false} canRun onRunStarted={vi.fn()} />);
    expect(screen.getByText("offline")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: /retry/i }));
    expect(refetch).toHaveBeenCalled();
    second.unmount();
    hooks.sets.mockReturnValue(ready([]));
    render(<QuestionSets evalActive={false} canRun onRunStarted={vi.fn()} />);
    expect(screen.getByTestId("sets-empty")).toBeInTheDocument();
  });

  it("lists sets with counts and a Custom label", () => {
    setup();
    expect(screen.getByText("Bio set")).toBeInTheDocument();
    expect(screen.getByText("12 questions")).toBeInTheDocument();
    expect(screen.getByText("Custom")).toBeInTheDocument();
  });

  it("asks for a name and a file before uploading", async () => {
    const { user } = setup();
    await user.click(screen.getByRole("button", { name: /validate/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("Give the question set a name.");
    await user.type(screen.getByLabelText(/set name/i), "New set");
    await user.click(screen.getByRole("button", { name: /validate/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose a .json or .csv file.");
  });

  it("saves a valid file and clears the form", async () => {
    const mutateAsync = vi.fn().mockResolvedValue({ ...SET, name: "New set" });
    hooks.upload.mockReturnValue(mutation({ mutateAsync }));
    const { user } = setup();
    await user.type(screen.getByLabelText(/set name/i), "  New set ");
    await user.upload(screen.getByLabelText("File"), new File(["[]"], "set.json", { type: "application/json" }));
    await user.click(screen.getByRole("button", { name: /validate/i }));
    await waitFor(() => expect(mutateAsync).toHaveBeenCalled());
    expect(mutateAsync.mock.calls[0][0].name).toBe("New set");
    expect(toastMock.success).toHaveBeenCalled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("lists per-row problems when the server rejects the file", async () => {
    const error = new ApiError(422, "validation_error", "The question file has 2 error(s). Nothing was saved.", null, {
      errors: [
        { row: 2, field: "question", message: "question is required." },
        { row: 5, field: "expected_source", message: "'x.txt' is not a sample document." },
      ],
      total_errors: 2,
      truncated: false,
    });
    hooks.upload.mockReturnValue(mutation({ mutateAsync: vi.fn().mockRejectedValue(error) }));
    const { user } = setup();
    await user.type(screen.getByLabelText(/set name/i), "Bad");
    await user.upload(screen.getByLabelText("File"), new File(["x"], "bad.csv", { type: "text/csv" }));
    await user.click(screen.getByRole("button", { name: /validate/i }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Nothing was saved.");
    expect(alert).toHaveTextContent("Row 2 · question: question is required.");
    expect(alert).toHaveTextContent("Row 5 · expected_source");
  });

  it("starts an evaluation and reports the job", async () => {
    const mutateAsync = vi.fn().mockResolvedValue({ job_id: "job-9", run_id: "run-9" });
    hooks.run.mockReturnValue(mutation({ mutateAsync }));
    const { user, onRunStarted } = setup();
    await user.click(screen.getByRole("button", { name: "Evaluate Bio set" }));
    await waitFor(() => expect(onRunStarted).toHaveBeenCalledWith("job-9"));
    expect(mutateAsync).toHaveBeenCalledWith("s1");
  });

  it("explains a failed start instead of failing silently", async () => {
    hooks.run.mockReturnValue(mutation({ mutateAsync: vi.fn().mockRejectedValue(new Error("An evaluation is already running.")) }));
    const { user, onRunStarted } = setup();
    await user.click(screen.getByRole("button", { name: "Evaluate Bio set" }));
    await waitFor(() => expect(toastMock.error).toHaveBeenCalledWith("Could not start evaluation", "An evaluation is already running."));
    expect(onRunStarted).not.toHaveBeenCalled();
  });

  it("disables evaluation while a run is active or the account cannot run", () => {
    const first = render(<QuestionSets evalActive canRun onRunStarted={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Evaluate Bio set" })).toBeDisabled();
    first.unmount();
    render(<QuestionSets evalActive={false} canRun={false} cannotRunReason="Your account is not approved." onRunStarted={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Evaluate Bio set" })).toBeDisabled();
    expect(screen.getByText("Your account is not approved.")).toBeInTheDocument();
  });

  it("asks for confirmation before deleting", async () => {
    const mutateAsync = vi.fn().mockResolvedValue({ status: "deleted", id: "s1" });
    hooks.remove.mockReturnValue(mutation({ mutateAsync }));
    const { user } = setup();
    await user.click(screen.getByRole("button", { name: "Delete Bio set" }));
    expect(mutateAsync).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Delete Bio set" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete Bio set" }));
    await user.click(screen.getByRole("button", { name: "Confirm delete Bio set" }));
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledWith("s1"));
  });
});