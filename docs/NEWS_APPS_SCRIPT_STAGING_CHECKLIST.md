# Apps Script production and staging release checklist

## Source of truth

- Production candidate: apps_script/production/Code.gs
- Isolated staging source: apps_script/staging/Code.gs
- The shared route, quota, volume-recovery and date-handling functions are checked for parity by tests/apps_script_production_patch_parity_harness.js.
- The production and staging spreadsheet IDs are deliberately different. Never copy staging CONFIG or staging-only acceptance routes into production.
- apps_script/NewsBatchUsagePatch.gs is a superseded historical marker. Do not deploy or paste it. The complete production implementation is in production/Code.gs.
- Do not use a standalone patch file in place of the complete Code.gs.

## Core route contract

All routes remain behind ALERT_API_SECRET in doPost(e).

| Route | Purpose | Write behaviour |
|---|---|---|
| alert fallback | Append/dedupe Alert_Log | Writes only after validation and lock |
| daily_batch_get / daily_batch_get_latest | Read Daily_Batch_Log | Read-only |
| daily_batch_save | Upsert Daily_Batch_Log | Formula-safe text writes |
| news / news_batch | Upsert News_History A:N; merge duplicate URL matches | news_batch supports dryRun |
| sentiment_update | Update sentiment fields in News_History | Formula-safe text writes |
| provider_usage_reserve | Reserve Tavily or NewsData quota | dryRun never changes Script Properties |
| collectVolumeHistory | Collect MainWatchlist volume history | Bounded 25-stock batches with retry queue |

## Provider quota contract

### Tavily

- Free monthly allowance assumed by this project: 1,000 credits.
- Hard cap: 950 credits, intentionally leaving 50 credits unused.
- Protected allocations: 300 MainWatchlist credits, 500 Watchlist credits, 150 shared reserve credits.
- Advanced Search reserves 2 credits per search.
- Daily burst limits: 30 MainWatchlist credits and 50 Watchlist credits.
- Monthly aggregate and daily counters are maintained in Script Properties using Asia/Kolkata calendar keys.
- Tavily documents a calendar-month reset but does not publish the reset timezone. To avoid resetting the internal ledger early, reservations are held until 06:00 IST on day one (30 minutes after UTC month rollover). This does not affect Indian market hours or the 17:00 IST MainWatchlist batch. Because Tavily does not publish the timezone, verify the account dashboard's reset boundary; extend the grace if the provider confirms a later reset timezone.
- Missing/corrupt initialized ledger state fails closed. Existing legacy daily counters are migrated only when safe; old counters are pruned only after the aggregate is persisted.
- Dry-run reservations do not mutate quota properties.

### NewsData.io

- The free-tier contract enforced by the Apps Script ledger is 200 requests/credits in a rolling 24-hour window and 30 in any rolling 15-minute window.
- The Python adapter spaces request starts by 32 seconds, below the 30/15-minute limit.
- Every request reserves one credit before the HTTP call. The shared Script Properties ledger and script lock protect overlapping/manual runs.
- The internal ledger reserves one credit before every attempted v2 request and never refunds ambiguous transport failures. This matches the v1 credit documentation's one-request/one-credit rule regardless of returned result count, and prevents undercounting when a request may have reached the provider but the response was lost.
- HTTP 429 is not retried. The adapter stops the current pagination run and the Python provider circuit breaker prevents repeated calls during that workflow run.
- The adapter now uses the NewsData v2 News endpoint (/api/2/news), the X-ACCESS-KEY header and the v2 next_page cursor. The full pagination and integration tests must remain green; live provider coverage is a separate acceptance gate.

## Sheet safety and data validation

- All externally supplied news, AI analysis, sentiment and alert text is passed through safeSheetText before being written to cells.
- Bulk news accepts at most 100 articles per request, rejects malformed rows individually, validates URLs and finite relevance scores, and reports appended/merged/rejected counts.
- Duplicate article URLs merge stock codes/names without overwriting sentiment columns.
- News_History retains its 14-column A:N schema.
- Volume-history tickers are validated before insertion into GOOGLEFINANCE formulas. NSE/BSE prefixes and ampersands are supported, including M&M.
- Volume dates, alert deduplication keys and Daily_Batch_Log run dates use the configured Asia/Kolkata spreadsheet calendar.
- Existing VOLUME_FAILED_TICKERS values are migrated into VOLUME_RETRY_TICKERS. Retry batches are limited to five tickers, with at most three attempts per ticker per rotation; the normal MainWatchlist scan continues within the 25-item batch cap.
- Malformed retry state fails closed instead of silently dropping failed tickers.

