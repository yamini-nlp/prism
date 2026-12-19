import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchDocuments: vi.fn(),
    deleteDocument: vi.fn(),
  };
});

vi.mock("@/lib/toast", () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

import LibraryPage from "@/app/library/page";
import { fetchDocuments, deleteDocument, type DocumentRecord } from "@/lib/api";
import { toast } from "@/lib/toast";

function makeDoc(id: string, title: string): DocumentRecord {
  return {
    id,
    title,
    source_type: "pdf",
    chunk_count: 4,
    chunk_start_index: 0,
    ingested_at: "2026-12-01T00:00:00Z",
    status: "ready",
    size_bytes: 1024,
    updated_at: "2026-12-01T00:00:00Z",
  };
}

let serverDocs: DocumentRecord[] = [];

function renderLibrary() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <LibraryPage />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  serverDocs = [makeDoc("doc-1", "Alpha Paper"), makeDoc("doc-2", "Beta Paper"), makeDoc("doc-3", "Gamma Paper")];
  vi.mocked(fetchDocuments).mockReset();
  vi.mocked(deleteDocument).mockReset();
  vi.mocked(toast.success).mockClear();
  vi.mocked(toast.error).mockClear();
  vi.mocked(fetchDocuments).mockImplementation(async () => serverDocs.map((d) => ({ ...d })));
  vi.mocked(deleteDocument).mockImplementation(async (id: string) => {
    serverDocs = serverDocs.filter((d) => d.id !== id);
    return { status: "deleted", document_id: id };
  });
});

describe("LibraryPage document deletion", () => {
  it("asks for confirmation and deletes only the chosen document", async () => {
    const user = userEvent.setup();
    renderLibrary();

    expect(await screen.findByText("Beta Paper")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete Beta Paper" }));

    const dialog = await screen.findByRole("alertdialog", { name: /confirm deletion of beta paper/i });
    expect(deleteDocument).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: /^delete$/i }));

    await waitFor(() => expect(screen.queryByText("Beta Paper")).not.toBeInTheDocument());
    expect(deleteDocument).toHaveBeenCalledTimes(1);
    expect(deleteDocument).toHaveBeenCalledWith("doc-2");
    expect(screen.getByText("Alpha Paper")).toBeInTheDocument();
    expect(screen.getByText("Gamma Paper")).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith("Document deleted", "Beta Paper");
  });

  it("keeps the document when the confirmation is cancelled", async () => {
    const user = userEvent.setup();
    renderLibrary();

    await screen.findByText("Alpha Paper");
    await user.click(screen.getByRole("button", { name: "Delete Alpha Paper" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: /cancel/i }));

    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(deleteDocument).not.toHaveBeenCalled();
    expect(screen.getByText("Alpha Paper")).toBeInTheDocument();
  });

  it("shows a loading state while the delete request is in flight", async () => {
    const user = userEvent.setup();
    let resolveDelete: (value: { status: string; document_id: string }) => void = () => {};
    vi.mocked(deleteDocument).mockImplementationOnce(
      () => new Promise((resolve) => { resolveDelete = resolve; })
    );
    renderLibrary();

    await screen.findByText("Gamma Paper");
    await user.click(screen.getByRole("button", { name: "Delete Gamma Paper" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: /^delete$/i }));

    expect(await within(dialog).findByRole("button", { name: /deleting/i })).toBeDisabled();
    expect(within(dialog).getByRole("button", { name: /cancel/i })).toBeDisabled();

    serverDocs = serverDocs.filter((d) => d.id !== "doc-3");
    resolveDelete({ status: "deleted", document_id: "doc-3" });
    await waitFor(() => expect(screen.queryByText("Gamma Paper")).not.toBeInTheDocument());
  });

  it("shows the error and keeps the document when deletion fails", async () => {
    const user = userEvent.setup();
    vi.mocked(deleteDocument).mockRejectedValueOnce(new Error("Document not found"));
    renderLibrary();

    await screen.findByText("Alpha Paper");
    await user.click(screen.getByRole("button", { name: "Delete Alpha Paper" }));
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: /^delete$/i }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Document not found");
    expect(toast.error).toHaveBeenCalledWith("Could not delete document", "Document not found");
    expect(screen.getByText("Alpha Paper")).toBeInTheDocument();
    expect(serverDocs).toHaveLength(3);
    expect(within(dialog).getByRole("button", { name: /retry delete/i })).toBeEnabled();
  });
});
