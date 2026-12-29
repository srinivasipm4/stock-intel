# Isolated fundamentals API validation

This pilot is separate from production monitoring. It does not write to Google Sheets, send Telegram messages, or alter the stock-monitor workflow.

## Isolated one-shot run before merge

The workflow file is currently only on this unmerged PR branch. GitHub does not expose a new `workflow_dispatch` workflow for manual runs until the workflow file exists on the repository's default branch. Do not merge this PR just to enable the test.

For an isolated live check before merge, check out `feature/fundamentals-api-validation` in a local or isolated VM and run:

```bash
python -m pip install requests
read -s -p "DalalOS API key: " DALAL_API_KEY; echo; export DALAL_API_KEY
read -s -p "Fincrux API key: " FINCRUX_API_KEY; echo; export FINCRUX_API_KEY
TEST_SYMBOL=ADANIPORTS TEST_STATEMENT_BASIS=consolidated REPORT_PATH=fundamentals-api-report.json python fundamentals-api-test.py
```

The script makes at most one request to each provider, writes a sanitized report, and does not write to Google Sheets, Telegram, or production monitoring. Do not paste keys into chat, source files, shell history, logs, or artifacts.

After the workflow file is on the default branch, the manual GitHub Actions workflow can also be used to run the same one-company check and upload the `fundamentals-api-validation-report` artifact.

The provider workflow is opt-in. Before merge, a single pre-merge live run can be armed by adding `.github/workflows/run-one-shot-fundamentals-validation.trigger` on this feature branch with the exact commit message `RUN ONE-SHOT FUNDAMENTALS VALIDATION`. That marker is a one-shot trigger, not a scheduled workflow. It runs the complete targeted regression file first, then makes at most one request to each provider for ADANIPORTS (consolidated), and uploads a sanitized report. Do not repeat the trigger in the same quota window. The workflow also retains a manual `workflow_dispatch` entry for use after the file is available from the default branch. HTTP 429 is never retried.

Published free-tier limits:
- DalalOS Free: 500 REST credits/month (REST and MCP allowances are separate). Most REST routes cost one credit; financial trends cost four; bulk routes scale at roughly one credit per 25 requested rows with a minimum of two; the changes/filings feed costs one credit per filing returned. Credits reset on the first of each month IST.
- Fincrux Hobby: five API requests per day (account-level).

Fincrux's limit is not sufficient for a daily 190–250-stock fundamentals sweep. DalalOS has materially more free capacity and publishes bulk-screen pricing; a 190–250-row screen may cost roughly 8–10 credits if the documented bulk pricing applies. This must be confirmed from the actual X-DalalOS-Credits-Charged response before any schedule is designed. Keep Fincrux for selective deep checks and both providers outside the 10-minute market monitor. The current workflow validates one symbol and must not be looped over the universe. Avoid rerunning after a quota response.

## Endpoints used

- DalalOS: `GET https://mcp.dalalos.in/v1/stocks/{symbol}/financials`, Bearer authentication, `period_type=quarterly`, `limit=4`, `statement_type=consolidated`.
- Fincrux: `GET https://api.fincrux.org/api/financials/{symbol}`, `api_key` query parameter, `statement_type=consolidated`.

Official documentation:
- https://dalalos.in/docs/rest-api/financials-and-peers/stocks-q-financials
- https://fincrux.org/docs/company-financials
- https://fincrux.org/docs/getting-started

## What the test validates

