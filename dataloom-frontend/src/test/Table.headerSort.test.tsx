import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach, type Mock } from "vitest";

import Table from "../Components/Table";
import { ToastProvider } from "../context/ToastContext";
import { SORT } from "../constants/operationTypes";
import { transformProject } from "../api";

vi.mock("../api", () => ({
  transformProject: vi.fn(),
  getColumnProfile: vi.fn(() => Promise.resolve({})),
}));

type Pending = { projectId: string; payload: unknown } | null;

// enterPreviewMode and cancelPreview update pendingTransform like the real
// context does, since the header derives its indicator from it.
const mockContext = {
  columns: ["City", "Amount"],
  rows: [["Delhi", "420"]] as unknown[][],
  dtypes: { City: "string", Amount: "int64" },
  columnOrder: [0, 1],
  setColumnOrder: vi.fn(),
  updateData: vi.fn(),
  dataVersion: 0,
  totalRows: 1,
  totalPages: 1,
  page: 1,
  pageSize: 50,
  isPreviewMode: false,
  pendingTransform: null as Pending,
  setPaginationData: vi.fn(),
  updatePreviewPage: vi.fn(),
  refreshProject: vi.fn(),
  enterPreviewMode: vi.fn((_c: unknown, _r: unknown, _d: unknown, info: Pending) => {
    mockContext.pendingTransform = info;
    mockContext.isPreviewMode = true;
  }),
  cancelPreview: vi.fn(() => {
    mockContext.pendingTransform = null;
    mockContext.isPreviewMode = false;
  }),
  loading: false,
};

vi.mock("../context/ProjectContext", () => ({ useProjectContext: () => mockContext }));
vi.mock("../context/HistoryRefreshContext", () => ({
  useHistoryRefresh: () => ({ refreshLogs: vi.fn(), refreshCheckpoints: vi.fn() }),
}));
const openPanel = vi.fn();
vi.mock("../context/PanelContext", () => ({ usePanel: () => ({ openPanel }) }));

const tree = () => (
  <ToastProvider>
    <Table projectId="p1" />
  </ToastProvider>
);
const amount = () => screen.getByRole("button", { name: "Amount" });
const ariaSort = () => amount().closest("th")?.getAttribute("aria-sort");
const payload = (ascending: boolean) => ({
  operation_type: SORT,
  sort_params: { criteria: [{ column: "Amount", ascending }] },
});

beforeEach(() => {
  vi.clearAllMocks();
  mockContext.isPreviewMode = false;
  mockContext.pendingTransform = null;
  mockContext.totalPages = 1;
  (transformProject as Mock).mockResolvedValue({ columns: [], rows: [], dtypes: {} });
});

