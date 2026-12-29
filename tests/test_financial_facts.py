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


    def test_extracts_inline_xbrl_scale_sign_taxonomy_and_schema_reference(self):
        xml = b"""<?xml version="1.0"?>
        <html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
              xmlns:xbrli="http://www.xbrl.org/2003/instance"
              xmlns:xlink="http://www.w3.org/1999/xlink"
              xmlns:ind-as="urn:ind-as">
          <body>
            <ix:header>
              <ix:references>
                <ix:relationship fromRefs="r1" toRefs="r2"/>
              </ix:references>
            </ix:header>
            <xbrli:xbrl>
              <link:schemaRef xmlns:link="http://www.xbrl.org/2003/linkbase"
                xlink:type="simple" xlink:href="https://example.test/ind-as-2026.xsd"/>
              <xbrli:context id="q1">
                <xbrli:entity><xbrli:identifier scheme="https://example.test/cin">L12345</xbrli:identifier></xbrli:entity>
                <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period>
              </xbrli:context>
              <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
              <ix:nonFraction name="ind-as:RevenueFromOperations" contextRef="q1"
                unitRef="INR" scale="7" sign="-" decimals="-6">123.45</ix:nonFraction>
            </xbrli:xbrl>
          </body>
        </html>"""
        result = extract_xbrl_facts(xml)
        fact = result["facts"][0]
        self.assertEqual(fact["concept"], "revenuefromoperations")
        self.assertEqual(fact["namespace"], "urn:ind-as")
        self.assertTrue(fact["is_inline_fact"])
        self.assertEqual(fact["normalized_value"], "-1234500000")
        self.assertEqual(fact["decimals"], "-6")
        self.assertEqual(result["schema_refs"], ["https://example.test/ind-as-2026.xsd"])
        self.assertEqual(fact["period_class"], "THREE_MONTH_DURATION")
        self.assertTrue(validate_xbrl_result(result, {"L12345"})[0])

    def test_preserves_explicit_and_typed_dimensions_and_ratio_units(self):
        xml = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance"
            xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
          <context id="c1">
            <entity><identifier scheme="test">L12345</identifier>
              <segment>
                <xbrldi:explicitMember dimension="ind-as:BusinessSegmentAxis">ind-as:RetailMember</xbrldi:explicitMember>
                <xbrldi:typedMember dimension="ind-as:GeographyAxis"><region>Domestic</region></xbrldi:typedMember>
              </segment>
            </entity>
            <period><instant>2026-06-30</instant></period>
          </context>
          <unit id="INRPerShare"><divide>
            <unitNumerator><measure>iso4217:INR</measure></unitNumerator>
            <unitDenominator><measure>xbrli:shares</measure></unitDenominator>
          </divide></unit>
          <EarningsPerShare contextRef="c1" unitRef="INRPerShare" decimals="2">5.25</EarningsPerShare>
        </xbrl>"""
        result = extract_xbrl_facts(xml)
        fact = result["facts"][0]
        self.assertTrue(fact["is_dimensioned"])
        self.assertEqual(fact["dimensions"][0]["kind"], "explicit")
        self.assertEqual(fact["dimensions"][1]["kind"], "typed")
        self.assertTrue(fact["unit_is_divide"])
        self.assertEqual(fact["unit"], ["iso4217:INR", "xbrli:shares"])
        self.assertEqual(fact["period_class"], "INSTANT")

    def test_nil_and_nonnumeric_facts_are_not_returned_as_numeric(self):
        xml = b"""<xbrl xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
          <context id="c1"><entity><identifier>L12345</identifier></entity>
            <period><instant>2026-06-30</instant></period></context>
          <Revenue contextRef="c1" unitRef="INR" xsi:nil="true"/>
          <Narrative contextRef="c1">not a number</Narrative>
        </xbrl>"""
        result = extract_xbrl_facts(xml)
        self.assertEqual(result["facts"], [])

    def test_invalid_period_and_forever_context_are_rejected_for_financial_data(self):
        malformed = extract_xbrl_facts(
            b'<xbrl><context id="c1"><entity><identifier>L12345</identifier></entity>'
            b'<period><startDate>2026-04-01</startDate></period></context>'
            b'<Revenue contextRef="c1" unitRef="INR">100</Revenue></xbrl>'
        )
        self.assertFalse(validate_xbrl_result(malformed, {"L12345"})[0])

        forever = extract_xbrl_facts(
            b'<xbrl><context id="c1"><entity><identifier>L12345</identifier></entity>'
            b'<period/></context><Revenue contextRef="c1" unitRef="INR">100</Revenue></xbrl>'
        )
        self.assertFalse(validate_xbrl_result(forever, {"L12345"})[0])

    def test_period_classification_distinguishes_quarter_half_year_nine_month_and_year(self):
        from financial_facts import classify_period

        self.assertEqual(classify_period({"startdate": "2026-04-01", "enddate": "2026-06-30"}), "THREE_MONTH_DURATION")
        self.assertEqual(classify_period({"startdate": "2026-04-01", "enddate": "2026-09-30"}), "SIX_MONTH_DURATION")
        self.assertEqual(classify_period({"startdate": "2026-04-01", "enddate": "2026-12-31"}), "NINE_MONTH_DURATION")
        self.assertEqual(classify_period({"startdate": "2025-04-01", "enddate": "2026-03-31"}), "TWELVE_MONTH_DURATION")

    def test_inline_xbrl_html_named_entities_are_xml_safe(self):
        xml = b"""<html xmlns:xbrli="http://www.xbrl.org/2003/instance">
          <xbrli:xbrl>
            <xbrli:context id="c1"><xbrli:entity><xbrli:identifier>L12345</xbrli:identifier></xbrli:entity>
              <xbrli:period><xbrli:instant>2026-06-30</xbrli:instant></xbrli:period></xbrli:context>
            <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
            <ix:nonFraction xmlns:ix="http://www.xbrl.org/2013/inlineXBRL"
              name="in-gaap:Revenue" contextRef="c1" unitRef="INR"><span>123</span></ix:nonFraction>
            <p>Notes include &mdash; and &nbsp; characters; RF & Microwave Products.</p>
            <table><tbody><tr><th background-color:lightgray;>A</th></tr></tbody></table>
            <table><tbody><tr><td>Malformed table</tbody></table>
          </xbrli:xbrl>
        </html>"""
        result = extract_xbrl_facts(xml)
        self.assertEqual(len(result["facts"]), 1)
        self.assertEqual(result["facts"][0]["normalized_value"], "123")

    def test_rejects_numeric_facts_without_a_known_unit(self):
        xml = b'<xbrl><context id="c1"><entity><identifier>L12345</identifier></entity><period><instant>2026-06-30</instant></period></context><Revenue contextRef="c1">100</Revenue></xbrl>'
        result = extract_xbrl_facts(xml)
        self.assertEqual(len(result["facts"]), 1)
        self.assertFalse(validate_xbrl_result(result, {"L12345"})[0])

        unknown = b'<xbrl><context id="c1"><entity><identifier>L12345</identifier></entity><period><instant>2026-06-30</instant></period></context><Revenue contextRef="c1" unitRef="MISSING">100</Revenue></xbrl>'
        result = extract_xbrl_facts(unknown)
        self.assertFalse(validate_xbrl_result(result, {"L12345"})[0])

    def test_period_classification_rejects_partial_calendar_quarters(self):
        from financial_facts import classify_period

        self.assertEqual(
            classify_period({"startdate": "2026-04-15", "enddate": "2026-06-30"}),
            "OTHER_DURATION",
        )

    def test_ratio_unit_preserves_numerator_and_denominator(self):
        xml = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance">
          <context id="c1"><entity><identifier>L12345</identifier></entity>
            <period><instant>2026-06-30</instant></period></context>
          <unit id="INRPerShare"><divide>
            <unitNumerator><measure>iso4217:INR</measure></unitNumerator>
            <unitDenominator><measure>xbrli:shares</measure></unitDenominator>
          </divide></unit>
          <EarningsPerShare contextRef="c1" unitRef="INRPerShare">5.25</EarningsPerShare>
        </xbrl>"""
        fact = extract_xbrl_facts(xml)["facts"][0]
        self.assertEqual(fact["unit_numerator"], ["iso4217:INR"])
        self.assertEqual(fact["unit_denominator"], ["xbrli:shares"])
        self.assertTrue(validate_xbrl_result(
            extract_xbrl_facts(xml), {"L12345"}
        )[0])

    def test_rejects_numeric_facts_without_context(self):
        result = extract_xbrl_facts(
            b'<xbrl><Revenue contextRef="missing" unitRef="INR">10</Revenue></xbrl>'
        )
        self.assertEqual(result["facts"], [])
        self.assertFalse(validate_xbrl_result(result, {"L12345"})[0])


if __name__ == "__main__":
    unittest.main()
