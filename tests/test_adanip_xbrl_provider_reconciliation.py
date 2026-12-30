import unittest

from adanip_xbrl_provider_reconciliation import (
    EXPECTED_COMPANY,
    EXPECTED_RAW_URL if False else EXPECTED_SYMBOL,
    reconcile_provider_sample,
    run_probe,
)


RAW_URL = (
    "https://nsearchives.nseindia.in/corporate/xbrl/"
    "INTEGRATED_FILING_INDAS_TEST_ADANIPORTS_WEB.xml"
)


def _adani_xml(*, entity_id="532921", period_end="2026-09-30"):
    return (
        b'<?xml version="1.0"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" '
        b'xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<link:schemaRef xlink:href="in-capmkt-ent-2026-01-31.xsd"/>'
        b'<xbrli:context id="Q2"><xbrli:entity>'
        + (
            '<xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">'
            + entity_id
            + '</xbrli:identifier>'
        ).encode()
        + b'</xbrli:entity><xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate>'
        + f'<xbrli:endDate>{period_end}</xbrli:endDate>'.encode()
        + b'</xbrli:period></xbrli:context>'
        b'<xbrli:context id="I"><xbrli:entity>'
        b'<xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">'
        + entity_id.encode()
        + b'</xbrli:identifier></xbrli:entity>'
        + f'<xbrli:period><xbrli:instant>{period_end}</xbrli:instant></xbrli:period></xbrli:context>'.encode()
        + b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<in-capmkt:Symbol contextRef="Q2">ADANIPORTS</in-capmkt:Symbol>'
        b'<in-capmkt:ISIN contextRef="Q2">INE742F01042</in-capmkt:ISIN>'
        b'<in-capmkt:NameOfTheCompany contextRef="Q2">ADANI PORTS AND SPECIAL ECONOMIC ZONE LIMITED</in-capmkt:NameOfTheCompany>'
        b'<in-capmkt:NatureOfReportStandaloneConsolidated contextRef="Q2">Consolidated</in-capmkt:NatureOfReportStandaloneConsolidated>'
        b'<in-capmkt:RevenueFromOperations contextRef="Q2" unitRef="INR" decimals="-7">113404000000</in-capmkt:RevenueFromOperations>'
        b'<in-capmkt:FinanceCosts contextRef="Q2" unitRef="INR" decimals="-7">10060500000</in-capmkt:FinanceCosts>'
        b'<in-capmkt:DepreciationDepletionAndAmortisationExpense contextRef="Q2" unitRef="INR" decimals="-7">17129600000</in-capmkt:DepreciationDepletionAndAmortisationExpense>'
        b'<in-capmkt:ProfitBeforeTax contextRef="Q2" unitRef="INR" decimals="-7">43262500000</in-capmkt:ProfitBeforeTax>'
        b'<in-capmkt:ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod contextRef="Q2" unitRef="INR" decimals="-7">1395100000</in-capmkt:ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod>'
        b'<in-capmkt:ProfitLossForPeriod contextRef="Q2" unitRef="INR" decimals="-7">36824400000</in-capmkt:ProfitLossForPeriod>'
        b'<in-capmkt:TotalAssets contextRef="I" unitRef="INR" decimals="-7">1969205200000</in-capmkt:TotalAssets>'
        b'<in-capmkt:TotalLiabilities contextRef="I" unitRef="INR" decimals="-7">915988700000</in-capmkt:TotalLiabilities>'
        b'<in-capmkt:CashAndCashEquivalents contextRef="I" unitRef="INR" decimals="-7">50744500000</in-capmkt:CashAndCashEquivalents>'
        b'<in-capmkt:BorrowingsCurrent contextRef="I" unitRef="INR" decimals="-7">142503000000</in-capmkt:BorrowingsCurrent>'
        b'<in-capmkt:BorrowingsNoncurrent contextRef="I" unitRef="INR" decimals="-7">434662100000</in-capmkt:BorrowingsNoncurrent>'
        b'</xbrli:xbrl>'
    )


class _Response:
    def __init__(self, status_code, content=b"", json_payload=None, headers=None):
        self.status_code = status_code
        self.content = content
        self._json_payload = json_payload
        self.headers = headers or {"Content-Type": "application/xml"}

    def json(self):
        if self._json_payload is None:
            raise ValueError("No JSON payload")
        return self._json_payload


