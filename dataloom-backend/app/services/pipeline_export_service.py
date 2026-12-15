"""Pipeline export and import services: standalone pandas script generation and JSON round-trip."""

import re
import uuid
from collections.abc import Callable

from sqlmodel import Session

from app import models
from app.schemas import OperationType, PipelineExportJson, PipelineImportRequest, PipelineStepResponse
from app.services.pipeline_service import create_pipeline_from_steps, pipeline_steps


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


def _emit_filter(details: dict) -> list[str]:
    params = details.get("parameters") or {}
    col = repr(params.get("column", ""))
    cond = params.get("condition", "=")
    val = params.get("value", "")

    if cond == "contains":
        return [f"df = df[df[{col}].astype(str).str.contains({repr(str(val))}, na=False, regex=False)]"]

    op_map = {
        "=": "==",
        "!=": "!=",
        ">": ">",
        "<": "<",
        ">=": ">=",
        "<=": "<=",
    }
    py_op = op_map.get(cond)
    if py_op is None:
        raise ValueError(f"Unsupported filter condition for script export: {cond!r}")

    if cond in {">", "<", ">=", "<="}:
        return [
            f"_num_val = float({repr(str(val))})",
            f"df = df[pd.to_numeric(df[{col}], errors='coerce') {py_op} _num_val]",
        ]

    # '=' or '!=': try numeric comparison if column is numeric, falling back cleanly on non-numeric value
    return [
        f"_col_s = df[{col}]",
        "if pd.api.types.is_numeric_dtype(_col_s):",
        "    try:",
        f"        _cmp_val = float({repr(str(val))})",
        f"        df = df[_col_s {py_op} _cmp_val]",
        "    except (ValueError, TypeError):",
        f"        df = df[_col_s.astype(str) {py_op} {repr(str(val))}]",
        "else:",
        f"    df = df[_col_s.astype(str) {py_op} {repr(str(val))}]",
    ]


def _emit_sort(details: dict) -> list[str]:
    params = details.get("sort_params") or {}
    criteria = params.get("criteria")
    if criteria:
        by_cols = [c["column"] for c in criteria]
        asc_list = [bool(c.get("ascending", True)) for c in criteria]
        return [f"df = df.sort_values(by={repr(by_cols)}, ascending={repr(asc_list)}).reset_index(drop=True)"]
    col_name = params.get("column")
    if col_name:
        asc = bool(params.get("ascending", True))
        return [f"df = df.sort_values(by={repr(col_name)}, ascending={asc}).reset_index(drop=True)"]
    raise ValueError("Sort step is missing both 'column' and 'criteria'")


def _emit_del_col(details: dict) -> list[str]:
    params = details.get("del_col_params") or details.get("col_params") or {}
    col_name = params.get("column_name")
    if col_name is not None:
        return [f"df = df.drop(columns=[{repr(col_name)}])"]
    if "index" in params and params["index"] is not None:
        col_idx = int(params["index"])
    elif "col_index" in params and params["col_index"] is not None:
        col_idx = int(params["col_index"])
    else:
        raise ValueError("Delete column step is missing 'index' or 'column_name'")
    return [f"df = df.drop(columns=[df.columns[{col_idx}]])"]


def _emit_rename_col(details: dict) -> list[str]:
    params = details.get("rename_col_params") or {}
    old_name = params.get("column_name")
    new_name = repr(params.get("new_name", ""))
    if old_name is not None:
        return [f"df = df.rename(columns={{{repr(old_name)}: {new_name}}})"]
    col_idx = int(params.get("col_index", 0))
    return [f"df = df.rename(columns={{df.columns[{col_idx}]: {new_name}}})"]


