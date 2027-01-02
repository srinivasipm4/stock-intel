import re
import unittest
from pathlib import Path

MAPPING = Path("docs/stock_intelligence_sheet_mapping.md").read_text(
    encoding="utf-8"
)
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


class StockIntelligenceSchemaMappingTests(unittest.TestCase):
    def test_documented_headers_match_verified_staging_order(self):
        header_section = MAPPING.split("## Header mapping", 1)[1].split("## Read-only value-shape audit", 1)[0]
        headers = re.findall(r"^\| [A-Z] \| ([^|]+) \|", header_section, re.M)
        headers = [value.strip() for value in headers]
        self.assertEqual(headers, EXPECTED_HEADERS)
        self.assertEqual(len(headers), 26)

    def test_document_does_not_claim_a_verified_writer(self):
        self.assertIn("The repository has no `Stock_Intelligence` writer", MAPPING)
        self.assertIn("No application code currently writes to this sheet", MAPPING)
        self.assertIn("No staging or production write is authorized by this audit", MAPPING)


if __name__ == "__main__":
    unittest.main()
