# Official NSE filing validation and reconciliation

Date: 2026-12-29  
Branch: `feature/xbrl-facts-validation`  
Scope: one read-only issuer filing; no Google Sheets writes, no API calls, no production changes.

## Source identity and filing metadata

The official NSE iXBRL web-view endpoint returned HTTP 200 (87,739 bytes). The page identified:

- NSE symbol: ASTRAMICRO
- ISIN: INE386C01029
- Issuer: Astra Microwave Products Limited
- Reporting basis: consolidated
- Reporting period: quarter and half-year ended 30 September 2026
- Status: unaudited
- Presentation unit: INR lakhs

The page is a human-readable HTML rendering, not a raw XBRL instance: the response contains zero `xbrli:context` and zero `ix:nonFraction` tags. It must not be passed to the strict XML XBRL parser. An HTML recovery parser was prototyped during validation and removed when it was confirmed that the viewer contains no XBRL facts.

Official sources:
- NSE viewer: https://nsearchives.nseindia.com/corporate/ixbrl/INTEGRATED_FILING_INDAS_212897_12112026181111_iXBRL_WEB.html
- NSE filing PDF: https://nsearchives.nseindia.com/corporate/ASTRAMICRO_12112026122358_OutcomeofBoardMeeting.pdf

## Numeric reconciliation: viewer against filed PDF

The viewer and the filed PDF agree exactly on the overlapping consolidated figures below. All amounts are INR lakhs.

| Metric | Period | Viewer | Filed PDF | Difference |
|---|---|---:|---:|---:|
| Revenue from operations | Q2 FY27 (3 months) | 26,280.49 | 26,280.49 | 0.00 |
| Total expenses | Q2 FY27 (3 months) | 20,049.60 | 20,049.60 | 0.00 |
| Profit for the period | Q2 FY27 (3 months) | 5,108.17 | 5,108.17 | 0.00 |
| Total assets | 30-Sep-2026 (instant) | 220,614.70 | 220,614.70 | 0.00 |
| Total liabilities | 30-Sep-2026 (instant) | 84,972.34 | 84,972.34 | 0.00 |
| Net cash from operating activities | H1 FY27 (6 months) | (14,784.83) | (14,784.83) | 0.00 |

The P&L figures are quarter-duration facts; the cash-flow figure is a six-month duration; assets and liabilities are instant facts. They must not be treated as the same period type.

## XBRL parser status

- Offline regression suite passes for issuer identity, period classification, unit validation, scale/sign handling, dimensions, ratio-unit numerator/denominator preservation and malformed/missing data.
- The live viewer metadata check passes, but it is not an XBRL parser test.
- A raw `.xml` / `.xbrl` instance URL was not present in the viewer response. The undocumented NSE integrated-filing API remains disabled because earlier live checks found symbol/company identity mismatches.
- Therefore live XBRL extraction, concept mapping and raw-fact numeric reconciliation remain blocked pending a verified official XBRL instance link. Do not substitute the rendered HTML page or silently accept empty extraction results.

## Decision

The parser remains strict XML and read-only. Do not connect it to financial-data writes or approve production use until one official raw XBRL instance is obtained and the extracted facts reconcile to the corresponding filed statements.
