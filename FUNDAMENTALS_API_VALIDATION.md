# Isolated fundamentals API validation

This pilot is separate from production monitoring. It does not write to Google Sheets, send Telegram messages, or alter the stock-monitor workflow.

## Current live-validation evidence (29 December 2026)

The one-company live pilot was run for **ADANIPORTS (NSE), consolidated**. Two GitHub Actions artifacts were retrieved and inspected:

- [Run 52447492983](https://github.com/srinivasipm4/stock-intel/actions/runs/52447492983)
- [Run 52447568966](https://github.com/srinivasipm4/stock-intel/actions/runs/52447568966)

Each run made at most one request to DalalOS and one to Fincrux. Both providers returned HTTP 200 and passed issuer, statement-basis, schema, and financial-period validation. These were two separate live runs; do not repeat them merely to obtain another identical response.

### Findings from the actual responses

- Fincrux's live response uses **row-major financial matrices**: reporting periods are column headers and financial metrics are rows. The parser recognized this actual layout and extracted the line-item / period / value records.
- Fincrux supplied seven financial sections. Its quarterly-results periods overlapped DalalOS at 2025-12-31, 2026-03-31, 2026-06-30, and 2026-09-30.
- DalalOS explicitly identified currency as INR. Its latest period was 2026-09-30; `cached_at` was 2026-12-17T06:26:09Z and the API reported `stale=false`. Its cache age was about 11.9 days at the time of the run. The cache age is distinct from the reporting-period date; the provider's source-check said recent and reported no newer filing through 28 December 2026.
- Fincrux reported `last_updated_at=2026-12-25T15:36:36.334992`, but the timestamp had no timezone. Its calendar date is known; an exact age in seconds is deliberately not calculated.
- Fincrux did not explicitly return currency or scale metadata. The code must not describe INR crore as provider-declared. It also does not assume the inferred quarterly-results scale applies to the separate balance-sheet section.

## Evidence-gated scale inference and numeric reconciliation

To support a cautious cross-provider comparison when Fincrux omits unit metadata, the isolated parser now permits **inference**, not silent assumption. It requires all of the following:

1. DalalOS explicitly declares INR.
2. At least 12 unique same-period numeric matches across four independent line items and at least three distinct periods; each calibration line item must be present in at least three periods. Duplicate or conflicting metric/period rows do not increase the evidence count. Net profit is excluded as a scale-calibration anchor because group-versus-owners attribution can differ.
3. One unique candidate scale must place every matched value within 0.1% of the corresponding DalalOS value.
4. The report labels the result `INFERRED_BY_CROSS_PROVIDER`, not provider-declared metadata, and includes the evidence and threshold.

The actual ADANIPORTS live values provide 16 matches across four line items and four quarters (Sales, Interest, Depreciation and Profit before tax). Net profit is deliberately excluded from scale calibration. The inferred Fincrux scale is INR crore (10,000,000 rupees per displayed unit); the largest relative difference among the 20 anchor values is approximately 0.0286%, below the 0.1% threshold. This supports the inferred scale for this issuer/sample; it does not prove that every Fincrux issuer or endpoint uses the same scale.

The mapped calibration line items are Sales to DalalOS revenue from operations, Interest to interest expense, Depreciation to depreciation, and Profit before tax to pretax income after associates. Each line item must occur in at least three distinct periods. Net Profit can still be displayed as a definition-review comparison once the quarterly-results scale is established, but it cannot establish the unit scale. The inferred quarterly-results scale is not automatically applied to the balance-sheet section. Integer crore display values are compared with a half-crore rounding tolerance. Group net profit is numerically aligned but remains tagged as definition-review because the group-versus-owners attribution must be confirmed; inference and numerical agreement do not erase accounting-definition differences.

### Comparisons that remain restricted

- Although the live display values at 2026-09-30 appear numerically close for total assets and materially different for borrowings versus total debt, Fincrux did not declare the balance-sheet section's currency/scale. The inference is calibrated from quarterly income-statement rows only, so balance-sheet figures remain unscaled and are not compared. A future balance-sheet comparison requires section-specific unit metadata or independent multi-period corroboration.
- Fincrux's simplified quarterly Expenses line is not mapped to DalalOS total expenses.
- Fincrux Operating Profit and Other Income are not directly mapped because their definitions did not consistently reconcile across the four quarters.
- Fincrux Total Liabilities includes equity in its displayed presentation and equals its Total Assets; it is not compared with DalalOS liabilities-only.
- Fincrux cash-flow rows are annual in this sample, while the requested DalalOS quarterly response does not provide quarterly cash flow. No annual/quarterly flow comparison is made.
- Annual Profit & Loss sections are kept separate from quarterly flows.

A successful HTTP 200 or a provider-level PASS is not, by itself, a financial accuracy pass. The reconciliation report distinguishes declared units, inferred units, numeric equality, rounding matches, definition-review items, and non-comparable values.

## One-shot workflow and quota safeguards

The repository's default branch contains the manual workflow `.github/workflows/isolated-provider-fundamentals-validation.yml`. It checks out the branch selected for `workflow_dispatch` and runs one company. A workflow-level guard allows at most one manual live validation dispatch per IST calendar day and fails closed if GitHub run history cannot be read. The protected-priority reserve cannot be enabled from this workflow. This daily limit is a conservative workflow guard, not an account-wide quota ledger: other tools or machines must share a durable `PROVIDER_LEDGER_PATH`. A separate branch workflow runs the full repository unit-test suite without provider calls.

The two completed live runs above are sufficient to confirm the real row-major layout and provider response schemas. Avoid another live call unless a specific unresolved discrepancy requires it, because provider quotas are limited. If a future controlled live validation is justified:

- Use one NSE symbol and one statement basis.
- Check available quota first. The GitHub Actions live workflow additionally limits itself to one dispatch per IST calendar day and routine quota only.
- Keep one request per provider and never retry HTTP 429, 401, 402 or 403.
- Do not use a fresh empty quota ledger to bypass account-level limits; the workflow's hosted runner ledger is ephemeral and does not persist between runs.
- Preserve only the sanitized report. Never upload raw provider payloads, API keys, or the SQLite quota database.

Published free-tier limits in the project notes:
- DalalOS Free: 500 REST credits/month (REST and MCP allowances are separate); exact charges should be read from the response header when available.
- Fincrux Hobby: five API requests per day at account level.

Fincrux is not suitable for a daily 190–250-stock fundamentals sweep. Keep these providers out of the 10-minute market monitor. Any broader use must be designed around the documented quotas, data quality, and an account-persistent quota ledger.

## Endpoints used

- DalalOS: `GET https://mcp.dalalos.in/v1/stocks/{symbol}/financials`, Bearer authentication, `period_type=quarterly`, `limit=4`, `statement_type=consolidated`.
- Fincrux: `GET https://api.fincrux.org/api/financials/{symbol}`, `api_key` query parameter, `statement_type=consolidated`.

Official documentation:
- https://dalalos.in/docs/rest-api/financials-and-peers/stocks-q-financials
- https://fincrux.org/docs/company-financials
- https://fincrux.org/docs/getting-started

## Validation coverage

- HTTP status and JSON envelope; returned NSE symbol; served statement basis.
- Section schemas, non-empty financial rows, extractable reporting periods, and an actual Indian calendar-quarter-end date in `quarterly_results`. A random date or month-only bucket cannot satisfy the quarterly-period gate. DalalOS quarterly validation also requires quarter-end dates and an explicit `period_type=quarterly`.
- Numeric comparisons and inferred scale are blocked unless DalalOS explicitly reports `stale=false`; missing or ambiguous freshness is not treated as fresh.
- Nested arrays and objects; row-major matrices with dates in column headers; date-first/transposed matrices; object wrappers with headers/columns and rows/data/values; malformed and missing-period data.
- Separate API-envelope, schema, financial-data, and reporting-period statuses.
- DalalOS reporting date (`as_of`), API cache timestamp (`cached_at`), cache age, stale status, reasons, filing date, source-check status, and newer-filing indication. An old financial reporting period is not automatically a stale cache.
- Fincrux `last_updated_at` age is calculated only when timezone-aware. Naive timestamps retain a missing-timezone status.
- Numeric extraction preserves integer precision. Scale inference is evidence-gated and explicitly labelled. No annual/quarterly flow alignment, liabilities/equity conflation, or unsupported line-item mapping is allowed.

## Safety

- No automatic retry, backoff, or force-refresh.
- No full raw provider payload or API key is written to the report.
- No production code, Google Sheets, Telegram, or monitoring schedule is changed.

## Local quota ledger, cache and circuit breaker

The one-shot runner uses `provider_quota.py` with a local SQLite ledger.

- DalalOS usage is tracked by calendar month in Asia/Kolkata; Fincrux usage is tracked by IST calendar day.
- Each network request reserves quota before it is sent. DalalOS actual credit usage is reconciled when `X-DalalOS-Credits-Charged` is available; otherwise the one-unit reservation remains as a conservative estimate.
- Successful API envelopes are cached for six hours using a credential-free request identity (provider, endpoint, symbol, and non-secret parameters). Cache hits do not consume quota.
- HTTP 401, 402, 403 and 429 open the provider circuit for the current quota window. No retry is performed.
- The default local database is `.stock_intel_provider_quota.sqlite3`. Set `PROVIDER_LEDGER_PATH` to a durable private path when running locally. GitHub-hosted runners are ephemeral; their SQLite database does not persist between runs.
- The ledger never stores API keys or credential-bearing URLs. Do not upload the SQLite database or raw provider responses.
- Routine calls are capped at 300 DalalOS credits/month and three Fincrux requests/day; hard caps remain 500/month and five/day. The one-shot runner defaults to routine quota.

The regression suite covers parser layouts, all four Indian fiscal-quarter labels including Q1, strict quarterly period validation, explicit currency requirements, rejection of explicit foreign currencies, stale-data comparison blocking, point-in-time balance-sheet date alignment, exact symbol/ISIN reconciliation, screen pagination schema, the actual sanitized live numeric sample, evidence-gated unit inference, IST quota windows, cache expiry, charge reconciliation, and no-retry circuit-breaker behaviour.
