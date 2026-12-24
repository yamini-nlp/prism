"use client";

import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { motion } from "framer-motion";
import Link from "next/link";
import {
  ArrowRight, BookOpen, AlertTriangle, CheckCircle, TrendingUp,
  FileText, Link as LinkIcon, Type, Upload, Loader2, RotateCcw, Ban,
} from "lucide-react";
import { S, C } from "@/lib/styles";
import { uploadFile, ingestUrl, fetchJobStatus, cancelJob, ApiError, type SummaryResult } from "@/lib/api";
import { useGenerateSummary, documentsQueryKey } from "@/lib/queries/documents";
import { toast } from "@/lib/toast";

type Mode = "file" | "url" | "text";
type Phase = "idle" | "running" | "done" | "error";

interface SummaryView {
  source: string;
  summary: SummaryResult;
  ingested: boolean;
  truncated: boolean;
}

const ALLOWED_EXTENSIONS = [".pdf", ".docx", ".txt"];
const MAX_UPLOAD_SIZE_BYTES = 20 * 1024 * 1024;
const MIN_TEXT_CHARS = 100;
const MAX_SUMMARY_CHARS = 12000;
const POLL_INTERVAL_MS = 1200;
const JOB_TIMEOUT_MS = 5 * 60 * 1000;

const STAGE_LABELS: Record<string, string> = {
  uploading: "Uploading the document…",
  parsing: "Reading the document…",
  chunking: "Splitting the text…",
  embedding: "Indexing the document…",
};

const MODE_LABELS: Record<Mode, string> = {
  file: "Upload File",
  url: "From URL",
  text: "Paste Text",
};

class RunCancelled extends Error {}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function validateFile(file: File | null): string | null {
  if (!file) return "Choose a PDF, DOCX or TXT file to summarize.";
  const ext = "." + (file.name.split(".").pop() || "").toLowerCase();
  if (!ALLOWED_EXTENSIONS.includes(ext)) return `Unsupported file type ${ext}. Allowed: ${ALLOWED_EXTENSIONS.join(", ")}.`;
  if (file.size === 0) return "File is empty.";
  if (file.size > MAX_UPLOAD_SIZE_BYTES) return `File exceeds the maximum size of ${formatBytes(MAX_UPLOAD_SIZE_BYTES)}.`;
  return null;
}

function validateUrl(value: string): string | null {
  const trimmed = value.trim();
  if (!trimmed) return "Enter the URL of a paper.";
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "Enter a valid URL, including https://.";
  } catch {
    return "Enter a valid URL, including https://.";
  }
  return null;
}

function validateText(value: string): string | null {
  if (value.trim().length < MIN_TEXT_CHARS) return `Paste at least ${MIN_TEXT_CHARS} characters of the paper.`;
  return null;
}

function errorMessage(err: unknown): string {
  if (err instanceof ApiError || err instanceof Error) return err.message;
  return "Something went wrong while summarizing. Please try again.";
}

async function waitForExtractedText(
  jobId: string,
  isActive: () => boolean,
  onStage: (label: string) => void,
  fallbackSource: string
): Promise<{ text: string; source: string }> {
  const deadline = Date.now() + JOB_TIMEOUT_MS;
  while (isActive()) {
    const job = await fetchJobStatus(jobId);
    if (!isActive()) break;
    if (job.status === "complete") {
      const text = typeof job.result?.summary_text === "string" ? job.result.summary_text : "";
      if (!text.trim()) throw new Error("The document was processed but no readable text could be extracted from it.");
      return { text, source: job.result?.source || fallbackSource };
    }
    if (job.status === "failed") throw new Error(job.error || "The document could not be processed.");
    if (job.status === "cancelled") throw new RunCancelled();
    onStage(STAGE_LABELS[job.stage || ""] || "Processing the document…");
    if (Date.now() > deadline) throw new Error("Processing the document took too long. Please try again.");
    await sleep(POLL_INTERVAL_MS);
  }
  throw new RunCancelled();
}

