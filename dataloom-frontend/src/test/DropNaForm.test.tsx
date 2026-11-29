import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { DROP_NA } from "../constants/operationTypes";
import DropNaForm from "../Components/forms/DropNaForm";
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

vi.mock("../Components/common/ColumnMultiSelect", () => ({
  default: ({
    value,
    onChange,
    options,
  }: {
    value: string[];
    onChange: (value: string[]) => void;
    options?: string[];
  }) => (
    <select
      multiple
      aria-label="Columns"
      value={value}
      onChange={(event) =>
        onChange(Array.from(event.target.selectedOptions).map((option) => option.value))
      }
    >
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
      aria-label="Check Missing In"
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
  operation_type: DROP_NA,
  row_count: 1,
  columns: ["name", "age", "email"],
  rows: [["Alice", 30, "alice@example.com"]],
  dtypes: { name: "string", age: "int", email: "string" },
  total_rows: 1,
  total_pages: 1,
  page: 1,
  page_size: 50,
};

const renderForm = ({
  isPreviewMode = false,
  onClose = vi.fn(),
  onCapture,
  saving = false,
  columns = ["name", "age", "email"],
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
    ...render(<DropNaForm projectId="project-123" onClose={onClose} onCapture={onCapture} />),
  };
};

describe("DropNaForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockTransformProject.mockResolvedValue(PREVIEW_RESPONSE);
  });

  it("renders scope control defaulting to All columns and hides column picker initially", () => {
    renderForm();

    const scopeSelect = screen.getByLabelText("Check Missing In");
    expect(scopeSelect).toBeInTheDocument();
    expect(scopeSelect).toHaveValue("all");
    expect(screen.queryByLabelText("Columns")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Apply" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
  });

  it("submits null drop_na_params when All columns scope is selected", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: DROP_NA,
          drop_na_params: null,
        },
        {
          preview: true,
          page: 1,
          pageSize: 50,
        },
      );
    });
  });

  it("disables Apply when Selected columns is chosen with nothing selected", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Check Missing In"), "selected");
    expect(screen.getByLabelText("Columns")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
    expect(mockTransformProject).not.toHaveBeenCalled();

    // Selecting a column re-enables Apply
    await user.selectOptions(screen.getByLabelText("Columns"), ["age"]);
    expect(screen.getByRole("button", { name: "Apply" })).not.toBeDisabled();
  });

  it("submits selected subset of columns for preview", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Check Missing In"), "selected");
    await user.selectOptions(screen.getByLabelText("Columns"), ["age", "email"]);
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: DROP_NA,
          drop_na_params: {
            columns: ["age", "email"],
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

    await user.selectOptions(screen.getByLabelText("Check Missing In"), "selected");
    await user.selectOptions(screen.getByLabelText("Columns"), ["email"]);
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(onCapture).toHaveBeenCalledWith({
      action_type: DROP_NA,
      action_details: {
        operation_type: DROP_NA,
        drop_na_params: {
          columns: ["email"],
        },
      },
    });
    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("enters preview mode with returned table data and pagination", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockEnterPreviewMode).toHaveBeenCalledWith(
        PREVIEW_RESPONSE.columns,
        PREVIEW_RESPONSE.rows,
        PREVIEW_RESPONSE.dtypes,
        {
          projectId: "project-123",
          payload: {
            operation_type: DROP_NA,
            drop_na_params: null,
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
          detail: "Columns not found in dataset: missing_col",
        },
      },
    });

    renderForm();

    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(screen.getByText(/Columns not found in dataset/)).toBeInTheDocument();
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

    await user.click(screen.getByRole("button", { name: "Apply" }));
    unmount();

    resolveTransform(PREVIEW_RESPONSE);
    await Promise.resolve();

    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });
});
