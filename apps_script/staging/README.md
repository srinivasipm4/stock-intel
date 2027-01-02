# Standalone Apps Script staging project

This is the isolated staging counterpart to apps_script/production/Code.gs.

## Staging configuration

- Spreadsheet ID: 10VWCAPNXGf-K0RlV13szBKw6k3FTJLS6qBNgm9V4qiY
- Apps Script Script ID: 1cGco4548GEyxwErcTl2kEOOO37NgooSm-C7TzyIomcOFWA40Aq0g71T5
- Project: Stock Intelligence Automation - STAGING
- The tracked `.clasp.json` in this directory targets only this staging Script ID.
- Confirmed staging deployment ID: `AKfycbyqVES8EuUD43cpVJBfzlFUDksjsDBeQTY-ISLIACp6lAEhnJHphE9x3-QRBC8M3_K1`; current deployed version 9, with version 8 retained for rollback.
- The staging Script Property ALERT_API_SECRET and GitHub Actions staging environment secrets must match.
- Do not copy the staging spreadsheet ID, URL, secret or staging-only helper routes into production.
- Production and staging share the reviewed route, quota, news-write, volume-recovery and date-handling functions. A parity harness checks the shared function bodies.
- The Telegram outbox state machine and staging-only UUID cleanup route are implemented only in this isolated feature branch; they have not yet been deployed to the staging web app or production. After staging verification, port the reviewed outbox functions into the production project separately; never copy the entire staging `Code.gs` over production.
- The staging project must continue to target only the staging spreadsheet above. Production Apps Script and its spreadsheet remain untouched during this work.

## Supported routes

- news_batch -> saveNewsArticlesBatch(data)
- provider_usage_reserve -> reserveProviderCredit(data)
- daily batch progress get/save and latest
- single-news archive and sentiment update
- Alert_Log fallback
- MainWatchlist volume-history collection
- Telegram outbox initialization, prepare/claim, request-start, completion, failure, status, MainWatchlist retry lookup and manual reconciliation

All web routes are protected by ALERT_API_SECRET. The bulk news route supports dryRun: true. The quota route supports dryRun: true and must not change Script Properties during a dry-run.

## Quotas

- Tavily: 950 monthly credits maximum (300 MainWatchlist, 500 Watchlist, 150 shared reserve), 2 credits per Advanced Search, with daily burst limits of 30 and 50 credits.
- NewsData.io: 200 rolling-24-hour credits and 30 rolling-15-minute credits. Python request starts are paced 32 seconds apart. HTTP 429 is not retried.
- Corrupt or unexpectedly missing initialized ledgers fail closed.
- Tavily does not publish the timezone for its first-of-month reset. The internal IST ledger holds reservations until 06:00 IST on day one (30 minutes after UTC month rollover), avoiding an early local reset without affecting market-hours monitoring. Because Tavily does not publish the timezone, verify the account dashboard's reset boundary and extend the grace if the provider confirms a later reset timezone.
- The internal ledger reserves one credit before every attempted v2 request and does not refund ambiguous transport failures. This follows the v2 one-request/one-credit rule and avoids undercounting requests that may have reached the provider.

## Safety and data handling

- safeSheetText escapes formula-like news, AI, sentiment and alert strings before sheet writes.
- Bulk news batches are capped at 100 articles, reject malformed rows individually and report append/merge/reject counts.
- Volume ticker values are validated before they are interpolated into GOOGLEFINANCE formulas. Valid NSE/BSE symbols containing ampersands, such as M&M, are supported.
- Volume history uses 25-stock batches, retries up to five failed tickers per continuation, and limits each ticker to three attempts per rotation. Legacy VOLUME_FAILED_TICKERS state is migrated to VOLUME_RETRY_TICKERS.
- ISO timestamps with explicit time zones are converted to the configured Asia/Kolkata spreadsheet calendar date.

## AI provider and zero-cost guard

The model identifiers are fixed in stock-intel.py: Gemini 3.8 Flash, NVIDIA Nemotron 3.5 Super VL and Lightning free NIM endpoints, Groq GPT-OSS 20B, OpenRouter openrouter/free, and Cloudflare Workers AI Llama 3.1 8B Instruct Fast.

