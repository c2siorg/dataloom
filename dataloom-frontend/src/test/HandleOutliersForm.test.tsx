import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { HANDLE_OUTLIERS } from "../constants/operationTypes";
import HandleOutliersForm from "../Components/forms/HandleOutliersForm";
import type { CaptureStep, OutlierFormInitialValues } from "../Components/forms/transformFormProps";
import { transformProject, type TransformResult } from "../api";
import { useProjectContext } from "../context/ProjectContext";
import usePreviewSave from "../hooks/usePreviewSave";

vi.mock("../api", () => ({
  transformProject: vi.fn(),
}));

vi.mock("../context/ProjectContext", () => ({
  useProjectContext: vi.fn(),
}));

vi.mock("../hooks/usePreviewSave", () => ({
  default: vi.fn(),
}));

vi.mock("../Components/common/ColumnSelect", () => ({
  default: ({
    value,
    onChange,
    options,
    placeholder,
  }: {
    value: string;
    onChange: (value: string) => void;
    options?: string[];
    placeholder?: string;
  }) => (
    <select aria-label="Column" value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="">{placeholder}</option>
      {(options ?? []).map((option) => (
        <option key={option} value={option}>
          {option}
        </option>
      ))}
    </select>
  ),
}));

vi.mock("../Components/common/Select", () => ({
  default: ({
    value,
    onChange,
    options,
  }: {
    value: string;
    onChange: (value: string) => void;
    options: { value: string; label: string }[];
  }) => {
    const isMethod = options.some((opt) => opt.value === "iqr");
    return (
      <select
        aria-label={isMethod ? "Method" : "Action"}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    );
  },
}));

const mockTransformProject = vi.mocked(transformProject);
const mockUseProjectContext = vi.mocked(useProjectContext);
const mockUsePreviewSave = vi.mocked(usePreviewSave);

const mockEnterPreviewMode = vi.fn();
const mockCancelPreview = vi.fn();
const mockHandleSave = vi.fn();

const PREVIEW_RESPONSE: TransformResult = {
  project_id: "project-123",
  operation_type: HANDLE_OUTLIERS,
  row_count: 3,
  columns: ["name", "score", "price"],
  rows: [
    ["Alice", 10, 19.5],
    ["Bob", 20, 25.0],
    ["Charlie", 30, 40.0],
  ],
  dtypes: { name: "str", score: "int", price: "float" },
  total_rows: 3,
  total_pages: 1,
  page: 1,
  page_size: 50,
};

const renderForm = ({
  isPreviewMode = false,
  onClose = vi.fn(),
  onCapture,
  initialValues,
  saving = false,
  columns = ["name", "score", "price"],
  dtypes = { name: "str", score: "int", price: "float" } as Record<string, string>,
}: {
  isPreviewMode?: boolean;
  onClose?: () => void;
  onCapture?: (step: CaptureStep) => void;
  initialValues?: OutlierFormInitialValues | Record<string, unknown>;
  saving?: boolean;
  columns?: string[];
  dtypes?: Record<string, string>;
} = {}) => {
  mockUseProjectContext.mockReturnValue({
    isPreviewMode,
    enterPreviewMode: mockEnterPreviewMode,
    cancelPreview: mockCancelPreview,
    pageSize: 50,
    columns,
    dtypes,
  } as unknown as ReturnType<typeof useProjectContext>);

  mockUsePreviewSave.mockReturnValue({
    saving,
    handleSave: mockHandleSave,
  } as unknown as ReturnType<typeof usePreviewSave>);

  return {
    onClose,
    ...render(
      <HandleOutliersForm
        projectId="project-123"
        onClose={onClose}
        onCapture={onCapture}
        initialValues={initialValues}
      />,
    ),
  };
};

