import type {
  IssueSeverity,
  QualityIssue,
  QualityRemediation,
  QualityAssessment,
} from "../../api/quality";
import type { QualityRunEntry } from "../../context/QualityViewContext";
import { usePanel } from "../../context/PanelContext";
import type { OutlierFormInitialValues } from "../forms/transformFormProps";

const SEVERITY_ORDER: IssueSeverity[] = ["critical", "high", "medium", "low"];

/**
 * Docked form(s) (by registered panel name) that apply each fixable operation,
 * with clean button labels. Missing-value remediations ("Fill or drop ...")
 * expose both FillEmptyForm and DropNaForm. Operations without a form (edit
 * mistyped or pattern-violating values) get no action button.
 */
const OPERATION_ACTIONS: Record<string, { panel: string; label: string }[]> = {
  dropDuplicate: [{ panel: "DropDuplicateForm", label: "Drop duplicates" }],
  handleOutliers: [{ panel: "HandleOutliersForm", label: "Handle outliers" }],
  fillEmpty: [
    { panel: "FillEmptyForm", label: "Fill empty" },
    { panel: "DropNaForm", label: "Drop rows" },
  ],
  dropNa: [{ panel: "DropNaForm", label: "Drop rows" }],
  castDataType: [{ panel: "CastDataTypeForm", label: "Cast type" }],
  trimWhitespace: [{ panel: "TrimWhitespaceForm", label: "Trim whitespace" }],
  stringReplace: [{ panel: "StringReplaceForm", label: "Replace values" }],
  standardizeDates: [{ panel: "StandardizeDatesForm", label: "Standardize dates" }],
  standardizeCase: [{ panel: "StandardizeCaseForm", label: "Standardize case" }],
};

const SEVERITY_STYLE: Record<IssueSeverity, { label: string; dot: string; badge: string }> = {
  critical: {
    label: "Critical",
    dot: "bg-red-600",
    badge: "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-400",
  },
  high: {
    label: "High",
    dot: "bg-orange-500",
    badge: "bg-orange-50 text-orange-700 dark:bg-orange-950/40 dark:text-orange-400",
  },
  medium: {
    label: "Medium",
    dot: "bg-amber-400",
    badge: "bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-400",
  },
  low: {
    label: "Low",
    dot: "bg-gray-300 dark:bg-gray-600",
    badge: "bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-400",
  },
};

/** Proposal §9.4 score bands: excellent → critical. */
function scoreBand(score: number): { label: string; text: string; bar: string } {
  if (score >= 90)
    return { label: "Excellent", text: "text-green-600 dark:text-green-400", bar: "bg-green-500" };
  if (score >= 70)
    return { label: "Good", text: "text-lime-600 dark:text-lime-400", bar: "bg-lime-500" };
  if (score >= 50)
    return { label: "Fair", text: "text-amber-500 dark:text-amber-400", bar: "bg-amber-400" };
  if (score >= 30)
    return { label: "Poor", text: "text-orange-500 dark:text-orange-400", bar: "bg-orange-500" };
  return { label: "Critical", text: "text-red-600 dark:text-red-400", bar: "bg-red-500" };
}

function ScoreCard({ assessment }: { assessment: QualityAssessment }) {
  const band = scoreBand(assessment.overall_score);
  return (
    <div className="flex items-center gap-4 rounded-lg border border-app-border bg-surface p-4 shadow-xs">
      <div className="text-center">
        <div data-testid="overall-score" className={`text-4xl font-semibold ${band.text}`}>
          {Math.round(assessment.overall_score)}
        </div>
        <div className={`text-xs font-medium uppercase tracking-wider ${band.text}`}>
          {band.label}
        </div>
      </div>
      <div className="min-w-0 text-sm text-muted-foreground">
        <p>
          {assessment.issue_count === 0
            ? "No issues detected."
            : `${assessment.issue_count} issue(s) detected across the dataset.`}
        </p>
      </div>
    </div>
  );
}

