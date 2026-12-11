/**
 * Frontend mirror of the `OperationType` enum defined in:
 *   dataloom-backend/app/schemas.py
 *
 * ⚠️  Any change here MUST be kept in sync with the backend enum.
 *     String values are part of the API contract — do NOT rename them
 *     without a corresponding backend change.
 *
 * Values must match OperationType enum in dataloom-backend/app/schemas.py
 */

/** Filter rows by column condition */
export const FILTER = "filter";
/** Sort rows by column */
export const SORT = "sort";
/** Add a new row */
export const ADD_ROW = "addRow";
/** Delete a row by index */
export const DELETE_ROW = "delRow";
/** Add a new column */
export const ADD_COLUMN = "addCol";
/** Delete a column by index */
export const DELETE_COLUMN = "delCol";
/** Change a single cell value */
export const CHANGE_CELL_VALUE = "changeCellValue";
/** Fill empty cells */
export const FILL_EMPTY = "fillEmpty";
/** Drop duplicate rows */
export const DROP_DUPLICATE = "dropDuplicate";
/** Advanced pandas query filter */
export const ADV_QUERY_FILTER = "advQueryFilter";
/** Create a pivot table */
export const PIVOT_TABLES = "pivotTables";
/** Rename a column */
export const RENAME_COLUMN = "renameCol";
/** Cast column to different data type */
export const CAST_DATA_TYPE = "castDataType";
/** Trim whitespace from columns */
export const TRIM_WHITESPACE = "trimWhitespace";
export const GROUPBY = "groupby";
export const SAMPLE_ROWS = "sample";
/** Find and replace string values in a column */
export const STRING_REPLACE = "stringReplace";
/** Drop rows with missing values */
export const DROP_NA = "dropNa";
/** Melt wide columns into long form */
export const MELT = "melt";
/** Append another file's rows into the project */
export const ADD_FILE = "addFile";
/** Add a computed column from a formula expression */
export const ADD_FORMULA_COLUMN = "addFormulaCol";
/** Rewrite a date column into a single consistent format */
export const STANDARDIZE_DATES = "standardizeDates";
/** Convert text column values to a consistent case format */
export const STANDARDIZE_CASE = "standardizeCase";
/** Detect and remediate statistical outliers */
export const HANDLE_OUTLIERS = "handleOutliers";
/** Scale and normalize numeric column values */
export const SCALE_NUMERIC = "scaleNumeric";
/** Clamp numeric column values within lower and/or upper bounds */
export const CLIP_NUMERIC = "clipNumeric";
/** Categorical encoding operations */
export const ENCODE_CATEGORICAL = "encodeCategorical";
/** Apply a mathematical function to a numeric column */
export const MATH_TRANSFORM = "mathTransform";
/** Numeric binning and discretization operations */
export const BIN_NUMERIC = "binNumeric";
/** Text pattern cleaning and capitalization operations */
export const TEXT_TRANSFORM = "textTransform";
/** Split a text column on a literal delimiter into multiple columns */
export const SPLIT_COLUMN = "splitCol";
/** Concatenate two or more columns into a single column with a separator */
export const CONCAT_COLUMNS = "concatCols";
/** Extract a component (year, month, day, etc.) from a date column */
export const EXTRACT_DATE_PART = "extractDatePart";
/** Compute rolling or cumulative window aggregations */
export const ROLLING_WINDOW = "rollingWindow";
/** Compute numerical ranks or percentile ranks */
export const RANK_NUMERIC = "rankNumeric";
/** Coalesce multiple columns into the first non-null value */
export const COALESCE_COLS = "coalesceCols";
/** Round, floor, ceil, or truncate numeric column values */
export const ROUND_NUMERIC = "roundNumeric";
/** Map discrete column values using a lookup dictionary */
export const MAP_VALUES = "mapValues";
/** Apply regular-expression replace, extract, or match */
export const REGEX_TRANSFORM = "regexTransform";