describe("Table header sort", () => {
  it("cycles ascending, descending, then clears, issuing the Sort form's payload", async () => {
    const view = render(tree());

    fireEvent.click(amount());
    await waitFor(() => expect(openPanel).toHaveBeenCalledWith("SortForm"));
    expect(transformProject).toHaveBeenCalledWith("p1", payload(true), {
      preview: true,
      page: 1,
      pageSize: 50,
    });
    view.rerender(tree());
    expect(ariaSort()).toBe("ascending");

    fireEvent.click(amount());
    await waitFor(() => expect(transformProject).toHaveBeenCalledTimes(2));
    expect(transformProject).toHaveBeenLastCalledWith("p1", payload(false), expect.anything());
    view.rerender(tree());
    expect(ariaSort()).toBe("descending");

    fireEvent.click(amount());
    expect(mockContext.cancelPreview).toHaveBeenCalledOnce();
    expect(transformProject).toHaveBeenCalledTimes(2);
    view.rerender(tree());
    expect(ariaSort()).toBeNull();
  });

  it("shows a toast and leaves the panel closed when the sort request fails", async () => {
    (transformProject as Mock).mockRejectedValueOnce(new Error("boom"));
    render(tree());

    fireEvent.click(amount());

    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to sort column");
    expect(openPanel).not.toHaveBeenCalled();
  });

  it("ignores a header sort response from the first A workspace after A to B to A navigation", async () => {
    let resolveSort!: (value: {
      columns: string[];
      rows: unknown[][];
      dtypes: Record<string, string>;
    }) => void;
    (transformProject as Mock).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSort = resolve;
      }),
    );
    const view = render(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );

    fireEvent.click(amount());
    expect(transformProject).toHaveBeenCalledOnce();
    view.rerender(
      <ToastProvider>
        <Table projectId="p2" />
      </ToastProvider>,
    );
    view.rerender(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );

    await act(async () => {
      resolveSort({ columns: ["Amount"], rows: [["stale"]], dtypes: { Amount: "string" } });
    });

    expect(mockContext.enterPreviewMode).not.toHaveBeenCalled();
    expect(openPanel).not.toHaveBeenCalled();
  });

  it("stays inert while another form's preview is pending", () => {
    mockContext.isPreviewMode = true;
    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };
    render(tree());

    fireEvent.click(amount());

    expect(transformProject).not.toHaveBeenCalled();
  });

  it("does not paginate a preview owned by a different project", () => {
    mockContext.isPreviewMode = true;
    mockContext.totalPages = 2;
    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };
    render(
      <ToastProvider>
        <Table projectId="p2" />
      </ToastProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));

    expect(transformProject).not.toHaveBeenCalled();
  });

  it("ignores a preview page response after navigating away and back to its project", async () => {
    let resolvePage!: (value: {
      columns: string[];
      rows: unknown[][];
      dtypes: Record<string, string>;
    }) => void;
    (transformProject as Mock).mockReturnValueOnce(
      new Promise((resolve) => {
        resolvePage = resolve;
      }),
    );
    mockContext.isPreviewMode = true;
    mockContext.totalPages = 2;
    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };
    const view = render(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(transformProject).toHaveBeenCalledWith(
      "p1",
      expect.anything(),
      expect.objectContaining({ preview: true }),
    );

    mockContext.isPreviewMode = false;
    mockContext.pendingTransform = null;
    view.rerender(
      <ToastProvider>
        <Table projectId="p2" />
      </ToastProvider>,
    );
    view.rerender(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );

    await act(async () => {
      resolvePage({ columns: ["A"], rows: [["stale A"]], dtypes: { A: "string" } });
    });

    expect(mockContext.updatePreviewPage).not.toHaveBeenCalled();
  });

  it("ignores a late preview response after the original Table unmounts and project A remounts", async () => {
    let resolvePage!: (value: Record<string, unknown>) => void;
    (transformProject as Mock).mockReturnValueOnce(
      new Promise((resolve) => {
        resolvePage = resolve;
      }),
    );
    mockContext.isPreviewMode = true;
    mockContext.totalPages = 2;
    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };

    const originalA = render(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(transformProject).toHaveBeenCalledOnce();
    originalA.unmount();

    const projectB = render(
      <ToastProvider>
        <Table projectId="p2" />
      </ToastProvider>,
    );
    projectB.unmount();

    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };
    const freshA = render(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );

    await act(async () => {
      resolvePage({
        columns: ["A"],
        rows: [["stale A"]],
        dtypes: { A: "string" },
        total_rows: 1,
        total_pages: 2,
        page: 2,
        page_size: 50,
      });
    });

    expect(mockContext.updatePreviewPage).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Next page" })).toBeEnabled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    freshA.unmount();
  });

  it("does not show a late preview error after its Table instance unmounts", async () => {
    let rejectPage!: (error: Error) => void;
    (transformProject as Mock).mockReturnValueOnce(
      new Promise((_, reject) => {
        rejectPage = reject;
      }),
    );
    mockContext.isPreviewMode = true;
    mockContext.totalPages = 2;
    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };

    const originalA = render(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    originalA.unmount();

    const projectB = render(
      <ToastProvider>
        <Table projectId="p2" />
      </ToastProvider>,
    );
    projectB.unmount();

    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };
    const freshA = render(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );

    await act(async () => {
      rejectPage(new Error("stale preview failure"));
    });

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(mockContext.updatePreviewPage).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Next page" })).toBeEnabled();
    freshA.unmount();
  });

  it("does not let an older project's request clear a newer preview's loading state", async () => {
    const deferred = () => {
      let resolve!: (value: Record<string, unknown>) => void;
      const promise = new Promise<Record<string, unknown>>((resolvePromise) => {
        resolve = resolvePromise;
      });
      return { promise, resolve };
    };
    const pageA = deferred();
    const pageB = deferred();
    (transformProject as Mock)
      .mockReturnValueOnce(pageA.promise)
      .mockReturnValueOnce(pageB.promise);
    mockContext.isPreviewMode = true;
    mockContext.totalPages = 3;
    mockContext.pendingTransform = { projectId: "p1", payload: { operation_type: "filter" } };
    const view = render(
      <ToastProvider>
        <Table projectId="p1" />
      </ToastProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    mockContext.pendingTransform = { projectId: "p2", payload: { operation_type: "sort" } };
    view.rerender(
      <ToastProvider>
        <Table projectId="p2" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();

    await act(async () => {
      pageA.resolve({
        columns: ["A"],
        rows: [["stale"]],
        dtypes: { A: "string" },
        total_rows: 3,
        total_pages: 3,
        page: 2,
        page_size: 50,
      });
    });

    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();

    await act(async () => {
      pageB.resolve({
        columns: ["B"],
        rows: [["current"]],
        dtypes: { B: "string" },
        total_rows: 3,
        total_pages: 3,
        page: 2,
        page_size: 50,
      });
    });

    expect(screen.getByRole("button", { name: "Next page" })).toBeEnabled();
  });
});
