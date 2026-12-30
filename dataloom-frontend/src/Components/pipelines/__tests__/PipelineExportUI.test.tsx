import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { PipelineCard } from "../PipelineCard";
import { PipelinesTab } from "../../workspace/PipelinesTab";
import { ToastProvider } from "../../../context/ToastContext";
import { ActiveJobProvider } from "../../../context/ActiveJobContext";
import {
  exportPipelineJson,
  exportPipelineScript,
  getPipelines,
  importPipelineJson,
} from "../../../api";
import type { Pipeline } from "../../../api/pipelines";
import { downloadBlob } from "../../../utils/downloadBlob";
import { listProjectJobs } from "../../../api/jobs";

vi.mock("react-router-dom", () => ({
  useParams: () => ({ projectId: "proj-1" }),
}));

vi.mock("../../../api", () => ({
  checkPipeline: vi.fn(),
  deletePipeline: vi.fn(),
  exportPipelineScript: vi.fn(),
  exportPipelineJson: vi.fn(),
  getPipelines: vi.fn(),
  importPipelineJson: vi.fn(),
}));

vi.mock("../../../context/PanelContext", () => ({
  usePanel: () => ({ openPanel: vi.fn() }),
}));

vi.mock("../../../context/PipelineDraftContext", () => ({
  toStepInputs: (s: unknown[]) => s,
  usePipelineDraft: () => ({ steps: [] }),
}));

vi.mock("../DraftSequence", () => ({
  DraftSequence: () => <div data-testid="draft-sequence" />,
}));
vi.mock("../EligibilityCheck", () => ({
  EligibilityCheck: () => <div data-testid="eligibility-check" />,
}));
vi.mock("../HistoryList", () => ({
  HistoryList: () => <div data-testid="history-list" />,
}));
vi.mock("../SaveBar", () => ({
  SaveBar: () => <div data-testid="save-bar" />,
}));

vi.mock("../../../api/jobs", async () => {
  const actual = await vi.importActual<typeof import("../../../api/jobs")>("../../../api/jobs");
  return {
    ...actual,
    getJob: vi.fn(() => new Promise(() => {})),
    listProjectJobs: vi.fn(),
  };
});

vi.mock("../../../api/pipelines", () => ({
  checkPipeline: vi.fn(),
  deletePipeline: vi.fn(),
  exportPipelineScript: vi.fn(),
  exportPipelineJson: vi.fn(),
}));

vi.mock("../../../utils/downloadBlob", () => ({
  downloadBlob: vi.fn(),
}));

vi.mock("../../../context/ProjectContext", () => ({
  useProjectContext: () => ({
    refreshProject: vi.fn(),
    markDataChanged: vi.fn(),
    page: 1,
    pageSize: 50,
  }),
}));

vi.mock("../../../context/HistoryRefreshContext", () => ({
  useHistoryRefresh: () => ({ refreshLogs: vi.fn(), refreshCheckpoints: vi.fn() }),
}));

const samplePipeline: Pipeline = {
  id: "pipe-42",
  name: "Clean Sales!",
  description: "Filter and sort",
  created_at: "2026-12-01T00:00:00Z",
  steps: [{ step_order: 0, action_type: "filter", action_details: {} }],
};

beforeEach(() => {
  vi.clearAllMocks();
  (listProjectJobs as unknown as Mock).mockResolvedValue([]);
  (getPipelines as unknown as Mock).mockResolvedValue([]);
});

describe("PipelineCard export actions", () => {
  it("downloads standalone pandas script when Export .py is clicked", async () => {
    const blob = new Blob(["import pandas as pd\n"], { type: "text/x-python" });
    (exportPipelineScript as unknown as Mock).mockResolvedValue(blob);

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelineCard pipeline={samplePipeline} projectId="proj-1" onDeleted={vi.fn()} />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /Export \.py/i }));
    await waitFor(() => {
      expect(exportPipelineScript).toHaveBeenCalledWith("pipe-42");
      expect(downloadBlob).toHaveBeenCalledWith(blob, "Clean_Sales.py");
    });
  });

  it("downloads portable JSON when Export JSON is clicked", async () => {
    const blob = new Blob(['{"version":1}'], { type: "application/json" });
    (exportPipelineJson as unknown as Mock).mockResolvedValue(blob);

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelineCard pipeline={samplePipeline} projectId="proj-1" onDeleted={vi.fn()} />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /Export JSON/i }));
    await waitFor(() => {
      expect(exportPipelineJson).toHaveBeenCalledWith("pipe-42");
      expect(downloadBlob).toHaveBeenCalledWith(blob, "Clean_Sales.json");
    });
  });

  it("shows an error toast when script export fails", async () => {
    (exportPipelineScript as unknown as Mock).mockRejectedValue(new Error("Export failed"));

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelineCard pipeline={samplePipeline} projectId="proj-1" onDeleted={vi.fn()} />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /Export \.py/i }));
    await waitFor(() => {
      expect(screen.getByText(/Failed to export pandas script/i)).toBeInTheDocument();
      expect(downloadBlob).not.toHaveBeenCalled();
    });
  });

  it("parses Blob error detail when JSON export fails", async () => {
    const payload = JSON.stringify({ detail: "Unsupported step in pipeline" });
    const errorBlob = new Blob([payload], { type: "application/json" });
    Object.defineProperty(errorBlob, "text", {
      value: () => Promise.resolve(payload),
    });
    (exportPipelineJson as unknown as Mock).mockRejectedValue({
      response: { data: errorBlob },
    });

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelineCard pipeline={samplePipeline} projectId="proj-1" onDeleted={vi.fn()} />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /Export JSON/i }));
    await waitFor(() => {
      expect(screen.getByText(/Unsupported step in pipeline/i)).toBeInTheDocument();
      expect(downloadBlob).not.toHaveBeenCalled();
    });
  });
  it("keeps export buttons enabled while another project write job is active", async () => {
    (listProjectJobs as unknown as Mock).mockResolvedValue([
      {
        id: "job-1",
        project_id: "proj-1",
        kind: "pipelineRun",
        is_exclusive: true,
        status: "running",
        params: { pipeline_id: "other-pipe" },
        progress: { current: 0, total: 1, message: "Running" },
        result: null,
        error: null,
        cancel_requested: false,
        created_at: "2026-12-01T00:00:00Z",
        started_at: "2026-12-01T00:00:00Z",
        finished_at: null,
      },
    ]);

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelineCard pipeline={samplePipeline} projectId="proj-1" onDeleted={vi.fn()} />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Apply to this project/i })).toBeDisabled();
    });
    expect(screen.getByRole("button", { name: /Export \.py/i })).not.toBeDisabled();
    expect(screen.getByRole("button", { name: /Export JSON/i })).not.toBeDisabled();
  });
});