describe("HandleOutliersForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockTransformProject.mockResolvedValue(PREVIEW_RESPONSE);
  });

  it("filters column options to numeric columns and defaults to IQR + Clip", () => {
    renderForm();

    const colSelect = screen.getByLabelText("Column");
    const optionValues = Array.from(colSelect.querySelectorAll("option")).map((o) => o.value);
    expect(optionValues).toEqual(["", "score", "price"]);

    expect(screen.getByLabelText("Method")).toHaveValue("iqr");
    expect(screen.getByLabelText("Action")).toHaveValue("clip");
    expect(screen.getByLabelText("Sensitivity:")).toHaveAttribute("placeholder", "Default: 1.5");
    expect(screen.queryByLabelText("Flag Column (optional):")).not.toBeInTheDocument();
  });

  it("updates sensitivity placeholder to Default: 3 when Z-score is selected", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Method"), "zscore");
    expect(screen.getByLabelText("Sensitivity:")).toHaveAttribute("placeholder", "Default: 3");
  });

  it("switches to Lower and Upper Percentile fields when Percentile method is chosen", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Method"), "percentile");

    expect(screen.queryByLabelText("Sensitivity:")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Lower Percentile:")).toHaveValue(0.01);
    expect(screen.getByLabelText("Upper Percentile:")).toHaveValue(0.99);
  });

  it("shows optional Flag Column input when Flag action is chosen", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "score");
    await user.selectOptions(screen.getByLabelText("Action"), "flag");

    const flagInput = screen.getByLabelText("Flag Column (optional):");
    expect(flagInput).toBeInTheDocument();
    expect(flagInput).toHaveAttribute("placeholder", "score_is_outlier");
  });

  it("validates column selection, positive sensitivity, and percentile ordering", async () => {
    const user = userEvent.setup();
    renderForm();

    // Missing column
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Please select a column.")).toBeInTheDocument();

    // Non-positive sensitivity
    await user.selectOptions(screen.getByLabelText("Column"), "score");
    await user.type(screen.getByLabelText("Sensitivity:"), "0");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Sensitivity must be greater than 0.")).toBeInTheDocument();

    // Lower percentile >= upper percentile
    await user.selectOptions(screen.getByLabelText("Method"), "percentile");
    const lowerInput = screen.getByLabelText("Lower Percentile:");
    const upperInput = screen.getByLabelText("Upper Percentile:");
    await user.clear(lowerInput);
    await user.type(lowerInput, "0.95");
    await user.clear(upperInput);
    await user.type(upperInput, "0.05");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(
      screen.getByText("Lower percentile must be strictly less than upper percentile."),
    ).toBeInTheDocument();

    // Out of [0, 1] range
    await user.clear(upperInput);
    await user.type(upperInput, "1.5");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Percentiles must be between 0 and 1.")).toBeInTheDocument();

    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("submits IQR + clip payload without sensitivity when sensitivity is left blank", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "score");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: HANDLE_OUTLIERS,
          outlier_params: {
            column: "score",
            method: "iqr",
            action: "clip",
          },
        },
        { preview: true, page: 1, pageSize: 50 },
      );
    });
  });

  it("submits Z-score + drop payload with custom sensitivity", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "price");
    await user.selectOptions(screen.getByLabelText("Method"), "zscore");
    await user.type(screen.getByLabelText("Sensitivity:"), "2.5");
    await user.selectOptions(screen.getByLabelText("Action"), "drop");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: HANDLE_OUTLIERS,
          outlier_params: {
            column: "price",
            method: "zscore",
            action: "drop",
            sensitivity: 2.5,
          },
        },
        { preview: true, page: 1, pageSize: 50 },
      );
    });
  });

  it("submits Percentile + set_null payload with lower and upper percentiles", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "score");
    await user.selectOptions(screen.getByLabelText("Method"), "percentile");
    await user.selectOptions(screen.getByLabelText("Action"), "set_null");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: HANDLE_OUTLIERS,
          outlier_params: {
            column: "score",
            method: "percentile",
            action: "set_null",
            lower_percentile: 0.01,
            upper_percentile: 0.99,
          },
        },
        { preview: true, page: 1, pageSize: 50 },
      );
    });
  });

  it("submits Flag action payload with custom flag_column", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "score");
    await user.selectOptions(screen.getByLabelText("Action"), "flag");
    await user.type(screen.getByLabelText("Flag Column (optional):"), "score_extreme");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: HANDLE_OUTLIERS,
          outlier_params: {
            column: "score",
            method: "iqr",
            action: "flag",
            flag_column: "score_extreme",
          },
        },
        { preview: true, page: 1, pageSize: 50 },
      );
    });
  });

  it("prefills column, method, and sensitivity from initialValues and lets user adjust them", async () => {
    const user = userEvent.setup();
    const initialValues = { column: "price", method: "zscore", sensitivity: 2.2 };
    renderForm({ initialValues });

    expect(screen.getByLabelText("Column")).toHaveValue("price");
    expect(screen.getByLabelText("Method")).toHaveValue("zscore");
    expect(screen.getByLabelText("Sensitivity:")).toHaveValue(2.2);

    // User can adjust action and sensitivity after prefill without losing edits on re-render
    await user.selectOptions(screen.getByLabelText("Action"), "drop");
    await user.clear(screen.getByLabelText("Sensitivity:"));
    await user.type(screen.getByLabelText("Sensitivity:"), "3.5");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: HANDLE_OUTLIERS,
          outlier_params: {
            column: "price",
            method: "zscore",
            action: "drop",
            sensitivity: 3.5,
          },
        },
        { preview: true, page: 1, pageSize: 50 },
      );
    });
  });

  it("resets column, method, and sensitivity and clears errors when new initialValues arrive while open", async () => {
    const user = userEvent.setup();
    const firstPrefill: OutlierFormInitialValues = {
      column: "score",
      method: "iqr",
      sensitivity: 1.5,
    };
    const { rerender, onClose } = renderForm({ initialValues: firstPrefill });

    // Trigger a validation error and edit sensitivity in-place
    const sensitivityInput = screen.getByLabelText("Sensitivity:");
    await user.clear(sensitivityInput);
    await user.type(sensitivityInput, "-1");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Sensitivity must be greater than 0.")).toBeInTheDocument();

    // Clicking another outlier remediation while the panel is already docked updates initialValues
    const secondPrefill: OutlierFormInitialValues = {
      column: "price",
      method: "zscore",
      sensitivity: 2.8,
    };
    rerender(
      <HandleOutliersForm
        projectId="project-123"
        onClose={onClose}
        initialValues={secondPrefill}
      />,
    );

    expect(screen.getByLabelText("Column")).toHaveValue("price");
    expect(screen.getByLabelText("Method")).toHaveValue("zscore");
    expect(screen.getByLabelText("Sensitivity:")).toHaveValue(2.8);
    expect(screen.queryByText("Sensitivity must be greater than 0.")).not.toBeInTheDocument();
  });

  it("captures step without calling transformProject when onCapture is provided", async () => {
    const user = userEvent.setup();
    const onCapture = vi.fn();
    renderForm({ onCapture });

    await user.selectOptions(screen.getByLabelText("Column"), "score");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(onCapture).toHaveBeenCalledWith({
      action_type: HANDLE_OUTLIERS,
      action_details: {
        operation_type: HANDLE_OUTLIERS,
        outlier_params: {
          column: "score",
          method: "iqr",
          action: "clip",
        },
      },
    });
    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("handles preview mode Save Changes, Cancel, and error display", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();

    const { rerender } = renderForm({ isPreviewMode: true, onClose });
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Save Changes" }));
    expect(mockHandleSave).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(mockCancelPreview).toHaveBeenCalledTimes(1);
    expect(onClose).not.toHaveBeenCalled();

    mockUseProjectContext.mockReturnValue({
      isPreviewMode: false,
      enterPreviewMode: mockEnterPreviewMode,
      cancelPreview: mockCancelPreview,
      pageSize: 50,
      columns: ["score"],
      dtypes: { score: "int" },
    } as unknown as ReturnType<typeof useProjectContext>);
    rerender(<HandleOutliersForm projectId="project-123" onClose={onClose} />);

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
