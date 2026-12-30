# Isolated Research Engine (Stage 1)

This package is an isolated, read-only research layer. It is not imported by
`stock-intel.py` or `financial-intel.py` and contains no Google Sheets,
Telegram, GitHub Actions dispatch, or production mutation code.

## Data flow

1. Resolve watchlist symbols through an effective-dated exchange security master.
2. Parse NSE UDiFF/SME and BSE EOD files while retaining original columns.
3. Validate price/volume fields and quarantine duplicate or ambiguous rows.
4. Parse RSS/Atom and XBRL with timezone and issuer-identity controls.
5. Extract shareholding facts as raw facts; no score until taxonomy, units,
   reporting periods and issuer identity have been reconciled.
6. Group duplicate news only when verified issuer and timestamp agree.
7. Classify exchange events with deterministic rules; event classification is
   not an investment recommendation.
8. Calculate transparent financial ratios and opportunity scores. Peer scoring
   needs validated sector peer sets and comparable periods.
9. Store canonical source records and processing history locally in SQLite.
10. Locate target PDF pages and hand selected pages to pdfplumber.

## Important source rules

- NSE UDiFF Common Bhavcopy, NSE SME Bhavcopy, delivery files and BSE EOD are
  different datasets. Do not assume one file contains all instruments or fields.
- BSE numeric scrip codes and NSE symbols are different identifier types.
- NSE MII can publish multiple SM/ST series rows with different `FinInstrmId` values for the same ISIN. For NSE identity history, ISIN is canonical; series and instrument IDs are retained as metadata. BSE identity remains tied to its numeric scrip code.
- SME segment must come from exchange security-master metadata; ticker spelling
  is not sufficient.
- ISIN changes after corporate actions must be effective-dated.
- Shareholding XBRL facts preserve raw unit, concept, context and dimensions.
  Percentage is never inferred from a raw share count.