- HTTP status and JSON envelope.
- Returned NSE symbol and served statement basis.
- Presence and shape of financial sections.
- Available quarterly periods and overlap between providers. Fincrux period discovery walks nested arrays and objects, row-major matrices with period headers across columns, date-first/transposed matrices, and object wrappers with headers/columns plus rows/data/values. Month/year labels such as Sep 2026 normalize to calendar month-end (2026-09-30); Indian fiscal labels such as Q2 FY27 normalize to the corresponding calendar quarter-end. Public Fincrux company pages show matrix-style statements, but the API documentation does not fully specify the inner array layout. These supported layouts are parser hypotheses to confirm against the first sanitized live response, not claims about a captured API payload. Only Fincrux quarterly_results and quarterly shareholding are used for quarterly alignment; P&L, balance-sheet, cash-flow and ratio periods are reported separately until their cadence is confirmed. Annual shareholding dates are also excluded from quarterly overlap.
- A strict Fincrux PASS requires the expected issuer and basis, valid section schemas, non-empty financial rows, at least one extractable reporting period, and at least one extractable quarterly_results period. Non-empty arrays with zero reporting periods are a validation failure, not a PASS.
- DalalOS freshness is separated into reporting date (as_of), cache refresh time (cached_at), cache age (data_age_seconds), stale flag, reason codes/text, filing date, source-check status and newer-filing indication. An old reporting period is not automatically a stale API cache. Its quarterly financials response can include a balance sheet when present (see `balance_sheet_available`); quarterly cash flow may be unavailable (`cash_flow_available=false`).
- Explicit rate-limit, authentication, plan-limit, no-data, and schema outcomes.
- Validation separates API-envelope success, section-schema success, and financial-data/period success. Non-empty rows with no identifiable quarterly reporting period cannot pass. DalalOS standard freshness fields (`as_of`, `cached_at`, `data_age_seconds`, `stale`, `reason_code`) are reported separately from optional detailed freshness metadata. Fincrux `last_updated_at` is parsed for age only when timezone-aware; no timezone is invented for a naive timestamp.
- Numeric reconciliation extracts matrix line-item/period/value triples and preserves integer precision. Currency and scale conversion occurs only when Fincrux explicitly supplies a recognized INR unit/scale. Revenue, PBT and point-in-time assets are mapped conservatively; expenses and group net profit remain definition-review items. Total liabilities and cash flows are withheld when definitions or cadence do not match the DalalOS quarterly endpoint. No match is declared based on unknown units or coincident dates alone.

Numeric financial values must not be compared until exact line items, reporting periods, currency, scale/units, statement basis, and flow-vs-stock semantics are mapped. In particular, revenue from operations must not be compared with total income, and balance-sheet point-in-time values must not be compared with quarterly flows. The current pilot does not claim a numeric accuracy pass without those checks. Revenue, PBT and total assets are compared on matching periods where possible; expenses and net profit remain definition-review items; borrowings are compared against DalalOS total debt as a review item; Fincrux total liabilities are not directly compared to DalalOS liabilities because the Fincrux display's total-liabilities line includes equity and reconciles to total assets; cash-flow figures are withheld when the requested DalalOS quarterly periods do not carry a cash-flow block. A successful HTTP 200 alone is not an accuracy pass.

Important evidence limitation: the nested-array example currently covered by tests is a synthetic fixture (array[].financials...), not a captured live Fincrux response. No live Fincrux or DalalOS response was available in this validation session. The next live run must preserve only sanitized schema metadata and selected numeric reconciliation values; never publish API keys or unrestricted raw responses.

## Safety

- No automatic retry, backoff, or force-refresh.
- No full raw provider payload or API key is written to the report.
- No production code, Sheets, Telegram, or monitoring schedule is changed.


## Local quota ledger, cache and circuit breaker (isolated pilot)

The one-shot runner now uses `provider_quota.py` with a local SQLite ledger.

- DalalOS usage is tracked by calendar month in Asia/Kolkata; Fincrux usage is tracked by IST calendar day.
- Each network request reserves one unit before it is sent. DalalOS actual credit usage is reconciled when the response includes `X-DalalOS-Credits-Charged`; if absent, the one-unit reservation remains as a conservative estimate.
- Successful API envelopes are cached for six hours using a credential-free request identity (provider, endpoint, symbol and non-secret parameters). Cache hits do not consume quota.
- HTTP 401, 402, 403 and 429 open the provider circuit for the current quota window. No retry is performed. Other HTTP failures are recorded without retry; they do not automatically open the quota circuit.
- The default local database is `.stock_intel_provider_quota.sqlite3`. Set `PROVIDER_LEDGER_PATH` to a durable private path when running locally. GitHub-hosted workflow runners are ephemeral; their local SQLite file does not persist across separate workflow runs.
- The ledger never stores API keys or credential-bearing URLs. Do not upload the SQLite database or raw provider responses as public artifacts.
- Routine calls are capped at 300 DalalOS credits/month and 3 Fincrux requests/day. The hard caps remain 500/month and 5/day. Set `PROVIDER_PRIORITY_REQUEST=true` only for a ranked high-priority event (fresh weekly -20% crossing, material filing, or verified critical discrepancy) to access the protected reserve; even priority calls cannot exceed the hard cap. The one-shot runner defaults to routine quota.

Tests cover IST quota windows, atomic cap enforcement, charge reconciliation, cache expiry/keying, and no-retry circuit-breaker behaviour. The API runner tests additionally verify cache reuse and that a second request is skipped after HTTP 429.
