import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, useEffect, useRef, FormEvent } from "react";
import { transformProject } from "../../api";
import { STANDARDIZE_CASE } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Select from "../common/Select";
import Button from "../common/Button";

const CASE_OPTIONS = [
  { value: "lower", label: "lowercase" },
  { value: "upper", label: "UPPERCASE" },
  { value: "title", label: "Title Case" },
  { value: "sentence", label: "Sentence case" },
];

const StandardizeCaseForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const { columns, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } = useProjectContext();

  const [column, setColumn] = useState("");
  const [caseType, setCaseType] = useState("lower");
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

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();

    clearError();

    if (!column) {
      setError("Please select a column.");
      return;
    }

    setLoading(true);

    try {
      const payload = {
        operation_type: STANDARDIZE_CASE,
        standardize_case_params: {
          column,
          case_type: caseType,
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
          <label className="block text-sm font-medium text-foreground">Column:</label>
          <ColumnSelect
            value={column}
            onChange={setColumn}
            options={["All string columns", ...columns]}
            placeholder="Select column..."
            required
          />
        </div>

        <div className="mb-4">
          <label className="block text-sm font-medium text-foreground">Case Format:</label>
          <Select value={caseType} onChange={setCaseType} options={CASE_OPTIONS} />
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

export default StandardizeCaseForm;
