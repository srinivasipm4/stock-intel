# NewsData.io Apps Script staging and activation checklist

## Current deployment state

The NewsData.io Python integration and the additive Apps Script patch are merged into `main`, but the Apps Script patch is **not installed in the live Apps Script project**. The daily MainWatchlist schedule is intentionally paused in `.github/workflows/stock-intel.yml`.

The repository does not contain the existing production `doPost(e)` implementation or the complete `Macro.gs` project. Therefore, this checklist deliberately does not replace or reconstruct that handler. The existing project must be backed up and its current authentication and response helpers inspected before integration.

## Required Apps Script additions

The patch is `apps_script/NewsBatchUsagePatch.gs`. It adds two routes and two functions:

| Route | Function | Purpose |
|---|---|---|
| `news_batch` | `saveNewsArticlesBatch(data)` | Bulk upsert matched MainWatchlist news into the existing `News_History` A:N layout |
| `provider_usage_reserve` | `reserveProviderCredit(data)` | Lock-protected NewsData rolling-24-hour reservations and Tavily monthly/daily credit reservations |

### Integration rules

1. Export/download a versioned backup of the current Apps Script project before editing.
2. Make a **separate staging copy** of the Apps Script project and connect it only to a staging spreadsheet with the same required tab names and column layouts.
3. Inspect the current `doPost(e)` authentication block. Preserve it exactly. Both new routes must execute only **after** the existing shared-secret validation succeeds. Do not add a second weaker authentication path.
4. Add the `news_batch` and `provider_usage_reserve` route branches after authentication and alongside the existing `news` route.
5. Paste the `reserveProviderCredit(data)` and `saveNewsArticlesBatch(data)` functions from the patch into the same project.
6. Confirm the existing project defines the `jsonResponse(...)` helper and `CONFIG.SPREADSHEET_ID`. Keep the staging spreadsheet ID in staging only. The patch expects a `News_History` tab with at least 14 columns and uses columns E:G for article URL and matched stock codes/names.
7. Confirm the Apps Script project uses the same script properties namespace as the deployed web app. Do not clear or reset quota properties during deployment.
8. Save and deploy a **new staging web-app version**. Point only staging test configuration at the staging deployment URL and staging secret.

## Staging acceptance tests

Run the existing local quota harness first:

```bash
cp apps_script/NewsBatchUsagePatch.gs /tmp/NewsBatchUsagePatch.js
node --check /tmp/NewsBatchUsagePatch.js
node --check tests/news_batch_quota_harness.js
node tests/news_batch_quota_harness.js
```

The harness must report 12 passing scenarios, including preservation of legacy same-day Tavily burst counters when moving to the new property namespace.

Then test the staging deployment and staging spreadsheet:

- Invalid shared secret is rejected for both new routes.
- Unsupported providers and invalid reservation amounts are rejected without changing counters.
- Tavily reserves exactly two credits per Advanced Search; the monthly 300/500/150 allocations, 950-credit cap, and 30/50 daily burst guards remain enforced.
- NewsData reserves one request at a time and never allows more than 200 requests in a rolling 24-hour window.
- Corrupt quota properties and lock failures fail closed.
- A valid `news_batch` payload appends a row in A:N.
- Replaying the same URL merges matched stock codes/names rather than appending a duplicate.
- A payload over 100 articles is rejected.
- Existing single-article `news`, alert, and daily-batch routes still behave as before.

Use unique staging-only article URLs and a staging-only spreadsheet. Do not test bulk archive writes or quota mutations against production.

## Re-enable sequence

After all staging tests pass and the staging endpoint is confirmed:

1. Record the staging deployment version, test results, staging spreadsheet and endpoint verification in the release record.
2. Set the GitHub Actions repository variable `MAINWATCHLIST_APPS_SCRIPT_STAGING_CONFIRMED` to the literal string `true`. This is an explicit execution guard; without it, manual MainWatchlist dispatch fails before running `stock-intel.py`.
3. In a reviewed PR, re-enable the `40 9 * * *` cron (15:10 IST) in `.github/workflows/stock-intel.yml`.
4. Keep the Python 17:00 IST not-before gate. It runs after news collection and before MainWatchlist analysis, including the analysis that may generate Telegram alerts.
5. Verify the first production run's quota counters, News_History append/merge totals, daily analysis log, and Telegram reconciliation. Do not reset quota properties.

## Rollback

If staging or first-run verification fails, restore the previous Apps Script deployment, leave the daily cron paused, and remove or set the GitHub variable back to a value other than `true`. Preserve quota properties and logs for investigation. The frequent Watchlist schedule and existing single-news route should remain unchanged.
