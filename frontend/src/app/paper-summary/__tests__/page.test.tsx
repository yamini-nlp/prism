import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/auth", () => ({
  getAccessToken: vi.fn(),
  refreshAccessToken: vi.fn(),
  getLastRefreshFailureReason: vi.fn(() => null),
  getCurrentUser: vi.fn(() => null),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    uploadFile: vi.fn(),
    ingestUrl: vi.fn(),
    fetchJobStatus: vi.fn(),
    cancelJob: vi.fn(),
    fetchSummary: vi.fn(),
  };
});

import { uploadFile, ingestUrl, fetchJobStatus, cancelJob, fetchSummary, ApiError } from "@/lib/api";
import PaperSummaryPage from "@/app/paper-summary/page";

const summary = {
  source: "paper.txt",
  summary: {
    tldr: "A concise statement of the main idea.",
    key_concepts: ["Self-attention", "Positional encoding"],
    methodology: "The method description.",
    results: "The headline results.",
    limitations: "The stated limitations.",
  },
};

const longText = "Transformers rely on attention to model sequences. ".repeat(10);

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <PaperSummaryPage />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.mocked(uploadFile).mockReset();
  vi.mocked(ingestUrl).mockReset();
  vi.mocked(fetchJobStatus).mockReset();
  vi.mocked(cancelJob).mockReset().mockResolvedValue({ status: "cancelled" });
  vi.mocked(fetchSummary).mockReset();
});

