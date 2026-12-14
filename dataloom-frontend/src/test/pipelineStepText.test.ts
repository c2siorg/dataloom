import { describe, it, expect } from "vitest";
import {
  stepFailureMessage,
  stepLabel,
  stepSummary,
} from "../Components/pipelines/pipelineStepText";

describe("stepLabel", () => {
  it("maps known operations to friendly names", () => {
    expect(stepLabel("dropDuplicate")).toBe("Drop duplicates");
    expect(stepLabel("advQueryFilter")).toBe("Advanced query");
    expect(stepLabel("dropNa")).toBe("Drop missing");
    expect(stepLabel("standardizeCase")).toBe("Standardize case");
    expect(stepLabel("splitCol")).toBe("Split column");
    expect(stepLabel("concatCols")).toBe("Concatenate columns");
  });

  it("falls back to the raw action type when unknown", () => {
    expect(stepLabel("somethingNew")).toBe("somethingNew");
  });
});

describe("stepSummary", () => {
  it("summarizes a filter as `column condition value`", () => {
    const details = {
      operation_type: "filter",
      parameters: { column: "age", condition: ">", value: "26" },
    };
    expect(stepSummary("filter", details)).toBe("age > 26");
  });

  it("summarizes a valueless filter without trailing space", () => {
    const details = {
      operation_type: "filter",
      parameters: { column: "city", condition: "is_empty", value: "" },
    };
    expect(stepSummary("filter", details)).toBe("city is_empty");
  });

  it("summarizes multi-key sorts with direction arrows", () => {
    const details = {
      operation_type: "sort",
      sort_params: {
        criteria: [
          { column: "name", ascending: true },
          { column: "age", ascending: false },
        ],
      },
    };
    expect(stepSummary("sort", details)).toBe("name ↑, age ↓");
  });

  it("summarizes a cast as `column → type`", () => {
    const details = {
      operation_type: "castDataType",
      cast_data_type_params: { column: "price", target_type: "float" },
    };
    expect(stepSummary("castDataType", details)).toBe("price → float");
  });

  it("summarizes dropNa for selected columns and all columns", () => {
    expect(
      stepSummary("dropNa", {
        operation_type: "dropNa",
        drop_na_params: { columns: ["age", "email"] },
      }),
    ).toBe("age, email");
    expect(
      stepSummary("dropNa", {
        operation_type: "dropNa",
        drop_na_params: null,
      }),
    ).toBe("all columns");
  });

  it("summarizes standardizeCase as `column → case_type`", () => {
    const details = {
      operation_type: "standardizeCase",
      standardize_case_params: { column: "city", case_type: "title" },
    };
    expect(stepSummary("standardizeCase", details)).toBe("city → title");
  });

  it("summarizes splitCol as `column → new_columns`", () => {
    const details = {
      operation_type: "splitCol",
      split_col_params: {
        column: "full_name",
        delimiter: ", ",
        new_columns: ["last_name", "first_name"],
      },
    };
    expect(stepSummary("splitCol", details)).toBe("full_name → last_name, first_name");
  });

  it("summarizes concatCols as `col1 + col2 → new_column`", () => {
    const details = {
      operation_type: "concatCols",
      concat_cols_params: {
        columns: ["first_name", "last_name"],
        separator: " ",
        new_column: "full_name",
      },
    };
    expect(stepSummary("concatCols", details)).toBe("first_name + last_name → full_name");
  });

  it("returns an empty string when there is nothing legible", () => {
    expect(stepSummary("renameCol", { operation_type: "renameCol" })).toBe("");
    expect(stepSummary("filter", { operation_type: "filter" })).toBe("");
  });
});

describe("stepFailureMessage", () => {
  it("reports the failing step by its 1-based position and friendly label", () => {
    expect(
      stepFailureMessage({
        compatible: false,
        failing_step: 1,
        action_type: "dropDuplicate",
        reason: "Column 'x' not found",
      }),
    ).toBe("Step 2 (Drop duplicates) would fail: Column 'x' not found");
  });
});

describe("handleOutliers step text", () => {
  it("maps handleOutliers to its friendly label and `column · method · action` summary", () => {
    expect(stepLabel("handleOutliers")).toBe("Handle outliers");

    const details = {
      operation_type: "handleOutliers",
      outlier_params: { column: "score", method: "iqr", action: "clip" },
    };
    expect(stepSummary("handleOutliers", details)).toBe("score · iqr · clip");
  });
});
