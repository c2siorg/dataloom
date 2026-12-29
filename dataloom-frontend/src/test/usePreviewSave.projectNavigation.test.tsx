import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { useEffect, useRef, useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { getProjectDetails, transformProject } from "../api";
import { HistoryRefreshProvider, useHistoryRefreshTokens } from "../context/HistoryRefreshContext";
import { PanelProvider, usePanel } from "../context/PanelContext";
import { ProjectProvider, useProjectContext } from "../context/ProjectContext";
import usePreviewSave from "../hooks/usePreviewSave";

vi.mock("../api", () => ({
  getProjectDetails: vi.fn(),
  transformProject: vi.fn(),
}));

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <ProjectProvider>
    <HistoryRefreshProvider>{children}</HistoryRefreshProvider>
  </ProjectProvider>
);

const useSaveAndProject = () => ({
  project: useProjectContext(),
  save: usePreviewSave({ clearError: vi.fn(), handleError: mockHandleError, onClose: mockOnClose }),
  historyTokens: useHistoryRefreshTokens(),
});

const mockHandleError = vi.fn();
const mockOnClose = vi.fn();

let lateSavePromise: Promise<void>;

function SavePanel() {
  const { handleSave } = usePreviewSave({
    clearError: vi.fn(),
    handleError: vi.fn(),
    onClose: vi.fn(),
  });
  return (
    <button
      onClick={() => {
        lateSavePromise = handleSave();
      }}
    >
      Save A preview
    </button>
  );
}

function NavigationHarness() {
  const project = useProjectContext();
  const { setProjectInfo, setIsPreviewMode, setPendingTransform } = project;
  const [selectedProject, setSelectedProject] = useState("project-a");

  useEffect(() => {
    setProjectInfo(selectedProject);
    if (selectedProject === "project-b") {
      setIsPreviewMode(true);
      setPendingTransform({
        projectId: "project-b",
        payload: { operation_type: "sort" },
      });
    } else {
      setIsPreviewMode(true);
      setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      });
    }
  }, [selectedProject, setProjectInfo, setIsPreviewMode, setPendingTransform]);

  return (
    <>
      <button onClick={() => setSelectedProject("project-b")}>Navigate to B</button>
      <output data-testid="pending-transform">{project.pendingTransform?.projectId}</output>
      {selectedProject === "project-a" && <SavePanel />}
    </>
  );
}

function SavePanelLifecycleHarness() {
  const { activePanel, closePanel, openPanel } = usePanel();
  const project = useProjectContext();
  const { setProjectInfo, updateData, enterPreviewMode } = project;
  const seededRef = useRef(false);
  const previewSeededRef = useRef(false);
  useEffect(() => {
    if (!seededRef.current) {
      seededRef.current = true;
      setProjectInfo("project-a");
      updateData(["A"], [["original"]]);
      return;
    }
    if (previewSeededRef.current) return;
    previewSeededRef.current = true;
    enterPreviewMode(
      ["A"],
      [["preview"]],
      { A: "string" },
      { projectId: "project-a", payload: { operation_type: "filter" } },
    );
  }, [setProjectInfo, updateData, enterPreviewMode]);

  return (
    <>
      <button onClick={() => openPanel("SavePanel")}>Open save panel</button>
      {activePanel === "SavePanel" && <SavePanelWithClose onClose={closePanel} />}
      <output data-testid="saved-rows">{JSON.stringify(project.rows)}</output>
      <output data-testid="preview-state">{String(project.isPreviewMode)}</output>
    </>
  );
}

function SavePanelWithClose({ onClose }: { onClose: () => void }) {
  const { handleSave } = usePreviewSave({ clearError: vi.fn(), handleError: vi.fn(), onClose });
  return (
    <>
      <button
        onClick={() => {
          lateSavePromise = handleSave();
        }}
      >
        Save changes
      </button>
      <button onClick={onClose}>Close panel</button>
    </>
  );
}