describe("PaperSummaryPage", () => {
  it("shows no paper until the user supplies one", () => {
    renderPage();
    expect(screen.getByRole("heading", { name: /summarize a paper/i })).toBeInTheDocument();
    expect(screen.queryByText(/attention is all you need/i)).not.toBeInTheDocument();
    expect(fetchSummary).not.toHaveBeenCalled();
  });

  it("summarizes pasted text through the summary endpoint and shows the real result", async () => {
    vi.mocked(fetchSummary).mockResolvedValue(summary);
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: /paste text/i }));
    await user.type(screen.getByLabelText(/title/i), "My Paper");
    fireEvent.change(screen.getByLabelText(/paper text/i), { target: { value: longText } });
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByText("A concise statement of the main idea.")).toBeInTheDocument();
    expect(fetchSummary).toHaveBeenCalledWith(longText, "My Paper");
    expect(screen.getByRole("heading", { name: "My Paper" })).toBeInTheDocument();
    expect(screen.getByText("Self-attention")).toBeInTheDocument();
    expect(screen.getByText("The method description.")).toBeInTheDocument();
    expect(screen.getByText("The headline results.")).toBeInTheDocument();
    expect(screen.getByText("The stated limitations.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /query this paper/i })).not.toBeInTheDocument();
    expect(uploadFile).not.toHaveBeenCalled();
  });

  it("blocks text that is too short without calling the server", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: /paste text/i }));
    fireEvent.change(screen.getByLabelText(/paper text/i), { target: { value: "too short" } });
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByText(/paste at least 100 characters/i)).toBeInTheDocument();
    expect(fetchSummary).not.toHaveBeenCalled();
  });

  it("uploads a file, waits for the extraction job, then summarizes the extracted text", async () => {
    vi.mocked(uploadFile).mockResolvedValue({ job_id: "job-1" });
    vi.mocked(fetchJobStatus)
      .mockResolvedValueOnce({ status: "processing", stage: "parsing" })
      .mockResolvedValueOnce({ status: "complete", stage: "ready", result: { source: "paper.txt", summary_text: longText } });
    vi.mocked(fetchSummary).mockResolvedValue(summary);
    const user = userEvent.setup();
    renderPage();

    const file = new File([longText], "paper.txt", { type: "text/plain" });
    await user.upload(screen.getByLabelText(/drop a paper here/i), file);
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByText("A concise statement of the main idea.", {}, { timeout: 5000 })).toBeInTheDocument();
    expect(uploadFile).toHaveBeenCalledWith(file);
    expect(fetchJobStatus).toHaveBeenCalledWith("job-1");
    expect(fetchSummary).toHaveBeenCalledWith(longText, "paper.txt");
    expect(screen.getByRole("button", { name: /query this paper/i })).toBeInTheDocument();
  });

  it("rejects an unsupported file type before uploading", async () => {
    const user = userEvent.setup({ applyAccept: false });
    renderPage();

    await user.upload(screen.getByLabelText(/drop a paper here/i), new File(["x"], "paper.exe"));
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByText(/unsupported file type/i)).toBeInTheDocument();
    expect(uploadFile).not.toHaveBeenCalled();
  });

  it("summarizes a URL after the page has been fetched", async () => {
    vi.mocked(ingestUrl).mockResolvedValue({ job_id: "job-2" });
    vi.mocked(fetchJobStatus).mockResolvedValue({ status: "complete", stage: "ready", result: { source: "https://example.com/p", summary_text: longText } });
    vi.mocked(fetchSummary).mockResolvedValue(summary);
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: /from url/i }));
    await user.type(screen.getByLabelText(/research paper url/i), "https://example.com/p");
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByText("A concise statement of the main idea.")).toBeInTheDocument();
    expect(ingestUrl).toHaveBeenCalledWith("https://example.com/p");
    expect(fetchSummary).toHaveBeenCalledWith(longText, "https://example.com/p");
  });

  it("rejects an invalid URL before calling the server", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: /from url/i }));
    await user.type(screen.getByLabelText(/research paper url/i), "not a url");
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByText(/enter a valid url/i)).toBeInTheDocument();
    expect(ingestUrl).not.toHaveBeenCalled();
  });

  it("shows the server's error message when summarization fails", async () => {
    vi.mocked(fetchSummary).mockRejectedValue(new ApiError(502, "summary_generation_failed", "Failed to generate a summary right now. Please try again in a moment.", null, null));
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: /paste text/i }));
    fireEvent.change(screen.getByLabelText(/paper text/i), { target: { value: longText } });
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/failed to generate a summary right now/i);
    expect(screen.queryByText("A concise statement of the main idea.")).not.toBeInTheDocument();
  });

  it("shows the failure reason when the document cannot be processed", async () => {
    vi.mocked(uploadFile).mockResolvedValue({ job_id: "job-3" });
    vi.mocked(fetchJobStatus).mockResolvedValue({ status: "failed", stage: "error", error: "Could not extract meaningful text from file." });
    const user = userEvent.setup();
    renderPage();

    await user.upload(screen.getByLabelText(/drop a paper here/i), new File([longText], "scan.pdf", { type: "application/pdf" }));
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByText(/could not extract meaningful text from file/i)).toBeInTheDocument();
    expect(fetchSummary).not.toHaveBeenCalled();
  });

  it("shows a loading state and can be cancelled, cancelling the background job", async () => {
    vi.mocked(uploadFile).mockResolvedValue({ job_id: "job-4" });
    vi.mocked(fetchJobStatus).mockResolvedValue({ status: "processing", stage: "embedding" });
    const user = userEvent.setup();
    renderPage();

    await user.upload(screen.getByLabelText(/drop a paper here/i), new File([longText], "paper.txt", { type: "text/plain" }));
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(/indexing the document/i);
    await user.click(screen.getByRole("button", { name: /cancel/i }));

    await waitFor(() => expect(cancelJob).toHaveBeenCalledWith("job-4"));
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(fetchSummary).not.toHaveBeenCalled();
  });

  it("lets the user start over after a summary", async () => {
    vi.mocked(fetchSummary).mockResolvedValue(summary);
    const user = userEvent.setup();
    renderPage();

    await user.click(screen.getByRole("button", { name: /paste text/i }));
    fireEvent.change(screen.getByLabelText(/paper text/i), { target: { value: longText } });
    await user.click(screen.getByRole("button", { name: /summarize paper/i }));
    await screen.findByText("A concise statement of the main idea.");

    await user.click(screen.getByRole("button", { name: /summarize another paper/i }));
    expect(screen.getByRole("heading", { name: /summarize a paper/i })).toBeInTheDocument();
  });
});
