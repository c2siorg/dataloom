"""Pipeline export and import services: standalone pandas script generation and JSON round-trip."""

import math
import re
import uuid
from collections.abc import Callable

from sqlmodel import Session

from app import models
from app.schemas import OperationType, PipelineExportJson, PipelineImportRequest, PipelineStepResponse
from app.schemas.enums import FillStrategy
from app.schemas.transforms import MathFunction, ScalingMethod
from app.services.pipeline_service import create_pipeline_from_steps, pipeline_steps

_SUPPORTED_FILTER_CONDITIONS = {"=", "!=", ">", "<", ">=", "<=", "contains"}
_SUPPORTED_CASE_TYPES = {"lower", "upper", "title", "sentence"}
_SUPPORTED_CAST_TYPES = {"string", "integer", "float", "boolean", "datetime"}
_SUPPORTED_FILL_STRATEGIES = {s.value for s in FillStrategy}
_SUPPORTED_SCALING_METHODS = {m.value for m in ScalingMethod}
_SUPPORTED_MATH_FUNCTIONS = {f.value for f in MathFunction}

_HELPER_CODE: dict[str, str] = {
    "bool": """\
_TRUE_TOKENS = ("true", "1", "yes", "t", "y", "on")
_FALSE_TOKENS = ("false", "0", "no", "f", "n", "off")


def _parse_bool(value):
    normalized = str(value).strip().lower()
    if normalized in _TRUE_TOKENS:
        return True
    if normalized in _FALSE_TOKENS:
        return False
    return None
""",
    "filter": """\
def _match_text(col):
    text = col.astype(str)
    if pd.api.types.is_float_dtype(col):
        text = text.str.replace(r"\\.0$", "", regex=True)
    return text


def _apply_filter(df, column, condition, value=""):
    if column not in df.columns:
        raise ValueError(f"Column {column!r} not found")
    col = df[column]
    cmp_ops = {"=", "!=", ">", "<", ">=", "<="}
    if condition in cmp_ops:
        if pd.api.types.is_bool_dtype(col.dtype):
            parsed = _parse_bool(value)
            if parsed is None:
                raise ValueError(f"Invalid boolean value: {value}")
            value = parsed
        elif pd.api.types.is_numeric_dtype(col.dtype):
            value = float(value)
            if math.isnan(value):
                raise ValueError("Invalid numeric value: 'nan' never matches any row")
        elif pd.api.types.is_datetime64_any_dtype(col.dtype):
            pd.to_datetime(value)
        elif pd.api.types.is_timedelta64_dtype(col.dtype):
            pd.to_timedelta(value)

    is_text = pd.api.types.is_string_dtype(col) or pd.api.types.is_object_dtype(col)
    if condition == "=":
        mask = (col.notna() & (col.astype(str).str.lower() == str(value).lower())) if is_text else (col == value)
        return df[mask]
    if condition == "!=":
        mask = (col.isna() | (col.astype(str).str.lower() != str(value).lower())) if is_text else (col != value)
        return df[mask]
    if condition == ">":
        return df[col > value]
    if condition == "<":
        return df[col < value]
    if condition == ">=":
        return df[col >= value]
    if condition == "<=":
        return df[col <= value]
    if condition == "contains":
        return df[col.notna() & _match_text(col).str.contains(str(value), na=False, case=False, regex=False)]
    raise ValueError(f"Unsupported filter condition: {condition!r}")
""",
    "fill_empty": """\
def _is_object_bool_column(column):
    if not pd.api.types.is_object_dtype(column.dtype):
        return False
    non_null = column.dropna()
    return len(non_null) > 0 and all(isinstance(v, bool) for v in non_null)


def _is_non_numeric_for_stats(series):
    if (
        pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
        or pd.api.types.is_bool_dtype(series)
    ):
        return True
    non_null = series.dropna()
    return len(non_null) > 0 and all(isinstance(v, bool) for v in non_null)


def _coerce_fill_value(value):
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                return value
    return value


def _coerce_custom_fill_value(value, column, column_name, coerce_strings=True):
    if isinstance(value, (list, dict, set, tuple)):
        raise ValueError(f"Fill value for column {column_name!r} must be a single value")
    dtype = column.dtype
    if pd.api.types.is_bool_dtype(dtype) or _is_object_bool_column(column):
        if isinstance(value, bool):
            return value
        parsed = _parse_bool(value)
        if parsed is None:
            raise ValueError(f"Cannot fill boolean column {column_name!r} with {value!r}")
        return parsed
    if pd.api.types.is_datetime64_any_dtype(dtype):
        if isinstance(value, (datetime, date)):
            return pd.Timestamp(value)
        if isinstance(value, str):
            return pd.to_datetime(value)
        raise ValueError(f"Cannot fill datetime column {column_name!r} with {value!r}")
    if pd.api.types.is_timedelta64_dtype(dtype):
        if isinstance(value, pd.Timedelta):
            return value
        if isinstance(value, str):
            return pd.to_timedelta(value)
        raise ValueError(f"Cannot fill timedelta column {column_name!r} with {value!r}")
    if pd.api.types.is_numeric_dtype(dtype):
        if isinstance(value, bool):
            raise ValueError(f"Cannot fill numeric column {column_name!r} with a boolean value")
        coerced = _coerce_fill_value(value)
        if isinstance(coerced, str):
            raise ValueError(f"Cannot fill numeric column {column_name!r} with non-numeric value {value!r}")
        if isinstance(coerced, float) and not math.isfinite(coerced):
            raise ValueError(f"Cannot fill numeric column {column_name!r} with non-finite value {value!r}")
        return coerced
    return _coerce_fill_value(value) if coerce_strings else value


def _fillna_numeric_stat(series, fill_value):
    is_nullable_int = (
        isinstance(series.dtype, pd.api.extensions.ExtensionDtype)
        and pd.api.types.is_integer_dtype(series.dtype)
    )
    if is_nullable_int and series.isna().any() and not fill_value.is_integer():
        return series.astype(float).fillna(fill_value)
    return series.fillna(fill_value)


def _fill_empty(df, fill_value=None, column_index=None, strategy="custom"):
    if strategy == "custom" and (fill_value is None or (isinstance(fill_value, str) and fill_value.strip() == "")):
        raise ValueError("A fill value is required when using the custom strategy")
    df = df.copy()
    if column_index is not None:
        if column_index < 0 or column_index >= len(df.columns):
            raise ValueError(f"Column index {column_index} out of range")
        col_name = df.columns[column_index]
        series = df[col_name]
        if strategy == "custom":
            df[col_name] = series.fillna(_coerce_custom_fill_value(fill_value, series, col_name))
        elif strategy in ("mean", "median"):
            if _is_non_numeric_for_stats(series):
                raise ValueError(f"Cannot compute {strategy} on non-numeric column {col_name!r}")
            numeric_series = pd.to_numeric(series, errors="coerce")
            if numeric_series.dropna().empty:
                raise ValueError(f"Cannot compute {strategy} on non-numeric column {col_name!r}")
            if (series.notna() & numeric_series.isna()).any():
                raise ValueError(f"Cannot compute {strategy} on column {col_name!r}: contains non-numeric values")
            stat = numeric_series.mean() if strategy == "mean" else numeric_series.median()
            df[col_name] = _fillna_numeric_stat(series, round(float(stat), 2))
        elif strategy == "mode":
            mode_val = series.mode(dropna=True)
            if mode_val.empty:
                raise ValueError(f"Cannot compute mode: column {col_name!r} has no non-empty values")
            df[col_name] = series.fillna(mode_val.iloc[0])
        elif strategy == "ffill":
            df[col_name] = series.ffill()
        elif strategy == "bfill":
            df[col_name] = series.bfill()
        else:
            raise ValueError(f"Unsupported fill strategy: {strategy!r}")
        return df

    if strategy == "custom":
        return df.apply(
            lambda col: (
                col
                if not col.isna().any()
                else col.fillna(_coerce_custom_fill_value(fill_value, col, str(col.name), coerce_strings=False))
            )
        )
    if strategy == "ffill":
        return df.ffill()
    if strategy == "bfill":
        return df.bfill()
    raise ValueError(f"Strategy {strategy!r} requires a specific column to be selected")
""",
    "case": """\
_SENTENCE_START_RE = re.compile(r"(^\\s*|[.!?]\\s+)([^\\W\\d_])")
_TITLE_WORD_RE = re.compile(r"[^\\W_]+(?:['’][^\\W_]+)*")


def _to_title_case(value):
    return _TITLE_WORD_RE.sub(lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), value)


def _to_sentence_case(value):
    return _SENTENCE_START_RE.sub(lambda m: m.group(1) + m.group(2).upper(), value.lower())


def _standardize_case(df, column, case_type):
    converters = {"lower": str.lower, "upper": str.upper, "title": _to_title_case, "sentence": _to_sentence_case}
    converter = converters[case_type]
    df = df.copy()
    if column == "All string columns":
        for c in df.columns:
            if pd.api.types.is_string_dtype(df[c]) or pd.api.types.is_object_dtype(df[c]):
                df[c] = df[c].map(lambda x: converter(x) if isinstance(x, str) else x)
        return df
    if column not in df.columns:
        raise ValueError(f"Column {column!r} not found")
    series = df[column]
    if (
        pd.api.types.is_bool_dtype(series)
        or pd.api.types.is_datetime64_any_dtype(series)
        or pd.api.types.is_timedelta64_dtype(series)
        or pd.api.types.is_integer_dtype(series)
    ):
        raise ValueError(f"Column {column!r} is not a text column")
    non_null = series.dropna()
    if non_null.empty:
        return df
    if pd.api.types.is_float_dtype(series) or not any(isinstance(v, str) for v in non_null):
        raise ValueError(f"Column {column!r} is not a text column")
    df[column] = series.map(lambda x: converter(x) if isinstance(x, str) else x)
    return df
""",
    "cast": """\
_FLOAT_LITERALS = {"nan", "+nan", "-nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}


def _cast_to_bool(value, column):
    if pd.isna(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, numbers.Real):
        if float(value) in (0.0, 1.0):
            return bool(value)
        raise ValueError(f"Cannot interpret {value!r} as boolean for column {column!r}")
    if isinstance(value, str) and not value.strip():
        return None
    parsed = _parse_bool(value)
    if parsed is None:
        raise ValueError(f"Cannot interpret {value!r} as boolean for column {column!r}")
    return parsed


def _cast_data_type(df, column, target_type):
    if column not in df.columns:
        raise ValueError(f"Column {column!r} not found")
    df = df.copy()
    series = df[column]
    if target_type == "datetime" and pd.api.types.is_numeric_dtype(series):
        raise ValueError(f"Cannot cast numeric column {column!r} to datetime")
    if target_type in ("integer", "float") and (
        pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series)
    ):
        raise ValueError(f"Cannot cast temporal column {column!r} to {target_type}")

    if target_type == "string":
        df[column] = series.astype(str).astype(object).where(series.notna(), None)
    elif target_type in ("integer", "float"):
        coerced = pd.to_numeric(series, errors="coerce")
        present = series.notna()
        is_blank = series.map(lambda v: isinstance(v, str) and v.strip() == "")
        is_float_lit = series.map(lambda v: isinstance(v, str) and v.strip().lower() in _FLOAT_LITERALS)
        bad = coerced.isna() & present & ~is_blank & ~is_float_lit
        if bad.any():
            raise ValueError(
                f"Cannot cast column {column!r} to {target_type}: value {series[bad].iloc[0]!r} is not a valid number"
            )
        df[column] = coerced.astype("Int64") if target_type == "integer" else coerced.astype(float)
    elif target_type == "boolean":
        df[column] = series.apply(lambda v: _cast_to_bool(v, column)).astype("boolean")
    elif target_type == "datetime":
        parsed = pd.to_datetime(series, errors="coerce")
        present = series.notna()
        is_blank = series.map(lambda v: isinstance(v, str) and v.strip() == "")
        bad = parsed.isna() & present & ~is_blank
        if bad.any():
            raise ValueError(
                f"Cannot cast column {column!r} to datetime: value {series[bad].iloc[0]!r} is not a valid date"
            )
        df[column] = parsed
    else:
        raise ValueError(f"Unsupported target type: {target_type!r}")
    return df
""",
    "scale": """\
def _scale_numeric(df, column, target, method, target_min=0.0, target_max=1.0):
    if column not in df.columns:
        raise ValueError(f"Column {column!r} not found")
    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise ValueError(f"Column {column!r} is boolean. Feature scaling requires numeric data.")
    if not pd.api.types.is_numeric_dtype(series):
        if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
            raise ValueError(f"Column {column!r} is {series.dtype}. Feature scaling requires numeric data.")
        non_null_raw = series.dropna()
        if not non_null_raw.empty and pd.to_numeric(non_null_raw, errors="coerce").isna().any():
            raise ValueError(f"Column {column!r} is not numeric. Feature scaling requires numeric data.")
        series = pd.to_numeric(series, errors="coerce")
    non_null = series.dropna()
    if ((non_null == float("inf")) | (non_null == float("-inf"))).any():
        raise ValueError(f"Column {column!r} contains non-finite values (inf or -inf).")
    df = df.copy()
    if non_null.empty:
        df[target] = (
            pd.Series(float("nan"), index=df.index, dtype=float) if target != column else df[target].astype(float)
        )
        return df
    if method == "minmax":
        min_v, max_v = float(non_null.min()), float(non_null.max())
        diff = max_v - min_v
        if diff == 0 or math.isclose(diff, 0.0, abs_tol=1e-8):
            out = pd.Series(float(target_min), index=series.index, dtype=float)
            out[series.isna()] = float("nan")
        else:
            out = (series - min_v) / diff * (target_max - target_min) + target_min
    elif method == "standard":
        std_v = float(non_null.std(ddof=0))
        if std_v == 0 or math.isclose(std_v, 0.0, abs_tol=1e-8):
            out = pd.Series(0.0, index=series.index, dtype=float)
            out[series.isna()] = float("nan")
        else:
            out = (series - float(non_null.mean())) / std_v
    elif method == "robust":
        iqr = float(non_null.quantile(0.75)) - float(non_null.quantile(0.25))
        if iqr == 0 or math.isclose(iqr, 0.0, abs_tol=1e-8):
            out = pd.Series(0.0, index=series.index, dtype=float)
            out[series.isna()] = float("nan")
        else:
            out = (series - float(non_null.median())) / iqr
    elif method == "maxabs":
        mabs = float(non_null.abs().max())
        if mabs == 0 or math.isclose(mabs, 0.0, abs_tol=1e-8):
            out = pd.Series(0.0, index=series.index, dtype=float)
            out[series.isna()] = float("nan")
        else:
            out = series / mabs
    else:
        raise ValueError(f"Unsupported scaling method: {method!r}")
    df[target] = out
    return df
""",
    "math": """\
def _math_transform(df, column, target, func):
    if column not in df.columns:
        raise ValueError(f"Column {column!r} not found")
    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise ValueError(f"Column {column!r} is boolean. Math transform requires numeric data.")
    if pd.api.types.is_datetime64_any_dtype(series.dtype) or pd.api.types.is_timedelta64_dtype(series.dtype):
        raise ValueError(f"Column {column!r} is temporal. Math transform requires numeric data.")
    if not pd.api.types.is_numeric_dtype(series):
        non_null_raw = series.dropna()
        if non_null_raw.empty and not series.empty:
            raise ValueError(f"Column {column!r} does not contain numeric data.")
        try:
            pd.to_numeric(non_null_raw, errors="raise")
        except (ValueError, TypeError) as err:
            raise ValueError(f"Column {column!r} is not numeric. Math transform requires numeric data.") from err
        series_num = pd.to_numeric(series, errors="coerce")
    else:
        series_num = series
    non_null = series_num.dropna()
    if not non_null.empty:
        if np.isinf(non_null).any():
            raise ValueError(f"Cannot compute {func!r} on column {column!r}: contains infinite values.")
        if func in ("log", "log10") and (non_null <= 0).any():
            raise ValueError(f"Cannot compute {func!r} on column {column!r}: contains non-positive values (<= 0).")
        if func == "log1p" and (non_null <= -1).any():
            raise ValueError(f"Cannot compute 'log1p' on column {column!r}: contains values <= -1.")
        if func == "sqrt" and (non_null < 0).any():
            raise ValueError(f"Cannot compute 'sqrt' on column {column!r}: contains negative values (< 0).")
    fn_map = {"log": np.log, "log10": np.log10, "log1p": np.log1p, "sqrt": np.sqrt}
    if func in fn_map:
        computed = fn_map[func](series_num.astype(float))
    elif func == "exp":
        with np.errstate(over="ignore"):
            computed = np.exp(series_num.astype(float))
        if np.isinf(computed).any():
            raise ValueError(f"Function 'exp' caused numerical overflow on column {column!r}.")
    elif func == "abs":
        if pd.api.types.is_integer_dtype(series_num) and (series_num == -9223372036854775808).any():
            raise ValueError(f"Cannot compute 'abs' on column {column!r}: INT64_MIN overflow.")
        computed = series_num.abs()
    else:
        raise ValueError(f"Unsupported math function: {func!r}")
    df = df.copy()
    df[target] = computed
    return df
""",
    "clip": """\
def _clip_numeric(df, column, target, lower=None, upper=None):
    if column not in df.columns:
        raise ValueError(f"Column {column!r} not found")
    series = df[column]
    if pd.api.types.is_bool_dtype(series):
        raise ValueError(f"Column {column!r} is boolean. Clamping requires a numeric column.")
    if not pd.api.types.is_numeric_dtype(series):
        if pd.api.types.is_datetime64_any_dtype(series) or pd.api.types.is_timedelta64_dtype(series):
            raise ValueError(f"Column {column!r} is {series.dtype}. Clamping requires a numeric column.")
        non_null_raw = series.dropna()
        if non_null_raw.empty and not series.empty:
            raise ValueError(f"Column {column!r} does not contain numeric data.")
        try:
            pd.to_numeric(non_null_raw, errors="raise")
        except (ValueError, TypeError) as err:
            raise ValueError(f"Column {column!r} is not numeric. Clamping requires a numeric column.") from err
        series_num = pd.to_numeric(series, errors="coerce")
    else:
        series_num = series
    df = df.copy()
    df[target] = series_num.clip(lower=lower, upper=upper)
    return df
""",
}