describe("usePreviewSave project navigation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHandleError.mockReset();
    mockOnClose.mockReset();
  });

  it("does not save a pending transform for a different selected project", async () => {
    const { result } = renderHook(useSaveAndProject, { wrapper });

    act(() => result.current.project.setProjectInfo("project-a"));
    act(() =>
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      }),
    );
    act(() => result.current.project.setProjectInfo("project-b"));
    // Simulate a stale value arriving from an old render or caller.
    act(() =>
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      }),
    );

    await act(async () => result.current.save.handleSave());

    expect(transformProject).not.toHaveBeenCalled();
  });

  it("confirms a successfully saved preview and refreshes its project", async () => {
    vi.mocked(transformProject).mockResolvedValueOnce(
      {} as Awaited<ReturnType<typeof transformProject>>,
    );
    let resolveRefresh!: (value: Awaited<ReturnType<typeof getProjectDetails>>) => void;
    vi.mocked(getProjectDetails).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRefresh = resolve;
      }),
    );
    const refreshedProject = {
      project_id: "project-a",
      filename: "project-a.csv",
      file_path: "project-a.csv",
      row_count: 1,
      columns: ["A"],
      rows: [["saved"]],
      dtypes: { A: "string" },
      page: 1,
      page_size: 50,
      total_rows: 1,
      total_pages: 1,
    } as Awaited<ReturnType<typeof getProjectDetails>>;
    const { result } = renderHook(useSaveAndProject, { wrapper });

    act(() => result.current.project.setProjectInfo("project-a"));
    act(() => {
      result.current.project.setIsPreviewMode(true);
      result.current.project.setPreviewSnapshot({
        columns: ["A"],
        rows: [["original"]],
        dtypes: { A: "string" },
        totalRows: 1,
        totalPages: 1,
        page: 1,
        pageSize: 50,
      });
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      });
    });

    const initialLogsToken = result.current.historyTokens.logsToken;
    const initialDataVersion = result.current.project.dataVersion;
    let savePromise!: Promise<void>;
    act(() => {
      savePromise = result.current.save.handleSave();
    });
    await waitFor(() => expect(getProjectDetails).toHaveBeenCalledOnce());

    // confirmPreview clears the pending transform before the project refresh resolves.
    expect(result.current.project.isPreviewMode).toBe(false);
    expect(result.current.project.pendingTransform).toBeNull();

    await act(async () => {
      resolveRefresh(refreshedProject);
      await savePromise;
    });

    expect(transformProject).toHaveBeenCalledWith(
      "project-a",
      { operation_type: "filter" },
      { preview: false },
    );
    expect(result.current.project.isPreviewMode).toBe(false);
    expect(result.current.project.previewSnapshot).toBeNull();
    expect(result.current.project.pendingTransform).toBeNull();
    expect(result.current.project.rows).toEqual([["saved"]]);
    expect(result.current.project.dataVersion).toBe(initialDataVersion + 1);
    expect(result.current.historyTokens.logsToken).toBe(initialLogsToken + 1);
    expect(mockOnClose).toHaveBeenCalledOnce();
  });

  it("lets a newer same-project save supersede an older in-flight save", async () => {
    let resolveFirst!: (value: Awaited<ReturnType<typeof transformProject>>) => void;
    let resolveSecond!: (value: Awaited<ReturnType<typeof transformProject>>) => void;
    vi.mocked(transformProject)
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveFirst = resolve;
        }),
      )
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveSecond = resolve;
        }),
      );
    vi.mocked(getProjectDetails).mockResolvedValueOnce({
      project_id: "project-a",
      filename: "project-a.csv",
      file_path: "project-a.csv",
      row_count: 1,
      columns: ["A"],
      rows: [["saved by newer operation"]],
      dtypes: { A: "string" },
      page: 1,
      page_size: 50,
      total_rows: 1,
      total_pages: 1,
    } as Awaited<ReturnType<typeof getProjectDetails>>);
    const { result } = renderHook(useSaveAndProject, { wrapper });

    act(() => result.current.project.setProjectInfo("project-a"));
    act(() => {
      result.current.project.setIsPreviewMode(true);
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      });
    });
    const initialLogsToken = result.current.historyTokens.logsToken;
    let firstSave!: Promise<void>;
    let secondSave!: Promise<void>;
    act(() => {
      firstSave = result.current.save.handleSave();
      secondSave = result.current.save.handleSave();
    });

    await act(async () => {
      resolveFirst({} as Awaited<ReturnType<typeof transformProject>>);
      await firstSave;
    });

    expect(result.current.project.isPreviewMode).toBe(true);
    expect(getProjectDetails).not.toHaveBeenCalled();
    expect(mockOnClose).not.toHaveBeenCalled();

    await act(async () => {
      resolveSecond({} as Awaited<ReturnType<typeof transformProject>>);
      await secondSave;
    });

    expect(result.current.project.rows).toEqual([["saved by newer operation"]]);
    expect(result.current.historyTokens.logsToken).toBe(initialLogsToken + 1);
    expect(mockOnClose).toHaveBeenCalledOnce();
  });

  it("does not clear the new project's preview when an old save finishes late", async () => {
    let resolveSave!: (value: Awaited<ReturnType<typeof transformProject>>) => void;
    vi.mocked(transformProject).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSave = resolve;
      }),
    );
    const { result } = renderHook(useSaveAndProject, { wrapper });

    act(() => result.current.project.setProjectInfo("project-a"));
    act(() => {
      result.current.project.setIsPreviewMode(true);
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      });
    });

    let savePromise!: Promise<void>;
    act(() => {
      savePromise = result.current.save.handleSave();
    });
    act(() => result.current.project.setProjectInfo("project-b"));
    act(() => {
      result.current.project.setIsPreviewMode(true);
      result.current.project.setPendingTransform({
        projectId: "project-b",
        payload: { operation_type: "sort" },
      });
    });

    await act(async () => {
      resolveSave({} as Awaited<ReturnType<typeof transformProject>>);
      await savePromise;
    });

    expect(result.current.project.isPreviewMode).toBe(true);
    expect(result.current.project.pendingTransform).toEqual({
      projectId: "project-b",
      payload: { operation_type: "sort" },
    });
    expect(getProjectDetails).not.toHaveBeenCalled();
  });

  it("does not clear a new Project A preview when an earlier A save finishes after A to B to A", async () => {
    let resolveSave!: (value: Awaited<ReturnType<typeof transformProject>>) => void;
    vi.mocked(transformProject).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSave = resolve;
      }),
    );
    const { result } = renderHook(useSaveAndProject, { wrapper });
    act(() => {
      result.current.project.setProjectInfo("project-a");
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      });
    });

    let savePromise!: Promise<void>;
    act(() => {
      savePromise = result.current.save.handleSave();
    });
    act(() => result.current.project.setProjectInfo("project-b"));
    act(() => result.current.project.setProjectInfo("project-a"));
    act(() => {
      result.current.project.setIsPreviewMode(true);
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "sort" },
      });
    });

    await act(async () => {
      resolveSave({} as Awaited<ReturnType<typeof transformProject>>);
      await savePromise;
    });

    expect(result.current.project.isPreviewMode).toBe(true);
    expect(result.current.project.pendingTransform).toEqual({
      projectId: "project-a",
      payload: { operation_type: "sort" },
    });
    expect(getProjectDetails).not.toHaveBeenCalled();
  });

  it("does not report a failed Project A save after navigating to Project B", async () => {
    let rejectSave!: (reason: Error) => void;
    vi.mocked(transformProject).mockReturnValueOnce(
      new Promise((_, reject) => {
        rejectSave = reject;
      }),
    );
    const { result } = renderHook(useSaveAndProject, { wrapper });

    act(() => result.current.project.setProjectInfo("project-a"));
    act(() => result.current.project.updateData(["A"], [["original A"]]));
    act(() =>
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      }),
    );
    let savePromise!: Promise<void>;
    act(() => {
      savePromise = result.current.save.handleSave();
    });
    act(() => result.current.project.setProjectInfo("project-b"));
    act(() =>
      result.current.project.setPendingTransform({
        projectId: "project-b",
        payload: { operation_type: "sort" },
      }),
    );

    await act(async () => {
      rejectSave(new Error("Project A save failed"));
      await savePromise;
    });

    expect(mockHandleError).not.toHaveBeenCalled();
    expect(result.current.project.projectId).toBe("project-b");
    expect(result.current.project.pendingTransform?.projectId).toBe("project-b");
  });

  it("does not refresh logs or close Project A's panel when its refresh finishes after navigation", async () => {
    vi.mocked(transformProject).mockResolvedValueOnce(
      {} as Awaited<ReturnType<typeof transformProject>>,
    );
    let resolveRefresh!: (value: Awaited<ReturnType<typeof getProjectDetails>>) => void;
    vi.mocked(getProjectDetails).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRefresh = resolve;
      }),
    );
    const { result } = renderHook(useSaveAndProject, { wrapper });

    act(() => result.current.project.setProjectInfo("project-a"));
    act(() =>
      result.current.project.setPendingTransform({
        projectId: "project-a",
        payload: { operation_type: "filter" },
      }),
    );
    const initialLogsToken = result.current.historyTokens.logsToken;
    const initialDataVersion = result.current.project.dataVersion;
    let savePromise!: Promise<void>;
    act(() => {
      savePromise = result.current.save.handleSave();
    });
    await waitFor(() => expect(getProjectDetails).toHaveBeenCalledOnce());

    act(() => result.current.project.setProjectInfo("project-b"));
    act(() =>
      result.current.project.setPendingTransform({
        projectId: "project-b",
        payload: { operation_type: "sort" },
      }),
    );
    act(() => result.current.project.updateData(["B"], [["current B"]]));

    await act(async () => {
      resolveRefresh({
        project_id: "project-a",
        filename: "project-a.csv",
        file_path: "project-a.csv",
        row_count: 1,
        columns: ["A"],
        rows: [["saved"]],
        dtypes: { A: "string" },
        page: 1,
        page_size: 50,
        total_rows: 1,
        total_pages: 1,
      } as Awaited<ReturnType<typeof getProjectDetails>>);
      await savePromise;
    });

    expect(result.current.historyTokens.logsToken).toBe(initialLogsToken);
    expect(result.current.project.projectId).toBe("project-b");
    expect(result.current.project.columns).toEqual(["B"]);
    expect(result.current.project.rows).toEqual([["current B"]]);
    expect(result.current.project.dataVersion).toBe(initialDataVersion + 1);
    expect(result.current.project.pendingTransform?.projectId).toBe("project-b");
    expect(mockOnClose).not.toHaveBeenCalled();
  });

  it("ignores a save response after navigation unmounts its panel", async () => {
    let resolveSave!: (value: Awaited<ReturnType<typeof transformProject>>) => void;
    vi.mocked(transformProject).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSave = resolve;
      }),
    );
    render(
      <ProjectProvider>
        <HistoryRefreshProvider>
          <NavigationHarness />
        </HistoryRefreshProvider>
      </ProjectProvider>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("pending-transform")).toHaveTextContent("project-a"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Save A preview" }));
    fireEvent.click(screen.getByRole("button", { name: "Navigate to B" }));
    await waitFor(() =>
      expect(screen.getByTestId("pending-transform")).toHaveTextContent("project-b"),
    );

    await act(async () => {
      resolveSave({} as Awaited<ReturnType<typeof transformProject>>);
      await lateSavePromise;
    });

    expect(screen.getByTestId("pending-transform")).toHaveTextContent("project-b");
    expect(getProjectDetails).not.toHaveBeenCalled();
  });

  it("refreshes persisted project state when the panel closes during save", async () => {
    let resolveSave!: (value: Awaited<ReturnType<typeof transformProject>>) => void;
    vi.mocked(transformProject).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSave = resolve;
      }),
    );
    vi.mocked(getProjectDetails).mockResolvedValueOnce({
      project_id: "project-a",
      filename: "project-a.csv",
      file_path: "project-a.csv",
      row_count: 1,
      columns: ["A"],
      rows: [["saved"]],
      dtypes: { A: "string" },
      page: 1,
      page_size: 50,
      total_rows: 1,
      total_pages: 1,
    } as Awaited<ReturnType<typeof getProjectDetails>>);
    render(
      <ProjectProvider>
        <PanelProvider projectId="project-a">
          <HistoryRefreshProvider>
            <SavePanelLifecycleHarness />
          </HistoryRefreshProvider>
        </PanelProvider>
      </ProjectProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Open save panel" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    fireEvent.click(screen.getByRole("button", { name: "Close panel" }));
    expect(screen.queryByRole("button", { name: "Save changes" })).not.toBeInTheDocument();

    await act(async () => {
      resolveSave({} as Awaited<ReturnType<typeof transformProject>>);
      await lateSavePromise;
    });

    await waitFor(() => expect(screen.getByTestId("saved-rows")).toHaveTextContent('[["saved"]]'));
    expect(screen.getByTestId("preview-state")).toHaveTextContent("false");
    expect(getProjectDetails).toHaveBeenCalledWith("project-a", 1, 50);
  });
});
