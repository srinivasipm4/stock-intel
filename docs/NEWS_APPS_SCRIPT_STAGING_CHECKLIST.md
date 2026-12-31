# NewsData.io and Tavily Apps Script integration checklist

## Current state

- The combined standalone staging source is `apps_script/staging/Code.gs`.
- It uses staging spreadsheet ID `10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY` and is intended for the separate **Stock Intelligence Automation - STAGING** project only.
- The additive production-installable route functions are mirrored in `apps_script/NewsBatchUsagePatch.gs`; this patch is not installed in production.
- `apps_script/production/VolumeAndStandaloneReadFix.patch.gs` contains the production-only fixes for volume ticker retry and standalone spreadsheet access. It is a patch reference, not a deployed production file.
- The production Apps Script deployment and production spreadsheet remain unchanged.
- The MainWatchlist daily schedule remains paused until staging acceptance, review and explicit release approval.

## Source-of-truth rules

1. Treat `apps_script/staging/Code.gs` as the canonical combined implementation for route functions and tests.
2. `apps_script/NewsBatchUsagePatch.gs` mirrors only `reserveProviderCredit(data)` and `saveNewsArticlesBatch(data)` for a future production integration. Keep its two function bodies in sync with the staging copy whenever they are changed.
3. Never copy the staging CONFIG or staging-only `staging_test_inspect` / `staging_test_cleanup` routes into production.
4. Before any production installation, compare the current production `Code.gs` with the user's actual live editor source, preserve its CONFIG, existing authentication, all existing routes, tabs and schema, and obtain explicit approval.
5. Do not change the Telegram alert threshold contract as part of this Apps Script integration.

## Required routes

| Route | Function | Purpose |
|---|---|---|
| `news_batch` | `saveNewsArticlesBatch(data)` | Bulk upsert MainWatchlist articles into `News_History` A:N; merge duplicate URL stock matches into F:G |
| `provider_usage_reserve` | `reserveProviderCredit(data)` | Lock-protected Tavily monthly/daily credits and NewsData rolling-24-hour request reservations |

Both routes must remain behind the existing `ALERT_API_SECRET` check. Existing daily-batch, single-news, sentiment, Alert_Log and volume-history routes must remain intact.

## Quota contract

- Tavily Advanced Search: 2 credits per search.
- Tavily total monthly hard cap: 950 credits per IST calendar month, with 300 MainWatchlist, 500 Watchlist and 150 shared-reserve allocation. The monthly aggregate and daily burst counters both use Asia/Kolkata.
- Tavily daily burst ceilings: 30 MainWatchlist credits and 50 Watchlist credits.
- Dated daily counters from previous UTC months are pruned only after their monthly aggregate has been safely persisted; current-month daily counters remain. Dry-runs never migrate or prune quota properties.
- NewsData.io: 200 requests in any rolling 24-hour window.
- Corrupt, malformed or unexpectedly missing initialized ledger state fails closed.
- Untrusted news and AI text is stored literally to prevent formula injection.
- Prior-month daily Tavily counters are removed only after current-month aggregate migration is persisted; current-month burst counters are preserved.
- Dry-runs must not modify sheet rows or Script Properties.
- Preserve the current 429 no-retry / run-level provider circuit-breaker behaviour in Python.

## Local validation

Run all three Apps Script harnesses and syntax checks:

```bash
cp apps_script/staging/Code.gs /tmp/stock-intelligence-staging.js
node --check /tmp/stock-intelligence-staging.js
cp apps_script/NewsBatchUsagePatch.gs /tmp/NewsBatchUsagePatch.js
node --check /tmp/NewsBatchUsagePatch.js
node --check tests/apps_script_staging_integration_harness.js
node --check tests/news_batch_quota_harness.js
node --check tests/apps_script_volume_recovery_harness.js
node --check apps_script/production/VolumeAndStandaloneReadFix.patch.gs
node --check tests/apps_script_production_patch_parity_harness.js
node tests/apps_script_staging_integration_harness.js
node tests/news_batch_quota_harness.js
node tests/apps_script_volume_recovery_harness.js
node tests/apps_script_production_patch_parity_harness.js
python -m unittest discover -s tests -v
```

Expected Apps Script harness coverage:
- 11 integrated staging scenarios.
- 18 quota scenarios.
- 10 production function parity comparisons and 9 production patch safety checks.
- 6 volume recovery / date-timezone / standalone spreadsheet scenarios.

CI must run these checks for changes to either Apps Script source, the harnesses or the workflows.

## Staging deployment and live acceptance

1. Use only the separate staging Apps Script project and staging spreadsheet.
2. Confirm the staging Script Property `ALERT_API_SECRET` matches the GitHub Actions `staging` environment secret. Never reveal the secret in logs.
3. Copy the current canonical staging source into the separate staging project and deploy a new version of the existing staging web-app deployment, keeping its URL, execution identity and access settings.
4. Only after redeployment, manually dispatch `.github/workflows/apps-script-staging-smoke.yml`. The workflow is deliberately manual because it performs one uniquely tagged staging-only append, duplicate merge, inspect and scoped cleanup.
5. Verify the cleanup read-back is empty. The workflow itself rejects any endpoint other than the exact staging deployment URL.
6. Record deployment version, timestamp, commit SHA, test output and cleanup confirmation.

The live smoke workflow does not run automatically on code pushes or pull requests. This prevents a code-only change from writing into an outdated or unintended deployment.

## Production release gate

Do not install the production patch or re-enable MainWatchlist execution until all of these are true:

- Latest CI checks are green.
- Staging Apps Script has been manually redeployed from the reviewed source.
- Staging persistent-write, duplicate-merge, read-back and cleanup acceptance all pass.
- The live production Apps Script source has been compared with the current user-supplied production baseline.
- Explicit approval is obtained for the production change and the separate schedule re-enable change.

Keep the MainWatchlist daily schedule paused until the separate release PR is approved. Preserve existing Script Properties and quota state; never reset quota counters as a deployment step.

## Rollback

If staging verification fails, leave the MainWatchlist schedule paused, restore the previous staging web-app version, and preserve quota properties and logs for diagnosis. Production remains untouched.


## Prepared production corrective patch

The uploaded production `Code.gs` baseline was compared with the staging copy. The shared functions were identical except for the intended timezone-safe date normalization, volume retry change and `getLatestDailyBatchProgress` standalone spreadsheet fix. The production patch file therefore contains only those three function replacements and three CONFIG additions (`SPREADSHEET_TIMEZONE`, `RETRY_BATCH_SIZE`, and `MAX_VOLUME_RETRY_ATTEMPTS`); it deliberately omits both spreadsheet IDs and leaves authentication, routes, all other functions and the first two CONFIG lines untouched. Apply it only after staging verification and explicit approval.
