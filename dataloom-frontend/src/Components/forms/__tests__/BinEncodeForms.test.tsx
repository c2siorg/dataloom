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
    dtypes: { score: "float", tier: "str" },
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
  it.each(["A,B,C,D,A", "A,B,,D,E"])(
    "rejects invalid labels %s before pipeline capture",
    (labels) => {
      const onCapture = vi.fn();
      render(<BinNumericForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);
      fireEvent.change(screen.getByLabelText("Column"), { target: { value: "score" } });
      fireEvent.change(screen.getByPlaceholderText("e.g. Low, Medium, High"), {
        target: { value: labels },
      });
      fireEvent.click(screen.getByRole("button", { name: "Apply" }));
      expect(screen.getByText(/non-empty and unique/i)).toBeInTheDocument();
      expect(onCapture).not.toHaveBeenCalled();
    },
  );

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

  it("BinNumericForm rejects empty or non-numeric custom edge tokens and submits valid custom edges", () => {
    const onCapture = vi.fn();
    render(<BinNumericForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "score" } });
    fireEvent.change(screen.getByLabelText("Method"), { target: { value: "custom" } });

    // Empty token "0,,10" must be rejected instead of coerced to 0
    fireEvent.change(screen.getByPlaceholderText("e.g. 0, 18, 65, 100"), {
      target: { value: "0,,10" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText(/must not contain empty entries/i)).toBeInTheDocument();
    expect(onCapture).not.toHaveBeenCalled();

    // Non-numeric token "0,abc,10" must be rejected
    fireEvent.change(screen.getByPlaceholderText("e.g. 0, 18, 65, 100"), {
      target: { value: "0,abc,10" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText(/Invalid custom edge/i)).toBeInTheDocument();
    expect(onCapture).not.toHaveBeenCalled();

    // Non-increasing edges must be rejected
    fireEvent.change(screen.getByPlaceholderText("e.g. 0, 18, 65, 100"), {
      target: { value: "10, 5" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText(/strictly increasing/i)).toBeInTheDocument();

    // Valid custom edges
    fireEvent.change(screen.getByPlaceholderText("e.g. 0, 18, 65, 100"), {
      target: { value: "0, 50, 100" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onCapture).toHaveBeenCalledWith({
      action_type: "binNumeric",
      action_details: {
        operation_type: "binNumeric",
        bin_numeric_params: {
          column: "score",
          method: "custom",
          custom_edges: [0, 50, 100],
          labels: null,
          output_column: null,
        },
      },
    });
  });

  it("BinNumericForm validates bins range and captures equal_frequency payload", () => {
    const onCapture = vi.fn();
    render(<BinNumericForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "score" } });
    fireEvent.change(screen.getByLabelText("Method"), { target: { value: "equal_frequency" } });
    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "1" } });
    fireEvent.submit(screen.getByRole("button", { name: "Apply" }).closest("form")!);
    expect(screen.getByText(/Bins must be an integer between 2 and 100/i)).toBeInTheDocument();

    fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onCapture).toHaveBeenCalledWith({
      action_type: "binNumeric",
      action_details: {
        operation_type: "binNumeric",
        bin_numeric_params: {
          column: "score",
          method: "equal_frequency",
          bins: 4,
          labels: null,
          output_column: null,
        },
      },
    });
  });

  it("EncodeCategoricalForm captures label and frequency payloads with output_column", () => {
    const onCapture = vi.fn();
    render(<EncodeCategoricalForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "tier" } });
    fireEvent.change(screen.getByLabelText("Method"), { target: { value: "label" } });
    fireEvent.change(screen.getByPlaceholderText("Leave blank to overwrite in-place"), {
      target: { value: "tier_code" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));

    expect(onCapture).toHaveBeenCalledWith({
      action_type: "encodeCategorical",
      action_details: {
        operation_type: "encodeCategorical",
        encode_categorical_params: {
          column: "tier",
          method: "label",
          output_column: "tier_code",
        },
      },
    });
  });
});
