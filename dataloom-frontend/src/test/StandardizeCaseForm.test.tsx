import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { STANDARDIZE_CASE } from "../constants/operationTypes";
import StandardizeCaseForm from "../Components/forms/StandardizeCaseForm";
import type { CaptureStep } from "../Components/forms/transformFormProps";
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
  }) => (
    <select
      aria-label="Case Format"
      value={value}
      onChange={(event) => onChange(event.target.value)}
    >
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  ),
}));

const mockTransformProject = vi.mocked(transformProject);
const mockUseProjectContext = vi.mocked(useProjectContext);
const mockUsePreviewSave = vi.mocked(usePreviewSave);

const mockEnterPreviewMode = vi.fn();
const mockCancelPreview = vi.fn();
const mockHandleSave = vi.fn();

const PREVIEW_RESPONSE: TransformResult = {
  project_id: "project-123",
  operation_type: STANDARDIZE_CASE,
  row_count: 2,
  columns: ["name", "city"],
  rows: [
    ["alice", "New York"],
    ["bob", "Chicago"],
  ],
  dtypes: { name: "string", city: "string" },
  total_rows: 2,
  total_pages: 1,
  page: 1,
  page_size: 50,
};

const renderForm = ({
  isPreviewMode = false,
  onClose = vi.fn(),
  onCapture,
  saving = false,
  columns = ["name", "city"],
}: {
  isPreviewMode?: boolean;
  onClose?: () => void;
  onCapture?: (step: CaptureStep) => void;
  saving?: boolean;
  columns?: string[];
} = {}) => {
  mockUseProjectContext.mockReturnValue({
    isPreviewMode,
    enterPreviewMode: mockEnterPreviewMode,
    cancelPreview: mockCancelPreview,
    pageSize: 50,
    columns,
  } as unknown as ReturnType<typeof useProjectContext>);

  mockUsePreviewSave.mockReturnValue({
    saving,
    handleSave: mockHandleSave,
  } as unknown as ReturnType<typeof usePreviewSave>);

  return {
    onClose,
    ...render(
      <StandardizeCaseForm projectId="project-123" onClose={onClose} onCapture={onCapture} />,
    ),
  };
};

describe("StandardizeCaseForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockTransformProject.mockResolvedValue(PREVIEW_RESPONSE);
  });

  it("renders column (including All string columns) and case format controls", () => {
    renderForm();

    expect(screen.getByLabelText("Column")).toBeInTheDocument();
    expect(screen.getByText("All string columns")).toBeInTheDocument();
    expect(screen.getByLabelText("Case Format")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "lowercase" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "UPPERCASE" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Title Case" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Sentence case" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Apply" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
  });

  it("uses lower as the default case format", () => {
    renderForm();

    expect(screen.getByLabelText("Case Format")).toHaveValue("lower");
  });

  it("shows validation error when no column is selected", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(screen.getByText("Please select a column.")).toBeInTheDocument();
    expect(mockTransformProject).not.toHaveBeenCalled();
    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });

  it("submits the selected column and case format for preview", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "city");
    await user.selectOptions(screen.getByLabelText("Case Format"), "title");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: STANDARDIZE_CASE,
          standardize_case_params: {
            column: "city",
            case_type: "title",
          },
        },
        {
          preview: true,
          page: 1,
          pageSize: 50,
        },
      );
    });
  });

  it("allows selecting All string columns", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "All string columns");
    await user.selectOptions(screen.getByLabelText("Case Format"), "upper");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: STANDARDIZE_CASE,
          standardize_case_params: {
            column: "All string columns",
            case_type: "upper",
          },
        },
        {
          preview: true,
          page: 1,
          pageSize: 50,
        },
      );
    });
  });

  it("captures step without calling transformProject when onCapture is provided", async () => {
    const user = userEvent.setup();
    const onCapture = vi.fn();
    renderForm({ onCapture });

    await user.selectOptions(screen.getByLabelText("Column"), "name");
    await user.selectOptions(screen.getByLabelText("Case Format"), "sentence");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(onCapture).toHaveBeenCalledWith({
      action_type: STANDARDIZE_CASE,
      action_details: {
        operation_type: STANDARDIZE_CASE,
        standardize_case_params: {
          column: "name",
          case_type: "sentence",
        },
      },
    });
    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("enters preview mode with the returned table and pagination", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockEnterPreviewMode).toHaveBeenCalledWith(
        PREVIEW_RESPONSE.columns,
        PREVIEW_RESPONSE.rows,
        PREVIEW_RESPONSE.dtypes,
        {
          projectId: "project-123",
          payload: {
            operation_type: STANDARDIZE_CASE,
            standardize_case_params: {
              column: "name",
              case_type: "lower",
            },
          },
        },
        {
          total_rows: PREVIEW_RESPONSE.total_rows,
          total_pages: PREVIEW_RESPONSE.total_pages,
          page: PREVIEW_RESPONSE.page,
          page_size: PREVIEW_RESPONSE.page_size,
        },
      );
    });
  });

  it("shows applying state while the preview request is pending", async () => {
    const user = userEvent.setup();

    let resolveTransform: (value: TransformResult) => void = () => {};

    mockTransformProject.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveTransform = resolve;
        }),
    );

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(screen.getByRole("button", { name: "Applying..." })).toBeDisabled();

    resolveTransform(PREVIEW_RESPONSE);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Apply" })).not.toBeDisabled();
    });
  });

  it("shows the backend error message when the request fails", async () => {
    const user = userEvent.setup();

    mockTransformProject.mockRejectedValue({
      response: {
        data: {
          detail: "Column 'name' is not a text column",
        },
      },
    });

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(screen.getByText(/not a text column/)).toBeInTheDocument();
    });

    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });

  it("disables Apply and displays Save Changes in preview mode", () => {
    renderForm({ isPreviewMode: true });

    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save Changes" })).toBeInTheDocument();
  });

  it("calls the preview save handler when Save Changes is clicked", async () => {
    const user = userEvent.setup();
    renderForm({ isPreviewMode: true });

    await user.click(screen.getByRole("button", { name: "Save Changes" }));

    expect(mockHandleSave).toHaveBeenCalledTimes(1);
  });

  it("shows saving state while preview changes are being saved", () => {
    renderForm({ isPreviewMode: true, saving: true });

    expect(screen.getByRole("button", { name: "Saving..." })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
  });

  it("cancels preview mode when Cancel is clicked during preview", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();

    renderForm({ isPreviewMode: true, onClose });

    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(mockCancelPreview).toHaveBeenCalledTimes(1);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("closes the form when Cancel is clicked outside preview mode", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();

    renderForm({ isPreviewMode: false, onClose });

    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(mockCancelPreview).not.toHaveBeenCalled();
  });

  it("does not call enterPreviewMode when the component unmounts during loading", async () => {
    const user = userEvent.setup();

    let resolveTransform: (value: TransformResult) => void = () => {};

    mockTransformProject.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveTransform = resolve;
        }),
    );

    const { unmount } = renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    unmount();

    resolveTransform(PREVIEW_RESPONSE);
    await Promise.resolve();

    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });

  it("submits the form when Enter is pressed", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "city");
    await user.selectOptions(screen.getByLabelText("Case Format"), "upper");

    fireEvent.submit(screen.getByRole("button", { name: "Apply" }).closest("form")!);

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: STANDARDIZE_CASE,
          standardize_case_params: {
            column: "city",
            case_type: "upper",
          },
        },
        {
          preview: true,
          page: 1,
          pageSize: 50,
        },
      );
    });
  });
});
