"""Enums shared across the API: operations, filter conditions, fill strategies, aggregations, charts and reports."""

from enum import StrEnum


class FilterCondition(StrEnum):
    """Supported filter comparison operators."""

    EQ = "="
    NEQ = "!="
    GT = ">"
    LT = "<"
    GTE = ">="
    LTE = "<="
    CONTAINS = "contains"


class OperationType(StrEnum):
    """All supported transformation operation types."""

    filter = "filter"
    groupby = "groupby"
    sort = "sort"
    addRow = "addRow"
    delRow = "delRow"
    addCol = "addCol"
    delCol = "delCol"
    fillEmpty = "fillEmpty"
    dropDuplicate = "dropDuplicate"
    advQueryFilter = "advQueryFilter"
    pivotTables = "pivotTables"
    changeCellValue = "changeCellValue"
    renameCol = "renameCol"
    castDataType = "castDataType"
    trimWhitespace = "trimWhitespace"
    dropNa = "dropNa"
    melt = "melt"
    sample = "sample"
    stringReplace = "stringReplace"
    addFile = "addFile"
    addFormulaCol = "addFormulaCol"
    standardizeDates = "standardizeDates"
    standardizeCase = "standardizeCase"
    mergeDataset = "mergeDataset"
    handleOutliers = "handleOutliers"
    scaleNumeric = "scaleNumeric"
    clipNumeric = "clipNumeric"
    encodeCategorical = "encodeCategorical"
    mathTransform = "mathTransform"
    binNumeric = "binNumeric"
    textTransform = "textTransform"
    extractDatePart = "extractDatePart"


class DropDup(StrEnum):
    """Options for which duplicate rows to keep."""

    first = "first"
    last = "last"


class FillStrategy(StrEnum):
    """Supported strategies for filling empty cells."""

    custom = "custom"
    mean = "mean"
    median = "median"
    mode = "mode"
    ffill = "ffill"
    bfill = "bfill"


class AggFunc(StrEnum):
    """Supported aggregation functions for pivot tables."""

    sum = "sum"
    mean = "mean"
    median = "median"
    min = "min"
    max = "max"
    count = "count"


class ChartType(StrEnum):
    """Supported chart types. The frontend maps each to a renderer."""

    histogram = "histogram"
    bar = "bar"
    line = "line"
    area = "area"
    scatter = "scatter"
    pie = "pie"


class ReportSection(StrEnum):
    """The parts a Report can carry. The user chooses which ones to include.

    ``overview`` is always rendered; listing it is allowed so the request can
    name every section it wants explicitly.
    """

    overview = "overview"
    profiles = "profiles"
    quality = "quality"
    provenance = "provenance"


class DateComponent(StrEnum):
    """Supported datetime components for extractDatePart."""

    year = "year"
    month = "month"
    day = "day"
    day_of_week = "day_of_week"
    hour = "hour"
    quarter = "quarter"
