import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { FILTER } from "../constants/operationTypes";
import FilterForm from "../Components/forms/FilterForm";
import { transformProject } from "../api";
import { useProjectContext } from "../context/ProjectContext";
import usePreviewSave from "../hooks/usePreviewSave";

/** Props accepted by the column-picker doubles stubbed in below. */
interface StubColumnSelectProps {
  value: string;
  onChange: (value: string) => void;
  options?: string[];
  placeholder?: string;
  includeEmptyOption?: boolean;
  emptyLabel?: string;
  "data-testid"?: string;
}

/** Props accepted by the Select double, whose options carry labels. */
interface StubSelectProps {
  value: string;
  onChange: (value: string) => void;
  options?: { value: string; label: string }[];
  placeholder?: string;
  includeEmptyOption?: boolean;
  emptyLabel?: string;
  "data-testid"?: string;
}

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
  default: ({ value, onChange, placeholder }: StubColumnSelectProps) => (
    <select aria-label="Column" value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="">{placeholder}</option>
      <option value="amount">Amount</option>
      <option value="created_at">Created At</option>
    </select>
  ),
}));

vi.mock("../Components/common/Select", () => ({
  default: ({ value, onChange, options }: StubSelectProps) => (
    <select aria-label="Condition" value={value} onChange={(event) => onChange(event.target.value)}>
      {(options ?? []).map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  ),
}));

const mockTransformProject = transformProject as unknown as Mock;
const mockUseProjectContext = useProjectContext as unknown as Mock;
const mockUsePreviewSave = usePreviewSave as unknown as Mock;

const mockEnterPreviewMode = vi.fn();
const mockCancelPreview = vi.fn();
const mockHandleSave = vi.fn();

const renderForm = ({
  isPreviewMode = false,
  onClose = vi.fn(),
  saving = false,
  pageSize = 50,
} = {}) => {
  mockUseProjectContext.mockReturnValue({
    pageSize,
    isPreviewMode,
    enterPreviewMode: mockEnterPreviewMode,
    cancelPreview: mockCancelPreview,
  });

  mockUsePreviewSave.mockReturnValue({
    saving,
    handleSave: mockHandleSave,
  });

  return {
    onClose,
    ...render(<FilterForm projectId="project-123" onClose={onClose} />),
  };
};

describe("FilterForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();

    mockTransformProject.mockResolvedValue({
      columns: ["amount", "created_at"],
      rows: [["100", "2026-07-18"]],
      dtypes: {
        amount: "integer",
        created_at: "datetime",
      },
      total_rows: 2,
      total_pages: 1,
      page: 1,
      page_size: 50,
    });
  });

  it("renders column, condition, value controls and buttons", () => {
    renderForm();

    expect(screen.getByTestId("filter-form")).toBeInTheDocument();
    expect(screen.getByLabelText("Column")).toBeInTheDocument();
    expect(screen.getByLabelText("Condition")).toBeInTheDocument();
    expect(screen.getByTestId("filter-value")).toBeInTheDocument();

    expect(screen.getByRole("button", { name: "Apply Filter" })).toBeInTheDocument();

    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
  });

  it("uses = as the default condition", () => {
    renderForm();

    expect(screen.getByLabelText("Condition")).toHaveValue("=");
  });

  it("renders all expanded condition options", () => {
    renderForm();

    const conditionSelect = screen.getByLabelText("Condition") as HTMLSelectElement;
    const options = Array.from(conditionSelect.options).map((o) => ({
      value: o.value,
      label: o.textContent,
    }));

    expect(options).toEqual([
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
    ]);
  });

  it.each(["is_empty", "is_not_empty"] as const)(
    "disables and clears the value input for %s and submits empty value",
    async (condition) => {
      const user = userEvent.setup();

      renderForm();

      await user.selectOptions(screen.getByLabelText("Column"), "amount");
      const valueInput = screen.getByTestId("filter-value");
      await user.type(valueInput, "123");
      expect(valueInput).toHaveValue("123");
      expect(valueInput).not.toBeDisabled();

      await user.selectOptions(screen.getByLabelText("Condition"), condition);
      expect(valueInput).toBeDisabled();
      expect(valueInput).toHaveValue("");

      await user.click(screen.getByRole("button", { name: "Apply Filter" }));

      await waitFor(() => {
        expect(transformProject).toHaveBeenCalledWith(
          "project-123",
          {
            operation_type: FILTER,
            parameters: {
              column: "amount",
              condition,
              value: "",
            },
          },
          {
            preview: true,
            page: 1,
            pageSize: 50,
          },
        );
      });

      // Switching back to a valued condition re-enables the input
      await user.selectOptions(screen.getByLabelText("Condition"), "starts_with");
      expect(valueInput).not.toBeDisabled();
    },
  );

  it.each([
    ["not_contains", "test"],
    ["starts_with", "INV-"],
    ["ends_with", ".pdf"],
  ] as const)("submits %s condition with value %s", async (condition, val) => {
    const user = userEvent.setup();

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "created_at");
    await user.selectOptions(screen.getByLabelText("Condition"), condition);
    await user.type(screen.getByTestId("filter-value"), val);
    await user.click(screen.getByRole("button", { name: "Apply Filter" }));

    await waitFor(() => {
      expect(transformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: FILTER,
          parameters: {
            column: "created_at",
            condition,
            value: val,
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

  it("shows a validation error when no column is selected", async () => {
    const user = userEvent.setup();

    renderForm();

    await user.type(screen.getByTestId("filter-value"), "100");

    fireEvent.submit(screen.getByTestId("filter-form").querySelector("form")!);

    await waitFor(() => {
      expect(screen.getByText("Please select a column.")).toBeInTheDocument();
    });

    expect(transformProject).not.toHaveBeenCalled();
    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });

  it("submits the filter parameters for preview", async () => {
    const user = userEvent.setup();

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "amount");

    await user.selectOptions(screen.getByLabelText("Condition"), ">");

    await user.type(screen.getByTestId("filter-value"), "50");

    await user.click(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    );

    await waitFor(() => {
      expect(transformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: FILTER,
          parameters: {
            column: "amount",
            condition: ">",
            value: "50",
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

  it("enters preview mode using the transformation response", async () => {
    const user = userEvent.setup();

    const response = {
      columns: ["amount"],
      rows: [[100]],
      dtypes: {
        amount: "integer",
      },
      total_rows: 1,
      total_pages: 1,
      page: 1,
      page_size: 50,
    };

    mockTransformProject.mockResolvedValue(response);

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "amount");

    await user.type(screen.getByTestId("filter-value"), "50");

    await user.click(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    );

    await waitFor(() => {
      expect(mockEnterPreviewMode).toHaveBeenCalledWith(
        response.columns,
        response.rows,
        response.dtypes,
        {
          projectId: "project-123",
          payload: {
            operation_type: FILTER,
            parameters: {
              column: "amount",
              condition: "=",
              value: "50",
            },
          },
        },
        {
          total_rows: response.total_rows,
          total_pages: response.total_pages,
          page: response.page,
          page_size: response.page_size,
        },
      );
    });
  });

  it("disables the Apply Filter button while the request is pending", async () => {
    const user = userEvent.setup();

    let resolveTransform!: (value?: unknown) => void;

    mockTransformProject.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveTransform = resolve;
        }),
    );

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "amount");

    await user.type(screen.getByTestId("filter-value"), "50");

    await user.click(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    );

    expect(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    ).toBeDisabled();

    resolveTransform({
      columns: [],
      rows: [],
      dtypes: {},
      total_rows: 0,
      total_pages: 0,
      page: 1,
      page_size: 50,
    });

    await waitFor(() => {
      expect(
        screen.getByRole("button", {
          name: "Apply Filter",
        }),
      ).not.toBeDisabled();
    });
  });

  it("shows the backend error message when the filter request fails", async () => {
    const user = userEvent.setup();

    mockTransformProject.mockRejectedValue({
      response: {
        data: {
          detail: "Invalid filter expression.",
        },
      },
    });

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "amount");

    await user.type(screen.getByTestId("filter-value"), "50");

    await user.click(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    );

    await waitFor(() => {
      expect(screen.getByText("Invalid filter expression.")).toBeInTheDocument();
    });

    expect(mockEnterPreviewMode).not.toHaveBeenCalled();
  });

  it("disables Apply Filter and displays Save Changes in preview mode", () => {
    renderForm({
      isPreviewMode: true,
    });

    expect(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    ).toBeDisabled();

    expect(
      screen.getByRole("button", {
        name: "Save Changes",
      }),
    ).toBeInTheDocument();
  });

  it("calls the preview save handler when Save Changes is clicked", async () => {
    const user = userEvent.setup();

    renderForm({
      isPreviewMode: true,
    });

    await user.click(
      screen.getByRole("button", {
        name: "Save Changes",
      }),
    );

    expect(mockHandleSave).toHaveBeenCalledTimes(1);
  });

  it("shows saving state while preview changes are being saved", () => {
    renderForm({
      isPreviewMode: true,
      saving: true,
    });

    expect(
      screen.getByRole("button", {
        name: "Saving...",
      }),
    ).toBeDisabled();

    expect(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    ).toBeDisabled();
  });

  it("cancels preview mode when Cancel is clicked during preview", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();

    renderForm({
      isPreviewMode: true,
      onClose,
    });

    await user.click(
      screen.getByRole("button", {
        name: "Cancel",
      }),
    );

    expect(mockCancelPreview).toHaveBeenCalledTimes(1);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("closes the form when Cancel is clicked outside preview mode", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();

    renderForm({
      isPreviewMode: false,
      onClose,
    });

    await user.click(
      screen.getByRole("button", {
        name: "Cancel",
      }),
    );

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(mockCancelPreview).not.toHaveBeenCalled();
  });

  it("enters preview mode using pagination metadata", async () => {
    const user = userEvent.setup();

    const response = {
      columns: ["amount"],
      rows: [[100]],
      dtypes: {
        amount: "integer",
      },
      total_rows: 38,
      total_pages: 4,
      page: 2,
      page_size: 10,
    };

    mockTransformProject.mockResolvedValue(response);

    renderForm({
      pageSize: 10,
    });

    await user.selectOptions(screen.getByLabelText("Column"), "amount");

    await user.type(screen.getByTestId("filter-value"), "50");

    await user.click(
      screen.getByRole("button", {
        name: "Apply Filter",
      }),
    );

    await waitFor(() => {
      expect(mockEnterPreviewMode).toHaveBeenCalledWith(
        response.columns,
        response.rows,
        response.dtypes,
        expect.objectContaining({
          projectId: "project-123",
        }),
        {
          total_rows: response.total_rows,
          total_pages: response.total_pages,
          page: response.page,
          page_size: response.page_size,
        },
      );
    });
  });

  it("renders all five new filter condition options", () => {
    renderForm();

    const conditionSelect = screen.getByLabelText("Condition");
    const options = Array.from(conditionSelect.querySelectorAll("option")).map((opt) => ({
      value: opt.getAttribute("value"),
      label: opt.textContent,
    }));

    expect(options).toEqual(
      expect.arrayContaining([
        { value: "not_contains", label: "does not contain" },
        { value: "starts_with", label: "starts with" },
        { value: "ends_with", label: "ends with" },
        { value: "is_empty", label: "is empty" },
        { value: "is_not_empty", label: "is not empty" },
      ]),
    );
  });

  it("disables the value input and sends empty value for is_empty and is_not_empty", async () => {
    const user = userEvent.setup();

    renderForm();

    await user.selectOptions(screen.getByLabelText("Column"), "amount");
    await user.type(screen.getByTestId("filter-value"), "abc");

    await user.selectOptions(screen.getByLabelText("Condition"), "is_empty");
    const valueInput = screen.getByTestId("filter-value");
    expect(valueInput).toBeDisabled();
    expect(valueInput).toHaveValue("");

    await user.click(screen.getByRole("button", { name: "Apply Filter" }));

    await waitFor(() => {
      expect(transformProject).toHaveBeenCalledWith(
        "project-123",
        {
          operation_type: FILTER,
          parameters: {
            column: "amount",
            condition: "is_empty",
            value: "",
          },
        },
        {
          preview: true,
          page: 1,
          pageSize: 50,
        },
      );
    });

    await user.selectOptions(screen.getByLabelText("Condition"), "is_not_empty");
    expect(screen.getByTestId("filter-value")).toBeDisabled();

    await user.selectOptions(screen.getByLabelText("Condition"), "starts_with");
    expect(screen.getByTestId("filter-value")).not.toBeDisabled();
  });
});
