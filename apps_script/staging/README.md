# Standalone Apps Script staging project

This source combines the standalone Stock Intelligence Automation Apps Script supplied on 31 December 2026 with the reviewed NewsData/Tavily routes.

## Current staging setup

- The source is configured for staging spreadsheet ID `10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY`.
- It is deployed in the separate standalone Apps Script project **Stock Intelligence Automation - STAGING**.
- The staging web app is configured to execute as the owner and allow access to anyone; requests are protected by the staging-only `ALERT_API_SECRET` Script Property.
- GitHub Actions Environment `staging` contains the matching staging-only `ALERT_WEB_APP_URL` and `ALERT_API_SECRET` secrets.
- Do not copy this staging configuration or its secret into the production Apps Script project.
- The production Apps Script deployment, production spreadsheet and separate `Macro.gs` project remain untouched.

## Added routes

- `news_batch` -> `saveNewsArticlesBatch(data)`
- `provider_usage_reserve` -> `reserveProviderCredit(data)`

Both routes are behind the existing shared-secret check in `doPost(e)`. Existing daily-batch, single-news, sentiment, Alert_Log fallback and volume-history functions are retained.

## Validation

The unit/integration harnesses run this source under a mocked Apps Script runtime and cover route dispatch, authentication, bulk archive upsert/deduplication, schema guards and provider quota-ledger behaviour.

The live staging smoke workflow checks:
1. The staging URL and secrets are configured.
2. An invalid secret is rejected.
3. A valid secret can call the empty `news_batch` route without writing rows.
4. An oversized batch is rejected before spreadsheet access.

The smoke workflow includes non-mutating authentication, empty-batch, oversized-batch and dry-run checks. It also runs an explicitly scoped persistent-write acceptance test in the staging spreadsheet: it appends a uniquely tagged example.test article, inspects it, merges a duplicate stock match, then deletes only that test-run's rows and verifies cleanup. Do not point this workflow at production.

The two write-capable routes also support `dryRun: true`:

- `news_batch` validates, deduplicates and calculates append/merge/reject counts against the real staging `News_History` rows, but skips every sheet write.
- `provider_usage_reserve` evaluates the real staging quota ledger and returns the projected allow/deny decision, but skips every Script Properties write.

Example request bodies (include the staging secret as usual):

```json
{
  "type": "news_batch",
  "dryRun": true,
  "articles": [{
    "headline": "Staging dry-run acceptance check",
    "source": "Staging Test",
    "articleUrl": "https://example.test/staging-dry-run",
    "matchedStockCodes": "NSE:DRYRUN",
    "matchedStockNames": "Dry Run Test",
    "relevanceScore": 1
  }]
}
```

```json
{
  "type": "provider_usage_reserve",
  "provider": "NewsData.io",
  "purpose": "staging_dry_run",
  "credits": 1,
  "dryRun": true
}
```

A dry-run response includes `dryRun: true`. The unit harnesses assert that the sheet rows and Script Properties remain byte-for-byte unchanged. Live dry-run acceptance requires this updated source to be copied into the separate staging Apps Script project and redeployed; no production deployment is involved.


## Volume-history recovery

The staging source applies `safeSheetText()` to untrusted news and AI text before writing it into cells. MainWatchlist ticker values are restricted to a safe ticker character set before being inserted into GOOGLEFINANCE formulas.

The staging source normalizes spreadsheet Date objects using `CONFIG.SPREADSHEET_TIMEZONE` (currently `Asia/Kolkata`) rather than UTC ISO date extraction. Set this property to the spreadsheet's actual timezone. This keeps volume-history keys and Daily_Batch_Log run dates aligned to the spreadsheet calendar.

The staging source preserves failed GOOGLEFINANCE tickers in the Script Properties key `VOLUME_RETRY_TICKERS`. Up to five queued tickers are retried per continuation, while the remaining batch capacity continues the normal MainWatchlist scan. A ticker is retried at most three times in a rotation; persistent failures are logged and become eligible again in the next full rotation. An unreadable or malformed retry queue fails closed rather than silently discarding failed ticker state. A stale end-of-list cursor with no retry queue restarts the next full scan instead of skipping a cycle. The cursor and retry queue are cleared when the MainWatchlist is empty or the rotation completes.


## Quota storage hygiene

Tavily's dated daily counters are retained only for the active UTC month. On a non-dry-run reservation, the code first persists the current month's aggregate ledger, then removes obsolete daily counter keys from prior months. Current-month counters are retained so the same-day burst guard is not reset. Dry-run requests do not migrate or delete properties. This limits long-term growth against the Apps Script Properties store's 500 KB total storage limit.

## Production-only corrections prepared

The separate file `apps_script/production/VolumeAndStandaloneReadFix.patch.gs` contains only the corrected volume-history function and standalone-safe latest daily-batch read. It contains no spreadsheet ID and is not deployed. Its parity harness checks that the two functions match the reviewed staging implementation. The patch instructions add `RETRY_BATCH_SIZE: 5` and `MAX_VOLUME_RETRY_ATTEMPTS: 3` to the existing production CONFIG without replacing any of its existing ID or first lines.


## Production date and volume correction patch

The production-only patch reference now includes `normalizeDate(value)`, `collectVolumeHistory()`, and `getLatestDailyBatchProgress(data)`. The date function uses `Utilities.formatDate` with the production spreadsheet timezone instead of `Date.toISOString()`. Before a production change, confirm the spreadsheet timezone and set `SPREADSHEET_TIMEZONE` in the existing production CONFIG accordingly. The patch remains uninstalled.