- Bulk/block transactions are not a substitute for quarter-end shareholding.
- Direct NSE EOD, SME, MII, FII/DII and shareholding-index/XBRL downloads are
  blocked by default. Use manually downloaded official files for local parsing.
  Set `NSE_AUTOMATION_PERMISSION_REFERENCE` only after obtaining express
  written permission for automated collection. See the
  [NSE Terms of Use](https://betanseapi.nseindia.com/static/nse-terms-of-use).
  Explicit RSS feeds are handled separately; this does not authorize scraping
  other NSE endpoints.
- News similarity never overrides issuer identity.
- AI output is supplemental. Deterministic source facts and calculations remain
  reproducible without AI.

## Local tests and workbook audit

Install base and isolated dependencies:

```bash
pip install -r requirements.txt
pip install -r requirements-research.txt
python -m unittest discover -s tests -v
```

Run a metadata-only audit of the MainWatchlist workbook without any exchange
EOD files or network access:

```bash
python -m research_engine.workbook_audit --workbook Stock\ Analysis.xlsx --sheet MainWatchlist --metadata-only --output watchlist_metadata_audit.json
```

For full exchange coverage, supply dated NSE and/or BSE official EOD files:

```bash
python -m research_engine.workbook_audit --workbook Stock\ Analysis.xlsx --sheet MainWatchlist --nse NSE_UDiFF.zip --bse BSE_Bhavcopy.csv --output market_coverage_audit.json
```

Live source checks are separate from unit tests and must be run with a dated
sample, with all results written to an audit report. No live API result should
be treated as verified solely because an HTTP request succeeded.

## Licensing

PyMuPDF is not a mandatory dependency because its AGPL/commercial licensing
needs review. pypdfium2 is currently used for page location. pdfplumber remains
the selected-page extractor. Tesseract is an optional external OCR dependency.


## Live validation commands and limitations

Run the dated public-source smoke checks separately from the unit suite:

```bash
python tests/research_live_smoke.py --date 2026-12-28 --lookback-days 10
```

Optional operator-selected sources:
- `RBI_DBIE_EXPORT_URL`: a public RBI DBIE CSV/XLS/XLSX export URL.
- `DATA_GOV_IN_RESOURCE_URL` and `DATA_GOV_IN_API_KEY`: a specific data.gov.in resource and the operator's free API key. Dataset IDs are never guessed.

The NSE `fiidiiTradeReact` endpoint is market-level daily activity, not stock-level
ownership. NSE labels FII/FPI and DII values provisional and subject to
custodial confirmation. The adapter preserves this status, records the values
in INR crore, checks buy minus sell against reported net, and does not claim the
endpoint's scope is verified. Daily snapshots must be stored to build history;
the endpoint is not treated as a historical archive.

NSE shareholding XBRL parsing is local and read-only. Fetching the filing
index or XBRL attachment is blocked unless
`NSE_AUTOMATION_PERMISSION_REFERENCE` records express written permission.
Without that permission, download the official filing manually and pass the
local file to the parser. Do not bypass exchange access controls or treat a
successful one-off HTTP response as permission for recurring collection.

BSE EOD file parsing is available for a manually obtained official file.
Automated BSE EOD ingestion remains disabled under the project's no-paid-data
constraint: BSE's published domestic tariff sheet lists an annual individual-
use fee for the EOD Bhavcopy product. Do not substitute private member-portal
access or bypass exchange access controls. Manual imports are allowed only
when the operator has obtained the file through a permitted route. Manually obtained NSE UDiFF
rows can be used for SME EOD coverage when a separate SME report is not published
or discoverable for the requested session.


For shareholding XBRL, the NSE filing index links each filing to an NSE symbol
and ISIN, while the XBRL instance may use a BSE scrip code as its entity
identifier (for example, RELIANCE uses BSE code 500325). Production identity
validation therefore requires an exact ISIN-to-BSE-scrip-code crosswalk.
The `bse_security_master.py` parser accepts a manually downloaded
`BSE_EQ_SCRIP_DDMMYYYY.csv` / documented Scrip Master file and joins it to
NSE MII records by ISIN only. Duplicate mappings are quarantined. BSE
automation remains disabled; the RELIANCE live-smoke fixture is separately
cross-checked against an official NSE archive filing.


## Sector and industry classification

The public NSE Indices structure is four-tiered: macro-economic sector,
sector, industry and basic industry. Its July 2023 guide describes 12 macro
sectors, 22 sectors, 59 industries and 197 basic industries. Company assignment
is based primarily on audited consolidated annual-report revenue; multi-line
businesses are classified by segment-revenue contribution. The public guide is
a taxonomy, not a complete free company-wise mapping file. NSE Indices states
that it retains proprietary rights in the classification material and asks
users to obtain prior consent for commercial use. Do not redistribute the
taxonomy or use it commercially without permission.

Do not label the workbook's existing custom Sector/Industry values as official
NSE/BSE classifications without issuer-level evidence. For any manually
researched mapping, retain the issuer, reporting period, source URL, source
date, revenue basis and all four taxonomy levels. Mark missing evidence as
UNVERIFIED; never infer an official classification from a ticker or company
name alone.

The BSE domestic tariff sheet lists INR 150,000 for a one-time sectoral
classification request and INR 250,000 for monthly/daily updates. Those paid
services are excluded under the project's no-paid-data requirement. BSE EOD
Bhavcopy and master-file products are also listed as paid products; automated
BSE EOD ingestion remains disabled.

## Financial ratio basis

The fact-based ratio helper requires explicit statement basis
(`CONSOLIDATED` or `STANDALONE`), normalized currency (`INR_CRORE`),
period type (`ANNUAL` or `QUARTERLY`), and a comparable growth basis
(`YOY` for annual; `YOY` or `QOQ` for quarterly). It keeps group PAT
separate from PAT attributable to owners: ROE uses owners' PAT and average
owners' equity when supplied, while operating-cash-flow/PAT uses group PAT.
ROCE uses EBIT over average capital employed; debt/equity uses gross
borrowings over total equity. Balance-sheet totals are checked separately
with `validate_balance_sheet_equation`.

A real-data calculation fixture uses Reliance Industries' FY2025-26
consolidated annual report. It validates growth, ROE, ROCE, operating cash
conversion, leverage, EBITDA margin, ROA, current ratio, interest coverage,
free cash flow and the balance-sheet equation. The live PDF smoke also
downloads the original 147-page report, locates the consolidated statements,
and extracts current/comparative operating, investing, financing and net
cash-movement values from the cash-flow statement in INR crore.


## Free RSS news sources

The news adapters support the NSE Financial Results RSS feed, BSE
announcements RSS, and Google News RSS search URLs. Google News RSS is built
per company/ticker query (no paid API key); exchange feeds are fetched once
and then matched against the issuer universe. RSS fetching is HTTPS-only,
host-allowlisted, redirect-bounded and response-size-limited. BSE RSS support
does not enable automated BSE EOD or security-master downloads.
