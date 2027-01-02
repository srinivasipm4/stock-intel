"""Pure, offline Stock_Intelligence score-contract helpers.

No Google Sheets client or write operation is used here. The only proposed
write boundary is blank E/F/G/J cells on an existing, uniquely keyed row.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from numbers import Real
from typing import Any, Mapping, Sequence

SCORE_WEIGHTS: dict[str, int] = {
    "Fundamental_Score": 20,
    "Growth_Score": 30,
    "Valuation_Score": 10,
    "Technical_Score": 15,
    "News_Sentiment_Score": 15,
    "Sector_Strength_Score": 10,
}

# These are the only candidate AI-populated input columns.
WRITABLE_SCORE_COLUMNS: dict[str, str] = {
    "Fundamental_Score": "E",
    "Growth_Score": "F",
    "Valuation_Score": "G",
    "Sector_Strength_Score": "J",
}

MIN_COMPONENT_COUNT = 4
MIN_WEIGHT_COVERAGE = 60


class StockIntelligenceContractError(ValueError):
    """Base error for invalid Stock_Intelligence data or row selection."""


class StockCodeNotFoundError(StockIntelligenceContractError):
    """The requested Stock_Code is not present; appending is not permitted."""


class DuplicateStockCodeError(StockIntelligenceContractError):
    """The requested Stock_Code is not unique; the writer must fail closed."""


class FormulaOwnedCellError(StockIntelligenceContractError):
    """A candidate input cell contains a formula and must not be overwritten."""


@dataclass(frozen=True)
class StockIntelligenceScorePatch:
    stock_code: str
    row_number: int
    updates: Mapping[str, float]
    skipped_existing: tuple[str, ...]
    missing_inputs: tuple[str, ...]


def _normalise_stock_code(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StockIntelligenceContractError("Stock_Code must be a nonblank string.")
    return value.strip().upper()


def _is_missing(value: Any) -> bool:
    return value is None or value == ""


def validate_score(value: Any, field_name: str) -> float:
    """Accept only finite numeric 0–100 values; booleans and numeric strings fail."""
    if isinstance(value, bool) or not isinstance(value, Real):
        raise StockIntelligenceContractError(
            f"{field_name} must be a numeric score between 0 and 100."
        )
    score = float(value)
    if not isfinite(score) or score < 0 or score > 100:
        raise StockIntelligenceContractError(
            f"{field_name} must be a finite score between 0 and 100."
        )
    return score


def calculate_overall_score(
    component_scores: Mapping[str, Any],
) -> float | str:
    """Calculate the approved weighted score or return 'Insufficient Data'.

    Missing components are excluded, never treated as zero. Eligibility
    requires at least four components and at least 60% of original weight.
    """
    unknown = set(component_scores) - set(SCORE_WEIGHTS)
    if unknown:
        raise StockIntelligenceContractError(
            f"Unknown score components: {', '.join(sorted(unknown))}"
        )

    available: dict[str, float] = {}
    for name, value in component_scores.items():
        if _is_missing(value):
            continue
        available[name] = validate_score(value, name)

    available_weight = sum(SCORE_WEIGHTS[name] for name in available)
    if (
        len(available) < MIN_COMPONENT_COUNT
        or available_weight < MIN_WEIGHT_COVERAGE
    ):
        return "Insufficient Data"

    weighted_total = sum(
        available[name] * SCORE_WEIGHTS[name] for name in available
    )
    return weighted_total / available_weight


def build_stock_intelligence_score_patch(
    stock_code: str,
    score_values: Mapping[str, Any],
    existing_rows: Sequence[Mapping[str, Any]],
) -> StockIntelligenceScorePatch:
    """Build a safe E/F/G/J-only patch for one existing Stock_Code row.

    Existing nonblank score cells are preserved (never overwritten). Missing
    model fields are omitted (never converted to zero or used to clear a cell).
    Rows are never appended. Duplicate or absent Stock_Code values fail closed.
    A target cell containing a formula is rejected even if its displayed value
    is blank.
    """
    code = _normalise_stock_code(stock_code)
    unknown = set(score_values) - set(WRITABLE_SCORE_COLUMNS)
    if unknown:
        raise StockIntelligenceContractError(
            f"Unknown writable score fields: {', '.join(sorted(unknown))}"
        )

    validated: dict[str, float] = {}
    missing_inputs: list[str] = []
    for field_name in WRITABLE_SCORE_COLUMNS:
        if field_name not in score_values or _is_missing(score_values[field_name]):
            missing_inputs.append(field_name)
        else:
            validated[field_name] = validate_score(score_values[field_name], field_name)

    matches: list[tuple[int, Mapping[str, Any]]] = []
    for index, row in enumerate(existing_rows, start=2):
        row_code = row.get("Stock_Code")
        if isinstance(row_code, str) and row_code.strip().upper() == code:
            row_number = row.get("_row_number", index)
            if isinstance(row_number, bool) or not isinstance(row_number, int) or row_number < 2:
                raise StockIntelligenceContractError(
                    "Existing row has an invalid sheet row number."
                )
            matches.append((row_number, row))

    if not matches:
        raise StockCodeNotFoundError(
            f"{code} is not present in Stock_Intelligence; appending is disabled."
        )
    if len(matches) != 1:
        raise DuplicateStockCodeError(
            f"{code} appears in {len(matches)} Stock_Intelligence rows; refusing to update."
        )

    row_number, existing = matches[0]
    formulas = existing.get("_formulas", {})
    if formulas is None:
        formulas = {}
    if not isinstance(formulas, Mapping):
        raise StockIntelligenceContractError("_formulas must be a mapping when supplied.")

    updates: dict[str, float] = {}
    skipped_existing: list[str] = []
    for field_name, score in validated.items():
        column = WRITABLE_SCORE_COLUMNS[field_name]
        formula = formulas.get(field_name, formulas.get(column, ""))
        if isinstance(formula, str) and formula.startswith("="):
            raise FormulaOwnedCellError(
                f"{field_name} ({column}{row_number}) contains a formula; refusing to overwrite."
            )
        existing_value = existing.get(field_name, existing.get(column, ""))
        if not _is_missing(existing_value):
            skipped_existing.append(field_name)
            continue
        updates[field_name] = score

    return StockIntelligenceScorePatch(
        stock_code=code,
        row_number=row_number,
        updates=updates,
        skipped_existing=tuple(sorted(skipped_existing)),
        missing_inputs=tuple(sorted(missing_inputs)),
    )
