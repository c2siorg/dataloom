import { useState, useEffect } from "react";
import { transformProject } from "../../api";
import { useProjectContext } from "../../context/ProjectContext";
import { SPLIT_COLUMN } from "../../constants/operationTypes";
import useError from "../../hooks/useError";
import usePreviewSave from "../../hooks/usePreviewSave";

interface TransformFormProps {
  onClose: () => void;
  onAddStep?: (step: Record<string, unknown>) => void;
}

const SplitColumnForm = ({ onClose, onAddStep }: TransformFormProps) => {
  const isPipelineMode = Boolean(onAddStep);
  const { projectId, columns, enterPreviewMode, cancelPreview, isPreviewMode } =
    useProjectContext();
  const { error, handleError, clearError } = useError();
  const { saving, handleSave } = usePreviewSave({ clearError, handleError, onClose });

  const [column, setColumn] = useState(columns[0] || "");
  const [delimiter, setDelimiter] = useState(",");
  const [newColumnsText, setNewColumnsText] = useState("part_1, part_2");
  const [dropSource, setDropSource] = useState(false);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (columns.length > 0 && !columns.includes(column)) {
      setColumn(columns[0] ?? "");
    }
  }, [columns, column]);

  const handleApply = async (e: React.FormEvent) => {
    e.preventDefault();
    clearError();
    const newColumns = newColumnsText
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!column) {
      handleError(new Error("Please select a column to split."));
      return;
    }
    if (!delimiter) {
      handleError(new Error("Delimiter must not be empty."));
      return;
    }
    if (newColumns.length < 2) {
      handleError(new Error("Enter at least 2 comma-separated output column names."));
      return;
    }

    const payload = {
      operation_type: SPLIT_COLUMN,
      split_col_params: {
        column,
        delimiter,
        new_columns: newColumns,
        drop_source: dropSource,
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
      <h3 className="text-base font-semibold text-gray-900 dark:text-white mb-3">Split Column</h3>

      {error && (
        <div className="mb-3 p-2 text-sm text-red-700 bg-red-50 dark:bg-red-900/20 dark:text-red-300 rounded">
          {error}
        </div>
      )}
      <form onSubmit={handleApply} className="space-y-3">
        <div>
          <label className="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
            Source Column
          </label>
          <select
            aria-label="Source Column"
            value={column}
            onChange={(e) => setColumn(e.target.value)}
            className="w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2.5 py-1.5 text-sm"
          >
            {columns.map((col) => (
              <option key={col} value={col}>
                {col}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
            Delimiter
          </label>
          <input
            type="text"
            aria-label="Delimiter"
            value={delimiter}
            onChange={(e) => setDelimiter(e.target.value)}
            placeholder="e.g. , or -"
            className="w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2.5 py-1.5 text-sm"
          />
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
            New Column Names (comma-separated)
          </label>
          <input
            type="text"
            aria-label="New Column Names"
            value={newColumnsText}
            onChange={(e) => setNewColumnsText(e.target.value)}
            placeholder="last_name, first_name"
            className="w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2.5 py-1.5 text-sm"
          />
        </div>
        <label className="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
          <input
            type="checkbox"
            checked={dropSource}
            onChange={(e) => setDropSource(e.target.checked)}
          />
          Drop source column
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

export default SplitColumnForm;
