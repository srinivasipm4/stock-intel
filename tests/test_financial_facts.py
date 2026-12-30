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


    def test_sebi_reliance_fixture_extracts_without_treating_scrip_code_as_money(self):
        xml = b"""<?xml version="1.0"?>
        <xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
          xmlns:link="http://www.xbrl.org/2003/linkbase"
          xmlns:xlink="http://www.w3.org/1999/xlink"
          xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
          xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt"
          xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
          <link:schemaRef xlink:href="in-capmkt-ent-2026-01-31.xsd" xlink:type="simple"/>
          <xbrli:context id="OneD">
            <xbrli:entity><xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">500325</xbrli:identifier></xbrli:entity>
            <xbrli:period><xbrli:startDate>2026-07-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period>
          </xbrli:context>
          <xbrli:context id="FourD">
            <xbrli:entity><xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">500325</xbrli:identifier></xbrli:entity>
            <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period>
          </xbrli:context>
          <xbrli:context id="OneI">
            <xbrli:entity><xbrli:identifier scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">500325</xbrli:identifier></xbrli:entity>
            <xbrli:period><xbrli:instant>2026-09-30</xbrli:instant></xbrli:period>
          </xbrli:context>
          <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
          <xbrli:unit id="pure"><xbrli:measure>xbrli:pure</xbrli:measure></xbrli:unit>
          <xbrli:unit id="INRPerShare"><xbrli:divide>
            <xbrli:unitNumerator><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unitNumerator>
            <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator>
          </xbrli:divide></xbrli:unit>
          <in-capmkt:ScripCode contextRef="OneD">500325</in-capmkt:ScripCode>
          <in-capmkt:Symbol contextRef="OneD">RELIANCE</in-capmkt:Symbol>
          <in-capmkt:ISIN contextRef="OneD">INE002A01018</in-capmkt:ISIN>
          <in-capmkt:NameOfTheCompany contextRef="OneD">RELIANCE INDUSTRIES LIMITED</in-capmkt:NameOfTheCompany>
          <in-capmkt:LevelOfRounding contextRef="OneD">Crores</in-capmkt:LevelOfRounding>
          <in-capmkt:NatureOfReportStandaloneConsolidated contextRef="OneD">Consolidated</in-capmkt:NatureOfReportStandaloneConsolidated>
          <in-capmkt:RevenueFromOperations contextRef="OneD" decimals="-7" unitRef="INR">3328610000000</in-capmkt:RevenueFromOperations>
          <in-capmkt:OtherIncome contextRef="OneD" decimals="-7" unitRef="INR">57930000000</in-capmkt:OtherIncome>
          <in-capmkt:Income contextRef="OneD" decimals="-7" unitRef="INR">3386540000000</in-capmkt:Income>
          <in-capmkt:Expenses contextRef="OneD" decimals="-7" unitRef="INR">3000410000000</in-capmkt:Expenses>
          <in-capmkt:ProfitBeforeTax contextRef="OneD" decimals="-7" unitRef="INR">386130000000</in-capmkt:ProfitBeforeTax>
          <in-capmkt:TaxExpense contextRef="OneD" decimals="-7" unitRef="INR">93630000000</in-capmkt:TaxExpense>
          <in-capmkt:ProfitLossForPeriod contextRef="OneD" decimals="-7" unitRef="INR">295500000000</in-capmkt:ProfitLossForPeriod>
          <in-capmkt:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations contextRef="OneD" decimals="INF" unitRef="INRPerShare">18.88</in-capmkt:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations>
          <in-capmkt:RevenueFromOperations contextRef="FourD" decimals="-7" unitRef="INR">6447110000000</in-capmkt:RevenueFromOperations>
          <in-capmkt:OtherIncome contextRef="FourD" decimals="-7" unitRef="INR">123430000000</in-capmkt:OtherIncome>
          <in-capmkt:Income contextRef="FourD" decimals="-7" unitRef="INR">6570540000000</in-capmkt:Income>
          <in-capmkt:Expenses contextRef="FourD" decimals="-7" unitRef="INR">5878110000000</in-capmkt:Expenses>
          <in-capmkt:ProfitBeforeTax contextRef="FourD" decimals="-7" unitRef="INR">692430000000</in-capmkt:ProfitBeforeTax>
          <in-capmkt:TaxExpense contextRef="FourD" decimals="-7" unitRef="INR">169920000000</in-capmkt:TaxExpense>
          <in-capmkt:ProfitLossForPeriod contextRef="FourD" decimals="-7" unitRef="INR">527460000000</in-capmkt:ProfitLossForPeriod>
          <in-capmkt:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations contextRef="FourD" decimals="INF" unitRef="INRPerShare">34.36</in-capmkt:BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations>
          <in-capmkt:CashFlowsFromUsedInOperatingActivities contextRef="FourD" decimals="-7" unitRef="INR">930550000000</in-capmkt:CashFlowsFromUsedInOperatingActivities>

          <in-capmkt:CurrentTax contextRef="OneD" decimals="-7" unitRef="INR">52500000000</in-capmkt:CurrentTax>
          <in-capmkt:DeferredTax contextRef="OneD" decimals="-7" unitRef="INR">41130000000</in-capmkt:DeferredTax>
          <in-capmkt:ProfitLossForPeriodFromContinuingOperations contextRef="OneD" decimals="-7" unitRef="INR">292500000000</in-capmkt:ProfitLossForPeriodFromContinuingOperations>
          <in-capmkt:ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod contextRef="OneD" decimals="-7" unitRef="INR">3000000000</in-capmkt:ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod>
          <in-capmkt:CurrentTax contextRef="FourD" decimals="-7" unitRef="INR">99210000000</in-capmkt:CurrentTax>
          <in-capmkt:DeferredTax contextRef="FourD" decimals="-7" unitRef="INR">70710000000</in-capmkt:DeferredTax>
          <in-capmkt:ProfitLossForPeriodFromContinuingOperations contextRef="FourD" decimals="-7" unitRef="INR">522510000000</in-capmkt:ProfitLossForPeriodFromContinuingOperations>
          <in-capmkt:ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod contextRef="FourD" decimals="-7" unitRef="INR">4950000000</in-capmkt:ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod>
          <in-capmkt:CashFlowsFromUsedInInvestingActivities contextRef="FourD" decimals="-7" unitRef="INR">-312020000000</in-capmkt:CashFlowsFromUsedInInvestingActivities>
          <in-capmkt:CashFlowsFromUsedInFinancingActivities contextRef="FourD" decimals="-7" unitRef="INR">-261070000000</in-capmkt:CashFlowsFromUsedInFinancingActivities>
          <in-capmkt:IncreaseDecreaseInCashAndCashEquivalents contextRef="FourD" decimals="-7" unitRef="INR">357460000000</in-capmkt:IncreaseDecreaseInCashAndCashEquivalents>
        </xbrli:xbrl>"""
        result = extract_xbrl_facts(xml)
        self.assertEqual(result["entity_ids"], ["500325"])
        self.assertEqual(len(result["facts"]), 28)
        self.assertEqual(result["text_facts"][0]["concept"], "scripcode")
        self.assertEqual(result["text_facts"][0]["value"], "500325")
        self.assertEqual(result["schema_refs"], ["in-capmkt-ent-2026-01-31.xsd"])
        self.assertEqual(result["contexts"]["OneD"]["period_class"], "THREE_MONTH_DURATION")
        self.assertEqual(result["contexts"]["FourD"]["period_class"], "SIX_MONTH_DURATION")
        self.assertEqual(result["contexts"]["OneI"]["period_class"], "INSTANT")

        metadata = {
            "symbol": "RELIANCE",
            "isin": "INE002A01018",
            "nameofthecompany": "RELIANCE INDUSTRIES LIMITED",
            "levelofrounding": "Crores",
            "natureofreportstandaloneconsolidated": "Consolidated",
        }
        valid, reason = validate_xbrl_result(
            result,
            {"500325"},
            expected_entity_schemes={"http://www.sebi.gov.in/in-capmkt/ScripCode"},
            expected_metadata=metadata,
            expected_period={"startdate": "2026-07-01", "enddate": "2026-09-30"},
        )
        self.assertTrue(valid, reason)
        quarter_revenue = next(
            fact for fact in result["facts"]
            if fact["concept"] == "revenuefromoperations" and fact["context_ref"] == "OneD"
        )
        self.assertEqual(quarter_revenue["normalized_value"], "3328610000000")
        self.assertEqual(quarter_revenue["decimals"], "-7")
        self.assertEqual(quarter_revenue["unit"], ["iso4217:INR"])

        from reliance_xbrl_live_probe import _reconcile
        reconciliation = _reconcile(result)
        self.assertEqual(
            {key: value["status"] for key, value in reconciliation.items()},
            {"OneD": "passed", "FourD": "passed", "FourD_cash_flow": "passed"},
        )



    def test_typed_dimension_dates_do_not_overwrite_reporting_period(self):
        xml = b"""<xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
            xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
            xmlns:custom="urn:custom">
          <xbrli:context id="c1">
            <xbrli:entity>
              <xbrli:identifier scheme="test">L12345</xbrli:identifier>
              <xbrli:segment>
                <xbrldi:typedMember dimension="custom:PeriodAxis">
                  <custom:StartDate>1999-01-01</custom:StartDate>
                </xbrldi:typedMember>
              </xbrli:segment>
            </xbrli:entity>
            <xbrli:period><xbrli:instant>2026-09-30</xbrli:instant></xbrli:period>
          </xbrli:context>
          <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
          <custom:Revenue contextRef="c1" unitRef="INR">100</custom:Revenue>
        </xbrl>"""
        result = extract_xbrl_facts(xml)
        self.assertEqual(result["contexts"]["c1"]["period"], {"instant": "2026-09-30"})
        self.assertEqual(result["facts"][0]["period_class"], "INSTANT")
        self.assertEqual(result["facts"][0]["dimensions"][0]["kind"], "typed")

    def test_rejects_fact_context_without_issuer_identity_or_scheme(self):
        xml = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance">
          <context id="valid">
            <entity><identifier scheme="test">L12345</identifier></entity>
            <period><instant>2026-09-30</instant></period>
          </context>
          <context id="missing">
            <entity/><period><instant>2026-09-30</instant></period>
          </context>
          <unit id="INR"><measure>INR</measure></unit>
          <Revenue contextRef="valid" unitRef="INR">10</Revenue>
          <Expenses contextRef="missing" unitRef="INR">2</Expenses>
        </xbrl>"""
        result = extract_xbrl_facts(xml)
        valid, reason = validate_xbrl_result(
            result, {"L12345"}, expected_entity_schemes={"test"}
        )
        self.assertFalse(valid)
        self.assertIn("no reporting entity identifier", reason)

        missing_scheme = extract_xbrl_facts(
            b'<xbrl><context id="c1"><entity><identifier>L12345</identifier></entity>'
            b'<period><instant>2026-09-30</instant></period></context>'
            b'<unit id="INR"><measure>INR</measure></unit>'
            b'<Revenue contextRef="c1" unitRef="INR">10</Revenue></xbrl>'
        )
        valid, reason = validate_xbrl_result(
            missing_scheme, {"L12345"}, expected_entity_schemes={"test"}
        )
        self.assertFalse(valid)
        self.assertIn("no entity identifier scheme", reason)

    def test_fraction_facts_are_divided_not_concatenated(self):
        xml = b"""<xbrl xmlns="http://www.xbrl.org/2003/instance">
          <context id="c1"><entity><identifier scheme="test">L12345</identifier></entity>
            <period><instant>2026-09-30</instant></period></context>
          <unit id="pure"><measure>pure</measure></unit>
          <fraction contextRef="c1" unitRef="pure">
            <numerator>3</numerator><denominator>2</denominator>
          </fraction>
        </xbrl>"""
        result = extract_xbrl_facts(xml)
        fact = result["facts"][0]
        self.assertEqual(fact["normalized_value"], "1.5")
        self.assertEqual(fact["value"], "3/2")
        self.assertEqual(fact["fraction_numerator"], "3")
        self.assertEqual(fact["fraction_denominator"], "2")
        self.assertTrue(validate_xbrl_result(result, {"L12345"})[0])

        zero_denominator = xml.replace(b"<denominator>2</denominator>", b"<denominator>0</denominator>")
        invalid = extract_xbrl_facts(zero_denominator)
        self.assertFalse(validate_xbrl_result(invalid, {"L12345"})[0])

    def test_rejects_nonfinite_numeric_and_wrong_schema_reference(self):
        xml = b"""<xbrl xmlns:link="http://www.xbrl.org/2003/linkbase"
            xmlns:xlink="http://www.w3.org/1999/xlink">
          <link:schemaRef xlink:href="taxonomy-v1.xsd"/>
          <context id="c1"><entity><identifier scheme="test">L12345</identifier></entity>
            <period><instant>2026-09-30</instant></period></context>
          <unit id="pure"><measure>pure</measure></unit>
          <Metric contextRef="c1" unitRef="pure">NaN</Metric>
        </xbrl>"""
        result = extract_xbrl_facts(xml)
        valid, reason = validate_xbrl_result(
            result, {"L12345"}, expected_schema_refs={"taxonomy-v1.xsd"}
        )
        self.assertFalse(valid)
        self.assertIn("No numeric facts", reason)

        valid_result = extract_xbrl_facts(
            xml.replace(b">NaN</Metric>", b">10</Metric>")
        )
        self.assertTrue(
            validate_xbrl_result(
                valid_result,
                {"L12345"},
                expected_schema_refs={"taxonomy-v1.xsd"},
            )[0]
        )
        self.assertFalse(
            validate_xbrl_result(
                valid_result,
                {"L12345"},
                expected_schema_refs={"taxonomy-v2.xsd"},
            )[0]
        )


    def test_standalone_reporting_basis_is_validated_separately(self):
        xml = b"""<?xml version="1.0"?>
        <xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
          xmlns:link="http://www.xbrl.org/2003/linkbase"
          xmlns:xlink="http://www.w3.org/1999/xlink"
          xmlns:in-capmkt="http://www.sebi.gov.in/xbrl/2026-01-31/in-capmkt"
          xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
          <link:schemaRef xlink:href="in-capmkt-ent-2026-01-31.xsd"/>
          <xbrli:context id="Q1">
            <xbrli:entity><xbrli:identifier
              scheme="http://www.sebi.gov.in/in-capmkt/ScripCode">500209</xbrli:identifier></xbrli:entity>
            <xbrli:period><xbrli:startDate>2026-04-01</xbrli:startDate>
              <xbrli:endDate>2026-06-30</xbrli:endDate></xbrli:period>
          </xbrli:context>
          <xbrli:unit id="INR"><xbrli:measure>iso4217:INR</xbrli:measure></xbrli:unit>
          <in-capmkt:Symbol contextRef="Q1">INFY</in-capmkt:Symbol>
          <in-capmkt:NatureOfReportStandaloneConsolidated contextRef="Q1">Standalone</in-capmkt:NatureOfReportStandaloneConsolidated>
          <in-capmkt:RevenueFromOperations contextRef="Q1" unitRef="INR">482110000000</in-capmkt:RevenueFromOperations>
        </xbrli:xbrl>"""
        result = extract_xbrl_facts(xml)
        common = {
            "expected_entity_schemes": {
                "http://www.sebi.gov.in/in-capmkt/ScripCode"
            },
            "expected_period": {
                "startdate": "2026-04-01",
                "enddate": "2026-06-30",
            },
            "expected_schema_refs": {"in-capmkt-ent-2026-01-31.xsd"},
        }
        valid, reason = validate_xbrl_result(
            result,
            {"500209"},
            expected_metadata={
                "symbol": "INFY",
                "natureofreportstandaloneconsolidated": "Standalone",
            },
            **common,
        )
        self.assertTrue(valid, reason)
        valid, reason = validate_xbrl_result(
            result,
            {"500209"},
            expected_metadata={
                "symbol": "INFY",
                "natureofreportstandaloneconsolidated": "Consolidated",
            },
            **common,
        )
        self.assertFalse(valid)
        self.assertIn("natureofreportstandaloneconsolidated", reason)

if __name__ == "__main__":
    unittest.main()
