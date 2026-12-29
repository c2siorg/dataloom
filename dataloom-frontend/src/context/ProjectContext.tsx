import {
  createContext,
  useContext,
  useState,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  type ReactNode,
} from "react";
import { getProjectDetails, type CellValue, type TransformationInput } from "../api";
import { clampPageSize, DEFAULT_PAGE_SIZE } from "../utils/pagination";

export type { CellValue };

/** Pagination metadata as the backend spells it, plus the camelCase alias. */
export interface PaginationInfo {
  page?: number;
  page_size?: number;
  total_rows?: number;
  total_pages?: number;
  pageSize?: number;
}

/** The table state captured on entering preview mode, restored on cancel. */
export interface PreviewSnapshot {
  columns: string[];
  rows: CellValue[][];
  dtypes: Record<string, string>;
  totalRows: number;
  totalPages: number;
  page: number;
  pageSize: number;
}

/** The transform awaiting confirmation while preview mode is active. */
export interface PendingTransform {
  projectId: string;
  payload: TransformationInput;
}

/** Options accepted by {@link ProjectContextValue.updateData}. */
export interface UpdateDataOptions {
  dtypes?: Record<string, string>;
  resetColumnOrder?: boolean;
}

/** Project state and actions shared across the workspace. */
export interface ProjectContextValue {
  projectId: string | null;
  projectName: string;
  columns: string[];
  rows: CellValue[][];
  dtypes: Record<string, string>;
  columnOrder: number[];
  deleteProjectOrder: (projectId: string) => void;
  loading: boolean;
  error: string | null;
  dataVersion: number;
  totalRows: number;
  totalPages: number;
  updatePageSizePreference: (newPageSize: number) => void;
  page: number;
  pageSize: number;
  refreshProject: (id?: string, targetPage?: number, preferredSize?: number) => Promise<void>;
  /**
   * Bump `dataVersion` without new rows in hand, for content changed elsewhere
   * (e.g. by a background job) and reloaded through `refreshProject`, which
   * does not bump it on its own.
   */
  markDataChanged: (expectedProjectId?: string, expectedSessionId?: number) => void;
  updateData: (columns: string[], rows: CellValue[][], options?: UpdateDataOptions) => void;
  setProjectInfo: (id: string | null, name?: string) => void;
  setPaginationData: (paginationInfo: PaginationInfo) => void;
  isPreviewMode: boolean;
  previewSnapshot: PreviewSnapshot | null;
  pendingTransform: PendingTransform | null;
  setIsPreviewMode: (isPreviewMode: boolean) => void;
  setPreviewSnapshot: (snapshot: PreviewSnapshot | null) => void;
  setPendingTransform: (transform: PendingTransform | null) => void;
  enterPreviewMode: (
    previewColumns: string[],
    previewRows: CellValue[][],
    previewDtypes?: Record<string, string>,
    transformInfo?: PendingTransform | null,
    paginationInfo?: PaginationInfo,
  ) => void;
  updatePreviewPage: (
    previewColumns: string[],
    previewRows: CellValue[][],
    previewDtypes?: Record<string, string>,
    paginationInfo?: PaginationInfo,
  ) => void;
  cancelPreview: () => void;
  confirmPreview: (expectedProjectId?: string, expectedSessionId?: number) => boolean;
  isCurrentProjectSession: (id: string, sessionId: number) => boolean;
  projectSessionId: number;
  setColumnOrder: (order: number[]) => void;
}

const ProjectContext = createContext<ProjectContextValue | null>(null);

/**
 * Hook to access project state and actions.
 */
// eslint-disable-next-line react-refresh/only-export-components
export function useProjectContext() {
  const context = useContext(ProjectContext);
  if (!context) throw new Error("useProjectContext must be used within ProjectProvider");
  return context;
}

/**
 * Provides project state and data-fetching actions to the component tree.
 */