## Market calendar

- `market_calendar.py` contains the verified 2026 and 2027 weekday holidays for NSE's Capital Market segment; the 2027 weekday closures match BSE's Equity segment notice.
- Watchlist and MainWatchlist both skip weekends and listed exchange holidays before reading sheets or collecting news.
- The monitor fails closed when a calendar year has not been added. Before each new calendar year, verify both exchanges' equity-segment circulars and update `MARKET_HOLIDAYS` plus its regression tests. Special Muhurat sessions are excluded from regular monitoring until their exchange-notified timings are explicitly supported.
- Sources: [NSE 2026 circular NSE/CMTR/71775](https://nsearchives.nseindia.in/content/circulars/CMTR71775.pdf), [NSE 2027 circular NSE/CMTR/78111](https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf), and [BSE 2027 notice 20261222-8](https://www.bseindia.com/downloads/UploadDocs/Notices/20261222-8/20261222-8.pdf).

## AI provider and zero-cost guard

The code uses fixed model identifiers rather than arbitrary paid-model overrides: Gemini 3.8 Flash, NVIDIA Nemotron 3.5 Super VL and Lightning free NIM endpoints, Groq GPT-OSS 20B, OpenRouter's openrouter/free router, and Cloudflare Workers AI Llama 3.1 8B Instruct Fast.

- OpenRouter is pinned to openrouter/free; do not replace it with a paid model.
- NVIDIA calls use the published free NIM endpoints, not partner-hosted paid endpoints.
- Cloudflare calls use the account's Workers AI endpoint and the free model identifier.
- Groq GPT-OSS 20B is available on Groq's Free tier (published base limits: 10 requests/minute, 100 requests/day, 8,000 tokens/minute and 200,000 tokens/day). Groq's Developer tier is token-priced and requires a payment method. The code cannot inspect the account's billing tier. Keep the Groq account on Free and do not add/enable Developer billing if the zero-cost requirement remains.
- Provider API keys and free-tier quotas are account-side settings. A 429/limit response disables that provider for the remainder of the workflow run; HTTP 429 is not retried.

## Local regression tests

The CI runs the following offline checks:

- tests/news_batch_quota_harness.js: 21 quota scenarios against production and staging.
- tests/apps_script_staging_integration_harness.js: 12 bulk archive, formula-safety and malformed-input scenarios.
- tests/apps_script_volume_recovery_harness.js: 9 bounded retry, legacy migration, ticker and India-date scenarios.
- tests/apps_script_production_patch_parity_harness.js: 10 shared-function and spreadsheet-isolation checks.
- Full Python unit suite and compileall across the repository.

These harnesses use mocked Apps Script services; they do not call Tavily, NewsData, Gemini, Groq, NVIDIA or Cloudflare.

## Staging deployment and acceptance

1. Use only the separate Stock Intelligence Automation - STAGING Apps Script project and staging spreadsheet.
2. Verify its ALERT_API_SECRET Script Property matches the GitHub Actions staging environment secret. Never print secrets in logs.
3. Copy apps_script/staging/Code.gs into the staging editor and deploy a new version of the existing staging web app, preserving its URL and access settings.
4. Run the staging acceptance workflow only against the staging endpoint. It performs a uniquely tagged append, duplicate merge, read-back and scoped cleanup.
5. Verify the cleanup read-back is empty and record the deployment version, commit SHA and workflow run.

A source-only CI pass does not deploy the staging source or prove that the live staging endpoint is running the latest source.

## Production deployment and release gate

1. Review and approve the production Code.gs candidate.
2. Merge the approved PR.
3. Copy the complete apps_script/production/Code.gs into the production Apps Script editor and deploy a new version of the existing production web app.
4. Reconcile any intentionally retained header lines in the production editor before replacing content; do not delete user-retained lines blindly.
5. After deployment, manually dispatch Production Apps Script Read-only Smoke and select DEPLOYED. It checks invalid-secret rejection, the 300/500/150 Tavily allocation, NewsData 200/24h plus 30/15m limits, news_batch dry-run and Daily_Batch_Log read access. It performs no sheet writes and makes no provider API calls.
6. Keep MainWatchlist paused until production smoke succeeds and the separate schedule re-enable change is explicitly approved.

The MainWatchlist AI not-before gate remains 17:00 IST. Its schedule is a separate release decision; deploying Code.gs does not automatically enable it.

## Rollback

If staging acceptance or production read-only smoke fails, keep MainWatchlist paused, do not reset Script Properties, preserve quota counters and logs, and restore the previous Apps Script web-app version. Production spreadsheet rows must not be manually cleared as a rollback step.

