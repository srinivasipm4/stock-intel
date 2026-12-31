# Standalone Apps Script staging copy

This file combines the uploaded 31 December 2026 standalone Stock Intelligence Automation source with the reviewed NewsData/Tavily additions.

## Safety

- This is a **staging-only source file**, not a deployed Apps Script project.
- The staging source is configured to use the staging spreadsheet copy supplied for this test. Do not replace it with the production spreadsheet ID.
- The existing live project and its `ALERT_API_SECRET` Script Property remain untouched.
- Do not modify the separate `Macro.gs` project.
- The staging spreadsheet copy has been created. Open its bound Apps Script project, paste the current `Code.gs` from this directory, and set a staging-only `ALERT_API_SECRET` Script Property before deployment.
- The two new routes are inserted after the existing authenticated `news` route and before the existing sentiment and Alert_Log fallback routes.

## Added routes

- `news_batch` -> `saveNewsArticlesBatch(data)`
- `provider_usage_reserve` -> `reserveProviderCredit(data)`

Both routes are behind the original shared-secret check in `doPost(e)`. Existing daily batch, single-news, sentiment, alert fallback, and volume-history functions are retained from the uploaded source.

## Validation

The repository's combined-source quota harness and integration harness execute this file under a mocked Apps Script runtime. This verifies syntax, route dispatch, authentication gates, bulk-upsert semantics and quota ledger logic. It does not replace an in-Google staging deployment test.
