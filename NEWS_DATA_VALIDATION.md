# NewsData.io isolated validation — v2

## Scope and safety

This branch is an isolated qualification exercise only. It is based on
main and is not imported by stock-intel.py. It does not write Google
Sheets, update any production data, or send Telegram messages. It must not
be merged as an integration without a separate review and explicit approval.

The live probe is deliberately capped at three outbound NewsData requests:
1. Reliance Industries with country=in.
2. The same query without a publisher-country filter.
3. Tata Motors OR State Bank of India with country=in.

The comparison tests whether the country filter hides foreign publishers
covering Indian issuers. It is not a statistically representative coverage
study; that requires a larger, carefully budgeted MainWatchlist sample.

## Fixes over the earlier experiment

- Every query group is sent, subject to a shared per-run cap and quota checks.
- The 100-character free keyword-query limit is enforced on every group.
- HTTP/transport validity is independent from news coverage. HTTP 200 with
  zero items is request_status=success, coverage_status=no_results.
- Returned articles without an exact issuer name/alias match are not reported
  as stock-specific coverage.
- A shared run guard stops subsequent groups after HTTP 401/402/403/429,
  malformed responses, request exceptions, or quota exhaustion.
- There are no retries. HTTP 429 is a one-attempt terminal outcome.
- SQLite accounting reserves one credit before each HTTP attempt and enforces
  both the 200/day and 30/15-minute advertised free-plan ceilings.
- Query responses are cached without credentials; canonical URLs deduplicate
  repeated articles across groups.
- The report records whether Sheets or Telegram were touched; both must remain
  false.

## Free-plan constraints and ambiguity

The current pricing page advertises 200 credits/day, 48-hour news access,
12-hour delay and 1–10 articles per credit. The provider's documentation
also has pages describing up to 30 days for the latest endpoint, so historical
access is not treated as an integration assumption. The free query limit is
100 characters. This experiment intentionally does not send the previously
rejected timeframe parameter and does not request pagination.

The free response provides titles, descriptions and metadata, not complete
article text. The 12-hour delay also makes this a possible evening-digest
candidate, not a source for intraday Watchlist alerts.

## Acceptance gates for any later integration

Do not integrate solely because the endpoint returns HTTP 200. Require:
- repeatable direct-company matches across sectors and issuer aliases;
- publisher diversity and freshness appropriate to the evening digest;
- a low duplicate rate against Google News, NSE/BSE, government RSS and
  Marketaux;
- measurable incremental coverage beyond existing sources;
- correct matching against the same MainWatchlist identities used by the
  current pipeline;
- an explicit cost/credit forecast for the actual 14-day rotation batch;
- cache and daily quota state that survives workflow runs, including failed
  or overlapping jobs; and
- zero changes to Watchlist alert logic, Telegram behavior or Sheets writes
  during qualification.

## Existing project pipeline context

At the validation baseline, the MainWatchlist daily collector uses Google
News RSS, exchange RSS (NSE/BSE), media RSS, government RSS and one Marketaux
batch. Tavily is currently called by the major-price-alert news path, not by
the daily MainWatchlist collector. This validation deliberately leaves all
those functions unchanged.


## Actual validation outcome — 30 December 2026

The isolated pull-request run completed 21 offline adapter tests successfully.
The full repository CI also passed on the same branch head.

The bounded live sample made exactly three requests:
- \`Reliance Industries\`, \`country=in\`: HTTP 200, zero results.
- \`Reliance Industries\`, no country filter: HTTP 200, zero results.
- \`Tata Motors OR State Bank of India\`, \`country=in\`: HTTP 200, zero results.

All three returned no article records and no direct-company candidates.
The probe returned no publisher names. This repeats the zero-result outcome
of the earlier NewsData test branch. The API key was accepted and the endpoint
responded, but the data did not demonstrate usable Indian listed-company news
coverage. Recommendation: **do not integrate**.

The actual report is attached to GitHub Actions run
[52783597881](https://github.com/srinivasipm4/stock-intel/actions/runs/52783597881)
as artifact
[newsdata-live-validation](https://github.com/srinivasipm4/stock-intel/actions/runs/52783597881/artifacts/18255350806).

### Credit protection for future PR iterations

The pull-request workflow now runs compilation and offline regression tests
only. It does not make provider requests or require the API secret. A live
probe must be started deliberately as a separate controlled action, with the
shared ledger and explicit request budget. The three-call experiment above
is complete; repeated live runs are not justified by the current zero-coverage
evidence.
