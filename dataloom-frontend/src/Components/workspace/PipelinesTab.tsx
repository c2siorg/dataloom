import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { useParams } from "react-router-dom";
import { LuPlus, LuUpload, LuWorkflow, LuX } from "react-icons/lu";
import { getPipelines, importPipelineJson } from "../../api";
import { previewPipelineStep, type Pipeline, type PipelineApplyResult } from "../../api/pipelines";
import { usePanel } from "../../context/PanelContext";
import { toStepInputs, usePipelineDraft } from "../../context/PipelineDraftContext";
import { useToast } from "../../context/ToastContext";
import type { WorkspaceTab } from "../../context/WorkspaceTabsContext";
import { getErrorMessage } from "../../utils/errorUtils";
import { DraftSequence } from "../pipelines/DraftSequence";
import { EligibilityCheck } from "../pipelines/EligibilityCheck";
import { HistoryList } from "../pipelines/HistoryList";
import { PipelineCard } from "../pipelines/PipelineCard";
import { SaveBar } from "../pipelines/SaveBar";
import { Section } from "../pipelines/Section";
import { STEP_BUILDER_PANEL } from "../pipelines/PipelineStepBuilderPanel";

/**
 * Pipelines tab — a full-page, numbered form for building a reusable pipeline:
 * choose steps (from history or built from scratch in the docked builder), check
 * eligibility against the current project, then name and save. Saved pipelines are
 * listed below with their steps and apply/check/delete actions.
 */