def _emit_fill_empty(details: dict) -> list[str]:
    params = details.get("fill_empty_params") or {}
    col = repr(params.get("column", ""))
    strategy = params.get("strategy", "custom")
    custom_val = params.get("custom_value")

    if strategy == "custom":
        return [f"df[{col}] = df[{col}].fillna({repr(custom_val)})"]
    if strategy == "mean":
        return [f"df[{col}] = df[{col}].fillna(pd.to_numeric(df[{col}], errors='coerce').mean())"]
    if strategy == "median":
        return [f"df[{col}] = df[{col}].fillna(pd.to_numeric(df[{col}], errors='coerce').median())"]
    if strategy == "mode":
        return [
            f"_modes = df[{col}].dropna().mode()",
            f"if not _modes.empty: df[{col}] = df[{col}].fillna(_modes.iloc[0])",
        ]
    if strategy == "ffill":
        return [f"df[{col}] = df[{col}].ffill()"]
    if strategy == "bfill":
        return [f"df[{col}] = df[{col}].bfill()"]
    raise ValueError(f"Unsupported fill strategy for script export: {strategy!r}")


def _emit_drop_duplicate(details: dict) -> list[str]:
    params = details.get("drop_duplicate") or {}
    columns = params.get("columns")
    keep = params.get("keep", "first")
    if columns and columns != "All columns":
        subset = [c.strip() for c in str(columns).split(",") if c.strip()]
        return [f"df = df.drop_duplicates(subset={repr(subset)}, keep={repr(keep)}).reset_index(drop=True)"]
    return [f"df = df.drop_duplicates(keep={repr(keep)}).reset_index(drop=True)"]


def _emit_drop_na(details: dict) -> list[str]:
    params = details.get("drop_na_params") or {}
    columns = params.get("columns")
    if columns:
        return [f"df = df.dropna(subset={repr(list(columns))}).reset_index(drop=True)"]
    return ["df = df.dropna().reset_index(drop=True)"]


def _emit_trim_whitespace(details: dict) -> list[str]:
    params = details.get("trim_whitespace_params") or {}
    col = params.get("column", "All string columns")
    if col == "All string columns":
        return [
            "for _c in df.select_dtypes(include=['object', 'string']).columns:",
            "    df[_c] = df[_c].map(lambda x: x.strip() if isinstance(x, str) else x)",
        ]
    return [f"df[{repr(col)}] = df[{repr(col)}].map(lambda x: x.strip() if isinstance(x, str) else x)"]


def _emit_string_replace(details: dict) -> list[str]:
    params = details.get("string_replace_params") or {}
    col = repr(params.get("column", ""))
    find_val = repr(params.get("find_value", ""))
    repl_val = repr(params.get("replace_value", ""))
    return [f"df[{col}] = df[{col}].astype(str).str.replace({find_val}, {repl_val}, regex=False)"]


def _emit_standardize_case(details: dict) -> list[str]:
    params = details.get("standardize_case_params") or {}
    col = params.get("column", "")
    case_type = params.get("case_type", "lower")
    method_map = {"lower": "lower", "upper": "upper", "title": "title", "sentence": "capitalize"}
    py_method = method_map.get(case_type, "lower")
    if col == "All string columns":
        return [
            "for _c in df.select_dtypes(include=['object', 'string']).columns:",
            f"    df[_c] = df[_c].map(lambda x: x.{py_method}() if isinstance(x, str) else x)",
        ]
    return [f"df[{repr(col)}] = df[{repr(col)}].map(lambda x: x.{py_method}() if isinstance(x, str) else x)"]


def _emit_cast_data_type(details: dict) -> list[str]:
    params = details.get("cast_data_type_params") or {}
    col = repr(params.get("column", ""))
    target = params.get("target_type", "string")
    if target == "integer":
        return [f"df[{col}] = pd.to_numeric(df[{col}], errors='coerce').astype('Int64')"]
    if target == "float":
        return [f"df[{col}] = pd.to_numeric(df[{col}], errors='coerce').astype(float)"]
    if target == "datetime":
        return [f"df[{col}] = pd.to_datetime(df[{col}], errors='coerce')"]
    if target == "boolean":
        return [f"df[{col}] = df[{col}].astype('boolean')"]
    return [f"df[{col}] = df[{col}].astype(str)"]


