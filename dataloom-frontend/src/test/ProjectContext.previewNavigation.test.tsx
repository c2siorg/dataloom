import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ProjectProvider, useProjectContext } from "../context/ProjectContext";

vi.mock("../api", () => ({
  getProjectDetails: vi.fn(),
}));

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <ProjectProvider>{children}</ProjectProvider>
);

describe("ProjectContext preview state across project navigation", () => {
  it("clears preview state when the selected project changes", () => {
    const { result } = renderHook(() => useProjectContext(), { wrapper });

    act(() => result.current.setProjectInfo("project-a"));
    act(() => result.current.updateData(["A"], [["original A"]]));
    act(() => {
      result.current.enterPreviewMode(
        ["Preview"],
        [["preview A"]],
        {},
        { projectId: "project-a", payload: { operation_type: "filter" } },
      );
    });

    expect(result.current.isPreviewMode).toBe(true);
    expect(result.current.previewSnapshot?.rows).toEqual([["original A"]]);
    expect(result.current.pendingTransform?.projectId).toBe("project-a");

    act(() => result.current.setProjectInfo("project-b"));

    expect(result.current.projectId).toBe("project-b");
    expect(result.current.isPreviewMode).toBe(false);
    expect(result.current.previewSnapshot).toBeNull();
    expect(result.current.pendingTransform).toBeNull();
  });

  it("does not restore the previous project's snapshot when cancelling after a switch", () => {
    const { result } = renderHook(() => useProjectContext(), { wrapper });

    act(() => result.current.setProjectInfo("project-a"));
    act(() => result.current.updateData(["A"], [["original A"]]));
    act(() => {
      result.current.enterPreviewMode(
        ["Preview"],
        [["preview A"]],
        {},
        { projectId: "project-a", payload: { operation_type: "filter" } },
      );
    });
    act(() => result.current.setProjectInfo("project-b"));
    act(() => result.current.updateData(["B"], [["loaded B"]]));
    act(() => {
      result.current.cancelPreview();
    });

    expect(result.current.projectId).toBe("project-b");
    expect(result.current.columns).toEqual(["B"]);
    expect(result.current.rows).toEqual([["loaded B"]]);
  });

  it("still restores the snapshot when cancelling within the same project", () => {
    const { result } = renderHook(() => useProjectContext(), { wrapper });

    act(() => result.current.setProjectInfo("project-a"));
    act(() => result.current.updateData(["A"], [["original A"]]));
    act(() => {
      result.current.enterPreviewMode(
        ["Preview"],
        [["preview A"]],
        {},
        { projectId: "project-a", payload: { operation_type: "filter" } },
      );
    });
    act(() => {
      result.current.cancelPreview();
    });

    expect(result.current.isPreviewMode).toBe(false);
    expect(result.current.previewSnapshot).toBeNull();
    expect(result.current.pendingTransform).toBeNull();
    expect(result.current.columns).toEqual(["A"]);
    expect(result.current.rows).toEqual([["original A"]]);
  });

  it("still clears preview state when a preview is confirmed", () => {
    const { result } = renderHook(() => useProjectContext(), { wrapper });

    act(() => result.current.setProjectInfo("project-a"));
    act(() => result.current.updateData(["A"], [["original A"]]));
    act(() => {
      result.current.enterPreviewMode(
        ["Preview"],
        [["preview A"]],
        {},
        { projectId: "project-a", payload: { operation_type: "filter" } },
      );
    });
    act(() => {
      result.current.confirmPreview();
    });

    expect(result.current.isPreviewMode).toBe(false);
    expect(result.current.previewSnapshot).toBeNull();
    expect(result.current.pendingTransform).toBeNull();
  });

  it("rejects a preview callback retained by an earlier A workspace session", () => {
    const { result } = renderHook(() => useProjectContext(), { wrapper });
    act(() => result.current.setProjectInfo("project-a"));
    const enterPreviewFromFirstA = result.current.enterPreviewMode;

    act(() => result.current.setProjectInfo("project-b"));
    act(() => result.current.setProjectInfo("project-a"));
    act(() => result.current.updateData(["A"], [["current A"]]));

    act(() => {
      enterPreviewFromFirstA(
        ["Stale"],
        [["stale preview"]],
        {},
        { projectId: "project-a", payload: { operation_type: "filter" } },
      );
    });

    expect(result.current.columns).toEqual(["A"]);
    expect(result.current.rows).toEqual([["current A"]]);
    expect(result.current.isPreviewMode).toBe(false);
    expect(result.current.pendingTransform).toBeNull();
  });
});