function ColumnHealth({ scores }: { scores: Record<string, number> }) {
  const entries = Object.entries(scores).sort(([, a], [, b]) => a - b);
  if (entries.length === 0) return null;
  return (
    <section>
      <h3 className="mb-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        Column health
      </h3>
      <div className="grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
        {entries.map(([column, score]) => (
          <div key={column} className="flex items-center gap-2 text-sm">
            <span className="w-32 shrink-0 truncate text-foreground font-medium" title={column}>
              {column}
            </span>
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-hover">
              <div
                className={`h-full rounded-full ${scoreBand(score).bar}`}
                style={{ width: `${score}%` }}
              />
            </div>
            <span className="w-8 shrink-0 text-right text-xs text-muted-foreground">
              {Math.round(score)}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}

function IssueList({ issues }: { issues: QualityIssue[] }) {
  if (issues.length === 0) return null;
  return (
    <section>
      <h3 className="mb-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        Issues
      </h3>
      <div className="space-y-3">
        {SEVERITY_ORDER.map((severity) => {
          const group = issues.filter((issue) => issue.severity === severity);
          if (group.length === 0) return null;
          const style = SEVERITY_STYLE[severity];
          return (
            <div key={severity}>
              <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                <span className={`h-2 w-2 rounded-full ${style.dot}`} />
                {style.label} ({group.length})
              </div>
              <ul className="space-y-1">
                {/* detail is unique per issue within an assessment (type + column + counts) */}
                {group.map((issue) => (
                  <li
                    key={issue.detail}
                    className="rounded-md border border-app-border bg-surface px-3 py-2 text-sm text-foreground shadow-xs"
                  >
                    {issue.detail}
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function RemediationList({
  remediations,
  outlierMethod,
  outlierSensitivity,
}: {
  remediations: QualityRemediation[];
  outlierMethod?: QualityAssessment["outlier_method"];
  outlierSensitivity?: QualityAssessment["outlier_sensitivity"];
}) {
  const { openPanel } = usePanel();
  if (remediations.length === 0) return null;

  const handleOpenRemediation = (remediation: QualityRemediation, panel: string) => {
    if (remediation.operation === "handleOutliers") {
      const prefill: OutlierFormInitialValues = {
        ...(remediation.column ? { column: remediation.column } : {}),
        ...(outlierMethod ? { method: outlierMethod } : {}),
        ...(outlierSensitivity != null ? { sensitivity: outlierSensitivity } : {}),
      };
      openPanel(panel, prefill);
      return;
    }
    openPanel(panel);
  };

  return (
    <section>
      <h3 className="mb-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        Suggested fixes
      </h3>
      <ul className="space-y-1">
        {/* suggestion mirrors its issue's detail, so it is unique within an assessment */}
        {remediations.map((remediation) => {
          const actions = remediation.operation
            ? OPERATION_ACTIONS[remediation.operation]
            : undefined;
          return (
            <li
              key={remediation.suggestion}
              className="flex items-center justify-between gap-2 rounded-md border border-app-border bg-surface px-3 py-2 text-sm text-foreground shadow-xs"
            >
              <span className="min-w-0">{remediation.suggestion}</span>
              {actions && actions.length > 0 && (
                <div className="flex shrink-0 items-center gap-1.5">
                  {actions.map((action) => (
                    <button
                      key={action.panel}
                      type="button"
                      onClick={() => handleOpenRemediation(remediation, action.panel)}
                      className="rounded-md border border-app-border px-2 py-1 text-xs font-medium text-blue-600 dark:text-blue-400 transition-colors hover:border-blue-300 dark:hover:border-blue-500 hover:bg-accent-subtle"
                    >
                      {action.label}
                    </button>
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function HistoryStrip({ history }: { history: QualityRunEntry[] }) {
  if (history.length < 2) return null; // a trend needs at least two points
  return (
    <section>
      <h3 className="mb-2 text-xs font-medium uppercase tracking-wider text-muted-foreground">
        Score this session
      </h3>
      <div className="flex flex-wrap gap-1.5">
        {history.map((entry) => (
          <span
            key={entry.at}
            title={new Date(entry.at).toLocaleTimeString()}
            className={`rounded-md border border-app-border bg-surface px-2 py-1 text-xs font-medium ${scoreBand(entry.score).text}`}
          >
            {Math.round(entry.score)}
          </span>
        ))}
      </div>
    </section>
  );
}

interface QualityAssessmentViewProps {
  assessment: QualityAssessment;
  history: QualityRunEntry[];
}

/** Renders a scored quality assessment: score card, column health, issues, fixes, trend. */
export default function QualityAssessmentView({ assessment, history }: QualityAssessmentViewProps) {
  return (
    <div className="space-y-5">
      <ScoreCard assessment={assessment} />
      <ColumnHealth scores={assessment.column_scores} />
      <IssueList issues={assessment.issues} />
      <RemediationList
        remediations={assessment.remediations}
        outlierMethod={assessment.outlier_method}
        outlierSensitivity={assessment.outlier_sensitivity}
      />
      <HistoryStrip history={history} />
    </div>
  );
}
