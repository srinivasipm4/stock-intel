import unittest

from financial_facts import extract_xbrl_facts, validate_xbrl_result


SAMPLE = b"""<?xml version="1.0"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance">
  <context id="c1"><entity><identifier scheme="test">L12345</identifier></entity>
    <period><startDate>2026-04-01</startDate><endDate>2026-09-30</endDate></period></context>
  <unit id="INR"><measure>INR</measure></unit>
  <Revenue contextRef="c1" unitRef="INR" decimals="0">123456</Revenue>
</xbrl>"""


class FinancialFactsTests(unittest.TestCase):
    def test_extracts_numeric_fact_with_identity_period_and_unit(self):
        result = extract_xbrl_facts(SAMPLE)
        self.assertEqual(result["entity_ids"], ["L12345"])
        self.assertEqual(result["facts"][0]["concept"], "revenue")
        self.assertEqual(result["facts"][0]["value"], "123456")
        self.assertEqual(result["facts"][0]["period"]["enddate"], "2026-09-30")
        self.assertEqual(result["facts"][0]["unit"], ["INR"])

    def test_requires_verified_exact_issuer_identity(self):
        result = extract_xbrl_facts(SAMPLE)
        self.assertTrue(validate_xbrl_result(result, {"L12345"})[0])
        self.assertFalse(validate_xbrl_result(result, {"OTHER"})[0])
        self.assertFalse(validate_xbrl_result(result, set())[0])

    def test_rejects_numeric_facts_without_context(self):
        result = extract_xbrl_facts(
            b'<xbrl><Revenue contextRef="missing" unitRef="INR">10</Revenue></xbrl>'
        )
        self.assertEqual(result["facts"], [])
        self.assertFalse(validate_xbrl_result(result, {"L12345"})[0])


if __name__ == "__main__":
    unittest.main()
