import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { PipelineCard } from "../PipelineCard";
import { ToastProvider } from "../../../context/ToastContext";
import { ActiveJobProvider } from "../../../context/ActiveJobContext";
import { exportPipelineJson, exportPipelineScript } from "../../../api/pipelines";
import type { Pipeline } from "../../../api/pipelines";
import { downloadBlob } from "../../../utils/downloadBlob";
import { listProjectJobs } from "../../../api/jobs";

vi.mock("../../../api/jobs", async () => {
  const actual = await vi.importActual<typeof import("../../../api/jobs")>("../../../api/jobs");
  return {
    ...actual,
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
      expect(screen.getByText(/Export failed/i)).toBeInTheDocument();
      expect(downloadBlob).not.toHaveBeenCalled();
    });
  });
});