def _emit_scale_numeric(details: dict) -> list[str]:
    params = details.get("scale_numeric_params") or {}
    col = repr(params.get("column", ""))
    target = repr(params.get("output_column") or params.get("column", ""))
    method = params.get("method", "minmax")
    tmin = float(params.get("target_min", 0.0))
    tmax = float(params.get("target_max", 1.0))

    lines = [f"_s = pd.to_numeric(df[{col}], errors='coerce').astype(float)"]
    if method == "minmax":
        lines.extend(
            [
                "_min, _max = _s.min(), _s.max()",
                "_span = _max - _min",
                f"df[{target}] = {tmin} if _span == 0 else ({tmin} + (_s - _min) / _span * ({tmax} - {tmin}))",
            ]
        )
    elif method in {"standard", "zscore"}:
        lines.extend(
            [
                "_std = _s.std(ddof=0)",
                f"df[{target}] = 0.0 if _std == 0 else (_s - _s.mean()) / _std",
            ]
        )
    elif method == "robust":
        lines.extend(
            [
                "_iqr = _s.quantile(0.75) - _s.quantile(0.25)",
                f"df[{target}] = 0.0 if _iqr == 0 else (_s - _s.median()) / _iqr",
            ]
        )
    elif method == "maxabs":
        lines.extend(
            [
                "_mabs = _s.abs().max()",
                f"df[{target}] = 0.0 if _mabs == 0 else _s / _mabs",
            ]
        )
    else:
        raise ValueError(f"Unsupported scaling method for script export: {method!r}")
    return lines


def _emit_clip_numeric(details: dict) -> list[str]:
    params = details.get("clip_numeric_params") or {}
    col = repr(params.get("column", ""))
    target = repr(params.get("output_column") or params.get("column", ""))
    lower = params.get("lower")
    upper = params.get("upper")
    return [f"df[{target}] = pd.to_numeric(df[{col}], errors='coerce').clip(lower={repr(lower)}, upper={repr(upper)})"]


_MATH_FUNC_MAP = {
    "log": "np.log",
    "log10": "np.log10",
    "log1p": "np.log1p",
    "exp": "np.exp",
    "sqrt": "np.sqrt",
}


def _emit_math_transform(details: dict) -> list[str]:
    params = details.get("math_transform_params") or {}
    col = repr(params.get("column", ""))
    target = repr(params.get("output_column") or params.get("column", ""))
    func = params.get("func", "log")
    if func == "abs":
        return [f"df[{target}] = pd.to_numeric(df[{col}], errors='coerce').abs()"]
    np_fn = _MATH_FUNC_MAP.get(func)
    if np_fn is None:
        raise ValueError(f"Unsupported math function for script export: {func!r}")
    return [f"df[{target}] = {np_fn}(pd.to_numeric(df[{col}], errors='coerce').astype(float))"]


def _emit_sample(details: dict) -> list[str]:
    params = details.get("sample_params") or {}
    size = int(params.get("sample_size", 10))
    seed = params.get("random_seed")
    return [f"df = df.sample(n=min({size}, len(df)), random_state={repr(seed)}).reset_index(drop=True)"]


_STEP_CODEGEN: dict[str, Callable[[dict], list[str]]] = {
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
    lines: list[str] = [
        "#!/usr/bin/env python3",
        f"# Standalone pandas pipeline script generated from DataLoom pipeline: {pipeline.name!r}",
        "",
        "import argparse",
        "import numpy as np",
        "import pandas as pd",
        "",
        "",
        "def run_pipeline(df: pd.DataFrame) -> pd.DataFrame:",
        '    """Apply all pipeline steps in order and return the transformed DataFrame."""',
        "    df = df.copy()",
    ]

    for idx, (action_type, action_details) in enumerate(steps, start=1):
        lines.append("")
        lines.append(f"    # Step {idx}: {action_type}")
        emitter = _STEP_CODEGEN.get(action_type)
        if emitter is None:
            raise ValueError(f"Unsupported operation for standalone script export: {action_type}")
        lines.extend(f"    {code_line}" for code_line in emitter(action_details))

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
