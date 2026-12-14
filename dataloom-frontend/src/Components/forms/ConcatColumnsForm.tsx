import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, useEffect, useRef, useCallback, FormEvent } from "react";
import { transformProject } from "../../api";
import { CONCAT_COLUMNS } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Button from "../common/Button";

interface SelectedColEntry {
  id: number;
  column: string;
}

const MIN_SOURCE_COLS = 2;

const ConcatColumnsForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const { columns, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } = useProjectContext();

  const [selectedEntries, setSelectedEntries] = useState<SelectedColEntry[]>([
    { id: 1, column: "" },
    { id: 2, column: "" },
  ]);
  const [nextId, setNextId] = useState(3);
  const [separator, setSeparator] = useState("");
  const [newColumn, setNewColumn] = useState("");
  const [skipNulls, setSkipNulls] = useState(true);
  const [dropSources, setDropSources] = useState(false);
  const [loading, setLoading] = useState(false);
  const { error, setError, clearError, handleError } = useError();
  const { saving, handleSave } = usePreviewSave({ clearError, handleError, onClose });

  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const addColumnEntry = useCallback(() => {
    setSelectedEntries((prev) => {
      if (columns.length > 0 && prev.length >= columns.length) return prev;
      return [...prev, { id: nextId, column: "" }];
    });
    setNextId((prev) => prev + 1);
  }, [columns.length, nextId]);

  const removeColumnEntry = useCallback((id: number) => {
    setSelectedEntries((prev) => {
      if (prev.length <= MIN_SOURCE_COLS) return prev;
      return prev.filter((item) => item.id !== id);
    });
  }, []);

  const updateColumnEntry = useCallback((id: number, column: string) => {
    setSelectedEntries((prev) => prev.map((item) => (item.id === id ? { ...item, column } : item)));
  }, []);

  const moveUp = useCallback((index: number) => {
    if (index === 0) return;
    setSelectedEntries((prev) => {
      const above = prev[index - 1];
      const current = prev[index];
      if (!above || !current) return prev;
      const next = [...prev];
      next[index - 1] = current;
      next[index] = above;
      return next;
    });
  }, []);

  const moveDown = useCallback((index: number) => {
    setSelectedEntries((prev) => {
      if (index >= prev.length - 1) return prev;
      const current = prev[index];
      const below = prev[index + 1];
      if (!current || !below) return prev;
      const next = [...prev];
      next[index] = below;
      next[index + 1] = current;
      return next;
    });
  }, []);

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    clearError();

    const chosenColumns = selectedEntries.map((item) => item.column);
    if (chosenColumns.length < MIN_SOURCE_COLS || chosenColumns.some((c) => !c || !c.trim())) {
      setError("Please select a column for every position.");
      return;
    }

    if (new Set(chosenColumns.map((c) => c.trim())).size !== chosenColumns.length) {
      setError("Selected columns must be unique.");
      return;
    }

    const trimmedNewColumn = newColumn.trim();
    if (!trimmedNewColumn) {
      setError("Please enter a name for the new column.");
      return;
    }

    if (columns.some((c) => c.trim() === trimmedNewColumn)) {
      setError(`Column '${trimmedNewColumn}' already exists.`);
      return;
    }

    setLoading(true);

    try {
      const payload = {
        operation_type: CONCAT_COLUMNS,
        concat_cols_params: {
          columns: chosenColumns,
          separator,
          new_column: trimmedNewColumn,
          skip_nulls: skipNulls,
          drop_sources: dropSources,
        },
      };
      if (captureStep(onCapture, payload)) return;

      const response = await transformProject(projectId, payload, {
        preview: true,
        page: 1,
        pageSize,
      });
      if (!mounted.current) return;
      enterPreviewMode(
        response.columns,
        response.rows,
        response.dtypes,
        { projectId, payload },
        {
          total_rows: response.total_rows,
          total_pages: response.total_pages,
          page: response.page,
          page_size: response.page_size,
        },
      );
    } catch (err) {
      if (mounted.current) handleError(err);
    } finally {
      if (mounted.current) setLoading(false);
    }
  };

  const handleCancel = () => {
    if (isPreviewMode) {
      cancelPreview();
    } else {
      onClose();
    }
  };

  const chosenSet = new Set(selectedEntries.map((item) => item.column).filter(Boolean));

  return (
    <div>
      <form onSubmit={handleSubmit} noValidate>
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground mb-1">Columns to Join:</label>
          <div className="space-y-2">
            {selectedEntries.map((item, index) => {
              const availableOptions = columns.filter(
                (col) => col === item.column || !chosenSet.has(col),
              );
              return (
                <div key={item.id} className="flex items-center gap-2">
                  <span className="text-xs text-muted-foreground w-5">{index + 1}.</span>
                  <label htmlFor={`concat-column-${index + 1}`} className="sr-only">
                    {`Column ${index + 1}`}
                  </label>
                  <div className="flex-1 min-w-0">
                    <ColumnSelect
                      id={`concat-column-${index + 1}`}
                      value={item.column}
                      onChange={(val) => updateColumnEntry(item.id, val)}
                      options={availableOptions}
                      placeholder="Select column..."
                      required
                    />
                  </div>
                  <div className="flex gap-0.5 shrink-0">
                    <button
                      type="button"
                      aria-label={`Move column ${index + 1} up`}
                      onClick={() => moveUp(index)}
                      disabled={index === 0}
                      className="p-1.5 text-muted-foreground hover:text-blue-600 hover:bg-surface-hover rounded disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                      title="Move up"
                    >
                      <svg
                        className="w-4 h-4"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                      >
                        <path
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          strokeWidth={2}
                          d="M5 15l7-7 7 7"
                        />
                      </svg>
                    </button>
                    <button
                      type="button"
                      aria-label={`Move column ${index + 1} down`}
                      onClick={() => moveDown(index)}
                      disabled={index === selectedEntries.length - 1}
                      className="p-1.5 text-muted-foreground hover:text-blue-600 hover:bg-surface-hover rounded disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                      title="Move down"
                    >
                      <svg
                        className="w-4 h-4"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                      >
                        <path
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          strokeWidth={2}
                          d="M19 9l-7 7-7-7"
                        />
                      </svg>
                    </button>
                    <button
                      type="button"
                      aria-label={`Remove column ${index + 1}`}
                      onClick={() => removeColumnEntry(item.id)}
                      disabled={selectedEntries.length <= MIN_SOURCE_COLS}
                      className="p-1.5 text-muted-foreground hover:text-danger hover:bg-danger-hover rounded disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                      title="Remove column"
                    >
                      <svg
                        className="w-4 h-4"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                      >
                        <path
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          strokeWidth={2}
                          d="M6 18L18 6M6 6l12 12"
                        />
                      </svg>
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
          <button
            type="button"
            onClick={addColumnEntry}
            disabled={columns.length > 0 && selectedEntries.length >= columns.length}
            className="mt-2 flex items-center gap-1.5 text-xs text-blue-600 dark:text-blue-300 hover:text-blue-700 dark:hover:text-blue-400 hover:bg-surface-hover px-2 py-1 rounded transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
          >
            + Add Column
          </button>
        </div>

        <div className="mb-3">
          <label
            htmlFor="concat-separator"
            className="block text-sm font-medium text-foreground mb-1"
          >
            Separator:
          </label>
          <input
            id="concat-separator"
            type="text"
            value={separator}
            onChange={(e) => setSeparator(e.target.value)}
            placeholder="e.g. space, comma, or - (leave empty for none)"
            className="border border-app-border rounded-md w-full px-3 py-2 bg-surface text-foreground focus:ring-2 focus:ring-blue-500 focus:border-blue-500 focus:outline-none"
          />
        </div>

        <div className="mb-3">
          <label
            htmlFor="concat-new-column"
            className="block text-sm font-medium text-foreground mb-1"
          >
            New Column Name:
          </label>
          <input
            id="concat-new-column"
            type="text"
            value={newColumn}
            onChange={(e) => setNewColumn(e.target.value)}
            placeholder="e.g. full_name"
            className="border border-app-border rounded-md w-full px-3 py-2 bg-surface text-foreground focus:ring-2 focus:ring-blue-500 focus:border-blue-500 focus:outline-none"
          />
        </div>

        <div className="mb-2 flex items-center gap-2">
          <input
            id="concat-skip-nulls"
            type="checkbox"
            checked={skipNulls}
            onChange={(e) => setSkipNulls(e.target.checked)}
            className="rounded text-blue-600"
          />
          <label htmlFor="concat-skip-nulls" className="text-sm text-foreground cursor-pointer">
            Skip empty values
          </label>
        </div>

        <div className="mb-4 flex items-center gap-2">
          <input
            id="concat-drop-sources"
            type="checkbox"
            checked={dropSources}
            onChange={(e) => setDropSources(e.target.checked)}
            className="rounded text-blue-600"
          />
          <label htmlFor="concat-drop-sources" className="text-sm text-foreground cursor-pointer">
            Drop source columns
          </label>
        </div>

        <div className="flex justify-between">
          <div className="flex gap-2">
            <Button type="submit" disabled={loading || saving || isPreviewMode}>
              {loading ? "Applying..." : "Apply"}
            </Button>
            {isPreviewMode && (
              <Button type="button" onClick={handleSave} disabled={saving} variant="success">
                {saving ? "Saving..." : "Save Changes"}
              </Button>
            )}
          </div>

          <Button type="button" variant="secondary" onClick={handleCancel}>
            Cancel
          </Button>
        </div>
        <FormErrorAlert message={error} />
      </form>
    </div>
  );
};

export default ConcatColumnsForm;
