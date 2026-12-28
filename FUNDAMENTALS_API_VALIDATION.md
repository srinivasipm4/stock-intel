# Isolated fundamentals API validation

This pilot is separate from production monitoring. It does not write to Google Sheets, send Telegram messages, or alter the stock-monitor workflow.

## Manual run

1. In GitHub Actions, select **Isolated DalalOS and Fincrux Fundamentals Test**.
2. Run it with symbol `ADANIPORTS` and statement basis `consolidated`.
3. The workflow reads repository secrets `DALAL_API_KEY` and `FINCRUX_API_KEY`. Do not put either key in workflow inputs, code, logs, or artifacts.
4. Download the `fundamentals-api-validation-report` artifact.

The workflow is manual-only. It makes at most one request to each provider per run and never retries HTTP 429.

Published free-tier limits:
- DalalOS Free: 50 REST credits per month; most routes cost one credit per call.
- Fincrux Hobby: five API requests per day.

These limits are not sufficient for a daily 190–250-stock fundamentals sweep. Keep both providers as isolated spot-check/fallback sources only; do not add per-stock calls to the MainWatchlist rotation. The current workflow validates one symbol and must not be looped over the universe. Avoid rerunning after a quota response.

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
- Available quarterly periods and overlap between providers. Only Fincrux quarterly_results and quarterly shareholding are used for quarterly alignment; P&L, balance-sheet, cash-flow and ratio periods are reported separately until their cadence is confirmed. Annual shareholding dates are also excluded from quarterly overlap.
- Freshness fields where supplied.
- Explicit rate-limit, authentication, plan-limit, no-data, and schema outcomes.

Numeric financial values are deliberately not compared yet. DalalOS and Fincrux use different response structures, and values must first be mapped by exact line item, period, currency, units, and consolidated/standalone basis. A successful HTTP 200 alone is not an accuracy pass.

## Safety

- No automatic retry, backoff, or force-refresh.
- No full raw provider payload or API key is written to the report.
- No production code, Sheets, Telegram, or monitoring schedule is changed.
