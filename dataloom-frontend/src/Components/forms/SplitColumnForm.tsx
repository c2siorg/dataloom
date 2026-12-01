import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, useEffect, useRef, useCallback, FormEvent } from "react";
import { transformProject } from "../../api";
import { SPLIT_COLUMN } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Button from "../common/Button";

interface OutputColEntry {
  id: number;
  name: string;
}

const MIN_OUTPUT_COLS = 2;
const MAX_OUTPUT_COLS = 20;

const SplitColumnForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const { columns, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } = useProjectContext();

  const [column, setColumn] = useState("");
  const [delimiter, setDelimiter] = useState("");
  const [outputCols, setOutputCols] = useState<OutputColEntry[]>([
    { id: 1, name: "" },
    { id: 2, name: "" },
  ]);
  const [nextId, setNextId] = useState(3);
  const [dropSource, setDropSource] = useState(false);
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

  const addOutputColumn = useCallback(() => {
    setOutputCols((prev) => {
      if (prev.length >= MAX_OUTPUT_COLS) return prev;
      return [...prev, { id: nextId, name: "" }];
    });
    setNextId((prev) => prev + 1);
  }, [nextId]);

  const removeOutputColumn = useCallback((id: number) => {
    setOutputCols((prev) => {
      if (prev.length <= MIN_OUTPUT_COLS) return prev;
      return prev.filter((c) => c.id !== id);
    });
  }, []);

  const updateOutputColumn = useCallback((id: number, name: string) => {
    setOutputCols((prev) => prev.map((c) => (c.id === id ? { ...c, name } : c)));
  }, []);

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    clearError();

    if (!column) {
      setError("Please select a column.");
      return;
    }

    if (delimiter === "") {
      setError("Please enter a delimiter.");
      return;
    }

    const trimmedNames = outputCols.map((c) => c.name.trim());
    if (trimmedNames.some((n) => !n)) {
      setError("Please enter a name for every output column.");
      return;
    }

    if (new Set(trimmedNames).size !== trimmedNames.length) {
      setError("Output column names must be unique.");
      return;
    }

    const existingStripped = new Set(columns.map((c) => c.trim()));
    const clashing = trimmedNames.find((n) => existingStripped.has(n));
    if (clashing) {
      setError(`Column '${clashing}' already exists.`);
      return;
    }

    setLoading(true);

    try {
      const payload = {
        operation_type: SPLIT_COLUMN,
        split_col_params: {
          column,
          delimiter,
          new_columns: trimmedNames,
          drop_source: dropSource,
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

  return (
    <div>
      <form onSubmit={handleSubmit} noValidate>
        <div className="mb-3">
          <label
            htmlFor="split-source-column"
            className="block text-sm font-medium text-foreground mb-1"
          >
            Column:
          </label>
          <ColumnSelect
            id="split-source-column"
            value={column}
            onChange={setColumn}
            options={columns}
            placeholder="Select column..."
            required
          />
        </div>

        <div className="mb-3">
          <label
            htmlFor="split-delimiter"
            className="block text-sm font-medium text-foreground mb-1"
          >
            Delimiter:
          </label>
          <input
            id="split-delimiter"
            type="text"
            value={delimiter}
            onChange={(e) => setDelimiter(e.target.value)}
            placeholder="e.g. , or -"
            className="border border-app-border rounded-md w-full px-3 py-2 bg-surface text-foreground focus:ring-2 focus:ring-blue-500 focus:border-blue-500 focus:outline-none"
          />
          <p className="text-xs text-muted-foreground mt-1">
            Matched literally (not as a regular expression). Any remainder stays in the last column.
          </p>
        </div>

        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground mb-1">New Columns:</label>
          <div className="space-y-2">
            {outputCols.map((item, index) => (
              <div key={item.id} className="flex items-center gap-2">
                <span className="text-xs text-muted-foreground w-5">{index + 1}.</span>
                <input
                  type="text"
                  aria-label={`New column ${index + 1}`}
                  value={item.name}
                  onChange={(e) => updateOutputColumn(item.id, e.target.value)}
                  placeholder={`e.g. ${column ? `${column}_${index + 1}` : `part_${index + 1}`}`}
                  className="flex-1 border border-app-border rounded-md px-3 py-1.5 text-sm bg-surface text-foreground focus:ring-2 focus:ring-blue-500 focus:border-blue-500 focus:outline-none"
                />
                <button
                  type="button"
                  aria-label={`Remove new column ${index + 1}`}
                  onClick={() => removeOutputColumn(item.id)}
                  disabled={outputCols.length <= MIN_OUTPUT_COLS}
                  className="p-1.5 text-muted-foreground hover:text-danger hover:bg-danger-hover rounded disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
                  title="Remove column"
                >
                  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M6 18L18 6M6 6l12 12"
                    />
                  </svg>
                </button>
              </div>
            ))}
          </div>
          <button
            type="button"
            onClick={addOutputColumn}
            disabled={outputCols.length >= MAX_OUTPUT_COLS}
            className="mt-2 flex items-center gap-1.5 text-xs text-blue-600 dark:text-blue-300 hover:text-blue-700 dark:hover:text-blue-400 hover:bg-surface-hover px-2 py-1 rounded transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
          >
            + Add Column
          </button>
        </div>

        <div className="mb-4 flex items-center gap-2">
          <input
            id="split-drop-source"
            type="checkbox"
            checked={dropSource}
            onChange={(e) => setDropSource(e.target.checked)}
            className="rounded text-blue-600"
          />
          <label htmlFor="split-drop-source" className="text-sm text-foreground cursor-pointer">
            Drop source column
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

export default SplitColumnForm;
