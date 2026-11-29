import {
  captureStep,
  type OutlierFormInitialValues,
  type TransformFormProps,
} from "./transformFormProps";
import { useState, useEffect, useMemo, useRef, FormEvent } from "react";
import { transformProject } from "../../api";
import { HANDLE_OUTLIERS } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Select from "../common/Select";
import Button from "../common/Button";
import { isNumeric } from "../visualizations/chartFields";

const METHOD_OPTIONS = [
  { value: "iqr", label: "IQR" },
  { value: "zscore", label: "Z-score" },
  { value: "percentile", label: "Percentile" },
];

const ACTION_OPTIONS = [
  { value: "clip", label: "Clip" },
  { value: "drop", label: "Drop rows" },
  { value: "set_null", label: "Set to null" },
  { value: "flag", label: "Flag" },
];

const VALID_METHODS = new Set<string>(["iqr", "zscore", "percentile"]);

const readInitialColumn = (
  initialValues?: OutlierFormInitialValues | Record<string, unknown>,
): string => (typeof initialValues?.column === "string" ? initialValues.column : "");

const readInitialMethod = (
  initialValues?: OutlierFormInitialValues | Record<string, unknown>,
): string =>
  typeof initialValues?.method === "string" && VALID_METHODS.has(initialValues.method)
    ? initialValues.method
    : "iqr";

const readInitialSensitivity = (
  initialValues?: OutlierFormInitialValues | Record<string, unknown>,
): string =>
  typeof initialValues?.sensitivity === "number" && Number.isFinite(initialValues.sensitivity)
    ? String(initialValues.sensitivity)
    : "";

