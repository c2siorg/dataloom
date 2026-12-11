import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, useEffect, useMemo, useRef, FormEvent } from "react";
import { transformProject } from "../../api";
import { BIN_NUMERIC } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Select from "../common/Select";
import Button from "../common/Button";
import { isNumeric } from "../visualizations/chartFields";

const METHOD_OPTIONS = [
  { value: "equal_width", label: "Equal Width" },
  { value: "equal_frequency", label: "Equal Frequency (Quantiles)" },
  { value: "custom", label: "Custom Edges" },
];

const BinNumericForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const { columns, dtypes, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } =
    useProjectContext();

  const [column, setColumn] = useState("");
  const [method, setMethod] = useState("equal_width");
  const [bins, setBins] = useState("5");
  const [customEdges, setCustomEdges] = useState("");
  const [labels, setLabels] = useState("");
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

  const numericColumns = useMemo(
    () => columns.filter((col) => isNumeric(dtypes[col] ?? "")),
    [columns, dtypes],
  );

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    clearError();

    if (!column) {
      setError("Please select a numeric column.");
      return;
    }

    const parsedLabels = labels.trim() ? labels.split(",").map((s) => s.trim()) : null;
    if (
      parsedLabels &&
      (parsedLabels.includes("") || new Set(parsedLabels).size !== parsedLabels.length)
    ) {
      setError("Labels must be non-empty and unique.");
      return;
    }

    const params: Record<string, unknown> = {
      column,
      method,
      labels: parsedLabels,
      output_column: outputColumn.trim() || null,
    };

    if (method === "custom") {
      const tokens = customEdges.split(",").map((s) => s.trim());
      if (tokens.some((t) => t === "")) {
        setError("Custom edges must not contain empty entries (e.g. '0, 10, 20').");
        return;
      }
      const edges: number[] = [];
      for (const token of tokens) {
        const num = Number(token);
        if (!Number.isFinite(num)) {
          setError(`Invalid custom edge '${token}'. Provide finite comma-separated numbers.`);
          return;
        }
        edges.push(num);
      }
      if (edges.length < 2) {
        setError("Provide at least 2 finite comma-separated custom edges.");
        return;
      }
      for (let i = 0; i < edges.length - 1; i += 1) {
        if (edges[i]! >= edges[i + 1]!) {
          setError("Custom edges must be strictly increasing.");
          return;
        }
      }
      if (parsedLabels && parsedLabels.length !== edges.length - 1) {
        setError(`Number of labels must equal ${edges.length - 1}.`);
        return;
      }
      params.custom_edges = edges;
    } else {
      const binCount = Number(bins);
      if (!Number.isInteger(binCount) || binCount < 2 || binCount > 100) {
        setError("Bins must be an integer between 2 and 100.");
        return;
      }
      if (parsedLabels && parsedLabels.length !== binCount) {
        setError(`Number of labels must equal bins (${binCount}).`);
        return;
      }
      params.bins = binCount;
    }

    setLoading(true);
    try {
      const payload = { operation_type: BIN_NUMERIC, bin_numeric_params: params };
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

  return (
    <div>
      <form onSubmit={handleSubmit}>
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground">Column:</label>
          <ColumnSelect
            value={column}
            onChange={setColumn}
            options={numericColumns}
            placeholder={
              numericColumns.length === 0
                ? "No numeric columns available"
                : "Select numeric column..."
            }
            required
          />
        </div>
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground">Binning Method:</label>
          <Select value={method} onChange={setMethod} options={METHOD_OPTIONS} />
        </div>
        {method === "custom" ? (
          <div className="mb-3">
            <label className="block text-sm font-medium text-foreground">
              Custom Edges (comma-separated):
            </label>
            <input
              type="text"
              value={customEdges}
              onChange={(e) => setCustomEdges(e.target.value)}
              placeholder="e.g. 0, 18, 65, 100"
              className="w-full rounded border border-app-border bg-surface px-2 py-1.5 text-sm text-foreground"
            />
          </div>
        ) : (
          <div className="mb-3">
            <label className="block text-sm font-medium text-foreground">Bins:</label>
            <input
              type="number"
              min={2}
              max={100}
              value={bins}
              onChange={(e) => setBins(e.target.value)}
              className="w-full rounded border border-app-border bg-surface px-2 py-1.5 text-sm text-foreground"
            />
          </div>
        )}
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground">
            Labels (optional, comma-separated):
          </label>
          <input
            type="text"
            value={labels}
            onChange={(e) => setLabels(e.target.value)}
            placeholder="e.g. Low, Medium, High"
            className="w-full rounded border border-app-border bg-surface px-2 py-1.5 text-sm text-foreground"
          />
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
          <Button
            type="button"
            onClick={() => (isPreviewMode ? cancelPreview() : onClose())}
            variant="secondary"
          >
            Cancel
          </Button>
        </div>
        <FormErrorAlert message={error} />
      </form>
    </div>
  );
};

export default BinNumericForm;
