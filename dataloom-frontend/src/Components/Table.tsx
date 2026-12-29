import ContextMenu from "./ContextMenu";
import { useContextMenu } from "../hooks/useContextMenu";
import {
  useState,
  useMemo,
  useRef,
  useLayoutEffect,
  type ReactNode,
  type KeyboardEvent,
  useCallback,
} from "react";
import {
  ArrowDown,
  ArrowUp,
  ChevronLeft,
  ChevronRight,
  ChevronsLeft,
  ChevronsRight,
} from "lucide-react";
import { transformProject, type CellValue, type TransformationInput } from "../api";
import { useProjectContext } from "../context/ProjectContext";
import { useHistoryRefresh } from "../context/HistoryRefreshContext";
import { useActiveWriteJob, useProjectReadsOnHold } from "../context/ActiveJobContext";
import {
  ADD_COLUMN,
  ADD_ROW,
  CHANGE_CELL_VALUE,
  DELETE_COLUMN,
  DELETE_ROW,
  RENAME_COLUMN,
  SORT,
} from "../constants/operationTypes";
import { sortCriteriaOf } from "./forms/transformFormProps";
import InputDialog from "./common/InputDialog";
import Toast from "./common/Toast";
import DtypeBadge from "./common/DtypeBadge";
import ColumnProfileCard from "./profiling/ColumnProfileCard";
import TableSkeleton from "./common/TableSkeleton";
import useColumnProfiles from "../hooks/useColumnProfiles";
import { useColumnWindow } from "../hooks/useColumnWindow";
import { useToast } from "../context/ToastContext";
import { usePanel } from "../context/PanelContext";

/** Above this many data columns, only the columns in view are rendered. */
export const VIRTUALIZE_COLUMN_THRESHOLD = 50;
/** Fixed width in px of every data column while columns are virtualized. */
export const COLUMN_WIDTH = 160;
/** Width in px of the sticky S.No. column (Tailwind `w-16`). */
const SERIAL_COLUMN_WIDTH = 64;
/** Columns rendered past each edge of the viewport. */
const COLUMN_OVERSCAN = 3;

/** A single table cell value, as the API layer defines it. */
type Cell = CellValue;

/** Backend transform response: rows may be arrays or column-keyed objects. */
interface TransformResponse {
  columns: string[];
  rows: Array<Cell[] | Record<string, Cell>>;
  dtypes?: Record<string, string>;
}

type ToastType = "success" | "error" | "info" | "warning";

interface ToastState {
  message: string;
  type: ToastType;
}

interface InputConfig {
  message: string;
  defaultValue: string;
  onSubmit: (value: string) => void | Promise<void>;
}

interface EditingCell {
  rowIndex: number;
  cellIndex: number;
}

/** Context payload carried by the right-click context menu. */
type ContextData = { type: "column"; columnIndex: number } | { type: "row"; rowIndex: number };

interface MenuButtonProps {
  children: ReactNode;
  onClick: () => void;
}

const MenuButton = ({ children, onClick }: MenuButtonProps) => (
  <button
    role="menuitem"
    className="block w-full text-left text-sm text-foreground px-3 py-1.5 hover:bg-surface-hover cursor-pointer rounded-md transition-colors duration-150 whitespace-nowrap"
    onClick={onClick}
  >
    {children}
  </button>
);

/** Normalize backend rows (arrays or column-keyed objects) to value arrays. */
function normalizeRows(rows: Array<Cell[] | Record<string, Cell>>): Cell[][] {
  return rows.map((row) => (Array.isArray(row) ? row : Object.values(row)));
}

interface TableProps {
  projectId: string;
  showColumnProfiles?: boolean;
}

