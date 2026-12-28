# DalalOS and Fincrux Usage Strategy

Status: proposed isolated operating policy. This document does not enable provider calls, alter production monitoring, or write to Google Sheets/Telegram.

## Executive decision

Keep both integrations optional and quota-governed. Do not call either provider for every MainWatchlist symbol, every 10-minute Watchlist cycle, or every AI-analysis batch. Their published free allowances are too small for a 190–250-stock sweep.

Use the providers for selective enrichment and independent verification after deterministic sources identify a stock or data point worth investigating:

- **DalalOS: discovery/context and peer comparison first; financial-statement spot-check second.** Its current isolated adapter uses the quarterly financials endpoint. Add peer/screener endpoints only after their exact schema, credit cost, coverage and terms are verified.
- **Fincrux: selective fundamental/ownership snapshot and second-source verification.** Its current adapter reads financial sections and quarterly/yearly shareholding sections. Do not assume that all sections share the same reporting cadence.

Neither provider is a price trigger source, a replacement for exchange filings, or a required dependency for the monitoring system.

## Quota policy

The current PR documentation records these published plan limits:
- DalalOS Free: 500 REST credits/month. REST and MCP credits are separate. Most REST routes cost one credit; financial trends cost four; bulk routes scale at roughly one credit per 25 requested rows (minimum two); changes/filings costs one credit per filing returned.
- Fincrux Hobby: 5 API requests/day.

Until endpoint-level costs and actual account quota headers are confirmed, apply conservative hard caps:

| Provider | Routine ceiling | Reserve | Absolute ceiling |
|---|---:|---:|---:|
| DalalOS | Target 300 credits/month across broad screens and selective lookups | 200 credits/month | 500 credits/month |
| Fincrux | 3 requests per day | 2 requests/day | 5 requests/day |

These are application-side ceilings, not claims about provider-enforced limits. A quota response, plan-limit response, or HTTP 429 immediately opens a circuit breaker for that provider. No retries, backoff loops, forced refreshes, or same-day reruns. Resume only at the next known quota window or after a documented operator reset.

If an endpoint costs more than one credit, decrement the budget by its documented cost, not by request count. If quota remaining cannot be established, fail closed and skip the call.

## Which stocks qualify

Provider requests are considered only after the deterministic pipeline has produced a candidate. Rank candidates in this order:

1. Fresh weekly price fall crossing the configured -20% threshold and eligible retry cases.
2. Material exchange filing, earnings surprise, auditor qualification, pledge/ownership change, governance event, or unusual delivery/volume signal.
3. Material disagreement between deterministic financial calculations and an existing stored provider value.
4. High-priority candidates in the fortnightly MainWatchlist research rotation.
5. Routine coverage gaps only when there is unused quota.

The existing project priority rule remains unchanged: newly eligible -20% weekly events and retries precede routine MainWatchlist work; the remaining universe rotates over 14 days. Provider quotas must not change that rotation or displace Watchlist price monitoring.

## Suggested division of labour

### DalalOS
Use DalalOS as the broad intelligence layer, not merely a one-stock lookup:
- Run broad screener queries for useful metrics (quality, growth, leverage, valuation, delivery and ownership signals), then intersect returned NSE symbols/ISINs with the local MainWatchlist. The documented screen/query endpoint screens DalalOS's market universe; its scope filters cover classifications/index membership, not an arbitrary user-supplied symbol list. Therefore, do not assume a screen result contains every MainWatchlist stock: test coverage against the complete local list and use targeted company calls only for important omissions.
- The screen endpoint supports up to 100 rows per page; cursor continuation of the same result does not cost another credit. Confirm the actual credit charge from X-DalalOS-Credits-Charged and record snapshot/as_of/stale metadata.
- A 190–250-row result might cost roughly 8–10 credits if the published bulk pricing applies to the requested row count, but the exact charge depends on the request and route metering. Treat this as a hypothesis, not a budget guarantee; measure it with one controlled live request before scheduling.
- Use screener condition counts and missing-data counts to identify coverage gaps without fetching every company individually.
- Use peer comparison and sector/market context to enrich shortlisted candidates, not as official NSE/BSE classifications.
- Use financials/shareholding/filing-change endpoints for priority stocks only. The changes/filings feed is charged per filing returned, so it must be tightly scoped to the user's issuer list and capped before use.
- Use one-stock quarterly consolidated financial snapshots as a verification path where needed.
- Keep a small monthly reserve for unexpected high-priority events and schema changes.

Do not spend credits retrieving generic fundamentals already available in the local research database. Do not use DalalOS sector/industry labels as official NSE/BSE classifications without independent evidence.

