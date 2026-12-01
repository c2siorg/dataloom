import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SPLIT_COLUMN } from "../constants/operationTypes";
import SplitColumnForm from "../Components/forms/SplitColumnForm";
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
  operation_type: SPLIT_COLUMN,
  row_count: 2,
  columns: ["last_name", "first_name", "city"],
  rows: [
    ["Lovelace", "Ada", "London"],
    ["Turing", "Alan", "Manchester"],
  ],
  dtypes: { last_name: "str", first_name: "str", city: "str" },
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
  columns = ["full_name", "city"],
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
    ...render(<SplitColumnForm projectId="project-123" onClose={onClose} onCapture={onCapture} />),
  };
};

describe("SplitColumnForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockTransformProject.mockResolvedValue(PREVIEW_RESPONSE);
  });

  it("renders column, delimiter, two output column inputs, and drop source checkbox", () => {
    renderForm();

    expect(screen.getByLabelText("Column:")).toBeInTheDocument();
    expect(screen.getByLabelText("Delimiter:")).toBeInTheDocument();
    expect(screen.getByLabelText("New column 1")).toBeInTheDocument();
    expect(screen.getByLabelText("New column 2")).toBeInTheDocument();
    expect(screen.getByLabelText("Drop source column")).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Apply" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
  });

  it("validates missing column, empty delimiter, blank, duplicate, and clashing output names", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Please select a column.")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Column:"), "full_name");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Please enter a delimiter.")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Delimiter:"), ", ");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Please enter a name for every output column.")).toBeInTheDocument();

    await user.type(screen.getByLabelText("New column 1"), "part");
    await user.type(screen.getByLabelText("New column 2"), "part");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Output column names must be unique.")).toBeInTheDocument();

    await user.clear(screen.getByLabelText("New column 2"));
    await user.type(screen.getByLabelText("New column 2"), "city");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText("Column 'city' already exists.")).toBeInTheDocument();

    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("supports adding and removing extra output columns and preserves literal space delimiter", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column:"), "full_name");
    await user.type(screen.getByLabelText("Delimiter:"), " ");

    await user.click(screen.getByRole("button", { name: "+ Add Column" }));
    expect(screen.getByLabelText("New column 3")).toBeInTheDocument();

    await user.type(screen.getByLabelText("New column 1"), "first");
    await user.type(screen.getByLabelText("New column 2"), "middle");
    await user.type(screen.getByLabelText("New column 3"), "last");
    await user.click(screen.getByLabelText("Drop source column"));

    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockTransformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: SPLIT_COLUMN,
          split_col_params: {
            column: "full_name",
            delimiter: " ",
            new_columns: ["first", "middle", "last"],
            drop_source: true,
          },
        },
        {
          preview: true,
          page: 1,
          pageSize: 50,
        },
      );
    });

    await user.click(screen.getByLabelText("Remove new column 3"));
    expect(screen.queryByLabelText("New column 3")).not.toBeInTheDocument();
  });

  it("captures step without calling transformProject when onCapture is provided", async () => {
    const user = userEvent.setup();
    const onCapture = vi.fn();
    renderForm({ onCapture });

    await user.selectOptions(screen.getByLabelText("Column:"), "full_name");
    await user.type(screen.getByLabelText("Delimiter:"), ", ");
    await user.type(screen.getByLabelText("New column 1"), " last_name ");
    await user.type(screen.getByLabelText("New column 2"), " first_name ");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    expect(onCapture).toHaveBeenCalledWith({
      action_type: SPLIT_COLUMN,
      action_details: {
        operation_type: SPLIT_COLUMN,
        split_col_params: {
          column: "full_name",
          delimiter: ", ",
          new_columns: ["last_name", "first_name"],
          drop_source: false,
        },
      },
    });
    expect(mockTransformProject).not.toHaveBeenCalled();
  });

  it("enters preview mode with returned columns, rows, dtypes, and pagination", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.selectOptions(screen.getByLabelText("Column:"), "full_name");
    await user.type(screen.getByLabelText("Delimiter:"), ", ");
    await user.type(screen.getByLabelText("New column 1"), "last_name");
    await user.type(screen.getByLabelText("New column 2"), "first_name");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(mockEnterPreviewMode).toHaveBeenCalledWith(
        PREVIEW_RESPONSE.columns,
        PREVIEW_RESPONSE.rows,
        PREVIEW_RESPONSE.dtypes,
        {
          projectId: "project-123",
          payload: {
            operation_type: SPLIT_COLUMN,
            split_col_params: {
              column: "full_name",
              delimiter: ", ",
              new_columns: ["last_name", "first_name"],
              drop_source: false,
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
          detail:
            "Column 'full_name' is not a text column. Use Cast Data Type to convert it to string first.",
        },
      },
    });

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column:"), "full_name");
    await user.type(screen.getByLabelText("Delimiter:"), ",");
    await user.type(screen.getByLabelText("New column 1"), "a");
    await user.type(screen.getByLabelText("New column 2"), "b");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      expect(screen.getByText(/Cast Data Type/)).toBeInTheDocument();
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

    await user.selectOptions(screen.getByLabelText("Column:"), "full_name");
    await user.type(screen.getByLabelText("Delimiter:"), ",");
    await user.type(screen.getByLabelText("New column 1"), "a");
    await user.type(screen.getByLabelText("New column 2"), "b");
    await user.click(screen.getByRole("button", { name: "Apply" }));

    unmount();
    resolveTransform(PREVIEW_RESPONSE);
    await Promise.resolve();

    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });
});
