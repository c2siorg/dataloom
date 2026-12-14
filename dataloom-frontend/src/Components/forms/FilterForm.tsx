import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, ChangeEvent, FormEvent } from "react";
import { transformProject } from "../../api";
import { FILTER } from "../../constants/operationTypes";
import useError from "../../hooks/useError";
import usePreviewSave from "../../hooks/usePreviewSave";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Select from "../common/Select";
import { useProjectContext } from "../../context/ProjectContext";
import Button from "../common/Button";

export type FilterCondition =
  | "="
  | "!="
  | ">"
  | "<"
  | ">="
  | "<="
  | "contains"
  | "not_contains"
  | "starts_with"
  | "ends_with"
  | "is_empty"
  | "is_not_empty";

const VALUELESS_CONDITIONS = new Set<FilterCondition>(["is_empty", "is_not_empty"]);

const CONDITIONS: { value: FilterCondition; label: string }[] = [
  { value: "=", label: "=" },
  { value: "!=", label: "!= (not equal)" },
  { value: ">", label: ">" },
  { value: "<", label: "<" },
  { value: ">=", label: ">=" },
  { value: "<=", label: "<=" },
  { value: "contains", label: "contains" },
  { value: "not_contains", label: "does not contain" },
  { value: "starts_with", label: "starts with" },
  { value: "ends_with", label: "ends with" },
  { value: "is_empty", label: "is empty" },
  { value: "is_not_empty", label: "is not empty" },
];

const NO_VALUE_CONDITIONS = new Set(["is_empty", "is_not_empty"]);

const FilterForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const [filterParams, setFilterParams] = useState<{
    column: string;
    condition: FilterCondition;
    value: string;
  }>({
    column: "",
    condition: "=",
    value: "",
  });
  const isValuelessCondition = VALUELESS_CONDITIONS.has(filterParams.condition);
  const [loading, setLoading] = useState(false);
  const { error, setError, clearError, handleError } = useError();
  const { pageSize, isPreviewMode, enterPreviewMode, cancelPreview } = useProjectContext();
  const { saving, handleSave } = usePreviewSave({
    clearError,
    handleError,
    onClose,
  });

  const isValueDisabled = NO_VALUE_CONDITIONS.has(filterParams.condition);

  const handleInputChange = (e: ChangeEvent<HTMLInputElement>) => {
    setFilterParams((p) => ({
      ...p,
      [e.target.name]: e.target.value,
    }));
  };

  const handleConditionChange = (value: string) => {
    const nextCondition = value as FilterCondition;
    setFilterParams((p) => ({
      ...p,
      condition: nextCondition,
      value: VALUELESS_CONDITIONS.has(nextCondition) ? "" : p.value,
    }));
  };

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    clearError();

    if (!filterParams.column) {
      setError("Please select a column.");
      return;
    }

    setLoading(true);
    try {
      const payload = {
        operation_type: FILTER,
        parameters: {
          ...filterParams,
          value: isValuelessCondition ? "" : filterParams.value,
        },
      };
      if (captureStep(onCapture, payload)) return;

      const response = await transformProject(projectId, payload, {
        preview: true,
        page: 1,
        pageSize,
      });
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
      const e = err as { response?: { data?: unknown }; message?: string };
      console.error("Error applying filter:", e.response?.data || e.message);
      handleError(err);
    } finally {
      setLoading(false);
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
    <div data-testid="filter-form">
      <form onSubmit={handleSubmit}>
        <div className="mb-3">
          <label className="block mb-1 text-sm font-medium text-foreground">Column:</label>
          <ColumnSelect
            name="column"
            data-testid="filter-column"
            value={filterParams.column}
            onChange={(value) => setFilterParams((p) => ({ ...p, column: value }))}
            placeholder="Select column to filter..."
          />
        </div>
        <div className="mb-3">
          <label className="block mb-1 text-sm font-medium text-foreground">Condition:</label>
          <Select
            value={filterParams.condition}
            onChange={handleConditionChange}
            options={CONDITIONS}
          />
        </div>
        <div className="mb-4">
          <label className="block mb-1 text-sm font-medium text-foreground">Value:</label>
          <input
            type="text"
            name="value"
            data-testid="filter-value"
            value={isValueDisabled ? "" : filterParams.value}
            onChange={handleInputChange}
            disabled={isValuelessCondition}
            className="border border-app-border rounded-md px-3 py-2 w-full bg-surface text-foreground focus:ring-2 focus:ring-blue-500 focus:border-blue-500 focus:outline-none disabled:opacity-50 disabled:cursor-not-allowed"
            required={!isValuelessCondition}
          />
        </div>
        <div className="flex justify-between">
          <div className="flex gap-2">
            <Button type="submit" disabled={loading || saving || isPreviewMode}>
              Apply Filter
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

export default FilterForm;