### Fincrux
Use its larger daily request allowance for selective company-level snapshots:
- Quarterly results and quarterly shareholding where the response explicitly labels those periods.
- Annual P&L, balance sheet, cash flow, ratios and annual shareholding in separate annual-period datasets.
- Verify one material metric or ownership record against an official filing before promoting it to verified status.
- Use for a limited number of candidates with high information value, not a fixed number of stocks per batch.

Never align annual P&L/balance-sheet/cash-flow dates with quarterly results merely because the dates overlap. Keep statement cadence, period end, units, currency, consolidated/standalone basis and source timestamp attached to every value.

## Call timing

- Do not call either provider from the 10-minute market-hours price-monitoring loop.
- Do not call providers for every stock during the 17:00 IST MainWatchlist AI run.
- Run an independent provider-selection step after the deterministic market-data/news/fundamental ingestion has ranked candidates. Prefer a bounded post-market window.
- The provider step must not delay Telegram price-threshold alerts or consume AI-provider quotas.
- A provider timeout or error must never block the rest of the research batch.

## Data quality and verification rules

A provider response is candidate data, not verified truth. Before storing or comparing a numeric value, require:

1. Exact issuer identity: NSE symbol plus ISIN where available; BSE scrip code as a separate exchange identifier.
2. Exact statement basis: consolidated or standalone. Never silently substitute one for the other.
3. Exact period end and cadence: quarterly, half-yearly or annual.
4. Currency and scale: e.g. INR, INR lakh, INR crore; never infer scale from magnitude.
5. Exact line-item definition and sign convention.
6. Source/updated timestamp and stale/cache indicator.
7. Plausibility checks against the official filing and accounting relationships where applicable.

Comparison should be performed only on normalized tuples:
(issuer_id, statement_basis, period_end, period_type, currency, scale, metric_definition).

Use tolerances only after confirming units and rounding conventions. A mismatch should be recorded as DISAGREEMENT_REVIEW, not resolved by averaging providers. Official exchange filings remain the preferred verification source when lawfully obtained.

## Storage and circuit breaker

Maintain a local provider audit ledger (SQLite in the isolated research layer) with:
- provider, endpoint class, hashed request identity, symbol/issuer ID;
- call timestamp, documented credit cost, quota window and remaining quota if supplied;
- HTTP status and normalized outcome category;
- response freshness, period coverage and schema version;
- sanitized metric hashes or normalized values needed for comparison;
- retry count (must remain zero) and circuit-breaker state.

Do not store API keys, full credential-bearing URLs, authorization headers, or raw response bodies in logs/artifacts. Fincrux currently accepts its key as a query parameter; ensure request URLs are never logged and redact query strings in exception/report paths.

Cache by issuer + endpoint + basis + period parameters. A fresh cached response should be reused rather than charged again. Do not force-refresh merely to make two providers appear simultaneous; record each source timestamp and compare only when period and freshness are acceptable.

## What success looks like

A provider is useful only if it adds at least one of:
- a verified new metric/period absent from the local official-source pipeline;
- an independent corroboration of an important value;
- useful peer context with comparable peer definitions;
- a useful ownership/fundamental signal with issuer and period provenance.

Track monthly: calls/credits, useful additions, verified matches, disagreements, stale responses, schema failures, quota errors and cost per useful verified fact. If a provider repeatedly adds no verified information, reduce or suspend its allocation.

## Rollout gates

1. Keep the existing one-company, one-request-per-provider pilot.
2. Complete one live isolated validation run when operator-side secrets are available; no key values are shared in chat.
3. Save sanitized responses and inspect actual field names, units, cadence, freshness and quota headers.
4. Build a normalized metric dictionary only for fields confirmed in real responses and official filings.
5. Add deterministic quota ledger, cache and circuit-breaker unit tests in a separate isolated change.
6. Run a small manually approved sample across distinct sectors and issuer sizes, staying within the hard caps.
7. Only after measured usefulness should any provider be eligible for a later production integration proposal. No production integration is authorized by this document.

## Explicit exclusions

- No per-stock full-universe API polling. A bounded, credit-priced bulk screener may cover the local universe after the one-shot metering test; do not mistake this for full financial statement retrieval.
- No provider calls from the 10-minute Watchlist monitor.
- No automated retry after 429, 401/403, 402, timeout or schema failure.
- No replacement of NSE/BSE filings, Google News/RSS, local EOD files, or deterministic calculations.
- No AI call solely to interpret a provider response when deterministic validation suffices.
- No production Sheet, Telegram, scheduler, or monitoring changes.
