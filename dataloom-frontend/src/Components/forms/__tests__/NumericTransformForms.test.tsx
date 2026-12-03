import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ScaleNumericForm from "../ScaleNumericForm";
import ClipNumericForm from "../ClipNumericForm";
import MathTransformForm from "../MathTransformForm";

vi.mock("../../../api", () => ({
  transformProject: vi.fn(),
}));

vi.mock("../../../hooks/usePreviewSave", () => ({
  default: () => ({ saving: false, handleSave: vi.fn() }),
}));

vi.mock("../../../context/ProjectContext", () => ({
  useProjectContext: () => ({
    columns: ["score", "label"],
    dtypes: { score: "float64", label: "object" },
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
    <select aria-label="Option" value={value} onChange={(event) => onChange(event.target.value)}>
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

describe("Numeric transform forms", () => {
  it("ScaleNumericForm validates minmax range and captures payload", () => {
    const onCapture = vi.fn();
    render(<ScaleNumericForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "score" } });
    const inputs = screen.getAllByRole("spinbutton");
    fireEvent.change(inputs[0]!, { target: { value: "10" } });
    fireEvent.change(inputs[1]!, { target: { value: "5" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText(/strictly less than target max/i)).toBeInTheDocument();
    expect(onCapture).not.toHaveBeenCalled();

    fireEvent.change(inputs[0]!, { target: { value: "0" } });
    fireEvent.change(inputs[1]!, { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onCapture).toHaveBeenCalledWith({
      action_type: "scaleNumeric",
      action_details: {
        operation_type: "scaleNumeric",
        scale_numeric_params: {
          column: "score",
          method: "minmax",
          target_min: 0,
          target_max: 1,
          output_column: null,
        },
      },
    });
  });

  it("ClipNumericForm requires at least one bound and captures payload", () => {
    const onCapture = vi.fn();
    render(<ClipNumericForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "score" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(screen.getByText(/at least one of Lower or Upper/i)).toBeInTheDocument();

    const inputs = screen.getAllByRole("spinbutton");
    fireEvent.change(inputs[0]!, { target: { value: "0" } });
    fireEvent.change(inputs[1]!, { target: { value: "100" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onCapture).toHaveBeenCalledWith({
      action_type: "clipNumeric",
      action_details: {
        operation_type: "clipNumeric",
        clip_numeric_params: {
          column: "score",
          lower: 0,
          upper: 100,
          output_column: null,
        },
      },
    });
  });

  it("MathTransformForm captures payload for selected function", () => {
    const onCapture = vi.fn();
    render(<MathTransformForm projectId="proj-1" onClose={vi.fn()} onCapture={onCapture} />);

    fireEvent.change(screen.getByLabelText("Column"), { target: { value: "score" } });
    fireEvent.change(screen.getByLabelText("Option"), { target: { value: "sqrt" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(onCapture).toHaveBeenCalledWith({
      action_type: "mathTransform",
      action_details: {
        operation_type: "mathTransform",
        math_transform_params: {
          column: "score",
          func: "sqrt",
          output_column: null,
        },
      },
    });
  });
});