OpenRouter is pinned to its free router, and NVIDIA uses free NIM endpoints rather than partner-hosted endpoints. Groq GPT-OSS 20B is free only while the Groq account remains on its Free tier (published base limits: 10 requests/minute, 100 requests/day, 8,000 tokens/minute and 200,000 tokens/day); the Developer tier is token-priced and requires a payment method. The code cannot inspect the account's billing tier, so keep Groq on Free and do not add/enable Developer billing. Provider rate-limit responses disable that provider for the remainder of the run; HTTP 429 is never retried.

## Testing and deployment

Offline CI checks production/staging parity, 21 quota scenarios, 12 archive/formula-safety scenarios, 9 volume-recovery scenarios, the expanded Telegram outbox state-machine harness and the full Python suite.

The read-only `Apps Script staging project inspect` workflow and manually confirmed `Apps Script staging deploy` workflow use Node 26.15.1 and pinned clasp 3.5.0. They require the staging environment secret `CLASP_CREDENTIALS_JSON`, containing the local `.clasprc.json` created with a custom Google Cloud OAuth Desktop client. Do not use clasp's default OAuth client: it is scheduled for disablement on 2027-03-01. Never commit or paste clasp credentials into chat. The inspect workflow only pulls and verifies the staging project, manifest, Script-to-spreadsheet mapping, existing deployment ID and rollback versions. The deploy workflow requires the exact `DEPLOY_STAGING` confirmation, preserves the remote manifest and other remote files, updates the existing staging deployment ID, and verifies that no new deployment was created. Neither workflow targets production.

The read-only `Apps Script staging project inspect` workflow and manually confirmed `Apps Script staging deploy` workflow use Node 26.15.1 and pinned clasp 3.5.0. They require the staging environment secret `CLASP_CREDENTIALS_JSON`, containing the local `.clasprc.json` created with a custom Google Cloud OAuth Desktop client. Do not use clasp's default OAuth client: it is scheduled for disablement on 2027-03-01. Never commit or paste clasp credentials into chat. The inspect workflow only pulls and verifies the staging project, manifest, Script-to-spreadsheet mapping, existing deployment ID and rollback versions. The deploy workflow requires the exact `DEPLOY_STAGING` confirmation, preserves the remote manifest and other remote files, updates the existing staging deployment ID, and verifies that no new deployment was created. Neither workflow targets production.

The live staging acceptance workflow is separate and must be run only after deploying this staging source to the staging web app. NewsData uses the v2 /api/2/news endpoint; no v1 endpoint is used. It performs a uniquely tagged staging append, duplicate merge, read-back and scoped cleanup. Never point it at production.

The acceptance workflow is pinned to the confirmed staging deployment ID, which currently points to immutable Apps Script version 9; version 8 is retained as the rollback. Version 9 does not yet contain the new Telegram outbox routes, so the expanded acceptance run must wait until the staging source is inspected and updated through the authenticated staging workflow. The deployment URL is unchanged. The runner validates the exact URL before it makes endpoint requests. It performs the existing uniquely tagged News_History append/merge/read-back/cleanup and the new Telegram_Outbox init/claim/start/complete/read-back/dedupe/cleanup checks. The outbox test uses a synthetic message ID and never calls Telegram. Both test rows use generated UUIDs and scoped cleanup; HTTP 429 is not retried.

The production candidate is the complete apps_script/production/Code.gs file. apps_script/NewsBatchUsagePatch.gs is superseded and must not be deployed. After the production candidate is approved, merged and manually deployed, use the manual Production Apps Script Read-only Smoke workflow to verify quota routes and read-only access. That smoke performs dry-runs only and makes no provider API calls.

MainWatchlist monitoring has been re-enabled by merged PR #76 at 17:00 IST on weekdays. Watchlist's existing 10-minute market-hours schedule remains active. This schedule restoration does not imply that the new outbox code has been deployed to production; production Apps Script and the live spreadsheet remain untouched.
