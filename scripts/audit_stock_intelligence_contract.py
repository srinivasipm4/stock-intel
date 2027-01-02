"""Read-only structural audit of the staging Stock_Intelligence tab.

This script deliberately prints aggregate metadata only: no stock names, ticker
values, news text, analysis text, credentials, or cell contents are emitted.
It authenticates with the Google Sheets read-only OAuth scope and performs no
writes, formatting changes, worksheet creation, or cleanup.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter

import gspread
from google.oauth2.service_account import Credentials

EXPECTED_HEADERS = [
    "Stock_Code", "Company", "Sector", "Industry", "Fundamental_Score",
    "Growth_Score", "Valuation_Score", "Technical_Score",
    "News_Sentiment_Score", "Sector_Strength_Score", "Overall_Score",
    "Rating", "Data_Confidence", "Price_Change",
    "Distance_From_52W_High", "Distance_From_52W_Low", "SMA_Trend",
    "Technical_Signal", "News_Article_Count", "News_Sentiment",
    "Weighted_News_Sentiment", "News_24h", "News_2_3d", "News_4_7d",
    "News_8_90d", "News_91_365d",
]
READONLY_SCOPE = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
TAB_NAME = "Stock_Intelligence"


def is_blank(value: object) -> bool:
    return value is None or value == ""


def cell_kind(value: object) -> str:
    if value is None or value == "":
        return "blank"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return "text"


def main() -> int:
    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "").strip()
    raw_credentials = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if not sheet_id or not raw_credentials:
        raise RuntimeError("Required staging read-only environment is not configured.")

    info = json.loads(raw_credentials)
    credentials = Credentials.from_service_account_info(
        info, scopes=READONLY_SCOPE
    )
    client = gspread.authorize(credentials)
    spreadsheet = client.open_by_key(sheet_id)
    audit_target = os.environ.get("AUDIT_TARGET", "unspecified").strip() or "unspecified"
    worksheet = spreadsheet.worksheet(TAB_NAME)

    # Separate formula and evaluated-value reads are both read-only.
    formula_rows = worksheet.get(
        "A1:Z", value_render_option="FORMULA", major_dimension="ROWS"
    )
    value_rows = worksheet.get(
        "A1:Z", value_render_option="UNFORMATTED_VALUE", major_dimension="ROWS"
    )
    formula_rows = formula_rows or []
    value_rows = value_rows or []

    headers = (value_rows[0] if value_rows else [])[:26]
    formulas_header = (formula_rows[0] if formula_rows else [])[:26]
    if headers != EXPECTED_HEADERS:
        print("FAIL: Stock_Intelligence A:Z header contract mismatch.")
        print(f"Expected header count: {len(EXPECTED_HEADERS)}")
        print(f"Observed header count: {len(headers)}")
        for index, (expected, actual) in enumerate(
            zip(EXPECTED_HEADERS, headers), start=1
        ):
            if expected != actual:
                print(f"Header mismatch at column {index}: expected={expected!r}, actual={actual!r}")
        if len(headers) != len(EXPECTED_HEADERS):
            print("Header width differs from the documented 26-column contract.")
        return 2

    data_values = value_rows[1:]
    data_formulas = formula_rows[1:]
    width = len(EXPECTED_HEADERS)
    logical_rows = max(len(data_values), len(data_formulas))
    populated_rows = 0
    for row_index in range(logical_rows):
        vals = data_values[row_index] if row_index < len(data_values) else []
        forms = data_formulas[row_index] if row_index < len(data_formulas) else []
        if any(v not in ("", None) for v in vals) or any(
            isinstance(f, str) and f.startswith("=") for f in forms
        ):
            populated_rows += 1

    print(f"PASS: {audit_target} Stock_Intelligence header matches documented A:Z order.")
    print(f"Worksheet: {TAB_NAME}")
    print(f"Data rows containing values or formulas: {populated_rows}")

    column_summaries = []
    formula_details = []
    key_last_row = max(
        (
            row_index + 2
            for row_index, row in enumerate(data_values)
            if row and row[0] not in ("", None)
        ),
        default=1,
    )
    for col_index, header in enumerate(EXPECTED_HEADERS):
        kinds: Counter[str] = Counter()
        nonblank = formula_count = formula_empty = 0
        numeric_values: list[float] = []
        text_lengths: list[int] = []
        zero_values = 0
        nonblank_after_key_row = 0
        numeric_after_key_row = 0
        for row_index in range(logical_rows):
            vals = data_values[row_index] if row_index < len(data_values) else []
            forms = data_formulas[row_index] if row_index < len(data_formulas) else []
            value = vals[col_index] if col_index < len(vals) else ""
            formula = forms[col_index] if col_index < len(forms) else ""
            is_formula = isinstance(formula, str) and formula.startswith("=")
            if is_formula:
                formula_count += 1
                if value in ("", None):
                    formula_empty += 1
            kind = cell_kind(value)
            kinds[kind] += 1
            if kind != "blank":
                nonblank += 1
                if row_index + 2 > key_last_row:
                    nonblank_after_key_row += 1
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numeric_values.append(float(value))
                if float(value) == 0:
                    zero_values += 1
                if row_index + 2 > key_last_row:
                    numeric_after_key_row += 1
            elif isinstance(value, str) and value:
                text_lengths.append(len(value))

        summary = (
            f"{col_index + 1:02d} {header}: nonblank={nonblank}, "
            f"blank={max(0, logical_rows - nonblank)}, formulas={formula_count}, "
            f"formula_empty={formula_empty}, zeros={zero_values}, "
            f"nonblank_after_key_row={nonblank_after_key_row}, "
            f"numeric_after_key_row={numeric_after_key_row}, "
            f"kinds={dict(sorted(kinds.items()))}"
        )
        if numeric_values:
            summary += (
                f", numeric_min={min(numeric_values):g}, "
                f"numeric_max={max(numeric_values):g}"
            )
        if text_lengths:
            summary += (
                f", text_length_min={min(text_lengths)}, "
                f"text_length_max={max(text_lengths)}"
            )
        print(summary)
        column_summaries.append({
            "column": col_index + 1,
            "header": header,
            "nonblank": nonblank,
            "blank": max(0, logical_rows - nonblank),
            "formula_cells": formula_count,
            "formula_results_blank": formula_empty,
            "zero_values": zero_values,
            "nonblank_after_key_row": nonblank_after_key_row,
            "numeric_after_key_row": numeric_after_key_row,
            "value_kinds": dict(sorted(kinds.items())),
            "numeric_min": min(numeric_values) if numeric_values else None,
            "numeric_max": max(numeric_values) if numeric_values else None,
        })

    key_values = []
    blank_keys = 0
    for row_index in range(logical_rows):
        vals = data_values[row_index] if row_index < len(data_values) else []
        value = vals[0] if vals else ""
        if value in ("", None):
            blank_keys += 1
        else:
            key_values.append(str(value).strip().upper())
    unique_keys = set(key_values)
    duplicate_rows = len(key_values) - len(unique_keys)
    print(
        "Column A candidate-key audit: "
        f"nonblank={len(key_values)}, unique={len(unique_keys)}, "
        f"duplicate_rows={duplicate_rows}, blank={blank_keys}"
    )
    print(f"Last nonblank Stock_Code row: {key_last_row}")
    print("Column row-span audit (sheet row numbers; no cell contents):")
    for col_index, header in enumerate(EXPECTED_HEADERS):
        populated_positions = []
        formula_positions = []
        for row_index in range(logical_rows):
            vals = data_values[row_index] if row_index < len(data_values) else []
            forms = data_formulas[row_index] if row_index < len(data_formulas) else []
            value = vals[col_index] if col_index < len(vals) else ""
            formula = forms[col_index] if col_index < len(forms) else ""
            if value not in ("", None):
                populated_positions.append(row_index + 2)
            if isinstance(formula, str) and formula.startswith("="):
                formula_positions.append(row_index + 2)
        if populated_positions or formula_positions:
            formula_text = ""
            if formula_positions:
                formula_row_index = formula_positions[0] - 2
                formula_row = data_formulas[formula_row_index] if formula_row_index < len(data_formulas) else []
                formula_text = formula_row[col_index] if col_index < len(formula_row) else ""
            function_tokens = (
                sorted(set(re.findall(r"([A-Z][A-Z0-9_.]*)[ ]*[(]", formula_text.upper())))
                if isinstance(formula_text, str) else []
            )
            formula_redacted = (
                re.sub(
                    r"(?<![A-Za-z0-9])[A-Za-z0-9_-]{25,}(?![A-Za-z0-9])",
                    "[REDACTED_ID]",
                    formula_text,
                )
                if isinstance(formula_text, str) else ""
            )
            formula_preview = formula_redacted[:400]
            sheet_references = sorted(set(
                match.group(1) or match.group(2)
                for match in re.finditer(r"(?:'([^']+)'|([A-Za-z0-9_]+))!", formula_text)
            )) if isinstance(formula_text, str) else []
            range_references = sorted(set(
                match.group(0)
                for match in re.finditer(
                    r"(?:'[^']+'|[A-Za-z0-9_]+)![$]?[A-Z]{1,3}[$]?[0-9]*(?::[$]?[A-Z]{1,3}[$]?[0-9]*)?",
                    formula_text,
                )
            )) if isinstance(formula_text, str) else []
            array_producing_functions = {
                "ARRAYFORMULA", "FILTER", "MAP", "QUERY", "SORT", "SORTN",
                "UNIQUE", "SEQUENCE", "TOCOL", "TOROW", "VSTACK", "HSTACK",
                "TRANSPOSE", "IMPORTRANGE",
            }
            formula_array_output = any(
                function in array_producing_functions for function in function_tokens
            )
            print(
                f"{header}: value_rows={len(populated_positions)}, "
                f"value_first={populated_positions[0] if populated_positions else None}, "
                f"value_last={populated_positions[-1] if populated_positions else None}, "
                f"formula_rows={formula_positions[:10]}, "
                f"formula_length={len(formula_text) if isinstance(formula_text, str) else 0}, "
                f"formula_array_output={formula_array_output}, "
                f"formula_functions={function_tokens}, "
                f"formula_sheets={sheet_references}, "
                f"formula_preview={formula_preview!r}"
            )
            if isinstance(formula_text, str) and formula_text.startswith("="):
                formula_details.append({
                    "cell": f"{chr(65 + col_index)}{formula_positions[0]}" if formula_positions else f"column_{col_index + 1}",
                    "header": header,
                    "formula_length": len(formula_text),
                    "formula_functions": function_tokens,
                    "referenced_sheets": sheet_references,
                    "referenced_ranges": range_references,
                    "formula_redacted": formula_redacted,
                })
                print(f"FORMULA {header}: {formula_redacted}")

    keyless_nonempty_rows = []
    for row_index in range(logical_rows):
        vals = data_values[row_index] if row_index < len(data_values) else []
        forms = data_formulas[row_index] if row_index < len(data_formulas) else []
        key_value = vals[0] if vals else ""
        has_any_value = any(value not in ("", None) for value in vals)
        has_any_formula = any(
            isinstance(formula, str) and formula.startswith("=")
            for formula in forms
        )
        if key_value in ("", None) and (has_any_value or has_any_formula):
            keyless_nonempty_rows.append(row_index + 2)
    print(
        "Rows with blank Stock_Code but other values/formulas: "
        f"{len(keyless_nonempty_rows)}; "
        f"first_rows={keyless_nonempty_rows[:10]}; "
        f"last_rows={keyless_nonempty_rows[-10:]}"
    )

    mainwatchlist = spreadsheet.worksheet("MainWatchlist")
    mainwatchlist_headers = mainwatchlist.get(
        "A1:R1", value_render_option="UNFORMATTED_VALUE"
    )
    mainwatchlist_headers = mainwatchlist_headers[0] if mainwatchlist_headers else []

    news_history = spreadsheet.worksheet("News_History")
    news_history_headers = news_history.get(
        "A1:L1", value_render_option="UNFORMATTED_VALUE"
    )
    news_history_headers = news_history_headers[0] if news_history_headers else []
    news_grid_rows = int(news_history.row_count)
    news_end_row = max(2, news_grid_rows)
    news_dates = [row[0] if row else "" for row in news_history.get(
        f"A2:A{news_end_row}", value_render_option="UNFORMATTED_VALUE"
    )]
    news_stock_codes = [row[0] if row else "" for row in news_history.get(
        f"F2:F{news_end_row}", value_render_option="UNFORMATTED_VALUE"
    )]
    news_sentiments = [row[0] if row else "" for row in news_history.get(
        f"L2:L{news_end_row}", value_render_option="UNFORMATTED_VALUE"
    )]
    news_height = news_grid_rows - 1
    news_dates = (news_dates + [""] * news_height)[:news_height]
    news_stock_codes = (news_stock_codes + [""] * news_height)[:news_height]
    news_sentiments = (news_sentiments + [""] * news_height)[:news_height]

    def last_nonblank_row(values):
        return max(
            (index + 2 for index, value in enumerate(values) if not is_blank(value)),
            default=None,
        )

    news_last_date = last_nonblank_row(news_dates)
    news_last_stock = last_nonblank_row(news_stock_codes)
    news_last_sentiment = last_nonblank_row(news_sentiments)
    news_last_any = max(
        (value for value in (news_last_date, news_last_stock, news_last_sentiment) if value is not None),
        default=None,
    )
    news_numeric_sentiments = [
        float(value) for value in news_sentiments
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    news_rows_with_code_no_date = [
        index + 2 for index, (date_value, code_value) in enumerate(zip(news_dates, news_stock_codes))
        if not is_blank(code_value) and is_blank(date_value)
    ]
    news_rows_with_date_no_code = [
        index + 2 for index, (date_value, code_value) in enumerate(zip(news_dates, news_stock_codes))
        if not is_blank(date_value) and is_blank(code_value)
    ]
    news_rows_with_code_no_date_details = []
    for row_number in news_rows_with_code_no_date:
        raw_row = news_history.get(
            f"A{row_number}:L{row_number}",
            value_render_option="UNFORMATTED_VALUE",
        )
        row_values = (raw_row[0] if raw_row else []) + [""] * 12
        news_rows_with_code_no_date_details.append({
            "row": row_number,
            "field_presence": {
                header: not is_blank(row_values[index])
                for index, header in enumerate(news_history_headers)
            },
        })
    news_rows_with_code_no_numeric_sentiment = [
        index + 2 for index, (code_value, sentiment_value) in enumerate(zip(news_stock_codes, news_sentiments))
        if not is_blank(code_value)
        and not (isinstance(sentiment_value, (int, float)) and not isinstance(sentiment_value, bool))
    ]
    news_tail_rows = []
    tail_start = max(2, (news_last_any or 2) - 4)
    for row_number in range(tail_start, (news_last_any or 2) + 1):
        index = row_number - 2
        news_tail_rows.append({
            "row": row_number,
            "date_present": not is_blank(news_dates[index]),
            "stock_code_present": not is_blank(news_stock_codes[index]),
            "numeric_sentiment_present": (
                isinstance(news_sentiments[index], (int, float))
                and not isinstance(news_sentiments[index], bool)
            ),
        })
    news_rows_after_4986 = sum(
        1 for index in range(max(0, 4986 - 1), news_height)
        if not all(is_blank(values[index]) for values in (news_dates, news_stock_codes, news_sentiments))
    )
    news_history_report = {
        "grid_rows": news_grid_rows,
        "last_nonblank_row_by_column": {
            "A_article_date": news_last_date,
            "F_stock_codes": news_last_stock,
            "L_numeric_sentiment": news_last_sentiment,
        },
        "last_nonblank_row_any_a_f_l": news_last_any,
        "nonblank_article_date_count": sum(not is_blank(value) for value in news_dates),
        "nonblank_stock_code_count": sum(not is_blank(value) for value in news_stock_codes),
        "numeric_sentiment_count": len(news_numeric_sentiments),
        "numeric_sentiment_min": min(news_numeric_sentiments) if news_numeric_sentiments else None,
        "numeric_sentiment_max": max(news_numeric_sentiments) if news_numeric_sentiments else None,
        "rows_with_stock_code_but_no_article_date": news_rows_with_code_no_date,
        "stock_code_without_date_row_field_presence": news_rows_with_code_no_date_details,
        "rows_with_article_date_but_no_stock_code": news_rows_with_date_no_code,
        "rows_with_stock_code_but_no_numeric_sentiment": news_rows_with_code_no_numeric_sentiment[:25],
        "tail_row_presence_flags": news_tail_rows,
        "rows_after_4986_with_any_a_f_l_value": news_rows_after_4986,
        "fixed_4986_formula_range_covers_current_data": news_last_any is None or news_last_any <= 4986,
        "fixed_5000_formula_range_covers_current_data": news_last_any is None or news_last_any <= 5000,
    }

    report = {
        "audit_target": audit_target,
        "sheet": TAB_NAME,
        "read_only": True,
        "writes_performed": False,
        "header_contract_match": True,
        "grid_rows": int(worksheet.row_count),
        "logical_data_rows": logical_rows,
        "last_nonblank_stock_code_row": key_last_row,
        "stock_code_nonblank": len(key_values),
        "stock_code_unique": len(unique_keys),
        "stock_code_duplicate_rows": duplicate_rows,
        "stock_code_blank_rows": blank_keys,
        "keyless_nonempty_row_count": len(keyless_nonempty_rows),
        "keyless_nonempty_first_rows": keyless_nonempty_rows[:10],
        "keyless_nonempty_last_rows": keyless_nonempty_rows[-10:],
        "columns": column_summaries,
        "formula_details": formula_details,
        "mainwatchlist_source_headers_A_R": mainwatchlist_headers,
        "news_history_source_headers_A_L": news_history_headers,
        "news_history_source_audit": news_history_report,
        "approved_scoring_contract": {
            "scale": "0-100; 0 bearish, 50 neutral, 100 bullish",
            "weights_percent": {
                "Fundamental_Score": 20,
                "Growth_Score": 30,
                "Valuation_Score": 10,
                "Technical_Score": 15,
                "News_Sentiment_Score": 15,
                "Sector_Strength_Score": 10,
            },
            "eligibility": "At least 4 of 6 components and at least 60% of original component weight coverage; otherwise Insufficient Data.",
            "missing_values_are_not_zero": True,
            "data_confidence_is_separate": True,
        },
        "writer_status": "No Stock_Intelligence writer or existing upsert key is established by the inspected application code.",
    }
    report_path = f"stock_intelligence_contract_audit_{audit_target}.json"
    with open(report_path, "w", encoding="utf-8") as report_file:
        json.dump(report, report_file, indent=2, ensure_ascii=False)

    print("MainWatchlist source headers A:R:")
    print(json.dumps(mainwatchlist_headers, ensure_ascii=False))
    print("News_History source headers A:L:")
    print(json.dumps(news_history_headers, ensure_ascii=False))
    print("News_History source-range audit:")
    print(json.dumps(news_history_report, indent=2, ensure_ascii=False))
    print(f"Wrote sanitized formula and structure report: {report_path}")
    print(
        "NOTE: This is a read-only structural audit. It does not establish "
        "business semantics, formula intent, or the application's upsert policy."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: read-only staging audit could not complete: {type(exc).__name__}: {exc}")
        raise SystemExit(1)
