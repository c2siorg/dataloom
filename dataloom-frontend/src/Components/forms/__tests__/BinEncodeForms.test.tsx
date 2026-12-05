import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import BinNumericForm from "../BinNumericForm";
import EncodeCategoricalForm from "../EncodeCategoricalForm";

vi.mock("../../../api", () => ({
  transformProject: vi.fn(),
}));

vi.mock("../../../hooks/usePreviewSave", () => ({
  default: () => ({ saving: false, handleSave: vi.fn() }),
}));

vi.mock("../../../context/ProjectContext", () => ({
  useProjectContext: () => ({
    columns: ["score", "tier"],
    dtypes: { score: "float64", tier: "object" },
    pageSize: 50,
    isPreviewMode: false,
    enterPreviewMode: vi.fn(),
    cancelPreview: vi.fn(),
  }),
}));

vi.mock("../../common/ColumnSelect", () => ({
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

vi.mock("../../common/Select", () => ({
  default: ({
    value,
    onChange,
    options,
  }: {
    value: string;
    onChange: (value: string) => void;
    options: { value: string; label: string }[];
  }) => (
    <select aria-label="Method" value={value} onChange={(event) => onChange(event.target.value)}>
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  ),
}));

beforeEach(() => {
  vi.clearAllMocks();
});

describe("BinNumericForm and EncodeCategoricalForm", () => {
  it("BinNumericForm validates label count and captures equal_width payload", () => {
    const onCapture = vi.fn();
    render(<BinNumericForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "score" } });
    fireEvent.change(screen.getByPlaceholderText("e.g. Low, Medium, High"), {
      target: { value: "A, B" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText(/Number of labels must equal bins/i)).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("e.g. Low, Medium, High"), {
      target: { value: "" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onCapture).toHaveBeenCalledWith({
      action_type: "binNumeric",
      action_details: {
        operation_type: "binNumeric",
        bin_numeric_params: {
          column: "score",
          method: "equal_width",
          bins: 5,
          labels: null,
          output_column: null,
        },
      },
    });
  });

  it("EncodeCategoricalForm captures one_hot payload with prefix and drop_first", () => {
    const onCapture = vi.fn();
    render(<EncodeCategoricalForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "tier" } });
    fireEvent.change(screen.getByPlaceholderText("Defaults to column name"), {
      target: { value: "t" },
    });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));

    expect(onCapture).toHaveBeenCalledWith({
      action_type: "encodeCategorical",
      action_details: {
        operation_type: "encodeCategorical",
        encode_categorical_params: {
          column: "tier",
          method: "one_hot",
          prefix: "t",
          drop_first: true,
        },
      },
    });
  });
});
