import { describe, it, expect } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { ProjectProvider, useProjectContext } from "../context/ProjectContext";

describe("ProjectContext — column order state", () => {
  it("setColumnOrder updates order for current project only", () => {
    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    act(() => {
      result.current.setProjectInfo("project-1", "Project 1");
    });

    act(() => {
      result.current.updateData(["City", "Amount", "Date"], [], {});
    });

    act(() => {
      result.current.setColumnOrder([2, 0, 1]);
    });

    expect(result.current.columnOrder).toEqual([2, 0, 1]);
  });

  it("switching project initializes a fresh column order", () => {
    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    act(() => {
      result.current.setProjectInfo("project-1", "Project 1");
    });

    act(() => {
      result.current.updateData(["City", "Amount", "Date"], [], {});
    });

    act(() => {
      result.current.setColumnOrder([2, 0, 1]);
    });

    expect(result.current.columnOrder).toEqual([2, 0, 1]);

    act(() => {
      result.current.setProjectInfo("project-2", "Project 2");
    });

    act(() => {
      result.current.updateData(["Name", "Score"], [], {});
    });

    expect(result.current.columnOrder).toEqual([0, 1]);
  });

  it("setColumnOrder does nothing when no projectId exists", () => {
    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    act(() => {
      result.current.setColumnOrder([2, 0, 1]);
    });

    expect(result.current.columnOrder).toEqual([]);
  });

  it("updates dtypes when options.dtypes is provided", () => {
    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    act(() => {
      result.current.updateData(["Name", "Score"], [["Ada", 42.5]], {
        dtypes: { Name: "str", Score: "float" },
      });
    });

    expect(result.current.dtypes).toEqual({
      Name: "str",
      Score: "float",
    });
  });

  it("hydrates column order from localStorage on mount", () => {
    localStorage.setItem("columnOrders", JSON.stringify({ "project-1": [2, 0, 1] }));

    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    act(() => {
      result.current.setProjectInfo("project-1", "Project 1");
    });

    act(() => {
      result.current.updateData(["City", "Amount", "Date"], [], {});
    });

    expect(result.current.columnOrder).toEqual([2, 0, 1]);

    localStorage.removeItem("columnOrders");
  });

  it("discards stale order when column count changes", () => {
    localStorage.setItem("columnOrders", JSON.stringify({ "project-1": [2, 0, 1] }));

    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    act(() => {
      result.current.setProjectInfo("project-1", "Project 1");
    });

    // Only 2 columns but stored order has 3 — should discard
    act(() => {
      result.current.updateData(["City", "Amount"], [], {});
    });

    expect(result.current.columnOrder).toEqual([0, 1]);

    localStorage.removeItem("columnOrders");
  });

  it("handles corrupted localStorage gracefully", () => {
    localStorage.setItem("columnOrders", "not-valid-json");

    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    expect(result.current.columnOrder).toEqual([]);

    localStorage.removeItem("columnOrders");
  });

  it("resets preview mode and pagination when switching to another project", () => {
    const { result } = renderHook(() => useProjectContext(), {
      wrapper: ProjectProvider,
    });

    act(() => {
      result.current.setProjectInfo("project-1", "Project 1");
      result.current.updateData(["A", "B"], [[1, 2]], { dtypes: { A: "int", B: "int" } });
      result.current.setPaginationData({ page: 4, total_pages: 5, total_rows: 250 });
      result.current.enterPreviewMode(["A"], [[1]], { A: "int" }, null, { page: 1 });
    });

    expect(result.current.isPreviewMode).toBe(true);

    act(() => {
      result.current.setProjectInfo("project-2", "Project 2");
    });

    expect(result.current.isPreviewMode).toBe(false);
    expect(result.current.pendingTransform).toBeNull();
    expect(result.current.columns).toEqual([]);
    expect(result.current.rows).toEqual([]);
    expect(result.current.dtypes).toEqual({});
    expect(result.current.page).toBe(1);
  });
});
