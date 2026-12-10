"""Formula columns, with an exact-integer re-check so int64 results cannot silently overflow."""

import ast
import keyword
import numbers
import operator
import warnings

import pandas as pd

from app.services.transformation_service.common import TransformationError
from app.utils.logging import get_logger
from app.utils.security import prepare_formula_expression

logger = get_logger(__name__)


class _ExactIntTooLargeError(Exception):
    """Internal: an exact intermediate exceeded _EXACT_INT_BIT_CAP bits."""


# Largest exact integer the overflow re-check will materialise, in bits.
# int64 values are at most 63 bits, so legitimate intermediates stay far
# below this; anything above it cannot fit the result dtype anyway, and
# refusing to compute it keeps ``a ** 99999999`` from hanging the worker.
_EXACT_INT_BIT_CAP = 8192

_EXACT_BINOPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_EXACT_COMPARE_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _exact_int_min_max(value) -> tuple[int, int] | None:
    """(min, max) of the integer values in a scalar or Series, or None.

    Returns None when the value is not integral throughout (floats, strings,
    or mixed object columns): those paths cannot produce a giant int, so no
    size estimate applies to them.
    """
    if isinstance(value, bool):
        return (int(value), int(value))
    if isinstance(value, numbers.Integral):
        return (int(value), int(value))
    if isinstance(value, pd.Series):
        if len(value) == 0:
            return (0, 0)
        try:
            low = value.min()
            high = value.max()
        except TypeError:
            return None
        if isinstance(low, (bool, numbers.Integral)) and isinstance(high, (bool, numbers.Integral)):
            return (int(low), int(high))
        return None
    return None


def _check_pow_size(base, exponent) -> None:
    """Raise _ExactIntTooLargeError if ``base ** exponent`` would be huge.

    Estimated from the largest base magnitude and the largest non-negative
    exponent before anything is computed: a negative exponent can only
    produce a float (or 1), and a base of 0, 1, or -1 stays bounded, so
    those need no check.
    """
    base_range = _exact_int_min_max(base)
    exp_range = _exact_int_min_max(exponent)
    if base_range is None or exp_range is None or exp_range[1] <= 0:
        return
    max_base = max(abs(base_range[0]), abs(base_range[1]))
    if max_base <= 1:
        return
    if exp_range[1] * max(1, max_base.bit_length()) > _EXACT_INT_BIT_CAP:
        raise _ExactIntTooLargeError(f"{max_base} ** {exp_range[1]} exceeds the exact-evaluation cap")


def _eval_exact_node(node, namespace: dict[str, pd.Series]):
    """Evaluate one AST node of a validated formula with exact arithmetic.

    Only the node types the formula allowlist permits are implemented, so a
    node outside that set fails closed instead of executing. Column values
    are object-dtype Series holding Python ints, so arithmetic is exact;
    boolean logic follows pandas ``eval`` semantics (elementwise ``&``/``|``
    on Series, short-circuit ``and``/``or`` on scalars).
    """
    if isinstance(node, ast.Expression):
        return _eval_exact_node(node.body, namespace)
    if isinstance(node, ast.Constant):
        if not isinstance(node.value, int | float | str | bool):
            raise TransformationError(f"Formula contains unsupported literal: {type(node.value).__name__}")
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in namespace:
            raise NameError(f"Unknown name '{node.id}' in formula")
        return namespace[node.id]
    if isinstance(node, ast.BinOp):
        left = _eval_exact_node(node.left, namespace)
        right = _eval_exact_node(node.right, namespace)
        if isinstance(node.op, ast.Pow):
            _check_pow_size(left, right)
        try:
            return _EXACT_BINOPS[type(node.op)](left, right)
        except KeyError:
            raise TransformationError(f"Formula contains unsupported operator: {type(node.op).__name__}") from None
    if isinstance(node, ast.UnaryOp):
        value = _eval_exact_node(node.operand, namespace)
        if isinstance(node.op, ast.USub):
            return -value
        if isinstance(node.op, ast.UAdd):
            return +value
        if isinstance(node.op, ast.Not):
            return ~value if isinstance(value, pd.Series) else (not value)
        raise TransformationError(f"Formula contains unsupported operator: {type(node.op).__name__}")
    if isinstance(node, ast.BoolOp):
        values = [_eval_exact_node(child, namespace) for child in node.values]
        if any(isinstance(value, pd.Series) for value in values):
            result = values[0]
            for value in values[1:]:
                result = (result & value) if isinstance(node.op, ast.And) else (result | value)
            return result
        result = values[0]
        for value in values[1:]:
            result = (result and value) if isinstance(node.op, ast.And) else (result or value)
        return result
    if isinstance(node, ast.Compare):
        left = _eval_exact_node(node.left, namespace)
        result = None
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval_exact_node(comparator, namespace)
            try:
                compared = _EXACT_COMPARE_OPS[type(op)](left, right)
            except KeyError:
                raise TransformationError(f"Formula contains unsupported operator: {type(op).__name__}") from None
            result = compared if result is None else (result & compared)
            left = right
        return result
    raise TransformationError(f"Formula contains unsupported syntax: {type(node).__name__}")


