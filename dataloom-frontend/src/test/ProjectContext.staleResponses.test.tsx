import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { getProjectDetails } from "../api";
import { ProjectProvider, useProjectContext } from "../context/ProjectContext";

vi.mock("../api", () => ({
  getProjectDetails: vi.fn(),
}));

const mockGetProjectDetails = vi.mocked(getProjectDetails);

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

function projectResponse(projectId: string, label: string) {
  return {
    project_id: projectId,
    filename: label,
    file_path: `${projectId}.csv`,
    columns: [`${label} column`],
    rows: [[label]],
    dtypes: { [`${label} column`]: "string" },
    page: 1,
    page_size: 50,
    row_count: 1,
    total_rows: 1,
    total_pages: 1,
  };
}

describe("ProjectContext stale refresh responses", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
  });

  it("keeps project B selected and displayed when project A resolves afterward", async () => {
    const requestA = deferred<ReturnType<typeof projectResponse>>();
    const requestB = deferred<ReturnType<typeof projectResponse>>();
    mockGetProjectDetails.mockImplementation((projectId) =>
      projectId === "project-A" ? requestA.promise : requestB.promise,
    );
    const { result } = renderHook(() => useProjectContext(), { wrapper: ProjectProvider });

    act(() => result.current.setProjectInfo("project-A", "Project A"));
    let loadA!: Promise<void>;
    act(() => {
      loadA = result.current.refreshProject("project-A");
    });

    act(() => result.current.setProjectInfo("project-B", "Project B"));
    let loadB!: Promise<void>;
    act(() => {
      loadB = result.current.refreshProject("project-B");
    });

    await act(async () => {
      requestB.resolve(projectResponse("project-B", "Project B"));
      await loadB;
    });
    await act(async () => {
      requestA.resolve(projectResponse("project-A", "Project A"));
      await loadA;
    });

    expect(result.current.projectId).toBe("project-B");
    expect(result.current.projectName).toBe("Project B");
    expect(result.current.columns).toEqual(["Project B column"]);
    expect(result.current.rows).toEqual([["Project B"]]);
    expect(result.current.dtypes).toEqual({ "Project B column": "string" });
  });

  it("keeps the latest requested data when same-project responses resolve out of order", async () => {
    const olderRequest = deferred<ReturnType<typeof projectResponse>>();
    const newerRequest = deferred<ReturnType<typeof projectResponse>>();
    mockGetProjectDetails
      .mockReturnValueOnce(olderRequest.promise)
      .mockReturnValueOnce(newerRequest.promise);
    const { result } = renderHook(() => useProjectContext(), { wrapper: ProjectProvider });
    act(() => result.current.setProjectInfo("project-A", "Project A"));

    let olderLoad!: Promise<void>;
    let newerLoad!: Promise<void>;
    act(() => {
      olderLoad = result.current.refreshProject("project-A", 1);
      newerLoad = result.current.refreshProject("project-A", 2);
    });

    await act(async () => {
      newerRequest.resolve({ ...projectResponse("project-A", "Latest"), page: 2 });
      await newerLoad;
    });
    await act(async () => {
      olderRequest.resolve({ ...projectResponse("project-A", "Older"), page: 1 });
      await olderLoad;
    });

    expect(result.current.projectName).toBe("Latest");
    expect(result.current.rows).toEqual([["Latest"]]);
    expect(result.current.page).toBe(2);
  });

  it("does not let an older request clear loading while the latest request is pending", async () => {
    const olderRequest = deferred<ReturnType<typeof projectResponse>>();
    const newerRequest = deferred<ReturnType<typeof projectResponse>>();
    mockGetProjectDetails
      .mockReturnValueOnce(olderRequest.promise)
      .mockReturnValueOnce(newerRequest.promise);
    const { result } = renderHook(() => useProjectContext(), { wrapper: ProjectProvider });
    act(() => result.current.setProjectInfo("project-A", "Project A"));

    let olderLoad!: Promise<void>;
    let newerLoad!: Promise<void>;
    act(() => {
      olderLoad = result.current.refreshProject("project-A");
      newerLoad = result.current.refreshProject("project-A");
    });

    await act(async () => {
      olderRequest.resolve(projectResponse("project-A", "Older"));
      await olderLoad;
    });
    expect(result.current.loading).toBe(true);
    expect(result.current.rows).toEqual([]);

    await act(async () => {
      newerRequest.resolve(projectResponse("project-A", "Latest"));
      await newerLoad;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.rows).toEqual([["Latest"]]);
  });
});
