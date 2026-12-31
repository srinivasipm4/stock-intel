# NewsData.io Apps Script staging and activation checklist

## Current deployment state

The NewsData.io Python integration and the additive Apps Script patch are merged into `main`, but the Apps Script patch is **not installed in the live Apps Script project**. The daily MainWatchlist schedule is intentionally paused in `.github/workflows/stock-intel.yml`.

The repository contains only the additive patch, not the current live Apps Script project source. A Library upload named `Pasted text(20261215-111448).txt` is a **15 December 2026 snapshot** of the standalone `Stock Intelligence Automation` Apps Script project; it is useful for understanding the existing handler but is not a live read of the editor or deployed runtime. It shows that `doPost(e)` reads `ALERT_API_SECRET` from Script Properties, checks the secret before routing, has existing `news` and `sentiment_update` routes, and uses `jsonResponse(...)` and `CONFIG.SPREADSHEET_ID`. The same snapshot shows the 14-column `News_History` row layout with article URL in E and matched stock codes/names in F:G.

Do not modify the user's separate `Macro.gs` project. The intended target is only the standalone `Stock Intelligence Automation` project. Before applying the patch, compare the current live `Code.gs` in the Apps Script editor with the 15 December snapshot and confirm its authentication, `CONFIG`, route list, and tab schema have not changed.

## Required Apps Script additions

The patch is `apps_script/NewsBatchUsagePatch.gs`. It adds two routes and two functions:

| Route | Function | Purpose |
|---|---|---|
| `news_batch` | `saveNewsArticlesBatch(data)` | Bulk upsert matched MainWatchlist news into the existing `News_History` A:N layout |
| `provider_usage_reserve` | `reserveProviderCredit(data)` | Lock-protected NewsData rolling-24-hour reservations and Tavily monthly/daily credit reservations |

### Integration rules

1. Export/download a versioned backup of the current Apps Script project before editing.
2. Make a **separate staging copy** of the Apps Script project and connect it only to a staging spreadsheet with the same required tab names and column layouts.
3. Inspect the live `doPost(e)` authentication block. Preserve it exactly. The 15 December snapshot shows the existing pattern: read `ALERT_API_SECRET` from Script Properties, compare it with `data.secret`, and reject unauthorised calls before any route. Do not add a second weaker authentication path.
4. In the existing `doPost(e)`, add the `news_batch` and `provider_usage_reserve` route branches after authentication, immediately after or alongside the existing `news` route and before the fallback price-alert parsing. Keep the existing `daily_batch_*`, `news`, `sentiment_update`, and Alert_Log fallback routes unchanged. Do not create a second `doPost(e)`.
5. Paste the `reserveProviderCredit(data)` and `saveNewsArticlesBatch(data)` functions from the patch into the same standalone project. Check that the function names do not already exist.
6. Confirm the live project still defines `jsonResponse(...)` and `CONFIG.SPREADSHEET_ID`. Keep the staging spreadsheet ID in staging only. The 15 December snapshot uses a `News_History` tab with 14 columns and columns E:G for article URL and matched stock codes/names; verify the current live header row and layout before integration.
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
