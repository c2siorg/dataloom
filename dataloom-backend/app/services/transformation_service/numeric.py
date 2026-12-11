"""Numeric and feature transforms: outliers, scaling, clipping, encoding, math functions and binning."""

import math
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal

import numpy as np
import pandas as pd

from app.services.transformation_service.common import (
    TransformationError,
    _has_stripped_column,
    _is_nullable_integer_dtype,
    _resolve_column,
)
from app.utils.logging import get_logger

logger = get_logger(__name__)


def handle_outliers(
    df: pd.DataFrame,
    column: str,
    method: str = "iqr",
    action: str = "clip",
    sensitivity: float | None = None,
    lower_percentile: float | None = None,
    upper_percentile: float | None = None,
    flag_column: str | None = None,
) -> pd.DataFrame:
    """Detect and remediate statistical outliers in a numeric column.

    Supports Tukey's IQR fences, Z-score distance, and percentile bounds,
    with four remediation actions:
    - ``clip`` (Winsorization): Clamp extreme values to lower/upper thresholds.
    - ``drop``: Remove rows containing outlier values.
    - ``set_null``: Replace outlier values with NaN for downstream imputation.
    - ``flag``: Append a boolean indicator column (e.g. ``<col>_is_outlier``).

    Args:
        df: Source DataFrame.
        column: Column name to evaluate.
        method: Outlier detection algorithm: 'iqr', 'zscore', or 'percentile'.
        action: Remediation strategy: 'clip', 'drop', 'set_null', or 'flag'.
        sensitivity: Fence multiplier for IQR (default 1.5) or |z| threshold (default 3.0).
        lower_percentile: Lower quantile for percentile method (default 0.01).
        upper_percentile: Upper quantile for percentile method (default 0.99).
        flag_column: Custom name for the boolean indicator column when action='flag'.

    Returns:
        New transformed DataFrame with outliers remediated.

    Raises:
        TransformationError: If the column is missing, non-numeric, or parameters are invalid.
    """
    column = _resolve_column(df, column)

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(
            f"Column '{column}' is boolean. Outlier detection requires continuous or discrete numeric data."
        )
    if not pd.api.types.is_numeric_dtype(series):
        # Datetime and timedelta columns are not numeric, but pd.to_numeric
        # converts them to nanosecond integers instead of NaN, so the guard
        # below would let them through and the column would come back as raw
        # integers. Reject them here, before the coercion (the same trap
        # _is_non_numeric_for_statistics guards for the fillEmpty
        # mean/median strategies).
        if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
            raise TransformationError(f"Column '{column}' is {series.dtype}. Outlier detection requires numeric data.")
        numeric_series = pd.to_numeric(series.dropna(), errors="coerce")
        if numeric_series.isna().any() or numeric_series.empty:
            raise TransformationError(f"Column '{column}' is not numeric. Outlier detection requires numeric data.")
        series = pd.to_numeric(series, errors="coerce")

    valid_methods = {"iqr", "zscore", "percentile"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown outlier method: '{method}'. Supported methods: {sorted(valid_methods)}")

    valid_actions = {"clip", "drop", "set_null", "flag"}
    action_str = str(action).lower().strip()
    if action_str not in valid_actions:
        raise TransformationError(f"Unknown outlier action: '{action}'. Supported actions: {sorted(valid_actions)}")

    flag_col = None
    if action_str == "flag":
        flag_col = flag_column.strip() if flag_column and flag_column.strip() else f"{column}_is_outlier"
        if _has_stripped_column(df, flag_col):
            raise TransformationError(
                f"Flag column '{flag_col}' already exists in DataFrame. Please specify a different flag_column name."
            )

    non_null = series.dropna()
    if len(non_null) < 4:
        logger.warning(
            "Column '%s' has fewer than 4 non-null values (%d); skipping outlier detection.", column, len(non_null)
        )
        result_df = df.copy()
        if not pd.api.types.is_numeric_dtype(df[column]):
            result_df[column] = series
        if action_str == "flag" and flag_col is not None:
            result_df[flag_col] = False
        return result_df

    if method_str == "iqr":
        k = 1.5 if sensitivity is None else float(sensitivity)
        if k <= 0:
            raise TransformationError("Sensitivity multiplier for IQR method must be positive.")
        q1 = float(non_null.quantile(0.25))
        q3 = float(non_null.quantile(0.75))
        iqr = q3 - q1
        lower_bound = q1 - k * iqr
        upper_bound = q3 + k * iqr
        outlier_mask = (series < lower_bound) | (series > upper_bound)

    elif method_str == "zscore":
        thresh = 3.0 if sensitivity is None else float(sensitivity)
        if thresh <= 0:
            raise TransformationError("Sensitivity threshold for Z-score method must be positive.")
        mean = float(non_null.mean())
        std = float(non_null.std(ddof=0))
        if std == 0 or math.isclose(std, 0.0, abs_tol=1e-8):
            outlier_mask = pd.Series(False, index=series.index)
            lower_bound = None
            upper_bound = None
        else:
            lower_bound = mean - thresh * std
            upper_bound = mean + thresh * std
            outlier_mask = ((series - mean) / std).abs() > thresh

    elif method_str == "percentile":
        low_p = 0.01 if lower_percentile is None else float(lower_percentile)
        high_p = 0.99 if upper_percentile is None else float(upper_percentile)
        if not (0.0 <= low_p < high_p <= 1.0):
            raise TransformationError(
                f"Invalid percentiles: lower ({low_p}) must be less than upper ({high_p}), both in [0, 1]."
            )
        lower_bound = float(non_null.quantile(low_p))
        upper_bound = float(non_null.quantile(high_p))
        outlier_mask = (series < lower_bound) | (series > upper_bound)

    outlier_mask = outlier_mask.fillna(False)
    result_df = df.copy()
    if not pd.api.types.is_numeric_dtype(df[column]):
        result_df[column] = series

    if action_str == "clip":
        if lower_bound is not None and upper_bound is not None:
            target = series
            if _is_nullable_integer_dtype(series.dtype):
                clipped_low = bool((series < lower_bound).fillna(False).any())
                clipped_high = bool((series > upper_bound).fillna(False).any())
                if (clipped_low and not float(lower_bound).is_integer()) or (
                    clipped_high and not float(upper_bound).is_integer()
                ):
                    target = series.astype(float)
            result_df[column] = target.clip(lower=lower_bound, upper=upper_bound)

    elif action_str == "drop":
        result_df = result_df[~outlier_mask].reset_index(drop=True)

    elif action_str == "set_null":
        if outlier_mask.any():
            if _is_nullable_integer_dtype(result_df[column].dtype):
                result_df.loc[outlier_mask, column] = pd.NA
            else:
                if pd.api.types.is_integer_dtype(result_df[column]):
                    result_df[column] = result_df[column].astype(float)
                result_df.loc[outlier_mask, column] = float("nan")

    elif action_str == "flag":
        result_df[flag_col] = outlier_mask

    return result_df


def scale_numeric(
    df: pd.DataFrame,
    column: str,
    method: str = "minmax",
    target_min: float = 0.0,
    target_max: float = 1.0,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Scale and normalize values in a numeric column.

    Supports four statistical scaling techniques:
    - ``minmax``: Linearly project values into ``[target_min, target_max]``.
    - ``standard``: Standardize to zero mean and unit variance (Z-score).
    - ``robust``: Center by median and scale by Interquartile Range (IQR).
    - ``maxabs``: Scale by the maximum absolute value into ``[-1, 1]``.

    Args:
        df: Source DataFrame.
        column: Column name to scale.
        method: Scaling algorithm: 'minmax', 'standard', 'robust', or 'maxabs'.
        target_min: Lower bound for 'minmax' scaling (default 0.0).
        target_max: Upper bound for 'minmax' scaling (default 1.0).
        output_column: Optional name for a new destination column. If omitted,
            the transformation overwrites the source column in-place.

    Returns:
        New DataFrame with scaled values.

    Raises:
        TransformationError: If the column is missing, non-numeric, boolean,
            parameters are invalid, or output_column collides with existing columns.
    """
    column = _resolve_column(df, column)

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(
            f"Column '{column}' is boolean. Feature scaling requires continuous or discrete numeric data."
        )
    if not pd.api.types.is_numeric_dtype(series):
        # Datetime and timedelta columns are not numeric, but pd.to_numeric
        # converts them to nanosecond integers instead of NaN, so the
        # coercion below would let them through and the column would come
        # back as scaled nanosecond counts. Reject them here, before the
        # coercion (the same trap _is_non_numeric_for_statistics guards for
        # the fillEmpty mean/median strategies, and the one handleOutliers
        # and clipNumeric reject).
        if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
            raise TransformationError(f"Column '{column}' is {series.dtype}. Feature scaling requires numeric data.")
        non_null_raw = series.dropna()
        if not non_null_raw.empty:
            numeric_series = pd.to_numeric(non_null_raw, errors="coerce")
            if numeric_series.isna().any():
                raise TransformationError(f"Column '{column}' is not numeric. Feature scaling requires numeric data.")
        series = pd.to_numeric(series, errors="coerce")

    valid_methods = {"minmax", "standard", "robust", "maxabs"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown scaling method: '{method}'. Supported methods: {sorted(valid_methods)}")

    if math.isnan(target_min) or math.isnan(target_max):
        raise TransformationError("target_min and target_max must not be NaN.")
    if method_str == "minmax" and target_min >= target_max:
        raise TransformationError(f"target_min ({target_min}) must be strictly less than target_max ({target_max}).")

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        column_stripped = column.strip()
        if _has_stripped_column(df, out_col_clean) and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    non_null = series.dropna()
    # Non-finite values (inf/-inf) silently corrupt every scaling method:
    # min/max, mean/std and the quartiles all become inf or NaN, so finite
    # rows collapse onto a single value and inf rows come back NaN. Reject
    # them instead of returning silently wrong data. NaN stays allowed —
    # it is excluded from the statistics and preserved in place below.
    if ((non_null == float("inf")) | (non_null == float("-inf"))).any():
        raise TransformationError(
            f"Column '{column}' contains non-finite values (inf or -inf). Feature scaling requires finite values."
        )
    result_df = df.copy()

    if non_null.empty:
        if target_col != column:
            result_df[target_col] = pd.Series(float("nan"), index=df.index, dtype=float)
        else:
            result_df[target_col] = result_df[target_col].astype(float)
        return result_df

    if method_str == "minmax":
        min_val = float(non_null.min())
        max_val = float(non_null.max())
        diff = max_val - min_val
        if diff == 0 or math.isclose(diff, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(target_min, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = (series - min_val) / diff * (target_max - target_min) + target_min

    elif method_str == "standard":
        mean_val = float(non_null.mean())
        std_val = float(non_null.std(ddof=0))
        if std_val == 0 or math.isclose(std_val, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(0.0, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = (series - mean_val) / std_val

    elif method_str == "robust":
        median_val = float(non_null.median())
        q1 = float(non_null.quantile(0.25))
        q3 = float(non_null.quantile(0.75))
        iqr = q3 - q1
        if iqr == 0 or math.isclose(iqr, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(0.0, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = (series - median_val) / iqr

    elif method_str == "maxabs":
        max_abs = float(non_null.abs().max())
        if max_abs == 0 or math.isclose(max_abs, 0.0, abs_tol=1e-8):
            scaled_series = pd.Series(0.0, index=series.index, dtype=float)
            scaled_series[series.isna()] = float("nan")
        else:
            scaled_series = series / max_abs

    result_df[target_col] = scaled_series.astype(float)
    return result_df


def clip_numeric(
    df: pd.DataFrame,
    column: str,
    lower: float | None = None,
    upper: float | None = None,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Clamp numeric column values within lower and/or upper bounds.

    Args:
        df: Source DataFrame.
        column: Column name to clip.
        lower: Minimum allowable value (values below are clamped to lower).
        upper: Maximum allowable value (values above are clamped to upper).
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column is missing, non-numeric, bounds are invalid,
            or output column collides with an existing column.
    """
    column = _resolve_column(df, column)

    if lower is not None and (math.isnan(lower) or math.isinf(lower)):
        raise TransformationError("Lower bound must not be NaN or Inf.")
    if upper is not None and (math.isnan(upper) or math.isinf(upper)):
        raise TransformationError("Upper bound must not be NaN or Inf.")
    if lower is None and upper is None:
        raise TransformationError("At least one of 'lower' or 'upper' boundary must be provided.")
    if lower is not None and upper is not None and lower > upper:
        raise TransformationError(f"Lower bound ({lower}) cannot be greater than upper bound ({upper}).")

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(f"Column '{column}' is boolean. Clamping requires a numeric column.")
    if not pd.api.types.is_numeric_dtype(series):
        # Datetime and timedelta columns are not numeric, but pd.to_numeric
        # converts them to nanosecond integers instead of NaN, so the
        # coercion below would let them through and the column would come
        # back as raw integers. Reject them here, before the coercion (the
        # same trap _is_non_numeric_for_statistics guards for the fillEmpty
        # mean/median strategies, and the one handleOutliers rejects).
        if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
            raise TransformationError(
                f"Column '{column}' is {series.dtype}. Clamping requires an integer or float column."
            )
        non_null_series = series.dropna()
        if non_null_series.empty and not series.empty:
            raise TransformationError(f"Column '{column}' does not contain numeric data.")
        try:
            pd.to_numeric(non_null_series, errors="raise")
        except (ValueError, TypeError) as err:
            raise TransformationError(
                f"Column '{column}' is not numeric. Clamping requires an integer or float column."
            ) from err
        series_numeric = pd.to_numeric(series, errors="coerce")
    else:
        series_numeric = series

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        column_stripped = column.strip()
        if _has_stripped_column(df, out_col_clean) and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    result_df = df.copy()
    if pd.api.types.is_integer_dtype(series):
        orig_dtype = series.dtype
        lower_is_int = lower is None or float(lower).is_integer()
        upper_is_int = upper is None or float(upper).is_integer()
        if lower_is_int and upper_is_int:
            clipped = series.clip(
                lower=int(lower) if lower is not None else None,
                upper=int(upper) if upper is not None else None,
            ).astype(orig_dtype)
        else:
            clipped = series_numeric.clip(lower=lower, upper=upper)
    else:
        clipped = series_numeric.clip(lower=lower, upper=upper)

    result_df[target_col] = clipped
    return result_df


def encode_categorical(
    df: pd.DataFrame,
    column: str,
    method: str = "one_hot",
    prefix: str | None = None,
    drop_first: bool = False,
    max_categories: int = 50,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Encode categorical column values into numeric representations.

    Supports three encoding techniques:
    - ``one_hot``: Expands discrete categories into binary 0/1 indicator columns.
      Optionally drops the first category level (``drop_first=True``) to prevent
      multicollinearity in linear regression.
    - ``label``: Maps unique category levels to sequential integers (0, 1, 2, ...),
      preserving missing (NaN) values.
    - ``frequency``: Replaces categories with their relative frequency (count / total non-nulls).

    Args:
        df: Source DataFrame.
        column: Column name to encode.
        method: Algorithm name: 'one_hot', 'label', or 'frequency'.
        prefix: Custom prefix for generated one-hot columns (default: column name).
        drop_first: Whether to omit the first category level in one-hot encoding.
        max_categories: Maximum allowed distinct categories for one-hot encoding before raising an error.
        output_column: Name for the destination column when using 'label' or 'frequency'.
            If omitted, updates the column in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column is missing, category count exceeds max_categories in one_hot,
            output column name collides with existing columns, or method is invalid.
    """
    column_stripped = column.strip()
    stripped_to_original = {col.strip(): col for col in df.columns}
    if column_stripped not in stripped_to_original:
        available = list(df.columns)
        raise TransformationError(f"Column '{column}' not found. Available columns: {available}")
    column = stripped_to_original[column_stripped]

    valid_methods = {"one_hot", "label", "frequency"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown encoding method: '{method}'. Supported methods: {sorted(valid_methods)}")

    series = df[column]
    non_null = series.dropna()

    try:
        distinct_categories = sorted(non_null.unique())
        use_string_keys = False
    except TypeError:
        distinct_categories = sorted(non_null.astype(str).unique())
        use_string_keys = True

    num_categories = len(distinct_categories)
    result_df = df.copy()

    if method_str == "one_hot":
        if output_column is not None:
            raise TransformationError(
                "output_column cannot be specified for 'one_hot' encoding (use 'prefix' instead)."
            )

        if len(df) == 0:
            return result_df

        if non_null.empty:
            raise TransformationError(
                f"Cannot perform one-hot encoding on column '{column}': column contains only missing/null values."
            )

        if num_categories > max_categories:
            raise TransformationError(
                f"Column '{column}' contains {num_categories} unique categories, "
                f"which exceeds the safety limit of {max_categories}. "
                "Please increase max_categories if intentional or filter the dataset first."
            )

        if drop_first and num_categories < 2:
            raise TransformationError(f"Cannot use drop_first=True on column '{column}' with only 1 unique category.")

        prefix_str = prefix.strip() if prefix and prefix.strip() else column
        str_distinct = [str(cat) for cat in distinct_categories]
        categories_to_encode = str_distinct[1:] if drop_first else str_distinct

        dummy_col_names = [f"{prefix_str}_{cat}" for cat in categories_to_encode]
        collisions = [
            col
            for col in dummy_col_names
            if col.strip() in stripped_to_original and stripped_to_original[col.strip()] != column
        ]
        if collisions:
            raise TransformationError(
                f"Generated dummy column(s) {collisions} already exist in DataFrame. "
                "Please specify a distinct prefix to avoid overwriting existing data."
            )

        col_pos = list(df.columns).index(column)
        left = df.iloc[:, :col_pos]
        right = df.iloc[:, col_pos + 1 :]
        dummy_dict = {
            f"{prefix_str}_{cat}": (
                ((series.astype(str) == str(cat)) if use_string_keys else (series == cat)) & series.notna()
            ).astype(int)
            for cat in categories_to_encode
        }
        dummy_df = pd.DataFrame(dummy_dict, index=df.index)
        return pd.concat([left, dummy_df, right], axis=1)

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        if out_col_clean in stripped_to_original and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    if non_null.empty:
        if target_col != column:
            result_df[target_col] = pd.Series(float("nan"), index=df.index, dtype=float)
        else:
            result_df[target_col] = result_df[target_col].astype(float)
        return result_df

    if method_str == "label":
        mapping = {cat: float(idx) for idx, cat in enumerate(distinct_categories)}
        if use_string_keys:
            encoded = series.astype(str).map(mapping).where(series.notna(), float("nan"))
        else:
            encoded = series.map(mapping)
        result_df[target_col] = encoded.astype(float)
        return result_df

    # Only "frequency" is left: unknown methods were rejected above.
    total_count = len(non_null)
    if use_string_keys:
        freq_map = (non_null.astype(str).value_counts() / total_count).to_dict()
        encoded = series.astype(str).map(freq_map).where(series.notna(), float("nan"))
    else:
        freq_map = (non_null.value_counts() / total_count).to_dict()
        encoded = series.map(freq_map)
    result_df[target_col] = encoded.astype(float)
    return result_df


def math_transform(
    df: pd.DataFrame,
    column: str,
    func: str = "log",
    output_column: str | None = None,
) -> pd.DataFrame:
    """Apply a mathematical function (log, log10, log1p, exp, sqrt, abs) to a numeric column.

    Args:
        df: Source DataFrame.
        column: Numeric column name to transform.
        func: Mathematical function name: 'log', 'log10', 'log1p', 'exp', 'sqrt', or 'abs'.
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column does not exist, is not numeric, values violate
            domain constraints (e.g. non-positive values for log), or output column collides.
    """
    column_stripped = column.strip()
    stripped_to_original = {col.strip(): col for col in df.columns}
    if column_stripped not in stripped_to_original:
        available = list(df.columns)
        raise TransformationError(f"Column '{column}' not found. Available columns: {available}")
    column = stripped_to_original[column_stripped]

    valid_funcs = {"log", "log10", "log1p", "exp", "sqrt", "abs"}
    func_str = str(func).lower().strip()
    if func_str not in valid_funcs:
        raise TransformationError(f"Unknown math function: '{func}'. Supported functions: {sorted(valid_funcs)}")

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(f"Column '{column}' is boolean. Math transform requires a numeric column.")
    if pd.api.types.is_datetime64_any_dtype(series.dtype) or pd.api.types.is_timedelta64_dtype(series.dtype):
        raise TransformationError(
            f"Column '{column}' is datetime or timedelta. Math transform requires an integer or float column."
        )
    if not pd.api.types.is_numeric_dtype(series):
        non_null_raw = series.dropna()
        if non_null_raw.empty and not series.empty:
            raise TransformationError(f"Column '{column}' does not contain numeric data.")
        try:
            pd.to_numeric(non_null_raw, errors="raise")
        except (ValueError, TypeError) as err:
            raise TransformationError(
                f"Column '{column}' is not numeric. Math transform requires an integer or float column."
            ) from err
        series_numeric = pd.to_numeric(series, errors="coerce")
    else:
        series_numeric = series

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        if out_col_clean in stripped_to_original and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    non_null = series_numeric.dropna()
    if not non_null.empty:
        if np.isinf(non_null).any():
            raise TransformationError(f"Cannot compute '{func_str}' on column '{column}': contains infinite values.")
        if func_str in ("log", "log10") and (non_null <= 0).any():
            raise TransformationError(
                f"Cannot compute '{func_str}' on column '{column}': contains non-positive values (<= 0)."
            )
        if func_str == "log1p" and (non_null <= -1).any():
            raise TransformationError(f"Cannot compute 'log1p' on column '{column}': contains values <= -1.")
        if func_str == "sqrt" and (non_null < 0).any():
            raise TransformationError(f"Cannot compute 'sqrt' on column '{column}': contains negative values (< 0).")

    dispatch = {
        "log": np.log,
        "log10": np.log10,
        "log1p": np.log1p,
        "sqrt": np.sqrt,
    }
    if func_str in dispatch:
        computed = dispatch[func_str](series_numeric.astype(float))
    elif func_str == "exp":
        with np.errstate(over="ignore"):
            computed = np.exp(series_numeric.astype(float))
        if np.isinf(computed).any():
            raise TransformationError(
                f"Function 'exp' caused numerical overflow on column '{column}'. Values exceed maximum float limit."
            )
    elif func_str == "abs":
        if pd.api.types.is_integer_dtype(series_numeric) and (series_numeric == -9223372036854775808).any():
            raise TransformationError(
                f"Cannot compute 'abs' on column '{column}': contains -9223372036854775808 (INT64_MIN), "
                "which overflows 64-bit signed integer limits."
            )
        computed = series_numeric.abs()
    else:
        raise TransformationError(f"Unknown math function: '{func}'. Supported functions: {sorted(valid_funcs)}")

    result_df = df.copy()
    result_df[target_col] = computed
    return result_df
    return result_df


def bin_numeric(
    df: pd.DataFrame,
    column: str,
    method: str = "equal_width",
    bins: int = 5,
    custom_edges: list[float] | None = None,
    labels: list[str] | None = None,
    include_lowest: bool = True,
    right: bool = True,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Discretize and bin numeric column values into intervals or categorical labels.

    Supports:
    - ``equal_width``: Partitions range into equal-width bins.
    - ``equal_frequency``: Partitions values into quantile-based frequency bins.
    - ``custom``: Uses user-defined boundary edges.

    Args:
        df: Source DataFrame.
        column: Column name to bin.
        method: Binning method: 'equal_width', 'equal_frequency', or 'custom'.
        bins: Number of bins for equal_width or equal_frequency (2 to 100).
        custom_edges: Monotonically increasing bin edges for 'custom' method.
        labels: Custom categorical labels for bins.
        include_lowest: Whether first interval includes left edge.
        right: Whether intervals include right boundary.
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If the column is missing, non-numeric, parameters are invalid,
            or output column collides with an existing column.
    """
    column_stripped = column.strip()
    stripped_to_original = {col.strip(): col for col in df.columns}
    if column_stripped not in stripped_to_original:
        available = list(df.columns)
        raise TransformationError(f"Column '{column}' not found. Available columns: {available}")
    column = stripped_to_original[column_stripped]

    valid_methods = {"equal_width", "equal_frequency", "custom"}
    method_str = str(method).lower().strip()
    if method_str not in valid_methods:
        raise TransformationError(f"Unknown binning method: '{method}'. Supported methods: {sorted(valid_methods)}")

    if method_str == "custom":
        if not custom_edges or len(custom_edges) < 2:
            raise TransformationError("custom_edges must contain at least 2 boundary values when method is 'custom'")
        if not all(math.isfinite(edge) for edge in custom_edges):
            raise TransformationError("custom_edges must be finite numbers (no NaN or infinity)")
        for i in range(len(custom_edges) - 1):
            if custom_edges[i] >= custom_edges[i + 1]:
                raise TransformationError("custom_edges must be strictly monotonically increasing")
        if labels is not None and len(labels) != len(custom_edges) - 1:
            raise TransformationError(
                f"Number of labels ({len(labels)}) must equal number of intervals ({len(custom_edges) - 1})"
            )
    else:
        if custom_edges is not None:
            raise TransformationError("custom_edges can only be specified when method is 'custom'")
        if not isinstance(bins, int) or bins < 2 or bins > 100:
            raise TransformationError(f"bins must be an integer between 2 and 100, got: {bins}")
        if labels is not None and len(labels) != bins:
            raise TransformationError(f"Number of labels ({len(labels)}) must equal bins ({bins})")

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        if out_col_clean in stripped_to_original and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(f"Column '{column}' is boolean. Binning requires a numeric column.")
    # pd.to_numeric would silently turn these into int64 nanoseconds.
    if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
        raise TransformationError(
            f"Column '{column}' is a datetime or duration column. Binning requires a numeric column."
        )
    if not pd.api.types.is_numeric_dtype(series):
        non_null_raw = series.dropna()
        if non_null_raw.empty and not series.empty:
            raise TransformationError(f"Column '{column}' does not contain numeric data.")
        try:
            pd.to_numeric(non_null_raw, errors="raise")
        except (ValueError, TypeError) as err:
            raise TransformationError(
                f"Column '{column}' is not numeric. Binning requires an integer or float column."
            ) from err
        series_numeric = pd.to_numeric(series, errors="coerce")
    else:
        series_numeric = series

    non_null = series_numeric.dropna()
    if non_null.empty:
        result_df = df.copy()
        result_df[target_col] = pd.Series(None, index=df.index, dtype=object)
        return result_df
    if np.isinf(non_null.astype(float)).any():
        raise TransformationError(f"Column '{column}' contains infinite values. Binning requires finite numbers.")

    def _cat_to_object_series(cat_s: pd.Series, use_str: bool = False) -> pd.Series:
        return pd.Series(
            [(str(v) if use_str else v) if pd.notna(v) else None for v in cat_s],
            index=cat_s.index,
            dtype=object,
        )

    if method_str == "equal_width":
        min_val = non_null.min()
        max_val = non_null.max()
        if min_val == max_val:
            val_label = labels[0] if labels is not None else f"[{min_val}]"
            binned = pd.Series(val_label, index=series_numeric.index, dtype=object)
            binned[series_numeric.isna()] = None
        else:
            cat_series = pd.cut(
                series_numeric,
                bins=bins,
                labels=labels if labels is not None else False,
                include_lowest=include_lowest,
                right=right,
            )
            binned = _cat_to_object_series(cat_series, use_str=(labels is None))
    elif method_str == "equal_frequency":
        min_val = non_null.min()
        max_val = non_null.max()
        if min_val == max_val:
            val_label = labels[0] if labels is not None else f"[{min_val}]"
            binned = pd.Series(val_label, index=series_numeric.index, dtype=object)
            binned[series_numeric.isna()] = None
        else:
            try:
                cat_series = pd.qcut(
                    series_numeric,
                    q=bins,
                    labels=labels if labels is not None else False,
                    duplicates="drop",
                )
            except ValueError as err:
                if (
                    "Bin labels must be one fewer than the number of bin edges" in str(err)
                    or "duplicate" in str(err).lower()
                ):
                    raise TransformationError(
                        "Equal frequency binning produced duplicate quantile boundaries. "
                        "Try using fewer bins or omitting custom labels."
                    ) from err
                raise TransformationError(f"Equal frequency binning failed: {err}") from err
            binned = _cat_to_object_series(cat_series, use_str=(labels is None))
    elif method_str == "custom":
        try:
            cat_series = pd.cut(
                series_numeric,
                bins=custom_edges,
                labels=labels if labels is not None else False,
                include_lowest=include_lowest,
                right=right,
            )
        except ValueError as err:
            raise TransformationError(f"Custom binning failed: {err}") from err
        binned = _cat_to_object_series(cat_series, use_str=(labels is None))

    result_df = df.copy()
    result_df[target_col] = binned
    return result_df


def round_numeric(
    df: pd.DataFrame,
    column: str,
    mode: str = "round",
    decimals: int = 0,
    output_column: str | None = None,
) -> pd.DataFrame:
    """Round, floor, ceil, or truncate numeric column values to a target decimal precision.

    Args:
        df: Source DataFrame.
        column: Numeric column name to transform.
        mode: Rounding mode: 'round', 'floor', 'ceil', or 'trunc'.
        decimals: Number of decimal places (-6 to 12). Defaults to 0.
        output_column: Destination column name. If omitted, transforms in-place.

    Returns:
        Transformed DataFrame.

    Raises:
        TransformationError: If column is missing, non-numeric, contains inf/-inf,
            mode/decimals are invalid, or output_column collides.
    """
    column = _resolve_column(df, column)
    column_stripped = column.strip()

    valid_modes = {"round", "floor", "ceil", "trunc"}
    mode_str = str(mode).lower().strip()
    if mode_str not in valid_modes:
        raise TransformationError(f"Unknown rounding mode: '{mode}'. Supported modes: {sorted(valid_modes)}")

    if isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < -6 or decimals > 12:
        raise TransformationError(f"decimals must be an integer between -6 and 12, got: {decimals}")

    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise TransformationError(f"Column '{column}' is boolean. Rounding requires a numeric column.")
    if pd.api.types.is_datetime64_any_dtype(series.dtype) or pd.api.types.is_timedelta64_dtype(series.dtype):
        raise TransformationError(f"Column '{column}' is datetime or timedelta. Rounding requires a numeric column.")

    if not pd.api.types.is_numeric_dtype(series):
        non_null_raw = series.dropna()
        if non_null_raw.empty and not series.empty:
            raise TransformationError(f"Column '{column}' does not contain numeric data.")
        try:
            pd.to_numeric(non_null_raw, errors="raise")
        except (ValueError, TypeError) as err:
            raise TransformationError(
                f"Column '{column}' is not numeric. Rounding requires an integer or float column."
            ) from err
        series_numeric = pd.to_numeric(series, errors="coerce")
    else:
        series_numeric = series

    target_col = column
    if output_column is not None:
        out_col_clean = output_column.strip()
        if not out_col_clean:
            raise TransformationError("output_column must not be empty or whitespace only.")
        stripped_to_original = {col.strip(): col for col in df.columns}
        if out_col_clean in stripped_to_original and out_col_clean != column_stripped:
            raise TransformationError(
                f"Output column '{out_col_clean}' already exists in DataFrame. Please specify a distinct output_column."
            )
        target_col = column if out_col_clean == column_stripped else out_col_clean

    non_null = series_numeric.dropna()
    if not non_null.empty and np.isinf(non_null.astype(float)).any():
        raise TransformationError(f"Column '{column}' contains infinite values. Rounding requires finite numbers.")

    is_int_input = pd.api.types.is_integer_dtype(series_numeric)
    if is_int_input and decimals <= 0:
        # Preserve integer dtype and exact precision (avoids float64 precision loss above 2**53).
        if decimals == 0:
            computed = series_numeric.copy()
        elif mode_str == "round":
            computed = series_numeric.round(decimals)
        else:
            rounding_map = {"floor": ROUND_FLOOR, "ceil": ROUND_CEILING, "trunc": ROUND_DOWN}
            quantum = Decimal(f"1e{-decimals}")
            rm = rounding_map[mode_str]
            computed = series_numeric.map(
                lambda v: int(Decimal(int(v)).quantize(quantum, rounding=rm)) if pd.notna(v) else pd.NA
            )
            if _is_nullable_integer_dtype(series_numeric.dtype) or not computed.isna().any():
                computed = computed.astype(series_numeric.dtype)
    else:
        float_series = series_numeric.astype(float)
        if mode_str == "round":
            computed = float_series.round(decimals)
        elif decimals == 0:
            np_fn = {"floor": np.floor, "ceil": np.ceil, "trunc": np.trunc}[mode_str]
            computed = np_fn(float_series)
        else:
            rounding_map = {"floor": ROUND_FLOOR, "ceil": ROUND_CEILING, "trunc": ROUND_DOWN}
            quantum = Decimal(f"1e{-decimals}")
            rm = rounding_map[mode_str]
            computed = float_series.map(
                lambda v: float(Decimal(str(v)).quantize(quantum, rounding=rm)) if pd.notna(v) else float("nan")
            )

    result_df = df.copy()
    result_df[target_col] = computed
    return result_df