describe("PipelinesTab JSON import flow", () => {
  const makeJsonFile = (content: string, name = "pipe.json") => {
    const file = new File([content], name, { type: "application/json" });
    Object.defineProperty(file, "text", {
      value: () => Promise.resolve(content),
    });
    return file;
  };

  it("shows friendly error toast on invalid JSON syntax and non-object JSON", async () => {
    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelinesTab />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    const input = screen.getByLabelText("Import pipeline JSON file") as HTMLInputElement;

    fireEvent.change(input, { target: { files: [makeJsonFile("{not-json")] } });
    await waitFor(() => {
      expect(
        screen.getByText(/Invalid JSON file: could not parse pipeline definition/i),
      ).toBeInTheDocument();
    });

    fireEvent.change(input, { target: { files: [makeJsonFile("[]")] } });
    await waitFor(() => {
      expect(screen.getByText(/expected a JSON object/i)).toBeInTheDocument();
    });

    fireEvent.change(input, { target: { files: [makeJsonFile("null")] } });
    await waitFor(() => {
      expect(screen.getByText(/expected a JSON object/i)).toBeInTheDocument();
    });
    expect(importPipelineJson).not.toHaveBeenCalled();
  });

  it("delegates schema validation to the backend and renders 422 detail arrays", async () => {
    (importPipelineJson as unknown as Mock).mockRejectedValue({
      response: {
        data: { detail: [{ msg: "List should have at least 1 item after validation" }] },
      },
    });

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelinesTab />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    const input = screen.getByLabelText("Import pipeline JSON file") as HTMLInputElement;
    fireEvent.change(input, {
      target: { files: [makeJsonFile(JSON.stringify({ name: "Empty", steps: [] }))] },
    });

    await waitFor(() => {
      expect(importPipelineJson).toHaveBeenCalledWith({ name: "Empty", steps: [] });
      expect(
        screen.getByText(/List should have at least 1 item after validation/i),
      ).toBeInTheDocument();
    });
  });

  it("imports valid pipeline JSON, shows success toast, reloads list, and resets file input", async () => {
    (importPipelineJson as unknown as Mock).mockResolvedValue({ id: "pipe-99", name: "My Pipe" });

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelinesTab />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    const input = screen.getByLabelText("Import pipeline JSON file") as HTMLInputElement;
    const validJson = JSON.stringify({
      version: 1,
      name: "My Pipe",
      description: "Imported",
      steps: [{ action_type: "sort", action_details: { sort_params: { column: "age" } } }],
    });

    fireEvent.change(input, { target: { files: [makeJsonFile(validJson)] } });
    await waitFor(() => {
      expect(importPipelineJson).toHaveBeenCalledWith({
        version: 1,
        name: "My Pipe",
        description: "Imported",
        steps: [{ action_type: "sort", action_details: { sort_params: { column: "age" } } }],
      });
      expect(screen.getByText(/Imported pipeline "My Pipe"/i)).toBeInTheDocument();
      expect(getPipelines).toHaveBeenCalledTimes(2);
      expect(input.value).toBe("");
    });
  });

  it("preserves unsupported file version and surfaces backend validation error", async () => {
    (importPipelineJson as unknown as Mock).mockRejectedValue({
      response: { data: { detail: "Unsupported pipeline export version: 2" } },
    });

    render(
      <ToastProvider>
        <ActiveJobProvider projectId="proj-1">
          <PipelinesTab />
        </ActiveJobProvider>
      </ToastProvider>,
    );

    const input = screen.getByLabelText("Import pipeline JSON file") as HTMLInputElement;
    const futureJson = JSON.stringify({
      version: 2,
      name: "Future Pipe",
      steps: [{ action_type: "sort", action_details: { sort_params: { column: "age" } } }],
    });

    fireEvent.change(input, { target: { files: [makeJsonFile(futureJson)] } });
    await waitFor(() => {
      expect(importPipelineJson).toHaveBeenCalledWith(
        expect.objectContaining({ version: 2, name: "Future Pipe" }),
      );
      expect(screen.getByText(/Unsupported pipeline export version: 2/i)).toBeInTheDocument();
    });
  });
});