const Table = ({ projectId, showColumnProfiles = false }: TableProps) => {
  const {
    columns: ctxColumns,
    rows: ctxRows,
    dtypes,
    updateData,
    columnOrder,
    setColumnOrder,
    dataVersion,
    totalRows,
    totalPages,
    page,
    pageSize,
    isPreviewMode,
    pendingTransform,
    enterPreviewMode,
    cancelPreview,
    setPaginationData,
    updatePreviewPage,
    refreshProject,
    loading,
  } = useProjectContext();
  const { refreshLogs } = useHistoryRefresh();
  const { openPanel } = usePanel();
  // While a job may be rewriting the project, any read of it would wait for the
  // job's write lock; hold off paging and profile fetches until the job ends.
  const readsOnHold = useProjectReadsOnHold();
  const heldByJob = useActiveWriteJob() !== null;
  const [editingCell, setEditingCell] = useState<EditingCell | null>(null);
  const [editValue, setEditValue] = useState("");
  const { isOpen, position, contextData, open, close } = useContextMenu<ContextData>();

  const [inputConfig, setInputConfig] = useState<InputConfig | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);

  const [draggedColIndex, setDraggedColIndex] = useState<number | null>(null);
  const [hoveredTargetIndex, setHoveredTargetIndex] = useState<number | null>(null);

  const [previewLoading, setPreviewLoading] = useState(false);
  // Derived from the pending preview, so a sort applied from the panel shows it too.
  const sortCriteria = sortCriteriaOf(pendingTransform?.payload);
  const headerSort = sortCriteria?.length === 1 ? sortCriteria[0] : undefined;
  const previewRequestIdRef = useRef(0);
  const mountedRef = useRef(true);
  const currentProjectIdRef = useRef(projectId);
  const previousProjectIdRef = useRef(projectId);
  currentProjectIdRef.current = projectId;
  useLayoutEffect(() => {
    if (previousProjectIdRef.current === projectId) return;
    previousProjectIdRef.current = projectId;
    previewRequestIdRef.current += 1;
    setPreviewLoading(false);
  }, [projectId]);

  useLayoutEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      previewRequestIdRef.current += 1;
    };
  }, []);

  // Per-column profiles for the "Columns" toggle. dataVersion is the change
  // signal (bumped on any content edit), so cached profiles refresh after a
  // transform or cell edit but survive pagination.
  const { profiles, loading: profilesLoading } = useColumnProfiles(
    projectId,
    showColumnProfiles && ctxColumns.length > 0 && !readsOnHold,
    dataVersion,
  );

  // The API types response rows as CellValue[][]; this component also handles
  // the column-keyed object form, so narrow to the local superset here.
  const applyTransform = (input: TransformationInput) =>
    transformProject(projectId, input) as unknown as Promise<TransformResponse>;

  const safeOrder = useMemo(() => {
    return columnOrder.length === ctxColumns.length ? columnOrder : ctxColumns.map((_, i) => i);
  }, [columnOrder, ctxColumns]);

  const columns = useMemo(
    () =>
      ctxColumns.length === 0 ? [] : ["S.No.", ...safeOrder.map((i) => ctxColumns[i] as string)],
    [ctxColumns, safeOrder],
  );

  const data = useMemo(
    () =>
      ctxRows.map((row, index) => [
        (page - 1) * pageSize + index + 1,
        ...safeOrder.map((i) => row[i]),
      ]),
    [ctxRows, page, pageSize, safeOrder],
  );

  // Wide datasets render only the columns in view. The column being edited or
  // dragged stays rendered, so scrolling away does not unmount it mid-gesture.
  const scrollRef = useRef<HTMLDivElement>(null);
  const pinnedColumns: number[] = [];
  if (editingCell) pinnedColumns.push(editingCell.cellIndex - 1);
  if (draggedColIndex !== null) pinnedColumns.push(draggedColIndex);
  const columnWindow = useColumnWindow(scrollRef, {
    enabled: ctxColumns.length > VIRTUALIZE_COLUMN_THRESHOLD,
    columnCount: ctxColumns.length,
    columnWidth: COLUMN_WIDTH,
    leadingOffset: SERIAL_COLUMN_WIDTH,
    overscan: COLUMN_OVERSCAN,
    pinned: pinnedColumns,
  });

  // Fixed widths and truncation apply only while virtualized. Otherwise these
  // are undefined or empty, so the grid renders exactly as it always has.
  const fixedWidth = columnWindow
    ? { width: COLUMN_WIDTH, minWidth: COLUMN_WIDTH, maxWidth: COLUMN_WIDTH }
    : undefined;
  const truncate = columnWindow ? " truncate" : "";

  /**
   * Render one row's cells. While virtualized, S.No. (index 0) always renders
   * and two spacers stand in for the columns outside the window. Indices passed
   * to `render` are always absolute display indices.
   */
  const windowColumns = <T,>(
    items: T[],
    Spacer: "th" | "td",
    render: (item: T, index: number) => ReactNode,
  ) => {
    if (!columnWindow) return items.map(render);

    const { start, end, leftPad, rightPad } = columnWindow;
    const spacer = (side: "left" | "right", width: number) => (
      <Spacer
        key={`${side}-spacer`}
        aria-hidden="true"
        className="p-0 border-0"
        style={{ width, minWidth: width, maxWidth: width }}
      />
    );
    const cells = [render(items[0] as T, 0), spacer("left", leftPad)];
    // Window indices count data columns; data column d is display index d + 1.
    for (let index = start + 1; index <= end; index++) {
      cells.push(render(items[index] as T, index));
    }
    cells.push(spacer("right", rightPad));
    return cells;
  };

  const updateTableData = (response: TransformResponse) => {
    const { columns, rows, dtypes: newDtypes } = response;
    setPaginationData({ page: 1 });
    // updateData resets the saved column order when the column count changes,
    // which covers add/delete column; rename and row ops keep the order.
    updateData(columns, normalizeRows(rows), { dtypes: newDtypes });
    // Every Table transform is persisted, so refresh any open Logs tab.
    refreshLogs();
  };

  const handleAddRow = async (index: number, position: "above" | "below") => {
    try {
      const globalIndex = (page - 1) * pageSize + index;
      const targetIndex = position === "above" ? globalIndex : globalIndex + 1;
      const response = await applyTransform({
        operation_type: ADD_ROW,
        row_params: { index: targetIndex },
      });
      updateTableData(response);
      refreshProject(projectId, 1, pageSize);
    } catch {
      setToast({
        message: "Failed to add row. Please try again.",
        type: "error",
      });
    }
  };

  const handleAddColumn = (index: number, position: "before" | "after") => {
    if (position === "before" && index === 0) {
      setToast({
        message: "Cannot add a column before the S.No. column.",
        type: "error",
      });
      return;
    }

    setInputConfig({
      message: "Enter column name:",
      defaultValue: "",
      onSubmit: async (newColumnName) => {
        if (!newColumnName) {
          setInputConfig(null);
          return;
        }

        try {
          let backendIndex: number; // Normalized index
          if (index === 0) {
            backendIndex = 0;
          } else {
            const displayDataIndex = index - 1;
            const baseIndex = columnOrder[displayDataIndex] as number;
            backendIndex = position === "before" ? baseIndex : baseIndex + 1;
          }
          const response = await applyTransform({
            operation_type: ADD_COLUMN,
            add_col_params: { index: backendIndex, name: newColumnName },
          });
          updateTableData(response);
          refreshProject(projectId, 1, pageSize);
        } catch {
          setToast({
            message: "Failed to add column. Please try again.",
            type: "error",
          });
        }

        setInputConfig(null);
      },
    });
  };

  const handleDeleteRow = async (index: number) => {
    try {
      const globalIndex = (page - 1) * pageSize + index;
      const response = await applyTransform({
        operation_type: DELETE_ROW,
        row_params: { index: globalIndex },
      });
      updateTableData(response);
      refreshProject(projectId, 1, pageSize);
    } catch {
      setToast({
        message: "Failed to delete row. Please try again.",
        type: "error",
      });
    }
  };

  const handleRenameColumn = (index: number) => {
    if (index === 0) {
      setToast({
        message: "Cannot rename the S.No. column.",
        type: "error",
      });
      return;
    }

    setInputConfig({
      message: "Enter new column name:",
      defaultValue: "",
      onSubmit: async (newName) => {
        if (!newName) {
          setInputConfig(null);
          return;
        }

        try {
          const displayDataIndex = index - 1;
          const backendIndex = columnOrder[displayDataIndex] as number; // Normalized index
          const response = await applyTransform({
            operation_type: RENAME_COLUMN,
            rename_col_params: { col_index: backendIndex, new_name: newName },
          });
          updateTableData(response);
          refreshProject(projectId, 1, pageSize);
        } catch {
          setToast({
            message: "Failed to rename column. Please try again.",
            type: "error",
          });
        }

        setInputConfig(null);
      },
    });
  };

  const handleDeleteColumn = async (index: number) => {
    if (index === 0) {
      setToast({
        message: "Cannot delete the S.No. column.",
        type: "error",
      });
      return;
    }

    try {
      const displayDataIndex = index - 1;
      const backendIndex = columnOrder[displayDataIndex] as number; // Normalized index
      const response = await applyTransform({
        operation_type: DELETE_COLUMN,
        del_col_params: { index: backendIndex },
      });
      updateTableData(response);
      refreshProject(projectId, 1, pageSize);
    } catch {
      setToast({
        message: "Failed to delete column. Please try again.",
        type: "error",
      });
    }
  };

  const stopEditing = () => {
    setEditingCell(null);
    setEditValue("");
  };

  const handleEditCell = async (rowIndex: number, cellIndex: number, newValue: string) => {
    const currentValue = data[rowIndex]?.[cellIndex];
    const normalizedCurrentValue = currentValue == null ? "" : String(currentValue);

    // Do not send a transformation request when the value was not changed.
    if (newValue === normalizedCurrentValue) {
      stopEditing();
      return;
    }

    try {
      const backendColIndex =
        cellIndex === 0
          ? 0
          : columnOrder.length > 0
            ? (columnOrder[cellIndex - 1] as number) + 1
            : cellIndex;

      const globalRowIndex = (page - 1) * pageSize + rowIndex;
      const response = await applyTransform({
        operation_type: CHANGE_CELL_VALUE,
        change_cell_value: {
          col_index: backendColIndex,
          row_index: globalRowIndex,
          fill_value: newValue,
        },
      });

      updateTableData(response);
      refreshProject(projectId, 1, pageSize);
      stopEditing();
    } catch {
      setToast({
        message: "Failed to edit cell. Please try again.",
        type: "error",
      });
    }
  };

  const handleInputKeyDown = (
    e: KeyboardEvent<HTMLInputElement>,
    rowIndex: number,
    cellIndex: number,
  ) => {
    if (e.key === "Enter") {
      handleEditCell(rowIndex, cellIndex, editValue);
    } else if (e.key === "Escape") {
      setEditingCell(null);
      setEditValue("");
      stopEditing();
    }
  };

  const handleHeaderSort = async (column: string) => {
    // Inert while something else owns the grid: an open menu, a cell edit, a refresh or preview
    // request in flight, or another form's preview. A header sort is the one this grid owns.
    if (isOpen || editingCell || loading || previewLoading || (isPreviewMode && !headerSort))
      return;
    if (headerSort?.column === column && !headerSort.ascending) return cancelPreview();

    const ascending = headerSort?.column !== column;
    const payload = { operation_type: SORT, sort_params: { criteria: [{ column, ascending }] } };
    const requestId = ++previewRequestIdRef.current;
    const requestProjectId = projectId;
    setPreviewLoading(true);
    try {
      const res = await transformProject(projectId, payload, { preview: true, page: 1, pageSize });
      if (
        !mountedRef.current ||
        requestId !== previewRequestIdRef.current ||
        currentProjectIdRef.current !== requestProjectId
      ) {
        return;
      }
      enterPreviewMode(res.columns, res.rows, res.dtypes, { projectId, payload }, res);
      // The Sort panel carries Save Changes and Cancel for the pending preview.
      openPanel("SortForm");
    } catch {
      if (
        mountedRef.current &&
        requestId === previewRequestIdRef.current &&
        currentProjectIdRef.current === requestProjectId
      ) {
        setToast({ message: "Failed to sort column. Please try again.", type: "error" });
      }
    } finally {
      if (mountedRef.current && requestId === previewRequestIdRef.current) setPreviewLoading(false);
    }
  };

  const handleCellClick = (rowIndex: number, cellIndex: number, cellValue: Cell) => {
    if (isPreviewMode) return;

    if (cellIndex !== 0) {
      setEditingCell({ rowIndex, cellIndex });
      // Coerce null/undefined (missing cells now serialize to null) to "" so the
      // controlled input stays controlled and never renders the literal "null".
      setEditValue(cellValue == null ? "" : String(cellValue));
    }
  };

  const fetchPreviewPage = useCallback(
    async (targetPage: number, targetPageSize: number) => {
      if (!pendingTransform || pendingTransform.projectId !== currentProjectIdRef.current) return;

      const requestId = ++previewRequestIdRef.current;

      setPreviewLoading(true);

      try {
        const response = (await transformProject(
          pendingTransform.projectId,
          pendingTransform.payload,
          {
            preview: true,
            page: targetPage,
            pageSize: targetPageSize,
          },
        )) as unknown as TransformResponse & {
          total_rows: number;
          total_pages: number;
          page: number;
          page_size: number;
        };

        // Ignore stale responses from older requests.
        if (
          requestId !== previewRequestIdRef.current ||
          currentProjectIdRef.current !== pendingTransform.projectId
        ) {
          return;
        }

        updatePreviewPage(response.columns, normalizeRows(response.rows), response.dtypes, {
          total_rows: response.total_rows,
          total_pages: response.total_pages,
          page: response.page,
          page_size: response.page_size,
        });
      } catch {
        // Ignore errors from stale requests.
        if (
          requestId !== previewRequestIdRef.current ||
          currentProjectIdRef.current !== pendingTransform.projectId
        ) {
          return;
        }

        setToast({
          message: "Failed to load preview page. Please try again.",
          type: "error",
        });
      } finally {
        // Only the latest request controls the loading state.
        if (
          requestId === previewRequestIdRef.current &&
          currentProjectIdRef.current === pendingTransform.projectId
        ) {
          setPreviewLoading(false);
        }
      }
    },
    [pendingTransform, updatePreviewPage],
  );

  const handlePageChange = async (newPage: number) => {
    if (isPreviewMode) {
      if (previewLoading) return;

      await fetchPreviewPage(newPage, pageSize);
      return;
    }

    setPaginationData({ page: newPage });
    refreshProject(projectId, newPage, pageSize);
  };

  const handlePageSizeChange = async (newSize: number) => {
    if (isPreviewMode) {
      if (previewLoading) return;

      await fetchPreviewPage(1, newSize);
      return;
    }

    setPaginationData({ page: 1, page_size: newSize });
    refreshProject(projectId, 1, newSize);
  };

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <div className="flex-1 min-h-0 overflow-hidden border-x border-b border-app-border shadow-sm">
        <div ref={scrollRef} className="h-full overflow-auto">
          {heldByJob && ctxRows.length === 0 ? (
            // Opened (or reloaded) while a job rewrites the project: the rows
            // load when it finishes, and reading now would only wait for it.
            <div
              data-testid="table-held-by-job"
              className="flex h-full items-center justify-center p-6 text-center text-sm text-muted-foreground"
            >
              The table loads when the running job finishes.
            </div>
          ) : (loading || readsOnHold) && ctxRows.length === 0 ? (
            // Only stand in when there is nothing to show. Every mutation
            // handler refreshes after updating the grid in place, and swapping
            // populated rows for a skeleton there would flash the whole table.
            // ctxColumns still survives a refresh, so the column count is real
            // whenever the schema is already known.
            <TableSkeleton
              columnCount={ctxColumns.length}
              rowCount={pageSize}
              showColumnProfiles={showColumnProfiles}
            />
          ) : (
            <table
              data-testid="data-table"
              className="min-w-full bg-surface border-separate border-spacing-0"
              // Fixed layout only takes effect when the table has an explicit width.
              style={
                columnWindow
                  ? {
                      tableLayout: "fixed",
                      width: SERIAL_COLUMN_WIDTH + ctxColumns.length * COLUMN_WIDTH,
                    }
                  : undefined
              }
              aria-colcount={columnWindow ? columns.length : undefined}
            >
              <thead className="sticky top-0 z-20 bg-surface">
                {showColumnProfiles && (
                  <tr>
                    {windowColumns(columns, "th", (column, columnIndex) => {
                      const isSerialNumber = columnIndex === 0;
                      return (
                        <th
                          key={columnIndex}
                          className={`align-top border-b border-r border-app-border ${
                            isSerialNumber
                              ? "w-16 sticky left-0 z-10 bg-surface"
                              : "bg-surface min-w-35"
                          }`}
                          style={isSerialNumber ? undefined : fixedWidth}
                          aria-colindex={columnWindow ? columnIndex + 1 : undefined}
                        >
                          {!isSerialNumber && (
                            <ColumnProfileCard
                              profile={profiles[column] ?? null}
                              loading={profilesLoading && !profiles[column]}
                            />
                          )}
                        </th>
                      );
                    })}
                  </tr>
                )}
                <tr>
                  {windowColumns(columns, "th", (column, columnIndex) => {
                    const isSerialNumber = columnIndex === 0;
                    const isDragged = !isSerialNumber && draggedColIndex === columnIndex - 1;
                    const isDropTarget = !isSerialNumber && hoveredTargetIndex === columnIndex - 1;
                    const sortDir =
                      !isSerialNumber && headerSort?.column === column
                        ? headerSort.ascending
                          ? "ascending"
                          : "descending"
                        : undefined;
                    const SortIcon = sortDir === "ascending" ? ArrowUp : ArrowDown;
                    return (
                      <th
                        key={columnIndex}
                        className={`h-6 px-0.5 py-0 border-r border-app-border text-left text-xs font-medium text-muted-foreground uppercase tracking-wider ${
                          isDropTarget ? "ring-2 ring-blue-400" : ""
                        } ${isSerialNumber ? "w-16 sticky left-0 z-10 bg-surface" : "bg-surface"}`}
                        style={isSerialNumber ? undefined : fixedWidth}
                        aria-colindex={columnWindow ? columnIndex + 1 : undefined}
                        aria-sort={sortDir}
                        onContextMenu={(e) => {
                          if (!isPreviewMode) {
                            open(e, { type: "column", columnIndex });
                          }
                        }}
                      >
                        <button
                          type="button"
                          className={`w-full text-left text-muted-foreground hover:text-foreground hover:bg-surface-hover rounded-md transition-colors duration-150 ${
                            isSerialNumber ? "" : `cursor-grab active:cursor-grabbing${truncate}`
                          } ${isDragged ? "opacity-50" : ""}`}
                          title={columnWindow && !isSerialNumber ? column : undefined}
                          draggable={!isSerialNumber}
                          onClick={() => {
                            if (!isSerialNumber) handleHeaderSort(column);
                          }}
                          onDragStart={(event) => {
                            if (isSerialNumber) return;
                            setDraggedColIndex(columnIndex - 1);
                            event.dataTransfer.effectAllowed = "move";
                          }}
                          onDragOver={(event) => {
                            if (isSerialNumber) return;
                            event.preventDefault();
                            event.dataTransfer.dropEffect = "move";
                            setHoveredTargetIndex(columnIndex - 1);
                          }}
                          onDrop={(event) => {
                            if (isSerialNumber) return;
                            event.preventDefault();
                            if (draggedColIndex === null) return;
                            const source = draggedColIndex;
                            const target = columnIndex - 1;
                            if (source === target) {
                              setHoveredTargetIndex(null);
                              return;
                            }
                            const newOrder = [...safeOrder];
                            const [moved] = newOrder.splice(source, 1);
                            newOrder.splice(target, 0, moved as number);
                            setColumnOrder(newOrder);
                            setDraggedColIndex(null);
                            setHoveredTargetIndex(null);
                          }}
                          onDragEnd={() => {
                            setDraggedColIndex(null);
                            setHoveredTargetIndex(null);
                          }}
                        >
                          {column}
                          {sortDir && (
                            <SortIcon className="inline w-3 h-3 ml-1" aria-hidden="true" />
                          )}
                        </button>
                      </th>
                    );
                  })}
                </tr>
                <tr>
                  {windowColumns(columns, "th", (column, columnIndex) => {
                    const isSerialNumber = columnIndex === 0;
                    const isDropTarget = !isSerialNumber && hoveredTargetIndex === columnIndex - 1;
                    return (
                      <th
                        key={columnIndex}
                        className={`h-5 px-0.5 py-0 border-b border-r border-app-border text-left text-[10px] leading-none ${
                          isDropTarget ? "ring-2 ring-blue-400" : ""
                        } ${isSerialNumber ? "w-16 sticky left-0 z-10 bg-surface" : "bg-surface"}`}
                        style={isSerialNumber ? undefined : fixedWidth}
                        aria-colindex={columnWindow ? columnIndex + 1 : undefined}
                        onContextMenu={(e) => open(e, { type: "column", columnIndex })}
                      >
                        {!isSerialNumber && dtypes[column] ? (
                          // empty className strips DtypeBadge's default ml-1.5 so the
                          // badge fills the dtype row flush; undefined would re-add it
                          <DtypeBadge dtype={dtypes[column]} className="" />
                        ) : null}
                      </th>
                    );
                  })}
                </tr>
              </thead>

              <tbody>
                {data.map((row, rowIndex) => (
                  <tr
                    key={rowIndex}
                    className="hover:bg-surface-hover transition-colors duration-150"
                  >
                    {windowColumns(row, "td", (cell, cellIndex) => (
                      <td
                        key={cellIndex}
                        className={`h-6 px-0.5 py-0 text-xs border-b border-r border-app-border ${
                          cellIndex === 0
                            ? "w-16 sticky left-0 z-10 bg-surface text-center font-medium text-muted-foreground"
                            : "text-foreground"
                        }`}
                        style={cellIndex === 0 ? undefined : fixedWidth}
                        aria-colindex={columnWindow ? cellIndex + 1 : undefined}
                        onContextMenu={(e) => {
                          if (!isPreviewMode) {
                            open(e, { type: "row", rowIndex });
                          }
                        }}
                      >
                        {editingCell &&
                        editingCell.rowIndex === rowIndex &&
                        editingCell.cellIndex === cellIndex ? (
                          <input
                            type="text"
                            value={editValue}
                            onChange={(e) => setEditValue(e.target.value)}
                            onBlur={() => handleEditCell(rowIndex, cellIndex, editValue)}
                            className="w-full p-1 border border-app-border rounded-md focus:ring-2 focus:ring-blue-500 focus:border-blue-500 focus:outline-none"
                            onKeyDown={(e) => handleInputKeyDown(e, rowIndex, cellIndex)}
                          />
                        ) : (
                          <div
                            onClick={() => handleCellClick(rowIndex, cellIndex, cell)}
                            className={
                              cellIndex !== 0
                                ? `cursor-pointer hover:bg-elevated px-1 py-0.5 rounded${truncate}`
                                : ""
                            }
                            title={columnWindow && cellIndex !== 0 ? String(cell ?? "") : undefined}
                          >
                            {cell}
                          </div>
                        )}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="mt-auto bg-surface border-t border-app-border z-10">
        <TablePagination
          totalRows={totalRows}
          totalPages={totalPages}
          page={page}
          pageSize={pageSize}
          onPageChange={handlePageChange}
          onPageSizeChange={handlePageSizeChange}
          isLoading={(isPreviewMode && previewLoading) || readsOnHold}
        />
      </div>

      <ContextMenu
        isOpen={isOpen}
        position={position}
        contextData={contextData}
        onClose={close}
        data-testid={contextData ? `context-menu-${contextData.type}` : "context-menu"}
        actions={(data: ContextData | null) => {
          if (!data) return null;
          if (data.type === "column")
            return (
              <>
                <MenuButton onClick={() => handleAddColumn(data.columnIndex, "before")}>
                  Add Column Before
                </MenuButton>
                <MenuButton onClick={() => handleAddColumn(data.columnIndex, "after")}>
                  Add Column After
                </MenuButton>
                <MenuButton onClick={() => handleDeleteColumn(data.columnIndex)}>
                  Delete Column
                </MenuButton>
                <MenuButton onClick={() => handleRenameColumn(data.columnIndex)}>
                  Rename Column
                </MenuButton>
              </>
            );
          if (data.type === "row")
            return (
              <>
                <MenuButton onClick={() => handleAddRow(data.rowIndex, "above")}>
                  Add Row Above
                </MenuButton>
                <MenuButton onClick={() => handleAddRow(data.rowIndex, "below")}>
                  Add Row Below
                </MenuButton>
                <MenuButton onClick={() => handleDeleteRow(data.rowIndex)}>Delete Row</MenuButton>
              </>
            );
          return null;
        }}
      />

      {inputConfig && (
        <InputDialog
          isOpen={true}
          message={inputConfig.message}
          defaultValue={inputConfig.defaultValue}
          onSubmit={inputConfig.onSubmit}
          onCancel={() => setInputConfig(null)}
        />
      )}

      {toast && (
        <div className="fixed bottom-4 right-4 z-50">
          <Toast message={toast.message} type={toast.type} onDismiss={() => setToast(null)} />
        </div>
      )}
    </div>
  );
};

export default Table;

interface TablePaginationProps {
  totalRows: number;
  totalPages: number;
  page: number;
  pageSize: number;
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
  isLoading?: boolean;
}

export function TablePagination({
  totalRows,
  totalPages,
  page,
  pageSize,
  onPageChange,
  onPageSizeChange,
  isLoading = false,
}: TablePaginationProps) {
  const [pageSizeOpen, setPageSizeOpen] = useState(false);
  const [pageInput, setPageInput] = useState(String(page));
  const pageInputRef = useRef<HTMLInputElement>(null);
  const pageSizeOptions = [10, 25, 50, 100];
  const { showToast } = useToast();

  const prevPageRef = useRef(page);
  if (prevPageRef.current !== page) {
    prevPageRef.current = page;
    setPageInput(String(page));
  }

  const handleFirst = () => {
    if (page !== 1) {
      onPageChange(1);
    }
  };

  const handlePrevious = () => {
    if (page > 1) {
      onPageChange(page - 1);
    }
  };

  const handleNext = () => {
    if (page < totalPages) {
      onPageChange(page + 1);
    }
  };

  const handleLast = () => {
    if (page !== totalPages) {
      onPageChange(totalPages);
    }
  };

  const commitPageInput = () => {
    if (isLoading) {
      return;
    }

    const input = pageInputRef.current;
    if (input && !input.reportValidity()) {
      showToast("Invalid page number", "error");
      setPageInput(String(page));
      return;
    }
    const parsed = Number(pageInput);
    if (parsed !== page) onPageChange(parsed);
  };

  const handlePageInputKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") {
      e.preventDefault();
      commitPageInput();
    }
    if (e.key === "Escape") {
      setPageInput(String(page));
    }
  };

  return (
    <div className="flex h-9 shrink-0 items-center justify-between gap-2 px-4 bg-surface text-xs sm:px-6 max-sm:py-8">
      {/* Left: Total Rows + Page Size */}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 text-muted-foreground">
        <div className="flex items-center gap-1.5">
          <span className="text-muted-foreground">Total Rows:</span>
          <span className="text-foreground">{totalRows}</span>
        </div>
        <div className="relative flex items-center gap-1.5">
          <span className="text-muted-foreground">Page Size:</span>
          <div className="relative inline-block">
            <button
              onClick={() => setPageSizeOpen(!pageSizeOpen)}
              disabled={isLoading}
              className="min-w-8.5 rounded border border-app-border px-2 py-0.5 text-center focus:outline-none focus:ring-1 focus:ring-blue-500"
            >
              {pageSize}
            </button>
            {pageSizeOpen && (
              <div className="absolute bottom-full z-10 mb-1 min-w-13 rounded-md border border-app-border bg-surface shadow-md">
                {pageSizeOptions.map((size) => (
                  <div
                    key={size}
                    onClick={() => {
                      if (isLoading) return;

                      onPageSizeChange(size);
                      setPageSizeOpen(false);
                    }}
                    className={`rounded px-3 py-1 ${
                      isLoading
                        ? "cursor-not-allowed opacity-40"
                        : "cursor-pointer hover:bg-surface-hover hover:text-blue-700"
                    }`}
                  >
                    {size}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Right: nav buttons + Page X of Y */}
      <div className="flex sm:flex-wrap items-center justify-end gap-1.5">
        <button
          onClick={handleFirst}
          disabled={page === 1 || isLoading}
          className="rounded border border-app-border p-1 transition-colors hover:bg-surface-hover focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-40"
          aria-label="First page"
        >
          <ChevronsLeft className="h-3.5 w-3.5 text-foreground" />
        </button>
        <button
          onClick={handlePrevious}
          disabled={page === 1 || isLoading}
          className="rounded border border-app-border p-1 transition-colors hover:bg-surface-hover focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-40"
          aria-label="Previous page"
        >
          <ChevronLeft className="h-3.5 w-3.5 text-foreground" />
        </button>

        {/* Page X of Y — X always editable */}
        <div className="flex items-center gap-1 text-muted-foreground select-none">
          <span className="text-muted-foreground">Page</span>
          <input
            ref={pageInputRef}
            type="number"
            min={1}
            max={totalPages}
            step={1}
            value={pageInput}
            disabled={isLoading}
            onChange={(e) => setPageInput(e.target.value)}
            onKeyDown={handlePageInputKeyDown}
            onBlur={commitPageInput}
            title={`Enter a page between 1 and ${totalPages}`}
            className="h-6 w-11 rounded border border-app-border px-1 text-center text-foreground focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-40 [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none"
            aria-label="Current page"
          />
          <span className="text-muted-foreground min-w-fit">of {totalPages}</span>
        </div>

        <button
          onClick={handleNext}
          disabled={page === totalPages || isLoading}
          className="rounded border border-app-border p-1 transition-colors hover:bg-surface-hover focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-40"
          aria-label="Next page"
        >
          <ChevronRight className="h-3.5 w-3.5 text-foreground" />
        </button>
        <button
          onClick={handleLast}
          disabled={page === totalPages || isLoading}
          className="rounded border border-app-border p-1 transition-colors hover:bg-surface-hover focus:outline-none focus:ring-1 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-40"
          aria-label="Last page"
        >
          <ChevronsRight className="h-3.5 w-3.5 text-foreground" />
        </button>
      </div>
    </div>
  );
}
