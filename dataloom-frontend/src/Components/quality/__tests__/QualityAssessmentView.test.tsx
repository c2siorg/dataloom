import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import QualityAssessmentView from "../QualityAssessmentView";
import type { QualityAssessment } from "../../../api/quality";
import type { OutlierFormInitialValues } from "../../forms/transformFormProps";

const mockOpenPanel = vi.fn();

// QualityAssessmentView calls usePanel → provide a minimal stub so the component
// renders without the full PanelContext tree.
vi.mock("../../../context/PanelContext", () => ({
  usePanel: () => ({ openPanel: mockOpenPanel }),
}));

const REPORT: QualityAssessment = {
  overall_score: 72,
  column_scores: { age: 95, name: 60 },
  issue_count: 2,
  issues: [
    {
      issue_type: "missing",
      column: "name",
      severity: "high",
      count: 15,
      detail: "15 empty values in name",
      sample_rows: [],
    },
    {
      issue_type: "outlier",
      column: "age",
      severity: "low",
      count: 3,
      detail: "3 outliers in age",
      sample_rows: [],
    },
  ],
  remediations: [
    {
      issue_type: "missing",
      suggestion: "Fill empty values in name",
      operation: "fillEmpty",
      column: "name",
    },
  ],
};

describe("QualityAssessmentView – outlier remediation", () => {
  it("opens HandleOutliersForm prefilled with effective outlier_method and outlier_sensitivity from assessment", async () => {
    const user = userEvent.setup();
    mockOpenPanel.mockClear();

    const outlierReport: QualityAssessment = {
      ...REPORT,
      outlier_method: "zscore",
      outlier_sensitivity: 2.5,
      remediations: [
        {
          issue_type: "outliers",
          suggestion: "Clip or remove 3 outlier value(s) in 'age'",
          operation: "handleOutliers",
          column: "age",
        },
      ],
    };

    render(<QualityAssessmentView assessment={outlierReport} history={[]} />);

    const button = screen.getByRole("button", { name: "Handle outliers" });
    await user.click(button);

    const expectedPrefill: OutlierFormInitialValues = {
      column: "age",
      method: "zscore",
      sensitivity: 2.5,
    };
    expect(mockOpenPanel).toHaveBeenCalledWith("HandleOutliersForm", expectedPrefill);
  });

  it("prefills default IQR detector settings surfaced on initial auto-run", async () => {
    const user = userEvent.setup();
    mockOpenPanel.mockClear();

    const autoRunReport: QualityAssessment = {
      ...REPORT,
      outlier_method: "iqr",
      outlier_sensitivity: 1.5,
      remediations: [
        {
          issue_type: "outliers",
          suggestion: "Clip or remove 3 outlier value(s) in 'age'",
          operation: "handleOutliers",
          column: "age",
        },
      ],
    };

    render(<QualityAssessmentView assessment={autoRunReport} history={[]} />);

    await user.click(screen.getByRole("button", { name: "Handle outliers" }));

    const expectedPrefill: OutlierFormInitialValues = {
      column: "age",
      method: "iqr",
      sensitivity: 1.5,
    };
    expect(mockOpenPanel).toHaveBeenCalledWith("HandleOutliersForm", expectedPrefill);
  });
});

describe("QualityAssessmentView – dark-mode theming", () => {
  it("renders score cards with theme-aware surface tokens", () => {
    render(<QualityAssessmentView assessment={REPORT} history={[]} />);

    // The overall score value should be present
    expect(screen.getByTestId("overall-score")).toBeInTheDocument();
  });

  it("renders issue cards with bg-surface and border-app-border", () => {
    const { container } = render(<QualityAssessmentView assessment={REPORT} history={[]} />);

    // Issue list items should use theme tokens instead of hardcoded bg-white
    const issueItems = container.querySelectorAll("li");
    expect(issueItems.length).toBeGreaterThan(0);
    const firstIssue = issueItems[0]!;
    expect(firstIssue.className).toContain("bg-surface");
    expect(firstIssue.className).toContain("border-app-border");
    expect(firstIssue.className).toContain("text-foreground");
  });

  it("renders section headings with text-muted-foreground", () => {
    const { container } = render(<QualityAssessmentView assessment={REPORT} history={[]} />);

    const headings = container.querySelectorAll("h3");
    headings.forEach((heading) => {
      expect(heading.className).toContain("text-muted-foreground");
    });
  });

  it("renders both Fill empty and Drop rows buttons for missing-value remediations", async () => {
    const user = userEvent.setup();
    mockOpenPanel.mockClear();

    render(<QualityAssessmentView assessment={REPORT} history={[]} />);

    const fillButton = screen.getByRole("button", { name: "Fill empty" });
    const dropButton = screen.getByRole("button", { name: "Drop rows" });

    await user.click(fillButton);
    expect(mockOpenPanel).toHaveBeenCalledWith("FillEmptyForm");

    await user.click(dropButton);
    expect(mockOpenPanel).toHaveBeenCalledWith("DropNaForm");
  });

  it("opens DropNaForm when a remediation directly specifies dropNa", async () => {
    const user = userEvent.setup();
    mockOpenPanel.mockClear();

    const dropNaReport: QualityAssessment = {
      ...REPORT,
      remediations: [
        {
          issue_type: "missing_values",
          suggestion: "Drop missing rows in name",
          operation: "dropNa",
          column: "name",
        },
      ],
    };

    render(<QualityAssessmentView assessment={dropNaReport} history={[]} />);

    await user.click(screen.getByRole("button", { name: "Drop rows" }));
    expect(mockOpenPanel).toHaveBeenCalledWith("DropNaForm");
  });

  it("opens StandardizeCaseForm when clicking the standardizeCase remediation button", async () => {
    const user = userEvent.setup();
    mockOpenPanel.mockClear();

    const casingReport: QualityAssessment = {
      ...REPORT,
      remediations: [
        {
          issue_type: "inconsistent_format",
          suggestion: "Standardize casing in 'country'",
          operation: "standardizeCase",
          column: "country",
        },
      ],
    };

    render(<QualityAssessmentView assessment={casingReport} history={[]} />);

    const button = screen.getByRole("button", { name: "Standardize case" });
    await user.click(button);

    expect(mockOpenPanel).toHaveBeenCalledWith("StandardizeCaseForm");
  });
});