_HELPER_DEPS: dict[str, tuple[str, ...]] = {
    "filter": ("bool",),
    "fill_empty": ("bool",),
    "cast": ("bool",),
}
_HELPER_ORDER = ("bool", "filter", "fill_empty", "case", "cast", "scale", "math", "clip")


def sanitize_export_filename(name: str, extension: str) -> str:
    """Turn a pipeline name into a safe download filename with the given extension."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "pipeline").strip()).strip("._-")
    if not slug:
        slug = "pipeline"
    return f"{slug}.{extension.lstrip('.')}"


def export_pipeline_json(pipeline: models.Pipeline) -> PipelineExportJson:
    """Serialize a saved Pipeline and its ordered Steps into a portable JSON schema."""
    steps = [
        PipelineStepResponse(
            step_order=idx,
            action_type=action_type,
            action_details=action_details,
        )
        for idx, (action_type, action_details) in enumerate(pipeline_steps(pipeline))
    ]
    return PipelineExportJson(
        version=1,
        name=pipeline.name,
        description=pipeline.description,
        steps=steps,
    )


def import_pipeline_json(
    db: Session,
    owner_id: uuid.UUID,
    payload: PipelineImportRequest,
) -> models.Pipeline:
    """Create a new Pipeline from an exported JSON definition."""
    return create_pipeline_from_steps(
        db=db,
        owner_id=owner_id,
        name=payload.name,
        description=payload.description,
        steps=payload.steps,
    )


def _require_dict(details: object, key: str, step_label: str) -> dict:
    if not isinstance(details, dict):
        raise ValueError(f"{step_label} step action_details must be an object")
    params = details.get(key)
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise ValueError(f"{step_label} step '{key}' must be an object")
    return params


def _require_col_name(params: dict, step_label: str, key: str = "column") -> str:
    col = params.get(key)
    if not isinstance(col, str) or not col:
        raise ValueError(f"{step_label} step is missing a valid '{key}' string")
    return col


def _require_finite_float(value: object, name: str, step_label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{step_label} step '{name}' must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{step_label} step '{name}' must be a finite number")
    return num


def _emit_filter(details: dict, helpers: set[str]) -> list[str]:
    params = _require_dict(details, "parameters", "Filter")
    col = _require_col_name(params, "Filter")
    cond = params.get("condition", "=")
    if not isinstance(cond, str) or cond not in _SUPPORTED_FILTER_CONDITIONS:
        raise ValueError(f"Unsupported filter condition for script export: {cond!r}")
    val = params.get("value", "")
    helpers.add("filter")
    return [f"df = _apply_filter(df, {col!r}, {cond!r}, {str(val)!r})"]


def _emit_sort(details: dict, _helpers: set[str]) -> list[str]:
    params = _require_dict(details, "sort_params", "Sort")
    criteria = params.get("criteria")
    if criteria is not None:
        if not isinstance(criteria, list) or len(criteria) == 0:
            raise ValueError("Sort step 'criteria' must be a non-empty list")
        by_cols: list[str] = []
        asc_list: list[bool] = []
        for idx, c in enumerate(criteria):
            if not isinstance(c, dict):
                raise ValueError(f"Sort criterion {idx} must be an object")
            col_name = c.get("column")
            if not isinstance(col_name, str) or not col_name:
                raise ValueError(f"Sort criterion {idx} is missing a valid 'column' string")
            by_cols.append(col_name)
            asc_list.append(bool(c.get("ascending", True)))
        return [f"df = df.sort_values(by={by_cols!r}, ascending={asc_list!r}).reset_index(drop=True)"]
    col_name = params.get("column")
    if isinstance(col_name, str) and col_name:
        asc = bool(params.get("ascending", True))
        return [f"df = df.sort_values(by={col_name!r}, ascending={asc!r}).reset_index(drop=True)"]
    raise ValueError("Sort step is missing both 'column' and 'criteria'")


def _emit_del_col(details: dict, _helpers: set[str]) -> list[str]:
    if not isinstance(details, dict):
        raise ValueError("Delete column step action_details must be an object")
    params = details.get("del_col_params")
    if params is None:
        params = details.get("col_params")
    if not isinstance(params, dict):
        raise ValueError("Delete column step is missing 'del_col_params' or 'col_params'")
    col_name = params.get("column_name")
    if isinstance(col_name, str) and col_name:
        return [f"df = df.drop(columns=[{col_name!r}])"]
    raw_idx = params.get("index") if "index" in params and params["index"] is not None else params.get("col_index")
    if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
        raise ValueError("Delete column step is missing a valid integer 'index' or 'column_name'")
    return [f"df = df.drop(columns=[df.columns[{raw_idx}]])"]


def _emit_rename_col(details: dict, _helpers: set[str]) -> list[str]:
    params = _require_dict(details, "rename_col_params", "Rename column")
    new_name = params.get("new_name")
    if not isinstance(new_name, str) or not new_name:
        raise ValueError("Rename column step is missing a valid 'new_name' string")
    old_name = params.get("column_name")
    if isinstance(old_name, str) and old_name:
        return [f"df = df.rename(columns={{{old_name!r}: {new_name!r}}})"]
    col_idx = params.get("col_index")
    if isinstance(col_idx, bool) or not isinstance(col_idx, int):
        raise ValueError("Rename column step is missing a valid integer 'col_index' or 'column_name'")
    return [f"df = df.rename(columns={{df.columns[{col_idx}]: {new_name!r}}})"]


def _emit_fill_empty(details: dict, helpers: set[str]) -> list[str]:
    params = _require_dict(details, "fill_empty_params", "Fill empty")
    strategy = params.get("strategy", "custom")
    if not isinstance(strategy, str) or strategy not in _SUPPORTED_FILL_STRATEGIES:
        raise ValueError(f"Unsupported fill strategy for script export: {strategy!r}")
    raw_idx = params.get("index")
    if raw_idx is not None and (isinstance(raw_idx, bool) or not isinstance(raw_idx, int)):
        raise ValueError("Fill empty step 'index' must be an integer or null")
    if raw_idx is None and strategy in {"mean", "median", "mode"}:
        raise ValueError(f"Fill strategy {strategy!r} requires a specific column index")
    fill_value = params.get("fill_value")
    if strategy == "custom" and (fill_value is None or (isinstance(fill_value, str) and fill_value.strip() == "")):
        raise ValueError("Fill empty step with strategy 'custom' requires a non-empty 'fill_value'")
    helpers.add("fill_empty")
    return [f"df = _fill_empty(df, fill_value={fill_value!r}, column_index={raw_idx!r}, strategy={strategy!r})"]


def _emit_drop_duplicate(details: dict, _helpers: set[str]) -> list[str]:
    params = _require_dict(details, "drop_duplicate", "Drop duplicates")
    columns = params.get("columns")
    keep = params.get("keep", "first")
    if keep not in ("first", "last", False):
        raise ValueError(f"Unsupported dropDuplicate keep value: {keep!r}")
    if isinstance(columns, str) and columns and columns != "All columns":
        subset = [c.strip() for c in columns.split(",") if c.strip()]
        return [f"df = df.drop_duplicates(subset={subset!r}, keep={keep!r}).reset_index(drop=True)"]
    return [f"df = df.drop_duplicates(keep={keep!r}).reset_index(drop=True)"]


def _emit_drop_na(details: dict, _helpers: set[str]) -> list[str]:
    params = _require_dict(details, "drop_na_params", "Drop NA")
    columns = params.get("columns")
    if columns is not None:
        if not isinstance(columns, list) or not all(isinstance(c, str) for c in columns):
            raise ValueError("Drop NA step 'columns' must be a list of strings")
        if columns:
            return [f"df = df.dropna(subset={columns!r}).reset_index(drop=True)"]
    return ["df = df.dropna().reset_index(drop=True)"]


def _emit_trim_whitespace(details: dict, _helpers: set[str]) -> list[str]:
    params = _require_dict(details, "trim_whitespace_params", "Trim whitespace")
    col = params.get("column", "All string columns")
    if not isinstance(col, str) or not col:
        raise ValueError("Trim whitespace step 'column' must be a non-empty string")
    if col == "All string columns":
        return [
            "for _c in df.select_dtypes(include=['object', 'string']).columns:",
            "    df[_c] = df[_c].map(lambda x: x.strip() if isinstance(x, str) else x)",
        ]
    return [f"df[{col!r}] = df[{col!r}].map(lambda x: x.strip() if isinstance(x, str) else x)"]


def _emit_string_replace(details: dict, _helpers: set[str]) -> list[str]:
    params = _require_dict(details, "string_replace_params", "String replace")
    col = _require_col_name(params, "String replace")
    find_val = params.get("find_value")
    if not isinstance(find_val, str) or not find_val:
        raise ValueError("String replace step requires a non-empty 'find_value' string")
    repl_val = params.get("replace_value", "")
    if not isinstance(repl_val, str):
        raise ValueError("String replace step 'replace_value' must be a string")
    return [
        f"_sr = df[{col!r}]",
        (
            f"df[{col!r}] = _sr.astype(str).str.replace({find_val!r}, {repl_val!r}, regex=False)"
            ".astype(object).where(_sr.notna(), _sr)"
        ),
    ]


def _emit_standardize_case(details: dict, helpers: set[str]) -> list[str]:
    params = _require_dict(details, "standardize_case_params", "Standardize case")
    col = _require_col_name(params, "Standardize case")
    case_type = params.get("case_type", "lower")
    if not isinstance(case_type, str) or case_type not in _SUPPORTED_CASE_TYPES:
        raise ValueError(f"Unsupported case type for script export: {case_type!r}")
    helpers.add("case")
    return [f"df = _standardize_case(df, {col!r}, {case_type!r})"]


def _emit_cast_data_type(details: dict, helpers: set[str]) -> list[str]:
    params = _require_dict(details, "cast_data_type_params", "Cast data type")
    col = _require_col_name(params, "Cast data type")
    target = params.get("target_type", "string")
    if not isinstance(target, str) or target not in _SUPPORTED_CAST_TYPES:
        raise ValueError(f"Unsupported target type for script export: {target!r}")
    helpers.add("cast")
    return [f"df = _cast_data_type(df, {col!r}, {target!r})"]


def _emit_scale_numeric(details: dict, helpers: set[str]) -> list[str]:
    params = _require_dict(details, "scale_numeric_params", "Scale numeric")
    col = _require_col_name(params, "Scale numeric")
    output_col = params.get("output_column")
    if output_col is not None and (not isinstance(output_col, str) or not output_col.strip()):
        raise ValueError("Scale numeric step 'output_column' must be a non-empty string")
    target = output_col.strip() if isinstance(output_col, str) else col
    method = params.get("method", "minmax")
    if not isinstance(method, str) or method not in _SUPPORTED_SCALING_METHODS:
        raise ValueError(f"Unsupported scaling method for script export: {method!r}")
    if method == "minmax":
        tmin = _require_finite_float(params.get("target_min", 0.0), "target_min", "Scale numeric")
        tmax = _require_finite_float(params.get("target_max", 1.0), "target_max", "Scale numeric")
        if not math.isfinite(tmax - tmin) or tmin >= tmax:
            raise ValueError("Scale numeric step requires finite target_min < target_max")
    else:
        tmin, tmax = 0.0, 1.0
    helpers.add("scale")
    return [f"df = _scale_numeric(df, {col!r}, {target!r}, {method!r}, target_min={tmin!r}, target_max={tmax!r})"]


def _emit_clip_numeric(details: dict, helpers: set[str]) -> list[str]:
    params = _require_dict(details, "clip_numeric_params", "Clip numeric")
    col = _require_col_name(params, "Clip numeric")
    output_col = params.get("output_column")
    if output_col is not None and (not isinstance(output_col, str) or not output_col.strip()):
        raise ValueError("Clip numeric step 'output_column' must be a non-empty string")
    target = output_col.strip() if isinstance(output_col, str) else col
    raw_lower = params.get("lower")
    raw_upper = params.get("upper")
    lower = _require_finite_float(raw_lower, "lower", "Clip numeric") if raw_lower is not None else None
    upper = _require_finite_float(raw_upper, "upper", "Clip numeric") if raw_upper is not None else None
    if lower is None and upper is None:
        raise ValueError("Clip numeric step requires at least one of 'lower' or 'upper'")
    if lower is not None and upper is not None and lower > upper:
        raise ValueError("Clip numeric step 'lower' cannot be greater than 'upper'")
    helpers.add("clip")
    return [f"df = _clip_numeric(df, {col!r}, {target!r}, lower={lower!r}, upper={upper!r})"]


def _emit_math_transform(details: dict, helpers: set[str]) -> list[str]:
    params = _require_dict(details, "math_transform_params", "Math transform")
    col = _require_col_name(params, "Math transform")
    output_col = params.get("output_column")
    if output_col is not None and (not isinstance(output_col, str) or not output_col.strip()):
        raise ValueError("Math transform step 'output_column' must be a non-empty string")
    target = output_col.strip() if isinstance(output_col, str) else col
    func = params.get("func", "log")
    if not isinstance(func, str) or func not in _SUPPORTED_MATH_FUNCTIONS:
        raise ValueError(f"Unsupported math function for script export: {func!r}")
    helpers.add("math")
    return [f"df = _math_transform(df, {col!r}, {target!r}, {func!r})"]


def _emit_sample(details: dict, _helpers: set[str]) -> list[str]:
    params = _require_dict(details, "sample_params", "Sample")
    raw_size = params.get("sample_size")
    if isinstance(raw_size, bool) or not isinstance(raw_size, int) or raw_size < 1:
        raise ValueError("Sample step 'sample_size' must be a positive integer")
    seed = params.get("random_seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
        raise ValueError("Sample step 'random_seed' must be an integer or null")
    return [f"df = df.sample(n=min({raw_size}, len(df)), random_state={seed!r}).reset_index(drop=True)"]


_STEP_CODEGEN: dict[str, Callable[[dict, set[str]], list[str]]] = {
    OperationType.filter: _emit_filter,
    OperationType.sort: _emit_sort,
    OperationType.delCol: _emit_del_col,
    OperationType.renameCol: _emit_rename_col,
    OperationType.fillEmpty: _emit_fill_empty,
    OperationType.dropDuplicate: _emit_drop_duplicate,
    OperationType.dropNa: _emit_drop_na,
    OperationType.trimWhitespace: _emit_trim_whitespace,
    OperationType.stringReplace: _emit_string_replace,
    OperationType.standardizeCase: _emit_standardize_case,
    OperationType.castDataType: _emit_cast_data_type,
    OperationType.scaleNumeric: _emit_scale_numeric,
    OperationType.clipNumeric: _emit_clip_numeric,
    OperationType.mathTransform: _emit_math_transform,
    OperationType.sample: _emit_sample,
}


def generate_pandas_script(pipeline: models.Pipeline) -> str:
    """Generate a standalone executable Python pandas script for a saved Pipeline."""
    steps = pipeline_steps(pipeline)
    helpers: set[str] = set()
    body_lines: list[str] = []

    for idx, (action_type, action_details) in enumerate(steps, start=1):
        body_lines.append("")
        body_lines.append(f"    # Step {idx}: {action_type}")
        emitter = _STEP_CODEGEN.get(action_type)
        if emitter is None:
            raise ValueError(f"Unsupported operation for standalone script export: {action_type}")
        body_lines.extend(f"    {code_line}" for code_line in emitter(action_details, helpers))

    # Expand transitive helper dependencies
    expanded = set(helpers)
    for h in list(helpers):
        expanded.update(_HELPER_DEPS.get(h, ()))

    lines: list[str] = [
        "#!/usr/bin/env python3",
        f"# Standalone pandas pipeline script generated from DataLoom pipeline: {pipeline.name!r}",
        "",
        "import argparse",
    ]
    if expanded & {"filter", "fill_empty", "scale"}:
        lines.append("import math")
    if "cast" in expanded:
        lines.append("import numbers")
    if "case" in expanded:
        lines.append("import re")
    if "fill_empty" in expanded:
        lines.append("from datetime import date, datetime")
    lines.extend(["import numpy as np", "import pandas as pd", ""])

    for name in _HELPER_ORDER:
        if name in expanded:
            lines.append("")
            lines.append(_HELPER_CODE[name].rstrip())
            lines.append("")

    lines.extend(
        [
            "",
            "def run_pipeline(df: pd.DataFrame) -> pd.DataFrame:",
            '    """Apply all pipeline steps in order and return the transformed DataFrame."""',
            "    df = df.copy()",
        ]
    )
    lines.extend(body_lines)
    lines.extend(
        [
            "",
            "    return df",
            "",
            "",
            "def main() -> None:",
            f"    parser = argparse.ArgumentParser(description={repr(f'Run DataLoom pipeline: {pipeline.name}')})",
            '    parser.add_argument("input_csv", help="Path to input CSV file")',
            '    parser.add_argument("output_csv", help="Path to output CSV file")',
            "    args = parser.parse_args()",
            "    df = pd.read_csv(args.input_csv)",
            "    result = run_pipeline(df)",
            "    result.to_csv(args.output_csv, index=False)",
            "",
            "",
            'if __name__ == "__main__":',
            "    main()",
            "",
        ]
    )
    return "\n".join(lines)