def _evaluate_formula_exactly(df: pd.DataFrame, expr: str) -> pd.Series:
    """Re-evaluate an already-validated formula with exact integer arithmetic.

    Integer and boolean columns are converted to object dtype, which holds
    arbitrary-precision Python ints, so no intermediate result wraps or
    rounds. The frame is a shallow copy: columns are only replaced on the
    copy, never mutated, so the caller's data is untouched.

    ``DataFrame.eval`` handles most expressions on the converted frame. The
    few it refuses on object dtype (notably ``**``) fall back to a restricted
    AST walker over the same validated expression — never raw ``eval()``.
    The walker only implements the node types the formula allowlist permits,
    and it refuses powers whose result would exceed ``_EXACT_INT_BIT_CAP``
    bits before computing them, so ``a ** 99999999`` is rejected instead of
    materialising a gigantic int.
    """
    ref_df = df.copy(deep=False)
    for col in ref_df.columns:
        if pd.api.types.is_integer_dtype(ref_df[col].dtype) or pd.api.types.is_bool_dtype(ref_df[col].dtype):
            ref_df[col] = ref_df[col].astype(object)
    try:
        return ref_df.eval(expr, local_dict={"__builtins__": {}})
    except TypeError:
        # pandas' expression parser refuses a few operators (notably **)
        # on object dtype even though the arithmetic itself is well-defined
        # for Python ints. Evaluate the same validated expression directly
        # over the converted columns instead: non-identifier column names
        # appear backtick-wrapped in the validated string, so swap each for
        # a generated placeholder bound to that column.
        namespace: dict[str, pd.Series] = {}
        rewritten = expr
        for position, col in enumerate(ref_df.columns):
            if f"`{col}`" in rewritten:
                placeholder = f"_exact_ref_col_{position}"
                rewritten = rewritten.replace(f"`{col}`", placeholder)
                namespace[placeholder] = ref_df[col]
            elif isinstance(col, str) and col.isidentifier() and not keyword.iskeyword(col):
                namespace[col] = ref_df[col]
        tree = ast.parse(rewritten, mode="eval")
        try:
            return _eval_exact_node(tree.body, namespace)
        except _ExactIntTooLargeError:
            raise TransformationError("Formula result overflows the 64-bit integer range") from None