export function ProjectProvider({ children }: { children: ReactNode }) {
  const [projectId, setProjectId] = useState<string | null>(null);
  const selectedProjectIdRef = useRef<string | null>(null);
  const projectSessionIdRef = useRef(0);
  const refreshSequenceRef = useRef(0);
  const [projectName, setProjectName] = useState("");
  const [columns, setColumns] = useState<string[]>([]);
  const [rows, setRows] = useState<CellValue[][]>([]);
  const [dtypes, setDtypes] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isPreviewMode, setIsPreviewMode] = useState(false);
  const [previewSnapshot, setPreviewSnapshot] = useState<PreviewSnapshot | null>(null);
  const [pendingTransform, setPendingTransform] = useState<PendingTransform | null>(null);

  // Monotonic counter bumped on every content mutation (via updateData), used to
  // key derived caches (e.g. column profiles). Pagination does not touch it, so
  // paging never invalidates those caches.
  const [dataVersion, setDataVersion] = useState(0);

  const [totalRows, setTotalRows] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(() => {
    try {
      // Clamp on read, not just on write: a user who hit the pre-fix bug may
      // already have an out-of-range value (e.g. a dataset's full row count)
      // persisted from before the backend enforced ge=1, le=100. Hydrating it
      // unclamped would send an out-of-range page_size on the very next
      // request and get a 422 back.
      return clampPageSize(localStorage.getItem("pageSize"));
    } catch {
      return DEFAULT_PAGE_SIZE;
    }
  });

  // Initialize "columnOrders" from localStorage
  const [columnOrders, setColumnOrders] = useState<Record<string, number[]>>(() => {
    try {
      const stored = localStorage.getItem("columnOrders");
      return stored ? JSON.parse(stored) : {};
    } catch {
      return {};
    }
  });

  useEffect(() => {
    if (!projectId || columns.length === 0) return;
    const currentOrder = columnOrders[projectId];
    if (!currentOrder || currentOrder.length === 0) {
      setColumnOrders((prev) => ({
        ...prev,
        [projectId]: columns.map((_, index) => index),
      }));
    }
  }, [projectId, columns, columnOrders]);

  useEffect(() => {
    try {
      localStorage.setItem("columnOrders", JSON.stringify(columnOrders));
    } catch {
      // localStorage unavailable — fail silently
    }
  }, [columnOrders]);

  useEffect(() => {
    try {
      localStorage.setItem("pageSize", String(pageSize));
    } catch {
      // localStorage unavailable — fail silently
    }
  }, [pageSize]);

  // Clamp here too, not just on hydration: this is the write path for the user's
  // stored preference, so an out-of-range caller would otherwise put a value the
  // backend rejects (422) into both state and localStorage. Persistence is left
  // entirely to the effect above, which fires on every pageSize change.
  const updatePageSizePreference = useCallback((newPageSize: number) => {
    setPageSize(clampPageSize(newPageSize));
  }, []);

  const refreshProject = useCallback(
    async (id?: string, targetPage?: number, preferredSize?: number) => {
      const targetId = id || projectId;
      const fetchPage = targetPage || page;
      const targetSize = preferredSize || pageSize;
      if (!targetId) return;

      if (selectedProjectIdRef.current && selectedProjectIdRef.current !== targetId) return;

      const requestSequence = ++refreshSequenceRef.current;
      const isCurrentRequest = () =>
        requestSequence === refreshSequenceRef.current &&
        (!selectedProjectIdRef.current || selectedProjectIdRef.current === targetId);

      setLoading(true);
      setError(null);
      try {
        const data = await getProjectDetails(targetId, fetchPage, targetSize);
        if (!isCurrentRequest()) return;

        selectedProjectIdRef.current = data.project_id;
        setProjectId(data.project_id);
        setProjectName(data.filename);
        setColumns(data.columns);
        setRows(data.rows);
        setDtypes(data.dtypes || {});
        setTotalRows(data.total_rows);
        setTotalPages(data.total_pages);
        setPage(data.page);
        setPageSize(data.page_size);
      } catch (err) {
        if (!isCurrentRequest()) return;

        const apiError = err as { response?: { data?: { detail?: string } }; message?: string };
        setError(apiError.response?.data?.detail || apiError.message || null);
      } finally {
        if (isCurrentRequest()) setLoading(false);
      }
    },
    [projectId, page, pageSize],
  );

  const isCurrentProjectSession = useCallback(
    (id: string, sessionId: number) =>
      selectedProjectIdRef.current === id && projectSessionIdRef.current === sessionId,
    [],
  );
  const markDataChanged = useCallback((expectedProjectId?: string, expectedSessionId?: number) => {
    if (
      expectedProjectId &&
      (selectedProjectIdRef.current !== expectedProjectId ||
        (expectedSessionId !== undefined && projectSessionIdRef.current !== expectedSessionId))
    )
      return;
    setDataVersion((v) => v + 1);
  }, []);

  const updateData = useCallback(
    (newColumns: string[], newRows: CellValue[][], options: UpdateDataOptions = {}) => {
      setColumns(newColumns);
      setRows(newRows);
      setDataVersion((v) => v + 1);
      if (options.dtypes) setDtypes(options.dtypes);
      if (!projectId) return;
      setColumnOrders((prev) => {
        const existingOrder = prev[projectId];
        const shouldResetColumnOrder =
          typeof options.resetColumnOrder === "boolean"
            ? options.resetColumnOrder
            : !existingOrder || existingOrder.length !== newColumns.length;
        return {
          ...prev,
          [projectId]: shouldResetColumnOrder
            ? newColumns.map((_, index) => index)
            : (existingOrder ?? []),
        };
      });
    },
    [projectId],
  );

  const setProjectInfo = useCallback((id: string | null, name?: string) => {
    if (selectedProjectIdRef.current !== id) {
      selectedProjectIdRef.current = id;
      projectSessionIdRef.current += 1;
      refreshSequenceRef.current += 1;
      setLoading(false);
      setColumns([]);
      setRows([]);
      setDtypes({});
      setTotalRows(0);
      setTotalPages(0);
      setPage(1);
      setError(null);
      setIsPreviewMode(false);
      setPreviewSnapshot(null);
      setPendingTransform(null);
    }
    setProjectId(id);
    setProjectName(name || "");
  }, []);

  const setPaginationData = useCallback((paginationInfo: PaginationInfo) => {
    if (paginationInfo.total_rows !== undefined) {
      setTotalRows(paginationInfo.total_rows);
    }

    if (paginationInfo.total_pages !== undefined) {
      setTotalPages(paginationInfo.total_pages);
    }

    if (paginationInfo.page !== undefined) {
      setPage(paginationInfo.page);
    }

    if (paginationInfo.page_size !== undefined) {
      setPageSize(clampPageSize(paginationInfo.page_size));
    }

    if (paginationInfo.pageSize !== undefined) {
      setPageSize(clampPageSize(paginationInfo.pageSize));
    }
  }, []);

  const enterPreviewMode = useCallback(
    (
      previewColumns: string[],
      previewRows: CellValue[][],
      previewDtypes?: Record<string, string>,
      transformInfo: PendingTransform | null = null,
      paginationInfo: PaginationInfo = {},
    ) => {
      if (transformInfo && transformInfo.projectId !== selectedProjectIdRef.current) return;
      // Save the current table state into the snapshot (only on first entry;
      // a second Apply click while already in preview mode refreshes the
      // preview data but keeps the original snapshot intact).
      if (!previewSnapshot) {
        setPreviewSnapshot({
          columns,
          rows,
          dtypes,
          totalRows,
          totalPages,
          page,
          pageSize,
        });
      }

      // Update the table to show the preview data.
      setColumns(previewColumns);
      setRows(previewRows);
      if (previewDtypes) setDtypes(previewDtypes);
      setPendingTransform(transformInfo);

      // Use pagination metadata returned for the transformed preview.
      setTotalRows(paginationInfo.total_rows ?? previewRows.length);
      setTotalPages(paginationInfo.total_pages ?? 1);
      setPage(paginationInfo.page ?? 1);
      setPageSize(paginationInfo.page_size ?? pageSize);

      // Activate preview mode.
      setIsPreviewMode(true);
    },
    [columns, rows, dtypes, totalRows, totalPages, page, pageSize, previewSnapshot],
  );

  const updatePreviewPage = useCallback(
    (
      previewColumns: string[],
      previewRows: CellValue[][],
      previewDtypes?: Record<string, string>,
      paginationInfo: PaginationInfo = {},
    ) => {
      if (projectId !== selectedProjectIdRef.current) return;
      setColumns(previewColumns);
      setRows(previewRows);

      if (previewDtypes) {
        setDtypes(previewDtypes);
      }

      setTotalRows(paginationInfo.total_rows ?? previewRows.length);
      setTotalPages(paginationInfo.total_pages ?? 1);
      setPage(paginationInfo.page ?? 1);
      setPageSize(paginationInfo.page_size ?? pageSize);
    },
    [pageSize, projectId],
  );

  const cancelPreview = useCallback(() => {
    if (!previewSnapshot) return;

    // Restore the table state from the snapshot
    setColumns(previewSnapshot.columns);
    setRows(previewSnapshot.rows);
    setDtypes(previewSnapshot.dtypes);
    setTotalRows(previewSnapshot.totalRows);
    setTotalPages(previewSnapshot.totalPages);
    setPage(previewSnapshot.page);
    setPageSize(previewSnapshot.pageSize);

    // Clear the snapshot and exit preview mode
    setPreviewSnapshot(null);
    setPendingTransform(null);
    setIsPreviewMode(false);
  }, [previewSnapshot]);

  const confirmPreview = useCallback((expectedProjectId?: string, expectedSessionId?: number) => {
    if (
      expectedProjectId &&
      (selectedProjectIdRef.current !== expectedProjectId ||
        (expectedSessionId !== undefined && projectSessionIdRef.current !== expectedSessionId))
    )
      return false;
    setPreviewSnapshot(null);
    setPendingTransform(null);
    setIsPreviewMode(false);
    return true;
  }, []);

  const currentProjectSessionId = projectSessionIdRef.current;
  const enterPreviewModeForSession = useCallback(
    (
      previewColumns: string[],
      previewRows: CellValue[][],
      previewDtypes?: Record<string, string>,
      transformInfo?: PendingTransform | null,
      paginationInfo?: PaginationInfo,
    ) => {
      if (projectSessionIdRef.current !== currentProjectSessionId) return;
      enterPreviewMode(previewColumns, previewRows, previewDtypes, transformInfo, paginationInfo);
    },
    [currentProjectSessionId, enterPreviewMode],
  );

  const columnOrder = useMemo(() => {
    if (!projectId || !columnOrders[projectId]) return [];
    const stored = columnOrders[projectId];
    if (stored.length !== columns.length) return [];
    if (stored.some((idx) => idx >= columns.length || idx < 0)) return [];
    return stored;
  }, [projectId, columnOrders, columns]);

  const setColumnOrder = useCallback(
    (order: number[]) => {
      if (!projectId) return;
      setColumnOrders((prev) => ({
        ...prev,
        [projectId]: order,
      }));
    },
    [projectId],
  );

  const deleteProjectOrder = useCallback((projectId: string) => {
    setColumnOrders((prev) => {
      const updated = { ...prev };
      delete updated[projectId];
      return updated;
    });
  }, []);

  return (
    <ProjectContext.Provider
      value={{
        projectId,
        projectSessionId: currentProjectSessionId,
        projectName,
        columns,
        rows,
        dtypes,
        columnOrder,
        deleteProjectOrder,
        loading,
        error,
        dataVersion,
        totalRows,
        totalPages,
        updatePageSizePreference,
        page,
        pageSize,
        refreshProject,
        markDataChanged,
        isCurrentProjectSession,
        updateData,
        setProjectInfo,
        setPaginationData,
        isPreviewMode,
        previewSnapshot,
        pendingTransform,
        setIsPreviewMode,
        setPreviewSnapshot,
        setPendingTransform,
        enterPreviewMode: enterPreviewModeForSession,
        updatePreviewPage,
        cancelPreview,
        confirmPreview,
        setColumnOrder,
      }}
    >
      {children}
    </ProjectContext.Provider>
  );
}