class _Session:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        if not self.responses:
            raise AssertionError("Unexpected extra request")
        return self.responses.pop(0)


def _index_response(url=RAW_URL, extras=None):
    record = {
        "symbol": "ADANIPORTS",
        "cmName": EXPECTED_COMPANY,
        "qe_Date": "30-Sep-2026",
        "consolidated": "true",
        "xbrl": url,
    }
    return _Response(
        200,
        json_payload={"data": [record, *(extras or [])]},
        headers={"Content-Type": "application/json"},
    )


class AdaniXbrlProviderReconciliationTests(unittest.TestCase):
    def test_reconciles_saved_provider_sample_with_xbrl_and_preserves_scale_boundaries(self):
        report = reconcile_provider_sample(__import__(
            "financial_facts"
        ).extract_xbrl_facts(_adani_xml()))
        self.assertEqual(report["status"], "passed", report)
        self.assertTrue(report["required_checks_pass"])
        self.assertEqual(report["required_comparison_count"], 12)
        self.assertEqual(report["comparison_count"], 14)
        self.assertEqual(report["disagreement_count"], 0)
        self.assertEqual(
            report["provider_unit_provenance"]["fincrux_quarterly_results"]["status"],
            "INFERRED_BY_CROSS_PROVIDER",
        )
        self.assertEqual(
            report["provider_unit_provenance"]["fincrux_balance_sheet"],
            "UNKNOWN_OR_UNSUPPORTED; no quarterly scale carry-over.",
        )
        self.assertTrue(any(
            row["status"] == "NOT_COMPARABLE_SECTION_SCALE_UNVERIFIED"
            for row in report["comparisons"]
        ))
        self.assertTrue(any(
            row["status"] == "NOT_COMPARABLE_CADENCE"
            for row in report["comparisons"]
        ))

    def test_live_probe_uses_one_index_and_one_raw_xml_request_without_redirects(self):
        session = _Session(
            _index_response(),
            _Response(200, content=_adani_xml()),
        )
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(all(call["allow_redirects"] is False for call in session.calls))
        self.assertEqual(report["metadata_status"], "passed", report)
        self.assertEqual(report["transport_status"], "passed")
        self.assertEqual(report["parser_status"], "passed")
        self.assertEqual(report["issuer_and_period_status"], "passed", report)
        self.assertEqual(report["reconciliation_status"], "passed", report)
        self.assertEqual(report["provider_api_calls"], 0)
        self.assertEqual(report["retry_count"], 0)

    def test_unavailable_nse_index_is_not_retried(self):
        session = _Session(_Response(429))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "unavailable")
        self.assertEqual(report["transport_status"], "not_run")
        self.assertEqual(report["retry_count"], 0)
        self.assertEqual(report["provider_api_calls"], 0)

    def test_ambiguous_filing_index_fails_closed(self):
        duplicate = {
            "symbol": "ADANIPORTS",
            "cmName": EXPECTED_COMPANY,
            "qe_Date": "30-Sep-2026",
            "consolidated": "Consolidated",
            "xbrl": RAW_URL,
        }
        session = _Session(_index_response(extras=[duplicate]))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "not_unique")
        self.assertEqual(report["transport_status"], "not_run")

    def test_untrusted_archive_url_fails_closed(self):
        session = _Session(_index_response(url="https://example.org/fake.xml"))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "untrusted_or_missing_xbrl_url")
        self.assertEqual(report["transport_status"], "not_run")

    def test_wrong_xbrl_entity_or_period_does_not_reach_reconciliation(self):
        wrong_entity = _Session(
            _index_response(),
            _Response(200, content=_adani_xml(entity_id="500325")),
        )
        report = run_probe(session=wrong_entity)
        self.assertEqual(report["transport_status"], "passed")
        self.assertEqual(report["parser_status"], "passed")
        self.assertEqual(report["issuer_and_period_status"], "failed")
        self.assertEqual(report["reconciliation_status"], "not_run")

        wrong_period = _Session(
            _index_response(),
            _Response(200, content=_adani_xml(period_end="2026-06-30")),
        )
        report = run_probe(session=wrong_period)
        self.assertEqual(report["issuer_and_period_status"], "failed")
        self.assertEqual(report["reconciliation_status"], "not_run")


if __name__ == "__main__":
    unittest.main()
