import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import usePreviewSave from "../hooks/usePreviewSave";

const mockConfirmPreview = vi.fn(() => true);
const mockRefreshProject = vi.fn().mockResolvedValue(undefined);
const mockMarkDataChanged = vi.fn();
const mockRefreshLogs = vi.fn();
const mockTransformProject = vi.fn().mockResolvedValue({});
const mockPendingTransform = {
  projectId: "proj-1",
  payload: { operation_type: "filter" },
};

vi.mock("../api", () => ({
  transformProject: (...args: unknown[]) => mockTransformProject(...args),
}));

vi.mock("../context/ProjectContext", () => ({
  useProjectContext: () => ({
    projectId: "proj-1",
    projectSessionId: 1,
    confirmPreview: mockConfirmPreview,
    refreshProject: mockRefreshProject,
    markDataChanged: mockMarkDataChanged,
    isCurrentProjectSession: (id: string, sessionId: number) => id === "proj-1" && sessionId === 1,
    pageSize: 50,
    pendingTransform: mockPendingTransform,
  }),
}));

vi.mock("../context/HistoryRefreshContext", () => ({
  useHistoryRefresh: () => ({
    refreshLogs: mockRefreshLogs,
  }),
}));

describe("usePreviewSave", () => {
  it("calls markDataChanged after saving a previewed transform", async () => {
    const clearError = vi.fn();
    const handleError = vi.fn();
    const onClose = vi.fn();

    const { result } = renderHook(() => usePreviewSave({ clearError, handleError, onClose }));

    await act(async () => {
      await result.current.handleSave();
    });

    expect(mockTransformProject).toHaveBeenCalledWith(
      "proj-1",
      { operation_type: "filter" },
      { preview: false },
    );
    expect(mockConfirmPreview).toHaveBeenCalledWith("proj-1", 1);
    expect(mockRefreshProject).toHaveBeenCalledWith("proj-1", 1, 50);
    expect(mockMarkDataChanged).toHaveBeenCalledTimes(1);
    expect(mockRefreshLogs).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
