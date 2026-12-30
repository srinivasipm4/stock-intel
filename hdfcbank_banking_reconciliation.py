"""Bank-specific HDFC Bank XBRL statement reconciliation.

Only explicit, dimensionless INR facts from a verified consolidated filing are
used. Missing, duplicate, dimensioned, wrong-unit or wrong-issuer inputs fail
closed. No provider, Sheets, Telegram or live network access is performed.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation


EXPECTED_ENTITY = "500180"
EXPECTED_ENTITY_SCHEME = "http://www.sebi.gov.in/in-capmkt/ScripCode"
INR_UNIT = ["iso4217:INR"]
QUARTER_PERIOD = {"startdate": "2026-07-01", "enddate": "2026-09-30"}
HALF_YEAR_PERIOD = {"startdate": "2026-04-01", "enddate": "2026-09-30"}
BALANCE_SHEET_PERIOD = {"instant": "2026-09-30"}

ZERO_VALUE_INDICATORS = {
    "additionaltier1ratio",
    "cet1ratio",
    "grossnonperformingassets",
    "nonperformingassets",
    "percentageofgrossnpa",
    "percentageofnpa",
    "returnonassets",
}


def _decimal(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def _rounding_uncertainty(fact: dict) -> Decimal:
    """Half of the unit implied by XBRL decimals; INF means exact."""
    decimals = str(fact.get("decimals") or "").strip().upper()
    if decimals in {"", "INF"}:
        return Decimal("0")
    try:
        exponent = int(decimals)
    except ValueError:
        return Decimal("0")
    return Decimal("0.5") * (Decimal(10) ** (-exponent))


def _select_fact(facts: list[dict], concept: str, period: dict):
    matches = [
        fact for fact in facts
        if str(fact.get("concept") or "").casefold() == concept.casefold()
        and fact.get("period") == period
        and not fact.get("is_dimensioned")
        and not fact.get("dimensions")
    ]
    if len(matches) != 1:
        return None, (
            "missing_fact" if not matches else "duplicate_fact",
            f"Expected exactly one dimensionless {concept} fact for period {period}; found {len(matches)}."
        )

    fact = matches[0]
    if str(fact.get("entity") or "") != EXPECTED_ENTITY:
        return None, ("issuer_mismatch", f"{concept} does not belong to HDFC Bank ScripCode {EXPECTED_ENTITY}.")
    if str(fact.get("entity_scheme") or "") != EXPECTED_ENTITY_SCHEME:
        return None, ("issuer_scheme_mismatch", f"{concept} has an unexpected XBRL entity scheme.")
    if fact.get("unit") != INR_UNIT:
        return None, ("unit_mismatch", f"{concept} must be denominated in INR; found {fact.get('unit')!r}.")
    if fact.get("normalization_error"):
        return None, ("normalization_error", f"{concept} contains a parser normalization error.")
    value = _decimal(fact.get("normalized_value"))
    if value is None:
        return None, ("invalid_numeric_value", f"{concept} has no finite normalized numeric value.")
    return (fact, value), None


def _check_equation(
    facts: list[dict],
    *,
    name: str,
    period_label: str,
    period: dict,
    reported_concept: str,
    terms: list[tuple[str, int]],
    formula: str,
) -> dict:
    selected = {}
    issues = []
    required = [reported_concept, *(concept for concept, _sign in terms)]
    for concept in required:
        selected_result, issue = _select_fact(facts, concept, period)
        if issue:
            issues.append({"concept": concept, "code": issue[0], "message": issue[1]})
        else:
            selected[concept] = selected_result

    base = {
        "name": name,
        "period": period_label,
        "period_definition": period,
        "formula": formula,
    }
    if issues:
        return {**base, "status": "incomplete", "issues": issues}

    reported_fact, reported = selected[reported_concept]
    calculated = sum(
        (selected[concept][1] * Decimal(sign) for concept, sign in terms),
        Decimal("0"),
    )
    tolerance = _rounding_uncertainty(reported_fact) + sum(
        (_rounding_uncertainty(selected[concept][0]) for concept, _sign in terms),
        Decimal("0"),
    )
    difference = reported - calculated
    return {
        **base,
        "status": "passed" if abs(difference) <= tolerance else "failed",
        "reported_value_inr": str(reported),
        "calculated_value_inr": str(calculated),
        "difference_inr": str(difference),
        "rounding_tolerance_inr": str(tolerance),
        "reported_concept": reported_concept,
        "input_concepts": [concept for concept, _sign in terms],
        "source_contexts": {
            concept: selected[concept][0].get("context_ref", "")
            for concept in required
        },
    }


def reconcile_hdfcbank_facts(result: dict) -> dict:
    """Reconcile the filed Q2 FY2026-27 / H1 FY2026-27 bank statements."""
    facts = result.get("facts", []) if isinstance(result, dict) else []
    if not isinstance(facts, list) or not facts:
        return {"status": "incomplete", "check_count": 0, "checks": [], "reason": "No XBRL facts supplied."}

    checks = []
    periods = (
        ("Q2 FY2026-27", QUARTER_PERIOD),
        ("H1 FY2026-27", HALF_YEAR_PERIOD),
    )

    for period_label, period in periods:
        checks.extend([
            _check_equation(
                facts, name="interest_earned_equals_bank_interest_components",
                period_label=period_label, period=period,
                reported_concept="interestearned",
                terms=[
                    ("interestonbalanceswithreservebankofindiaandotherinterbankfunds", 1),
                    ("interestordiscountonadvancesorbills", 1),
                    ("revenueoninvestments", 1),
                    ("otherinterest", 1),
                ],
                formula="Interest earned = RBI/inter-bank interest + interest/discount on advances/bills + revenue on investments + other interest",
            ),
            _check_equation(
                facts, name="total_income_equals_interest_earned_plus_other_income",
                period_label=period_label, period=period,
                reported_concept="income",
                terms=[("interestearned", 1), ("otherincome", 1)],
                formula="Total income = Interest earned + Other income",
            ),
            _check_equation(
                facts, name="expenditure_before_provisions_equals_interest_and_operating_expenses",
                period_label=period_label, period=period,
                reported_concept="expenditureexcludingprovisionsandcontingencies",
                terms=[("interestexpended", 1), ("operatingexpenses", 1)],
                formula="Expenditure excluding provisions and contingencies = Interest expended + Operating expenses",
            ),
            _check_equation(
                facts, name="profit_before_tax_reconciles_to_income_less_expenses_and_provisions",
                period_label=period_label, period=period,
                reported_concept="profitlossfromordinaryactivitiesbeforetax",
                terms=[
                    ("income", 1),
                    ("expenditureexcludingprovisionsandcontingencies", -1),
                    ("provisionsotherthantaxandcontingencies", -1),
                    ("exceptionalitems", 1),
                ],
                formula="Profit before tax = Total income - expenditure before provisions - provisions other than tax and contingencies + exceptional items",
            ),
            _check_equation(
                facts, name="profit_after_tax_equals_profit_before_tax_less_tax",
                period_label=period_label, period=period,
                reported_concept="profitlossfortheperiod",
                terms=[
                    ("profitlossfromordinaryactivitiesbeforetax", 1),
                    ("taxexpense", -1),
                ],
                formula="Profit for the period = Profit before tax - Tax expense",
            ),
        ])

    checks.extend([
        _check_equation(
            facts, name="total_assets_equal_total_capital_and_liabilities",
            period_label="As at 30 Sep 2026", period=BALANCE_SHEET_PERIOD,
            reported_concept="assets",
            terms=[("capitalandliabilities", 1)],
            formula="Total assets = Total capital and liabilities",
        ),
        _check_equation(
            facts, name="total_assets_reconcile_to_bank_asset_components",
            period_label="As at 30 Sep 2026", period=BALANCE_SHEET_PERIOD,
            reported_concept="assets",
            terms=[
                ("advances", 1),
                ("cashandbalanceswithreservebankofindia", 1),
                ("balanceswithbanksandmoneyatcallandshortnotice", 1),
                ("investments", 1),
                ("fixedassets", 1),
                ("otherassets", 1),
            ],
            formula="Total assets = Advances + cash/RBI balances + bank balances/money at call + investments + fixed assets + other assets",
        ),
        _check_equation(
            facts, name="capital_and_liabilities_reconcile_to_bank_funding_components",
            period_label="As at 30 Sep 2026", period=BALANCE_SHEET_PERIOD,
            reported_concept="capitalandliabilities",
            terms=[
                ("capital", 1),
                ("reservesandsurplus", 1),
                ("deposits", 1),
                ("borrowings", 1),
                ("otherliabilitiesandprovisions", 1),
            ],
            formula="Capital and liabilities = Capital + reserves and surplus + deposits + borrowings + other liabilities and provisions",
        ),
        _check_equation(
            facts, name="cash_change_before_fx_equals_operating_investing_and_financing_cashflows",
            period_label="H1 FY2026-27", period=HALF_YEAR_PERIOD,
            reported_concept="increasedecreaseincashandcashequivalentsbeforeeffectofexchangeratechanges",
            terms=[
                ("cashflowsfromusedinoperatingactivities", 1),
                ("cashflowsfromusedininvestingactivities", 1),
                ("cashflowsfromusedinfinancingactivities", 1),
            ],
            formula="Cash change before FX = Operating cash flow + Investing cash flow + Financing cash flow",
        ),
        _check_equation(
            facts, name="cash_change_including_fx_equals_pre_fx_change_plus_fx_effect",
            period_label="H1 FY2026-27", period=HALF_YEAR_PERIOD,
            reported_concept="increasedecreaseincashandcashequivalents",
            terms=[
                ("increasedecreaseincashandcashequivalentsbeforeeffectofexchangeratechanges", 1),
                ("effectofexchangeratechangesoncashandcashequivalents", 1),
            ],
            formula="Cash change including FX = Cash change before FX + FX effect",
        ),
    ])

    statuses = [check["status"] for check in checks]
    if any(status == "failed" for status in statuses):
        overall = "failed"
    elif any(status != "passed" for status in statuses):
        overall = "incomplete"
    else:
        overall = "passed"

    zero_valued = []
    for fact in facts:
        concept = str(fact.get("concept") or "").casefold()
        if concept not in ZERO_VALUE_INDICATORS or fact.get("dimensions") or fact.get("is_dimensioned"):
            continue
        value = _decimal(fact.get("normalized_value"))
        if value == 0:
            zero_valued.append({
                "concept": concept,
                "period": fact.get("period", {}),
                "value": str(value),
                "unit": fact.get("unit", []),
                "interpretation": "reported_zero_not_used_as_a_validated_ratio_or_quality_metric",
            })

    return {
        "status": overall,
        "check_count": len(checks),
        "passed_count": sum(status == "passed" for status in statuses),
        "failed_count": sum(status == "failed" for status in statuses),
        "incomplete_count": sum(status == "incomplete" for status in statuses),
        "currency": "INR",
        "amount_scale": "native INR; no crore/lakh scaling applied",
        "checks": checks,
        "zero_valued_indicators_excluded_from_analysis": zero_valued,
        "provider_api_calls": 0,
        "sheets_accessed": False,
        "telegram_accessed": False,
    }
