import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, useEffect, useMemo, useRef, FormEvent } from "react";
import { transformProject } from "../../api";
import { CLIP_NUMERIC } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Button from "../common/Button";
import { isNumeric } from "../visualizations/chartFields";

const ClipNumericForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const { columns, dtypes, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } =
    useProjectContext();

  const [column, setColumn] = useState("");
  const [lower, setLower] = useState("");
  const [upper, setUpper] = useState("");
  const [outputColumn, setOutputColumn] = useState("");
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

  const numericColumns = useMemo(() => {
    const filtered = columns.filter((col) => isNumeric(dtypes[col] ?? ""));
    return filtered.length > 0 ? filtered : columns;
  }, [columns, dtypes]);

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    clearError();

    if (!column) {
      setError("Please select a numeric column.");
      return;
    }

    const hasLower = lower.trim() !== "";
    const hasUpper = upper.trim() !== "";
    if (!hasLower && !hasUpper) {
      setError("Provide at least one of Lower or Upper bound.");
      return;
    }

    const parsedLower = hasLower ? Number(lower) : null;
    const parsedUpper = hasUpper ? Number(upper) : null;
    if (parsedLower !== null && !Number.isFinite(parsedLower)) {
      setError("Lower bound must be a finite number.");
      return;
    }
    if (parsedUpper !== null && !Number.isFinite(parsedUpper)) {
      setError("Upper bound must be a finite number.");
      return;
    }
    if (parsedLower !== null && parsedUpper !== null && parsedLower > parsedUpper) {
      setError("Lower bound cannot be greater than upper bound.");
      return;
    }

    setLoading(true);
    try {
      const payload = {
        operation_type: CLIP_NUMERIC,
        clip_numeric_params: {
          column,
          lower: parsedLower,
          upper: parsedUpper,
          output_column: outputColumn.trim() || null,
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
      <form onSubmit={handleSubmit}>
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground">Column:</label>
          <ColumnSelect
            value={column}
            onChange={setColumn}
            options={numericColumns}
            placeholder="Select numeric column..."
            required
          />
        </div>

        <div className="mb-3 grid grid-cols-2 gap-2">
          <div>
            <label className="block text-sm font-medium text-foreground">Lower Bound:</label>
            <input
              type="number"
              step="any"
              value={lower}
              onChange={(e) => setLower(e.target.value)}
              placeholder="Optional"
              className="w-full rounded border border-app-border bg-surface px-2 py-1.5 text-sm text-foreground"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-foreground">Upper Bound:</label>
            <input
              type="number"
              step="any"
              value={upper}
              onChange={(e) => setUpper(e.target.value)}
              placeholder="Optional"
              className="w-full rounded border border-app-border bg-surface px-2 py-1.5 text-sm text-foreground"
            />
          </div>
        </div>

        <div className="mb-4">
          <label className="block text-sm font-medium text-foreground">
            Output Column (optional):
          </label>
          <input
            type="text"
            value={outputColumn}
            onChange={(e) => setOutputColumn(e.target.value)}
            placeholder="Leave blank to overwrite in-place"
            className="w-full rounded border border-app-border bg-surface px-2 py-1.5 text-sm text-foreground"
          />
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
          <Button type="button" onClick={handleCancel} variant="secondary">
            Cancel
          </Button>
        </div>

        <FormErrorAlert message={error} />
      </form>
    </div>
  );
};

export default ClipNumericForm;