const HandleOutliersForm = ({
  projectId,
  onClose,
  onCapture,
  initialValues,
}: TransformFormProps) => {
  const { columns, dtypes, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } =
    useProjectContext();

  const [column, setColumn] = useState(() => readInitialColumn(initialValues));
  const [method, setMethod] = useState(() => readInitialMethod(initialValues));
  const [action, setAction] = useState("clip");
  const [sensitivity, setSensitivity] = useState(() => readInitialSensitivity(initialValues));
  const [lowerPercentile, setLowerPercentile] = useState("0.01");
  const [upperPercentile, setUpperPercentile] = useState("0.99");
  const [flagColumn, setFlagColumn] = useState("");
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

  // Intentional: clicking another outlier remediation in Quality Assessment while
  // this panel is already docked replaces column/method/sensitivity with the newly
  // selected issue's detector settings and clears any stale validation error.
  useEffect(() => {
    if (!initialValues) return;
    setColumn(readInitialColumn(initialValues));
    setMethod(readInitialMethod(initialValues));
    setSensitivity(readInitialSensitivity(initialValues));
    setError(null);
  }, [initialValues, setError]);

  const numericColumns = useMemo(() => {
    if (!dtypes || Object.keys(dtypes).length === 0) return columns;
    const filtered = columns.filter((col) => isNumeric(dtypes[col]));
    if (column && columns.includes(column) && !filtered.includes(column)) {
      return [column, ...filtered];
    }
    return filtered;
  }, [columns, dtypes, column]);

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();

    clearError();

    if (!column) {
      setError("Please select a column.");
      return;
    }

    const outlierParams: Record<string, unknown> = {
      column,
      method,
      action,
    };

    if (method === "percentile") {
      if (lowerPercentile.trim() === "" || upperPercentile.trim() === "") {
        setError("Both lower and upper percentiles are required.");
        return;
      }
      const lower = Number(lowerPercentile);
      const upper = Number(upperPercentile);
      if (
        !Number.isFinite(lower) ||
        lower < 0 ||
        lower > 1 ||
        !Number.isFinite(upper) ||
        upper < 0 ||
        upper > 1
      ) {
        setError("Percentiles must be between 0 and 1.");
        return;
      }
      if (lower >= upper) {
        setError("Lower percentile must be strictly less than upper percentile.");
        return;
      }
      outlierParams.lower_percentile = lower;
      outlierParams.upper_percentile = upper;
    } else if (sensitivity.trim() !== "") {
      const parsedSensitivity = Number(sensitivity);
      if (!Number.isFinite(parsedSensitivity) || parsedSensitivity <= 0) {
        setError("Sensitivity must be greater than 0.");
        return;
      }
      outlierParams.sensitivity = parsedSensitivity;
    }

    if (action === "flag" && flagColumn.trim() !== "") {
      outlierParams.flag_column = flagColumn.trim();
    }

    setLoading(true);

    try {
      const payload = {
        operation_type: HANDLE_OUTLIERS,
        outlier_params: outlierParams,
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
    } catch (error) {
      if (mounted.current) handleError(error);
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
      <form noValidate onSubmit={handleSubmit}>
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground mb-1">Column:</label>
          <ColumnSelect
            value={column}
            onChange={setColumn}
            options={numericColumns}
            placeholder="Select column..."
            required
          />
        </div>

        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground mb-1">Method:</label>
          <Select
            value={method}
            onChange={(value) => {
              setMethod(value);
              clearError();
            }}
            options={METHOD_OPTIONS}
          />
        </div>

        {method === "percentile" ? (
          <div className="mb-3 grid grid-cols-2 gap-2">
            <div>
              <label
                htmlFor="outlier-lower-percentile"
                className="block text-sm font-medium text-foreground mb-1"
              >
                Lower Percentile:
              </label>
              <input
                id="outlier-lower-percentile"
                type="number"
                step="0.01"
                value={lowerPercentile}
                onChange={(e) => setLowerPercentile(e.target.value)}
                className="w-full rounded-md border border-app-border bg-surface px-3 py-2 text-sm text-foreground focus:border-blue-500 focus:outline-none"
              />
            </div>
            <div>
              <label
                htmlFor="outlier-upper-percentile"
                className="block text-sm font-medium text-foreground mb-1"
              >
                Upper Percentile:
              </label>
              <input
                id="outlier-upper-percentile"
                type="number"
                step="0.01"
                value={upperPercentile}
                onChange={(e) => setUpperPercentile(e.target.value)}
                className="w-full rounded-md border border-app-border bg-surface px-3 py-2 text-sm text-foreground focus:border-blue-500 focus:outline-none"
              />
            </div>
          </div>
        ) : (
          <div className="mb-3">
            <label
              htmlFor="outlier-sensitivity"
              className="block text-sm font-medium text-foreground mb-1"
            >
              Sensitivity:
            </label>
            <input
              id="outlier-sensitivity"
              type="number"
              step="any"
              value={sensitivity}
              onChange={(e) => setSensitivity(e.target.value)}
              placeholder={method === "iqr" ? "Default: 1.5" : "Default: 3"}
              className="w-full rounded-md border border-app-border bg-surface px-3 py-2 text-sm text-foreground focus:border-blue-500 focus:outline-none"
            />
          </div>
        )}

        <div className="mb-4">
          <label className="block text-sm font-medium text-foreground mb-1">Action:</label>
          <Select value={action} onChange={setAction} options={ACTION_OPTIONS} />
        </div>

        {action === "flag" && (
          <div className="mb-4">
            <label
              htmlFor="outlier-flag-column"
              className="block text-sm font-medium text-foreground mb-1"
            >
              Flag Column (optional):
            </label>
            <input
              id="outlier-flag-column"
              type="text"
              value={flagColumn}
              onChange={(e) => setFlagColumn(e.target.value)}
              placeholder={column ? `${column}_is_outlier` : "e.g. score_is_outlier"}
              className="w-full rounded-md border border-app-border bg-surface px-3 py-2 text-sm text-foreground focus:border-blue-500 focus:outline-none"
            />
          </div>
        )}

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

export default HandleOutliersForm;
