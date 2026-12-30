import unittest

from hdfcbank_xbrl_live_probe import EXPECTED_COMPANY, run_probe


RAW_URL = (
    "https://nsearchives.nseindia.in/corporate/xbrl/"
    "INTEGRATED_FILING_INDAS_TEST_HDFCBANK_WEB.xml"
)


def _hdfc_xml(*, entity_id="500180", period_end="2026-09-30"):
    return (
        b'<?xml version="1.0"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" '
        b'xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        b'<link:schemaRef xlink:href="in-capmkt-ent-2026-01-31.xsd"/>'
        b'<xbrli:context id="Q2"><xbrli:entity>'
        b'<xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">'
        + entity_id.encode()
        + b'</xbrli:identifier></xbrli:entity>'
        b'<xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate>'
        + f'<xbrli:endDate>{period_end}</xbrli:endDate>'.encode()
        + b'</xbrli:period></xbrli:context>'
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<in-capmkt:Symbol contextRef="Q2">HDFCBANK</in-capmkt:Symbol>'
        b'<in-capmkt:ISIN contextRef="Q2">INE040A01034</in-capmkt:ISIN>'
        b'<in-capmkt:NameOfTheCompany contextRef="Q2">HDFC BANK LIMITED</in-capmkt:NameOfTheCompany>'
        b'<in-capmkt:NatureOfReportStandaloneConsolidated contextRef="Q2">Consolidated</in-capmkt:'
        b'NatureOfReportStandaloneConsolidated>'
        b'<in-capmkt:RevenueFromOperations contextRef="Q2" unitRef="INR">'
        b'100000000000</in-capmkt:RevenueFromOperations>'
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


def _index_response(url=RAW_URL, extras=None, *, company=EXPECTED_COMPANY):
    record = {
        "symbol": "HDFCBANK",
        "cmName": company,
        "qe_Date": "30-Sep-2026",
        "consolidated": "true",
        "xbrl": url,
    }
    return _Response(
        200,
        json_payload={"data": [record, *(extras or [])]},
        headers={"Content-Type": "application/json"},
    )


class HdfcBankXbrlLiveProbeTests(unittest.TestCase):
    def test_live_probe_parses_and_validates_exact_hdfc_issuer_period(self):
        # The live banking instance omits NameOfTheCompany; company name is
        # independently verified using the official NSE filing-index row.
        xml_without_optional_company_text = _hdfc_xml().replace(
            b"<in-capmkt:NameOfTheCompany contextRef=\"Q2\">HDFC BANK LIMITED</in-capmkt:NameOfTheCompany>",
            b"",
        )
        session = _Session(
            _index_response(company="HDFC Bank Limited"),
            _Response(200, content=xml_without_optional_company_text),
        )
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(all(call["allow_redirects"] is False for call in session.calls))
        self.assertEqual(report["metadata_status"], "passed", report)
        self.assertEqual(report["transport_status"], "passed")
        self.assertEqual(report["parser_status"], "passed")
        self.assertEqual(report["issuer_and_period_status"], "passed", report)
        self.assertEqual(report["financial_reconciliation_status"], "not_attempted")
        self.assertEqual(report["provider_api_calls"], 0)
        self.assertEqual(report["retry_count"], 0)
        self.assertFalse(report["sheets_accessed"])
        self.assertFalse(report["telegram_accessed"])

    def test_index_rate_limit_is_not_retried_and_raw_xml_is_not_requested(self):
        session = _Session(_Response(429))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "unavailable")
        self.assertEqual(report["transport_status"], "not_run")
        self.assertEqual(report["retry_count"], 0)
        self.assertEqual(report["provider_api_calls"], 0)

    def test_duplicate_consolidated_filing_fails_closed(self):
        duplicate = {
            "symbol": "HDFCBANK",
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
        session = _Session(_index_response(url="https://evil.example/fake.xml"))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "untrusted_or_missing_xbrl_url")
        self.assertEqual(report["transport_status"], "not_run")

    def test_wrong_company_name_in_official_index_fails_before_xml_download(self):
        session = _Session(_index_response(company="An Unrelated Bank Limited"))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(report["metadata_status"], "company_name_mismatch")
        self.assertEqual(report["transport_status"], "not_run")
    def test_wrong_issuer_or_period_never_passes(self):
        wrong_issuer = _Session(
            _index_response(),
            _Response(200, content=_hdfc_xml(entity_id="500325")),
        )
        report = run_probe(session=wrong_issuer)
        self.assertEqual(report["transport_status"], "passed")
        self.assertEqual(report["parser_status"], "passed")
        self.assertEqual(report["issuer_and_period_status"], "failed")

        wrong_period = _Session(
            _index_response(),
            _Response(200, content=_hdfc_xml(period_end="2026-06-30")),
        )
        report = run_probe(session=wrong_period)
        self.assertEqual(report["issuer_and_period_status"], "failed")

    def test_non_xml_payload_cannot_be_accepted_as_parsed_facts(self):
        session = _Session(
            _index_response(),
            _Response(200, content=b"<html><body>not XBRL</body></html>"),
        )
        report = run_probe(session=session)
        self.assertEqual(report["transport_status"], "passed")
        self.assertNotEqual(report["issuer_and_period_status"], "passed")


if __name__ == "__main__":
    unittest.main()
