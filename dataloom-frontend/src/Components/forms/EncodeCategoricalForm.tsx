import { captureStep, type TransformFormProps } from "./transformFormProps";
import { useState, useEffect, useRef, FormEvent } from "react";
import { transformProject } from "../../api";
import { ENCODE_CATEGORICAL } from "../../constants/operationTypes";
import { useProjectContext } from "../../context/ProjectContext";
import usePreviewSave from "../../hooks/usePreviewSave";
import useError from "../../hooks/useError";
import FormErrorAlert from "../common/FormErrorAlert";
import ColumnSelect from "../common/ColumnSelect";
import Select from "../common/Select";
import Button from "../common/Button";

const METHOD_OPTIONS = [
  { value: "one_hot", label: "One-Hot Encoding" },
  { value: "label", label: "Label Encoding" },
  { value: "frequency", label: "Frequency Encoding" },
];

const EncodeCategoricalForm = ({ projectId, onClose, onCapture }: TransformFormProps) => {
  const { columns, pageSize, isPreviewMode, enterPreviewMode, cancelPreview } = useProjectContext();

  const [column, setColumn] = useState("");
  const [method, setMethod] = useState("one_hot");
  const [prefix, setPrefix] = useState("");
  const [dropFirst, setDropFirst] = useState(false);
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

  const handleSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    clearError();

    if (!column) {
      setError("Please select a column.");
      return;
    }

    const params: Record<string, unknown> = { column, method };
    if (method === "one_hot") {
      params.prefix = prefix.trim() || null;
      params.drop_first = dropFirst;
    } else {
      params.output_column = outputColumn.trim() || null;
    }

    setLoading(true);
    try {
      const payload = { operation_type: ENCODE_CATEGORICAL, encode_categorical_params: params };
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
            options={columns}
            placeholder="Select column..."
            required
          />
        </div>
        <div className="mb-3">
          <label className="block text-sm font-medium text-foreground">Encoding Method:</label>
          <Select value={method} onChange={setMethod} options={METHOD_OPTIONS} />
        </div>
        {method === "one_hot" ? (
          <>
            <div className="mb-3">
              <label className="block text-sm font-medium text-foreground">
                Column Prefix (optional):
              </label>
              <input
                type="text"
                value={prefix}
                onChange={(e) => setPrefix(e.target.value)}
                placeholder="Defaults to column name"
                className="w-full rounded border border-app-border bg-surface px-2 py-1.5 text-sm text-foreground"
              />
            </div>
            <label className="mb-4 flex items-center gap-2 text-sm text-foreground">
              <input
                type="checkbox"
                checked={dropFirst}
                onChange={(e) => setDropFirst(e.target.checked)}
              />
              Drop first category (avoid multicollinearity)
            </label>
          </>
        ) : (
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

export default EncodeCategoricalForm;
