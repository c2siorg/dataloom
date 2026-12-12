import { useState } from "react";
import { transformProject } from "../../api";
import { useProjectContext } from "../../context/ProjectContext";
import { CONCAT_COLUMNS } from "../../constants/operationTypes";
import useError from "../../hooks/useError";
import usePreviewSave from "../../hooks/usePreviewSave";

interface TransformFormProps {
  onClose: () => void;
  onAddStep?: (step: Record<string, unknown>) => void;
}

const ConcatColumnsForm = ({ onClose, onAddStep }: TransformFormProps) => {
  const isPipelineMode = Boolean(onAddStep);
  const { projectId, columns, enterPreviewMode, cancelPreview, isPreviewMode } =
    useProjectContext();
  const { error, handleError, clearError } = useError();
  const { saving, handleSave } = usePreviewSave({ clearError, handleError, onClose });

  const [selectedColumns, setSelectedColumns] = useState<string[]>(columns.slice(0, 2));
  const [separator, setSeparator] = useState(" ");
  const [newColumn, setNewColumn] = useState("concatenated");
  const [skipNulls, setSkipNulls] = useState(true);
  const [dropSources, setDropSources] = useState(false);
  const [loading, setLoading] = useState(false);

  const toggleColumn = (col: string) => {
    setSelectedColumns((prev) =>
      prev.includes(col) ? prev.filter((c) => c !== col) : [...prev, col],
    );
  };

  const handleApply = async (e: React.FormEvent) => {
    e.preventDefault();
    clearError();
    if (selectedColumns.length < 2) {
      handleError(new Error("Select at least 2 columns to concatenate."));
      return;
    }
    if (!newColumn.trim()) {
      handleError(new Error("New column name must not be empty."));
      return;
    }

    const payload = {
      operation_type: CONCAT_COLUMNS,
      concat_cols_params: {
        columns: selectedColumns,
        separator,
        new_column: newColumn.trim(),
        skip_nulls: skipNulls,
        drop_sources: dropSources,
      },
    };

    if (onAddStep) {
      onAddStep(payload);
      onClose();
      return;
    }
    if (!projectId) return;

    setLoading(true);
    try {
      const response = await transformProject(projectId, payload, { preview: true });
      enterPreviewMode(
        response.columns,
        response.rows,
        payload as unknown as Record<string, string>,
      );
    } catch (err) {
      handleError(err);
    } finally {
      setLoading(false);
    }
  };

  const handleCancel = () => {
    if (isPreviewMode) cancelPreview();
    onClose();
  };

  return (
    <div className="p-4 bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-700 w-full max-w-md">
      <h3 className="text-base font-semibold text-gray-900 dark:text-white mb-3">
        Concatenate Columns
      </h3>
      {error && (
        <div className="mb-3 p-2 text-sm text-red-700 bg-red-50 dark:bg-red-900/20 dark:text-red-300 rounded">
          {error}
        </div>
      )}
      <form onSubmit={handleApply} className="space-y-3">
        <div>
          <span className="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
            Columns to Join (in order)
          </span>
          <div className="max-h-32 overflow-y-auto border border-gray-300 dark:border-gray-600 rounded p-2 space-y-1">
            {columns.map((col) => (
              <label key={col} className="flex items-center gap-2 text-xs">
                <input
                  type="checkbox"
                  checked={selectedColumns.includes(col)}
                  onChange={() => toggleColumn(col)}
                />
                {col}
              </label>
            ))}
          </div>
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
            Separator
          </label>
          <input
            type="text"
            aria-label="Separator"
            value={separator}
            onChange={(e) => setSeparator(e.target.value)}
            placeholder="e.g. space, -, _"
            className="w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2.5 py-1.5 text-sm"
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
            New Column Name
          </label>
          <input
            type="text"
            aria-label="New Column Name"
            value={newColumn}
            onChange={(e) => setNewColumn(e.target.value)}
            placeholder="full_name"
            className="w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2.5 py-1.5 text-sm"
          />
        </div>
        <label className="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
          <input
            type="checkbox"
            checked={skipNulls}
            onChange={(e) => setSkipNulls(e.target.checked)}
          />
          Skip empty values
        </label>
        <label className="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
          <input
            type="checkbox"
            checked={dropSources}
            onChange={(e) => setDropSources(e.target.checked)}
          />
          Drop source columns
        </label>
        <div className="flex justify-end gap-2 pt-2">
          <button
            type="button"
            onClick={handleCancel}
            className="px-3 py-1.5 text-sm rounded border border-gray-300 dark:border-gray-600"
          >
            Cancel
          </button>
          {isPreviewMode && !isPipelineMode ? (
            <button
              type="button"
              onClick={handleSave}
              disabled={saving}
              className="px-3 py-1.5 text-sm rounded bg-green-600 text-white hover:bg-green-700 disabled:opacity-50"
            >
              {saving ? "Saving..." : "Save Changes"}
            </button>
          ) : (
            <button
              type="submit"
              disabled={loading}
              className="px-3 py-1.5 text-sm rounded bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
            >
              {isPipelineMode ? "Add Step" : loading ? "Applying..." : "Apply"}
            </button>
          )}
        </div>
      </form>
    </div>
  );
};

export default ConcatColumnsForm;
