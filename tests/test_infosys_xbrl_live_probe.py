import unittest

from infosys_xbrl_live_probe import run_probe


EXPECTED_RAW_URL = (
    "https://nsearchives.nseindia.in/corporate/xbrl/"
    "INTEGRATED_FILING_INDAS_TEST_INFOSYS_WEB.xml"
)


def _infosys_xml():
    facts = {
        "RevenueFromOperations": "482110000000",
        "OtherIncome": "9840000000",
        "Income": "491950000000",
        "Expenses": "381670000000",
        "ProfitBeforeTax": "110280000000",
        "CurrentTax": "33560000000",
        "DeferredTax": "-1030000000",
        "TaxExpense": "32530000000",
        "ProfitLossForPeriod": "77750000000",
    }
    rows = "\n".join(
        f'<in-capmkt:{name} contextRef="Q1" unitRef="INR">{value}</in-capmkt:{name}>'
        for name, value in facts.items()
    )
    return (
        b'<?xml version="1.0"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" '
        b'xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<link:schemaRef xlink:href="in-capmkt-ent-2026-01-31.xsd"/>'
        b'<xbrli:context id="Q1"><xbrli:entity>'
        b'<xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">500209</xbrli:identifier>'
        b'</xbrli:entity><xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate>'
        b'<xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period></xbrli:context>'
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<xbrli:unit id="INRPerShare"><xbrli:divide>'
        b'<xbrli:unitNumerator><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unitNumerator>'
        b'<xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator>'
        b'</xbrli:divide></xbrli:unit>'
        b'<in-capmkt:Symbol contextRef="Q1">INFY</in-capmkt:Symbol>'
        b'<in-capmkt:ISIN contextRef="Q1">INE009A01021</in-capmkt:ISIN>'
        b'<in-capmkt:NameOfTheCompany contextRef="Q1">INFOSYS LIMITED</in-capmkt:NameOfTheCompany>'
        b'<in-capmkt:LevelOfRounding contextRef="Q1">Crores</in-capmkt:LevelOfRounding>'
        b'<in-capmkt:NatureOfReportStandaloneConsolidated contextRef="Q1">Consolidated</in-capmkt:NatureOfReportStandaloneConsolidated>'
        + rows.encode("utf-8")
        + b'<in-capmkt:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations '
        b'contextRef="Q1" unitRef="INRPerShare">19.19</in-capmkt:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations>'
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
            raise AssertionError("Unexpected extra HTTP request")
        return self.responses.pop(0)


def _metadata_response(xbrl_url=EXPECTED_RAW_URL, extra_rows=None):
    row = {
        "symbol": "INFY",
        "cmName": "INFOSYS LIMITED",
        "qe_Date": "30-Jun-2026",
        "consolidated": "true",
        "xbrl": xbrl_url,
    }
    rows = [row, *(extra_rows or [])]
    return _Response(200, json_payload={"data": rows}, headers={"Content-Type": "application/json"})


class InfosysXbrlProbeTests(unittest.TestCase):
    def test_parses_identity_period_taxonomy_and_reconciles_against_nse_viewer(self):
        session = _Session(
            _metadata_response(),
            _Response(200, content=_infosys_xml()),
        )
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0]["allow_redirects"], False)
        self.assertEqual(session.calls[1]["allow_redirects"], False)
        self.assertEqual(report["metadata_status"], "passed", report)
        self.assertEqual(report["source_url"], EXPECTED_RAW_URL)
        self.assertEqual(report["transport_status"], "passed")
        self.assertEqual(report["parser_status"], "passed")
        self.assertEqual(report["issuer_and_period_status"], "passed", report)
        self.assertEqual(report["reconciliation_status"], "passed", report)
        self.assertEqual(report["rounding_metadata_comparison"]["raw_xbrl_value"], ["Crores"])
        self.assertEqual(report["rounding_metadata_comparison"]["nse_viewer_value"], "Lakhs")
        self.assertEqual(report["rounding_metadata_comparison"]["status"], "mismatch")
        self.assertEqual(report["retry_count"], 0)

    def test_unavailable_metadata_source_is_not_retried(self):
        session = _Session(_Response(404))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "unavailable")
        self.assertEqual(report["transport_status"], "not_run")
        self.assertEqual(report["retry_count"], 0)
        self.assertEqual(report["parser_status"], "not_run")

    def test_ambiguous_consolidated_filings_fail_closed(self):
        duplicate = {
            "symbol": "INFY",
            "cmName": "INFOSYS LIMITED",
            "qe_Date": "30-Jun-2026",
            "consolidated": "Y",
            "xbrl": EXPECTED_RAW_URL,
        }
        session = _Session(_metadata_response(extra_rows=[duplicate]))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "not_unique")
        self.assertEqual(report["transport_status"], "not_run")
        self.assertEqual(report["reconciliation_status"], "not_run")

    def test_external_archive_redirect_is_not_followed(self):
        session = _Session(
            _metadata_response(),
            _Response(
                302,
                headers={"Location": "https://example.org/redirect.xml"},
            ),
        )
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 2)
        self.assertFalse(session.calls[1]["allow_redirects"])
        self.assertEqual(report["transport_status"], "redirect_blocked")
        self.assertEqual(report["parser_status"], "not_run")
        self.assertEqual(report["retry_count"], 0)


if __name__ == "__main__":
    unittest.main()
