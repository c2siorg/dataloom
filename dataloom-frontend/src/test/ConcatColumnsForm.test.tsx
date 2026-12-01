import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CONCAT_COLUMNS } from "../constants/operationTypes";
import ConcatColumnsForm from "../Components/forms/ConcatColumnsForm";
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
    id,
    value,
    onChange,
    options,
    placeholder,
  }: {
    id?: string;
    value: string;
    onChange: (value: string) => void;
    options?: string[];
    placeholder?: string;
  }) => (
    <select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="">{placeholder}</option>
      {(options ?? []).map((option) => (
        <option key={option} value={option}>
          {option}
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
  operation_type: CONCAT_COLUMNS,
  row_count: 2,
  columns: ["first_name", "last_name", "zip", "full_name"],
  rows: [
    ["Ada", "Lovelace", 110001, "Ada Lovelace"],
    ["Grace", null, null, "Grace"],
  ],
  dtypes: { first_name: "str", last_name: "str", zip: "int", full_name: "str" },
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
  columns = ["first_name", "last_name", "zip"],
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
      <ConcatColumnsForm projectId="project-123" onClose={onClose} onCapture={onCapture} />,
    ),
  };
};

describe("ConcatColumnsForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockTransformProject.mockResolvedValue(PREVIEW_RESPONSE);
  });

  it("renders two column dropdowns, separator, new column input, and default checkboxes", () => {
    renderForm();

    expect(screen.getByLabelText("Column 1")).toBeInTheDocument();
    expect(screen.getByLabelText("Column 2")).toBeInTheDocument();
    expect(screen.getByLabelText("Separator:")).toHaveValue("");
    expect(screen.getByLabelText("New Column Name:")).toHaveValue("");
    expect(screen.getByLabelText("Skip empty values")).toBeChecked();
    expect(screen.getByLabelText("Drop source columns")).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Apply" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
  });

  it("validates unselected columns, blank new column name, and clashing new column name", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Please select a column for every position.")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Column 1"), "first_name");
    await user.selectOptions(screen.getByLabelText("Column 2"), "last_name");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Please enter a name for the new column.")).toBeInTheDocument();

    await user.type(screen.getByLabelText("New Column Name:"), "zip");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Column 'zip' already exists.")).toBeInTheDocument();

    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("supports adding, reordering, and removing columns and submits empty or custom separators", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column 1"), "first_name");
    await user.selectOptions(screen.getByLabelText("Column 2"), "last_name");

    await user.click(screen.getByRole("button", { name: "+ Add Column" }));
    await user.selectOptions(screen.getByLabelText("Column 3"), "zip");

    // Reorder: move Column 2 (last_name) up to position 1
    await user.click(screen.getByLabelText("Move column 2 up"));

    await user.type(screen.getByLabelText("Separator:"), ", ");
    await user.type(screen.getByLabelText("New Column Name:"), " display_label ");
    await user.click(screen.getByLabelText("Skip empty values"));
    await user.click(screen.getByLabelText("Drop source columns"));

    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: CONCAT_COLUMNS,
          concat_cols_params: {
            columns: ["last_name", "first_name", "zip"],
            separator: ", ",
            new_column: "display_label",
            skip_nulls: false,
            drop_sources: true,
          },
        },
        {
          preview: true,
          page: 1,
          pageSize: 50,
        },
      );
    });

    await user.click(screen.getByLabelText("Remove column 3"));
    expect(screen.queryByLabelText("Column 3")).not.toBeInTheDocument();
  });

  it("captures step without calling transformProject when onCapture is provided", async () => {
    const user = userEvent.setup();
    const onCapture = vi.fn();
    renderForm({ onCapture });

    await user.selectOptions(screen.getByLabelText("Column 1"), "first_name");
    await user.selectOptions(screen.getByLabelText("Column 2"), "last_name");
    await user.type(screen.getByLabelText("New Column Name:"), "joined");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(onCapture).toHaveBeenCalledWith({
      action_type: CONCAT_COLUMNS,
      action_details: {
        operation_type: CONCAT_COLUMNS,
        concat_cols_params: {
          columns: ["first_name", "last_name"],
          separator: "",
          new_column: "joined",
          skip_nulls: true,
          drop_sources: false,
        },
      },
    });
    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("enters preview mode with returned table and pagination", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column 1"), "first_name");
    await user.selectOptions(screen.getByLabelText("Column 2"), "last_name");
    await user.type(screen.getByLabelText("Separator:"), " ");
    await user.type(screen.getByLabelText("New Column Name:"), "full_name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockEnterPreviewMode).toHaveBeenCalledWith(
        PREVIEW_RESPONSE.columns,
        PREVIEW_RESPONSE.rows,
        PREVIEW_RESPONSE.dtypes,
        {
          projectId: "project-123",
          payload: {
            operation_type: CONCAT_COLUMNS,
            concat_cols_params: {
              columns: ["first_name", "last_name"],
              separator: " ",
              new_column: "full_name",
              skip_nulls: true,
              drop_sources: false,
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

  it("shows backend error message when preview fails", async () => {
    const user = userEvent.setup();
    mockTransformProject.mockRejectedValue({
      response: {
        data: {
          detail: "Column 'full_name' already exists.",
        },
      },
    });

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column 1"), "first_name");
    await user.selectOptions(screen.getByLabelText("Column 2"), "last_name");
    await user.type(screen.getByLabelText("New Column Name:"), "full_name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(screen.getByText(/already exists/)).toBeInTheDocument();
    });
    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });

  it("supports Save Changes and Cancel in preview mode and outside preview mode", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();

    const { unmount } = renderForm({ isPreviewMode: true, onClose });
    expect(screen.getByRole("button", { name: "Apply" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save Changes" }));
    expect(mockHandleSave).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(mockCancelPreview).toHaveBeenCalledTimes(1);
    expect(onClose).not.toHaveBeenCalled();

    unmount();

    renderForm({ isPreviewMode: false, onClose });
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("does not call enterPreviewMode when unmounted before preview resolves", async () => {
    const user = userEvent.setup();
    let resolveTransform: (value: TransformResult) => void = () => {};
    mockTransformProject.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveTransform = resolve;
        }),
    );

    const { unmount } = renderForm();

    await user.selectOptions(screen.getByLabelText("Column 1"), "first_name");
    await user.selectOptions(screen.getByLabelText("Column 2"), "last_name");
    await user.type(screen.getByLabelText("New Column Name:"), "full_name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    unmount();
    resolveTransform(PREVIEW_RESPONSE);
    await Promise.resolve();

    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });
});
