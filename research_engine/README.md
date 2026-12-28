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
- SME segment must come from exchange security-master metadata; ticker spelling
  is not sufficient.
- ISIN changes after corporate actions must be effective-dated.
- Shareholding XBRL facts preserve raw unit, concept, context and dimensions.
  Percentage is never inferred from a raw share count.
- Bulk/block transactions are not a substitute for quarter-end shareholding.
- News similarity never overrides issuer identity.
- AI output is supplemental. Deterministic source facts and calculations remain
  reproducible without AI.

## Local tests

Install base and isolated dependencies:

```bash
pip install -r requirements.txt
pip install -r requirements-research.txt
python -m unittest discover -s tests -v
```

Live source checks are separate from unit tests and must be run with a dated
sample, with all results written to an audit report. No live API result should
be treated as verified solely because an HTTP request succeeded.

## Licensing

PyMuPDF is not a mandatory dependency because its AGPL/commercial licensing
needs review. pypdfium2 is currently used for page location. pdfplumber remains
the selected-page extractor. Tesseract is an optional external OCR dependency.