def _reject_formula_int_overflow(df: pd.DataFrame, expr: str, result: pd.Series) -> None:
    """Reject a formula whose integer result silently wrapped past its range.

    pandas evaluates integer arithmetic in fixed-width dtypes, so
    ``a ** 1000`` wraps modulo 2**64 instead of erroring. Re-evaluate the
    same expression exactly (see ``_evaluate_formula_exactly``) and reject
    when an exact value disagrees with the computed one: disagreement means
    the true result does not fit the result dtype, so the computed value
    wrapped. Exact comparison also keeps large in-range formulas working —
    subtracting two epoch-nanosecond timestamps (~1.7e18, above the 2**53
    float64 precision limit) is checked exactly instead of against a
    rounded float reference. Only integer-dtype results are checked; float,
    boolean and object results cannot wrap this way. If the exact
    re-evaluation cannot run, the original result is left untouched, with a
    warning logged, rather than breaking a formula that works today.
    """
    if not isinstance(result, pd.Series):
        return
    if not pd.api.types.is_integer_dtype(result.dtype):
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ref = _evaluate_formula_exactly(df, expr)
    except TransformationError:
        # The re-check itself concluded the result overflows (e.g. the
        # exact-evaluation cap refused a giant power): that is a verdict,
        # not a failure to check, so it must reach the caller as a 400.
        raise
    except Exception:
        logger.warning("Could not re-check a formula result for integer overflow; leaving it unchecked")
        return
    if not isinstance(ref, pd.Series):
        return
    ref_vals = ref.to_numpy(dtype=object)
    int_vals = result.to_numpy(dtype=object)
    ref_na = pd.isna(ref_vals)
    int_na = pd.isna(int_vals)
    both_present = ~ref_na & ~int_na
    mismatched = bool((ref_na != int_na).any()) or bool((ref_vals[both_present] != int_vals[both_present]).any())
    if mismatched:
        raise TransformationError("Formula result overflows the 64-bit integer range")


def add_formula_column(
    df: pd.DataFrame, column_name: str, expression: str, *, validate_new_input: bool = True
) -> pd.DataFrame:
    """Add a computed column evaluated from a sandboxed formula expression.

    The expression is validated against an AST allowlist (arithmetic,
    comparisons, boolean logic, column references, and literals only) before
    being evaluated with ``DataFrame.eval`` — never raw ``eval()``. The
    integer-overflow re-check uses the same validated expression through a
    restricted AST walker, also without ``eval()``.

    Args:
        df: Source DataFrame.
        column_name: Name for the new computed column.
        expression: Formula referencing existing columns, e.g. ``price * quantity``.
        validate_new_input: Reject a complex result. Replay of an
            already-recorded step passes ``False`` so a history saved before
            the check existed still restores as recorded.

    Returns:
        DataFrame with the computed column appended.

    Raises:
        TransformationError: If the target name is blank, already exists, the
            formula cannot be evaluated against the dataset, its integer
            result overflows the 64-bit range, or its result is a complex
            number, which cannot be stored.
        HTTPException: If the formula fails validation — empty, dangerous,
            unparseable, or referencing an unknown column.
    """
    column_name = column_name.strip()
    if not column_name:
        raise TransformationError("New column name must not be empty")
    if column_name in df.columns:
        raise TransformationError(f"Column '{column_name}' already exists")

    # The validator returns the exact string to evaluate, with quotes
    # normalized and non-identifier column names backtick-wrapped, so the
    # string that passes the AST allowlist is the string that runs.
    expr = prepare_formula_expression(expression, list(df.columns))

    df = df.copy()
    try:
        result = df.eval(expr, local_dict={"__builtins__": {}})
    except Exception as e:
        reason = str(e).splitlines()[0][:200] if str(e) else type(e).__name__
        raise TransformationError(f"Formula could not be evaluated: {reason}") from e

    if isinstance(result, pd.DataFrame):
        raise TransformationError("Formula must produce a single column of values")

    # A complex result has no storable form: the working copy is CSV, so the
    # values come back as their string form on reload and the numeric result
    # is silently destroyed. Reject it, mirroring math_transform refusing
    # sqrt of negatives rather than producing an unusable column.
    if validate_new_input:
        if isinstance(result, pd.Series):
            if pd.api.types.is_complex_dtype(result.dtype):
                raise TransformationError("Formula result is a complex number, which cannot be stored")
        elif isinstance(result, complex):
            raise TransformationError("Formula result is a complex number, which cannot be stored")

    _reject_formula_int_overflow(df, expr, result)

    df[column_name] = result
    return df