const sections: { key: keyof Pick<SummaryResult, "tldr" | "methodology" | "results" | "limitations">; label: string; tag: string; tagClass: string; icon: typeof BookOpen }[] = [
  { key: "tldr", label: "TLDR", tag: "Summary", tagClass: "tag-indigo", icon: BookOpen },
  { key: "methodology", label: "Methodology", tag: "Methods", tagClass: "tag-indigo", icon: TrendingUp },
  { key: "results", label: "Results", tag: "Findings", tagClass: "tag-green", icon: CheckCircle },
  { key: "limitations", label: "Limitations", tag: "Caveats", tagClass: "tag-orange", icon: AlertTriangle },
];

export default function PaperSummaryPage() {
  const queryClient = useQueryClient();
  const summarize = useGenerateSummary();
  const [mode, setMode] = useState<Mode>("file");
  const [file, setFile] = useState<File | null>(null);
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [title, setTitle] = useState("");
  const [dragging, setDragging] = useState(false);
  const [phase, setPhase] = useState<Phase>("idle");
  const [stage, setStage] = useState("");
  const [inputError, setInputError] = useState("");
  const [runError, setRunError] = useState("");
  const [view, setView] = useState<SummaryView | null>(null);
  const runRef = useRef(0);
  const jobRef = useRef<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    return () => {
      runRef.current += 1;
    };
  }, []);

  function selectFile(next: File | null) {
    setFile(next);
    setInputError(next ? validateFile(next) || "" : "");
  }

  function switchMode(next: Mode) {
    setMode(next);
    setInputError("");
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (phase === "running") return;

    const problem = mode === "file" ? validateFile(file) : mode === "url" ? validateUrl(url) : validateText(text);
    if (problem) {
      setInputError(problem);
      return;
    }

    const runId = ++runRef.current;
    const isActive = () => runRef.current === runId;
    jobRef.current = null;
    setInputError("");
    setRunError("");
    setView(null);
    setPhase("running");

    try {
      let sourceText: string;
      let source: string;
      let ingested = false;

      if (mode === "text") {
        sourceText = text;
        source = title.trim() || "Pasted text";
      } else {
        setStage(mode === "file" ? "Uploading the document…" : "Fetching the page…");
        const fallbackSource = mode === "file" ? (file as File).name : url.trim();
        const job = mode === "file" ? await uploadFile(file as File) : await ingestUrl(url.trim());
        jobRef.current = job.job_id;
        if (!isActive()) {
          cancelJob(job.job_id).catch(() => undefined);
          return;
        }
        const extracted = await waitForExtractedText(job.job_id, isActive, setStage, fallbackSource);
        sourceText = extracted.text;
        source = extracted.source;
        ingested = true;
        queryClient.invalidateQueries({ queryKey: documentsQueryKey });
      }

      if (!isActive()) return;
      setStage("Summarizing with the language model…");
      const res = await summarize.mutateAsync({ text: sourceText, source });
      if (!isActive()) return;

      jobRef.current = null;
      setView({
        source,
        summary: res.summary,
        ingested,
        truncated: sourceText.length >= MAX_SUMMARY_CHARS,
      });
      setPhase("done");
      toast.success("Summary ready", source);
    } catch (err) {
      if (err instanceof RunCancelled || !isActive()) return;
      const message = errorMessage(err);
      jobRef.current = null;
      setRunError(message);
      setPhase("error");
      toast.error("Could not summarize the paper", message);
    }
  }

  function handleCancel() {
    runRef.current += 1;
    const jobId = jobRef.current;
    jobRef.current = null;
    if (jobId) cancelJob(jobId).catch(() => undefined);
    setPhase("idle");
    toast.info("Summarization cancelled");
  }

  function handleReset() {
    setView(null);
    setRunError("");
    setPhase("idle");
  }

  const running = phase === "running";

  return (
    <main className="pr-page" style={{ flex: 1, padding: "40px 48px", overflowY: "auto", maxWidth: 900, background: "var(--bg-base)" }}>
      <motion.div initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5 }}>
        <div className="tag tag-indigo" style={{ marginBottom: 16 }}>
          Paper Summary
        </div>

        {phase !== "done" && (
          <>
            <h1
              style={{
                fontFamily: "'DM Serif Display', serif",
                fontSize: "clamp(28px, 3vw, 44px)",
                letterSpacing: "-0.02em",
                color: "var(--text-primary)",
                lineHeight: 1.15,
                marginBottom: 14,
              }}
            >
              Summarize a paper
            </h1>
            <p style={{ fontSize: 14.5, color: "var(--text-secondary)", marginBottom: 28, lineHeight: 1.6, maxWidth: 620 }}>
              Upload a paper, link to one, or paste its text. Prism reads it and returns a structured summary: the main idea, key concepts, methodology, results and limitations. Only the first 12,000 characters are summarized.
            </p>

            <div style={{ display: "flex", gap: 8, marginBottom: 22, flexWrap: "wrap" }}>
              {(["file", "url", "text"] as Mode[]).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => switchMode(m)}
                  disabled={running}
                  aria-pressed={mode === m}
                  style={{
                    padding: "9px 19px",
                    borderRadius: 10,
                    border: `1.5px solid ${mode === m ? "var(--text-primary)" : "var(--border-strong)"}`,
                    background: mode === m ? "var(--text-primary)" : "var(--bg-surface)",
                    color: mode === m ? "var(--bg-surface)" : C.textSec,
                    fontSize: 13,
                    fontWeight: 600,
                    fontFamily: "inherit",
                    cursor: running ? "not-allowed" : "pointer",
                    opacity: running ? 0.6 : 1,
                    display: "flex",
                    alignItems: "center",
                    gap: 7,
                  }}
                >
                  {m === "file" && <FileText size={13} />}
                  {m === "url" && <LinkIcon size={13} />}
                  {m === "text" && <Type size={13} />}
                  {MODE_LABELS[m]}
                </button>
              ))}
            </div>

            <form onSubmit={handleSubmit} noValidate>
              {mode === "file" && (
                <div
                  onDragOver={(e) => {
                    e.preventDefault();
                    if (!running) setDragging(true);
                  }}
                  onDragLeave={() => setDragging(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragging(false);
                    if (!running && e.dataTransfer.files?.length) selectFile(e.dataTransfer.files[0]);
                  }}
                  style={{
                    border: `2px dashed ${inputError ? C.red : dragging ? "var(--accent)" : "var(--border-strong)"}`,
                    borderRadius: 14,
                    padding: "40px 28px",
                    textAlign: "center",
                    background: "var(--bg-surface)",
                    transition: "all 0.2s",
                  }}
                >
                  <label htmlFor="paper-file-input" style={{ cursor: running ? "not-allowed" : "pointer", display: "block" }}>
                    <input
                      id="paper-file-input"
                      ref={fileInputRef}
                      type="file"
                      accept=".pdf,.docx,.txt"
                      disabled={running}
                      style={{ position: "absolute", width: 1, height: 1, padding: 0, margin: -1, overflow: "hidden", clip: "rect(0,0,0,0)", whiteSpace: "nowrap", border: 0 }}
                      onChange={(e) => {
                        selectFile(e.target.files?.[0] ?? null);
                        e.target.value = "";
                      }}
                    />
                    <Upload size={28} color="var(--text-muted)" style={{ margin: "0 auto 10px" }} />
                    <div style={{ fontSize: 15, fontWeight: 600, color: C.text, marginBottom: 5 }}>
                      {file ? file.name : "Drop a paper here, or click to browse"}
                    </div>
                    <div style={{ fontSize: 12.5, color: C.textMuted }}>
                      {file ? formatBytes(file.size) : `PDF, DOCX or TXT · Max ${formatBytes(MAX_UPLOAD_SIZE_BYTES)}`}
                    </div>
                  </label>
                </div>
              )}

              {mode === "url" && (
                <div>
                  <label htmlFor="paper-url-input" style={{ display: "block", fontSize: 13, fontWeight: 600, color: C.textSec, marginBottom: 8 }}>
                    Research paper URL
                  </label>
                  <input
                    id="paper-url-input"
                    type="url"
                    value={url}
                    disabled={running}
                    placeholder="https://arxiv.org/pdf/..."
                    aria-invalid={inputError ? true : undefined}
                    onChange={(e) => {
                      setUrl(e.target.value);
                      setInputError("");
                    }}
                    style={{ ...S.input, borderColor: inputError ? C.red : undefined }}
                  />
                  <div style={{ fontSize: 12, color: C.textMuted, marginTop: 7 }}>
                    Works with public web pages and direct PDF links.
                  </div>
                </div>
              )}

              {mode === "text" && (
                <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
                  <div>
                    <label htmlFor="paper-title-input" style={{ display: "block", fontSize: 13, fontWeight: 600, color: C.textSec, marginBottom: 8 }}>
                      Title <span style={{ fontWeight: 400, color: C.textMuted }}>(optional)</span>
                    </label>
                    <input
                      id="paper-title-input"
                      type="text"
                      value={title}
                      disabled={running}
                      maxLength={200}
                      placeholder="Name of the paper"
                      onChange={(e) => setTitle(e.target.value)}
                      style={S.input}
                    />
                  </div>
                  <div>
                    <label htmlFor="paper-text-input" style={{ display: "block", fontSize: 13, fontWeight: 600, color: C.textSec, marginBottom: 8 }}>
                      Paper text
                    </label>
                    <textarea
                      id="paper-text-input"
                      value={text}
                      disabled={running}
                      placeholder="Paste the abstract, introduction or full text of the paper…"
                      aria-invalid={inputError ? true : undefined}
                      onChange={(e) => {
                        setText(e.target.value);
                        setInputError("");
                      }}
                      style={{ ...S.textarea, borderColor: inputError ? C.red : undefined }}
                    />
                    <div style={{ fontSize: 12, color: C.textMuted, marginTop: 7 }}>
                      {text.trim().length.toLocaleString()} characters
                      {text.length > MAX_SUMMARY_CHARS ? ` · only the first ${MAX_SUMMARY_CHARS.toLocaleString()} are summarized` : ""}
                    </div>
                  </div>
                </div>
              )}

              {inputError && (
                <div role="alert" style={{ fontSize: 12.5, color: C.red, fontWeight: 600, marginTop: 10 }}>
                  {inputError}
                </div>
              )}

              <div style={{ display: "flex", gap: 10, marginTop: 18, flexWrap: "wrap" }}>
                <button type="submit" disabled={running} style={running ? S.btnPrimaryDisabled : S.btnPrimary}>
                  {running ? (
                    <>
                      <Loader2 size={14} style={{ animation: "spin 0.7s linear infinite" }} />
                      Summarizing…
                    </>
                  ) : (
                    <>
                      Summarize Paper <ArrowRight size={14} />
                    </>
                  )}
                </button>
                {running && (
                  <button type="button" onClick={handleCancel} style={S.btnSecondary}>
                    <Ban size={14} /> Cancel
                  </button>
                )}
              </div>
            </form>

            {running && (
              <div
                role="status"
                aria-live="polite"
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  padding: "16px 20px",
                  borderRadius: 12,
                  background: "rgba(99,102,241,0.05)",
                  border: "1px solid rgba(99,102,241,0.15)",
                  marginTop: 24,
                }}
              >
                <Loader2 size={16} color={C.accent} style={{ animation: "spin 0.7s linear infinite", flexShrink: 0 }} />
                <span style={{ fontSize: 13.5, color: C.textSec }}>{stage || "Working…"}</span>
              </div>
            )}

            {phase === "error" && (
              <div
                role="alert"
                style={{
                  display: "flex",
                  alignItems: "flex-start",
                  gap: 10,
                  padding: "16px 18px",
                  borderRadius: 12,
                  background: C.redBg,
                  border: "1px solid rgba(220,38,38,0.2)",
                  marginTop: 24,
                }}
              >
                <AlertTriangle size={16} color={C.red} style={{ marginTop: 1, flexShrink: 0 }} />
                <div style={{ flex: 1 }}>
                  <div style={{ fontSize: 13.5, color: C.red, fontWeight: 700, marginBottom: 4 }}>Couldn&apos;t summarize this paper</div>
                  <div style={{ fontSize: 13, color: C.red, marginBottom: 10 }}>{runError}</div>
                  <button
                    type="button"
                    onClick={handleReset}
                    style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 700, color: C.red, background: "rgba(220,38,38,0.1)", border: "none", borderRadius: 8, padding: "7px 13px", cursor: "pointer", fontFamily: "inherit" }}
                  >
                    <RotateCcw size={12} /> Dismiss
                  </button>
                </div>
              </div>
            )}
          </>
        )}

        {phase === "done" && view && (
          <>
            <h1
              style={{
                fontFamily: "'DM Serif Display', serif",
                fontSize: "clamp(28px, 3vw, 44px)",
                letterSpacing: "-0.02em",
                color: "var(--text-primary)",
                lineHeight: 1.15,
                marginBottom: 14,
                overflowWrap: "anywhere",
              }}
            >
              {view.source}
            </h1>

            <div style={{ display: "flex", gap: 10, marginBottom: view.truncated ? 14 : 32, flexWrap: "wrap" }}>
              <span className="tag tag-indigo">AI summary</span>
              {view.ingested && (
                <span className="tag" style={{ background: "var(--bg-base)", color: "var(--text-muted)", border: "1px solid var(--border-subtle)" }}>
                  Added to your library
                </span>
              )}
            </div>

            {view.truncated && (
              <p style={{ fontSize: 12.5, color: "var(--text-muted)", marginBottom: 28, lineHeight: 1.6 }}>
                Long paper: this summary is based on the first {MAX_SUMMARY_CHARS.toLocaleString()} characters.
              </p>
            )}

            {view.summary.key_concepts.length > 0 && (
              <div
                style={{
                  padding: "18px 22px",
                  borderRadius: "var(--radius-md)",
                  background: "rgba(99,102,241,0.05)",
                  border: "1px solid rgba(99,102,241,0.15)",
                  marginBottom: 32,
                }}
              >
                <div style={{ fontSize: 11, fontWeight: 700, letterSpacing: "0.08em", textTransform: "uppercase", color: "var(--accent-prism)", marginBottom: 10 }}>
                  Key Concepts
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 7 }}>
                  {view.summary.key_concepts.map((c) => (
                    <span key={c} className="tag tag-indigo">
                      {c}
                    </span>
                  ))}
                </div>
              </div>
            )}

            <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
              {sections
                .filter((section) => view.summary[section.key].trim())
                .map((section, i) => (
                  <motion.div
                    key={section.label}
                    initial={{ opacity: 0, y: 12 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ delay: i * 0.1, duration: 0.4 }}
                    className="card"
                    style={{ padding: 28 }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 16 }}>
                      <div
                        style={{
                          width: 36,
                          height: 36,
                          borderRadius: 10,
                          background: "var(--bg-base)",
                          border: "1px solid var(--border-subtle)",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                        }}
                      >
                        <section.icon size={16} color="var(--text-secondary)" />
                      </div>
                      <div style={{ fontFamily: "'DM Serif Display', serif", fontSize: 20, color: "var(--text-primary)" }}>{section.label}</div>
                      <span className={`tag ${section.tagClass}`} style={{ marginLeft: "auto" }}>
                        {section.tag}
                      </span>
                    </div>
                    <p
                      style={{
                        color: "var(--text-secondary)",
                        lineHeight: 1.75,
                        fontFamily: section.key === "tldr" ? "'DM Serif Display', serif" : "inherit",
                        fontStyle: section.key === "tldr" ? "italic" : "normal",
                        fontSize: section.key === "tldr" ? 17 : 14,
                      }}
                    >
                      {view.summary[section.key]}
                    </p>
                  </motion.div>
                ))}
            </div>

            <div style={{ marginTop: 32, display: "flex", gap: 12, flexWrap: "wrap" }}>
              {view.ingested && (
                <Link href="/workspace" style={{ textDecoration: "none" }}>
                  <button className="btn-primary">
                    Query This Paper <ArrowRight size={14} />
                  </button>
                </Link>
              )}
              {view.ingested && (
                <Link href="/library" style={{ textDecoration: "none" }}>
                  <button className="btn-secondary">View Library</button>
                </Link>
              )}
              <button className="btn-secondary" onClick={handleReset}>
                Summarize Another Paper
              </button>
            </div>
          </>
        )}
      </motion.div>
    </main>
  );
}
