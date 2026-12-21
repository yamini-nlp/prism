import Badge from "@/components/ui/Badge";
import type { EvalDatasetLabel } from "@/lib/evalRuns";

export function datasetText(dataset: EvalDatasetLabel | null | undefined): string {
  if (!dataset || dataset.kind === "default") return "Default dataset";
  return dataset.deleted ? `${dataset.name} (deleted)` : dataset.name;
}

export default function DatasetBadge({ dataset }: { dataset: EvalDatasetLabel | null | undefined }) {
  const custom = dataset?.kind === "custom";
  return (
    <span className="inline-flex items-center gap-2">
      <Badge tone={custom ? "brand" : "neutral"}>{custom ? "Custom" : "Default"}</Badge>
      <span className="text-[13px] text-[var(--text-secondary)]">{datasetText(dataset)}</span>
    </span>
  );
}