export function PipelinesTab() {
  const { projectId } = useParams() as { projectId: string };
  const { openPanel } = usePanel();
  const { steps } = usePipelineDraft();
  const { showToast } = useToast();
  const [pipelines, setPipelines] = useState<Pipeline[]>([]);
  const [previewIndex, setPreviewIndex] = useState<number | null>(null);
  const [previewPage, setPreviewPage] = useState(1);
  const [previewData, setPreviewData] = useState<PipelineApplyResult | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const loadPipelines = useCallback(async () => {
    try {
      setPipelines(await getPipelines());
    } catch {
      setPipelines([]);
    }
  }, []);

  useEffect(() => {
    loadPipelines();
  }, [loadPipelines]);

  useEffect(() => {
    if (previewIndex === null || previewIndex >= steps.length) {
      setPreviewIndex(null);
      setPreviewData(null);
      setPreviewError(null);
      return;
    }
    let cancelled = false;
    setPreviewLoading(true);
    setPreviewError(null);
    previewPipelineStep(projectId, toStepInputs(steps), previewIndex, previewPage, 10)
      .then((res) => {
        if (!cancelled) setPreviewData(res);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          const msg =
            (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
            "Failed to preview step.";
          setPreviewError(msg);
          setPreviewData(null);
        }
      })
      .finally(() => {
        if (!cancelled) setPreviewLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, steps, previewIndex, previewPage]);

  const handleSelectStep = (index: number) => {
    if (previewIndex === index) {
      setPreviewIndex(null);
    } else {
      setPreviewPage(1);
      setPreviewIndex(index);
    }
  };

  const handleImportFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;

    const MAX_IMPORT_BYTES = 2 * 1024 * 1024;
    if (file.size > MAX_IMPORT_BYTES) {
      showToast("Pipeline JSON file is too large (max 2 MB).", "error");
      return;
    }

    setImporting(true);
    try {
      const text = await file.text();
      let raw: unknown;
      try {
        raw = JSON.parse(text);
      } catch {
        showToast("Invalid JSON file: could not parse pipeline definition.", "error");
        return;
      }

      if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
        showToast("Invalid pipeline JSON file: expected a JSON object.", "error");
        return;
      }

      const obj = raw as Record<string, unknown>;
      const name = typeof obj.name === "string" ? obj.name.trim() : "";
      const rawSteps = obj.steps;
      if (!name || !Array.isArray(rawSteps) || rawSteps.length === 0) {
        showToast("Invalid pipeline JSON file: missing name or steps.", "error");
        return;
      }

      const validSteps: { action_type: string; action_details: Record<string, unknown> }[] = [];
      for (const s of rawSteps) {
        if (typeof s !== "object" || s === null || Array.isArray(s)) {
          showToast("Invalid pipeline JSON file: each step must be an object.", "error");
          return;
        }
        const stepObj = s as Record<string, unknown>;
        if (
          typeof stepObj.action_type !== "string" ||
          !stepObj.action_type.trim() ||
          typeof stepObj.action_details !== "object" ||
          stepObj.action_details === null ||
          Array.isArray(stepObj.action_details)
        ) {
          showToast(
            "Invalid pipeline JSON file: each step requires action_type and action_details.",
            "error",
          );
          return;
        }
        validSteps.push({
          action_type: stepObj.action_type.trim(),
          action_details: stepObj.action_details as Record<string, unknown>,
        });
      }

      await importPipelineJson({
        ...(obj.version !== undefined ? { version: obj.version as number } : {}),
        name,
        description: typeof obj.description === "string" ? obj.description : null,
        steps: validSteps,
      });
      showToast(`Imported pipeline "${name}".`, "success");
      await loadPipelines();
    } catch (err) {
      showToast(getErrorMessage(err, "Failed to import pipeline JSON."), "error");
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="flex-1 space-y-8 overflow-auto p-6">
      <header>
        <h1 className="flex items-center gap-2 text-lg font-semibold text-foreground">
          <LuWorkflow className="h-5 w-5" />
          Build a pipeline
        </h1>
        <p className="text-sm text-muted-foreground">
          Assemble an ordered set of transformations once, then replay it on any project.
        </p>
      </header>

      <Section n={1} title="Choose transformations" hint="Add steps in the order they should run.">
        <div className="grid gap-6 lg:grid-cols-2">
          <div className="space-y-3">
            <button
              type="button"
              onClick={() => openPanel(STEP_BUILDER_PANEL)}
              className="flex w-full items-center justify-center gap-1.5 rounded-md border border-app-border px-3 py-2 text-sm text-foreground hover:bg-surface-hover"
            >
              <LuPlus className="h-4 w-4" />
              Build a step from scratch
            </button>
            <HistoryList projectId={projectId} />
          </div>
          <div>
            <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">
              Your pipeline
            </p>
            <DraftSequence selectedIndex={previewIndex} onSelectStep={handleSelectStep} />
            {previewIndex !== null && (
              <div className="mt-3 rounded-md border border-app-border p-3">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-xs font-medium text-foreground">
                    Preview after step {previewIndex + 1}
                    {previewData?.total_rows !== undefined
                      ? ` (${previewData.total_rows} rows)`
                      : ""}
                  </span>
                  <button
                    type="button"
                    aria-label="Close step preview"
                    onClick={() => setPreviewIndex(null)}
                    className="rounded p-1 text-muted-foreground hover:bg-surface-hover"
                  >
                    <LuX className="h-3.5 w-3.5" />
                  </button>
                </div>
                {previewLoading && (
                  <p className="text-xs text-muted-foreground">Loading preview…</p>
                )}
                {previewError && <p className="text-xs text-danger">{previewError}</p>}
                {!previewLoading && previewData && (
                  <>
                    <div className="max-h-56 overflow-auto rounded border border-app-border">
                      <table className="w-full text-left text-xs">
                        <thead className="bg-surface-hover text-muted-foreground">
                          <tr>
                            {previewData.columns.map((col) => (
                              <th key={col} className="whitespace-nowrap px-2 py-1 font-medium">
                                {col}
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {previewData.rows.map((row, rIdx) => (
                            <tr key={rIdx} className="border-t border-app-border">
                              {row.map((cell, cIdx) => (
                                <td
                                  key={cIdx}
                                  className="whitespace-nowrap px-2 py-1 text-foreground"
                                >
                                  {cell === null || cell === undefined ? "" : String(cell)}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {(previewData.total_pages ?? 1) > 1 && (
                      <div className="mt-2 flex items-center justify-end gap-2 text-xs text-muted-foreground">
                        <button
                          type="button"
                          disabled={previewPage <= 1}
                          onClick={() => setPreviewPage((p) => Math.max(1, p - 1))}
                          className="rounded border border-app-border px-2 py-0.5 disabled:opacity-40"
                        >
                          Prev
                        </button>
                        <span>
                          Page {previewPage} of {previewData.total_pages}
                        </span>
                        <button
                          type="button"
                          disabled={previewPage >= (previewData.total_pages ?? 1)}
                          onClick={() => setPreviewPage((p) => p + 1)}
                          className="rounded border border-app-border px-2 py-0.5 disabled:opacity-40"
                        >
                          Next
                        </button>
                      </div>
                    )}
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      </Section>

      <Section n={2} title="Check eligibility" hint="Optional: dry-run the draft on this project.">
        <EligibilityCheck projectId={projectId} />
      </Section>

      <Section n={3} title="Name & save">
        <SaveBar projectId={projectId} onSaved={loadPipelines} />
      </Section>

      <Section n={4} title="Saved pipelines" hint="Reapply or manage the ones you’ve saved.">
        <div className="mb-3 flex justify-end">
          <input
            ref={fileInputRef}
            type="file"
            accept="application/json,.json"
            aria-label="Import pipeline JSON file"
            onChange={handleImportFile}
            className="hidden"
          />
          <button
            type="button"
            disabled={importing}
            onClick={() => fileInputRef.current?.click()}
            className="flex items-center gap-1.5 rounded-md border border-app-border px-3 py-1.5 text-xs font-medium text-foreground hover:bg-surface-hover disabled:opacity-50"
          >
            <LuUpload className="h-3.5 w-3.5" />
            {importing ? "Importing…" : "Import JSON"}
          </button>
        </div>
        {pipelines.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            No pipelines saved yet. Build one above to reuse it here.
          </p>
        ) : (
          <ul className="grid gap-2 lg:grid-cols-2">
            {pipelines.map((pipeline) => (
              <PipelineCard
                key={pipeline.id}
                pipeline={pipeline}
                projectId={projectId}
                onDeleted={loadPipelines}
              />
            ))}
          </ul>
        )}
      </Section>
    </div>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export const PIPELINES_TAB: WorkspaceTab = {
  id: "pipelines",
  title: "Pipelines",
  type: "pipelines",
  closeable: true,
};
