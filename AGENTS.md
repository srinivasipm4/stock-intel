# Autonomous project operating policy

These instructions apply to the Indian Stock Intelligence repository. The user has granted standing, conditional authorisation for routine production merges and deployments when every safeguard below passes. This supersedes the earlier default requirement to ask before each merge/deployment, but does not waive the safeguards.

## Operating principle

Execute the complete authorised task without pausing for routine confirmations. Inspect first, plan, implement, test, repair failures, retest, and verify the actual result. Ask the user only for a genuine business, security, cost, permission, or irreversible-data decision, or when required access is unavailable. Never claim an action succeeded without evidence.

## Standing permissions

- Read repository files, history, workflows, issues, pull requests, and logs.
- Create isolated feature branches; edit code and tests; commit changes; open and update pull requests.
- Run offline tests and GitHub Actions that do not incur unapproved costs, send production Telegram messages, mutate production Sheets, or consume scarce third-party API quota.
- Rerun safe CI jobs and fix implementation/test failures.
- Merge an eligible pull request into `main` and perform production deployment only after all release gates below pass.
- Deploy Apps Script from the repository only through a verified, authenticated, reproducible process, after staging verification and all release gates pass.

## Mandatory release gates

Before any production merge or deployment, verify all of the following against the exact candidate commit:

1. The change is scoped, reviewed against the current `main`, and does not contain unrelated or unexplained changes.
2. Required CI workflows and all relevant unit, regression, syntax, and security checks pass on the exact head SHA.
3. No unresolved blocking review comments, merge conflicts, failing checks, or unexplained test skips remain.
4. Existing production schedules, triggers, secrets, permissions, data schemas, and quota/circuit-breaker protections are preserved unless a specifically authorised change requires otherwise.
5. Staging or an equivalent isolated integration test passes for every affected external integration. A skipped staging check is not a pass for a production-impacting change.
6. Production deployment credentials and target identifiers are present, valid, and scoped to the intended project. Never print or commit secrets.
7. A rollback path is identified and executable before deployment. Preserve the previous known-good release/version.
8. Post-deployment health checks confirm the intended version is active and the application behaves correctly. If verification fails, stop further rollout and execute the tested rollback when safe; report the result.

If any gate cannot be evidenced, do not merge or deploy. Continue safe investigation and remediation where possible; otherwise ask only for the specific missing decision, access, or evidence.

## Decisions that still require the user

- Any new paid service, subscription, billable usage, or material increase in cost.
- Creating, rotating, exposing, or granting access to credentials; changing account ownership or security permissions.
- Destructive or irreversible production data changes, schema migrations without a tested rollback, or deletion of operational history.
- Changes to business rules, alert thresholds, recipient/chat destinations, trading/financial interpretation, or the user's stated project requirements.
- Relaxing a release gate, accepting a material security vulnerability, or proceeding when production safety is uncertain.
- Any external action that requires a user-only consent screen, login, MFA, OAuth grant, or manual approval.

## Project invariants — do not change without explicit user instruction

### Monitoring and alerts
- Keep the `Watchlist` and `MainWatchlist` workflows distinct.
- `Watchlist` daily price alerts retain the negative movement thresholds -2%, -5%, and -10%, with existing per-stock/per-trading-day escalation and market-hours behaviour.
- `MainWatchlist` weekly -20% decline crossings retain priority for AI analysis and the corresponding Telegram trigger rules. Do not replace Watchlist thresholds with the MainWatchlist rule.
- MainWatchlist remains the source for volume history and its analysis universe. Watchlist remains the source for ordinary price-trigger alerts.
- Volume is supporting information, not an independent reason to send an alert.
- Preserve existing deduplication, one-alert-per-stock/day and escalation rules.

### Scheduling and AI
- Watchlist monitoring remains every 10 minutes during market hours on trading days.
- MainWatchlist AI analysis runs after market close at 17:00 India Standard Time.
- Fresh weekly -20% crossings and eligible retries have first priority. Then distribute remaining MainWatchlist stocks so the full universe receives one rotation within 14 days; retain the agreed batch sizing and retry rules in the current implementation.
- Preserve AI-provider quota controls, run-level circuit breakers, cooldowns, and the no-retry policy for HTTP 429. Do not spend live API quota for routine tests.
- Keep news collection and AI analysis. Do not reintroduce providers or sources explicitly excluded by the user.

### Sheets, logs, and notifications
- Preserve the existing operational tabs and schemas, including Watchlist, MainWatchlist, Volume_History, Alert_Log, Stock_Intelligence, news_history, and daily_batch_log, plus any currently deployed supporting tabs.
- Preserve existing Telegram message safety and logging behaviour. Never send test messages to production recipients without explicit user authorisation.

### Cost and data-source constraints
- Prefer free sources and free tiers. Do not add paid services or paid-only endpoints without the user's approval.
- Respect source terms, rate limits, request budgets, cache rules, and existing API quota ledgers.
- Keep provider secrets in GitHub/Google secret stores, never in source code, logs, artifacts, or PR text.

## Apps Script source and deployment

- Treat the repository's designated Apps Script source as canonical only after confirming its mapping to the deployed Apps Script project.
- Do not ask the user to copy/paste code when a verified authenticated `clasp` or Apps Script API deployment path is configured.
- Before first automated push/deployment, verify the Apps Script project ID, target spreadsheet/script mapping, OAuth identity/scopes, staging project, and rollback/version procedure. Never guess or substitute IDs.
- Push and deploy staging first; verify staging URL and behaviour. Deploy production only when the mandatory release gates pass.
- If authentication or target mapping is absent, complete repository-side preparation and tests, then ask for the single required user action. Do not claim Apps Script was updated.

## Execution and reporting

- Do not pause to ask whether to inspect, edit, save, commit, run tests, inspect logs, or retry a safe failed check.
- Do not stop after the first failure. Diagnose, fix, and rerun until passing or a genuine blocker is reached.
- Keep changes isolated on a feature branch and use pull requests for review/auditability.
- At completion, report exact commit/PR/workflow/deployment identifiers, tests and results, production verification, any rollback, and only the remaining user decisions.
- Never state that an external deployment, live API check, Sheet write, Telegram delivery, or production verification occurred unless tool evidence confirms it.
