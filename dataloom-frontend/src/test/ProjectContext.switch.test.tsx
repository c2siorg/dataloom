import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ProjectProvider, useProjectContext } from "../context/ProjectContext";

describe("ProjectContext setProjectInfo", () => {
  it("resets rows, columns, page, and preview state when switching projects", () => {
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <ProjectProvider>{children}</ProjectProvider>
    );
    const { result } = renderHook(() => useProjectContext(), { wrapper });

    act(() => result.current.setProjectInfo("proj-a", "Project A"));
    act(() => {
      result.current.updateData(["col1"], [["val1"]], { dtypes: { col1: "str" } });
      result.current.setPaginationData({ page: 4, total_rows: 200, total_pages: 4 });
      result.current.enterPreviewMode(["col1"], [["filtered"]], undefined, {
        projectId: "proj-a",
        payload: { operation_type: "filter" },
      });
    });

    expect(result.current.isPreviewMode).toBe(true);
    expect(result.current.totalRows).toBe(1);
    expect(result.current.rows).toEqual([["filtered"]]);

    act(() => {
      result.current.setProjectInfo("proj-b", "Project B");
    });

    expect(result.current.projectId).toBe("proj-b");
    expect(result.current.columns).toEqual([]);
    expect(result.current.rows).toEqual([]);
    expect(result.current.dtypes).toEqual({});
    expect(result.current.page).toBe(1);
    expect(result.current.totalRows).toBe(0);
    expect(result.current.totalPages).toBe(0);
    expect(result.current.isPreviewMode).toBe(false);
    expect(result.current.pendingTransform).toBeNull();
  });

  it("ignores late previews and preview pages from the previous project", () => {
    const { result } = renderHook(() => useProjectContext(), { wrapper: ProjectProvider });
    act(() => result.current.setProjectInfo("proj-a"));
    const { enterPreviewMode, updatePreviewPage } = result.current;
    act(() => {
      result.current.setProjectInfo("proj-b");
      result.current.updateData(["new"], [["current"]]);
    });
    act(() => {
      enterPreviewMode(["old"], [["stale"]], undefined, {
        projectId: "proj-a",
        payload: { operation_type: "filter" },
      });
      updatePreviewPage(["old"], [["stale page"]], undefined, { page: 3 });
    });
    expect(result.current.rows).toEqual([["current"]]);
    expect(result.current.page).toBe(1);
    expect(result.current.isPreviewMode).toBe(false);
    expect(result.current.pendingTransform).toBeNull();
  });
});
