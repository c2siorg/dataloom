import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, useEffect, useRef, FormEvent } from "react";
import { transformProject } from "../../api";
import { DROP_NA } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnMultiSelect from "../common/ColumnMultiSelect";
import Select from "../common/Select";
import Button from "../common/Button";

const SCOPE_OPTIONS = [
  { value: "all", label: "All columns" },
  { value: "selected", label: "Selected columns" },
];

const DropNaForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const { columns, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } = useProjectContext();

  const [scope, setScope] = useState("all");
  const [selectedColumns, setSelectedColumns] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const { error, setError, clearError, handleError } = useError();
  const { saving, handleSave } = usePreviewSave({ clearError, handleError, onClose });

  // The panel can be closed while a preview request is still in flight; dropping
  // the late response keeps it from entering preview mode for a dismissed form.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const isSubmitDisabled = scope === "selected" && selectedColumns.length === 0;

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();

    clearError();

    if (isSubmitDisabled) {
      setError("Please select at least one column.");
      return;
    }

    setLoading(true);

    try {
      const payload = {
        operation_type: DROP_NA,
        drop_na_params: scope === "selected" ? { columns: selectedColumns } : null,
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
      <form onSubmit={handleSubmit}>
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground mb-1">
            Check Missing In:
          </label>
          <Select
            value={scope}
            onChange={(value) => {
              setScope(value);
              clearError();
            }}
            options={SCOPE_OPTIONS}
          />
          <p className="text-xs text-muted-foreground mt-1">
            {scope === "all"
              ? "Drops any row that has a missing value in any column."
              : "Drops rows that have missing values in at least one selected column."}
          </p>
        </div>

        {scope === "selected" && (
          <div className="mb-4">
            <label className="block text-sm font-medium text-foreground mb-1">Columns:</label>
            <ColumnMultiSelect
              value={selectedColumns}
              onChange={setSelectedColumns}
              options={columns}
              required
            />
          </div>
        )}

        <div className="flex justify-between">
          <div className="flex gap-2">
            <Button type="submit" disabled={isSubmitDisabled || loading || saving || isPreviewMode}>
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

export default DropNaForm;
