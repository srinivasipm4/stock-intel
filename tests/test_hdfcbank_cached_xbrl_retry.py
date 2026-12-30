import unittest

from hdfcbank_cached_xbrl_retry import SOURCE_URL, run_probe


def _xml(*, entity_id="500180", period_end="2026-09-30", schema="in-capmkt-ent-2026-01-31.xsd"):
    return (
        b'<?xml version="1.0"?>'
        b'<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
        b'xmlns:link="http://www.xbrl.org/2003/linkbase" '
        b'xmlns:xlink="http://www.w3.org/1999/xlink" '
        b'xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt" '
        b'xmlns:iso4217="http://www.xbrl.org/2003/iso4217">'
        + f'<link:schemaRef xlink:href="{schema}"/>'.encode()
        + b'<xbrli:context id="Q2"><xbrli:entity>'
        b'<xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">'
        + entity_id.encode()
        + b'</xbrli:identifier></xbrli:entity>'
        b'<xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate>'
        + f'<xbrli:endDate>{period_end}</xbrli:endDate>'.encode()
        + b'</xbrli:period></xbrli:context>'
        b'<xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>'
        b'<in-capmkt:Symbol contextRef="Q2">HDFCBANK</in-capmkt:Symbol>'
        b'<in-capmkt:ISIN contextRef="Q2">INE040A01034</in-capmkt:ISIN>'
        b'<in-capmkt:NatureOfReportStandaloneConsolidated contextRef="Q2">Consolidated</in-capmkt:NatureOfReportStandaloneConsolidated>'
        b'<in-capmkt:RevenueFromOperations contextRef="Q2" unitRef="INR">100000000000</in-capmkt:RevenueFromOperations>'
        b'</xbrli:xbrl>'
    )


class _Response:
    def __init__(self, status_code, content=b"", headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {"Content-Type": "application/xml"}


class _Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return self.response


class HdfcBankCachedXbrlRetryTests(unittest.TestCase):
    def test_valid_cached_file_is_fetched_once_and_passes_identity_and_period(self):
        session = _Session(_Response(200, _xml()))
        report = run_probe(session=session)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]["url"], SOURCE_URL)
        self.assertFalse(session.calls[0]["allow_redirects"])
        self.assertEqual(report["request_count"], 1)
        self.assertEqual(report["retry_count"], 0)
        self.assertEqual(report["transport_status"], "passed")
        self.assertEqual(report["parser_status"], "passed")
        self.assertEqual(report["issuer_and_period_status"], "passed", report)
        self.assertEqual(report["overall_status"], "passed")
        self.assertEqual(report["financial_reconciliation_status"], "not_attempted")
        self.assertGreater(report["fact_catalog_count"], 0)
        self.assertIn("revenuefromoperations", {item["concept"] for item in report["fact_catalog"]})
        self.assertEqual(report["period_context_count"], 1)
        self.assertFalse(report["filing_index_evidence"]["index_requeried"])

    def test_wrong_entity_fails_closed(self):
        report = run_probe(session=_Session(_Response(200, _xml(entity_id="500325"))))
        self.assertEqual(report["parser_status"], "passed")
        self.assertEqual(report["issuer_and_period_status"], "failed")
        self.assertEqual(report["overall_status"], "failed")

    def test_wrong_period_fails_closed(self):
        report = run_probe(session=_Session(_Response(200, _xml(period_end="2026-06-30"))))
        self.assertEqual(report["issuer_and_period_status"], "failed")
        self.assertEqual(report["overall_status"], "failed")

    def test_wrong_taxonomy_fails_closed(self):
        report = run_probe(session=_Session(_Response(200, _xml(schema="wrong-taxonomy.xsd"))))
        self.assertEqual(report["issuer_and_period_status"], "failed")
        self.assertEqual(report["overall_status"], "failed")

    def test_http_403_is_one_request_and_is_not_retried(self):
        report = run_probe(session=_Session(_Response(403, b"forbidden")))
        self.assertEqual(report["request_count"], 1)
        self.assertEqual(report["retry_count"], 0)
        self.assertEqual(report["transport_status"], "unavailable")
        self.assertEqual(report["overall_status"], "not_run")

    def test_redirect_is_not_followed(self):
        report = run_probe(session=_Session(_Response(302, headers={"Location": "https://example.org/file.xml"})))
        self.assertEqual(report["transport_status"], "redirect_blocked")
        self.assertEqual(report["request_count"], 1)
        self.assertEqual(report["retry_count"], 0)


if __name__ == "__main__":
    unittest.main()
