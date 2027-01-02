# Telegram outbox design and release safeguards

## Purpose

The Telegram outbox is the durable hand-off between the stock monitor and Telegram. It prevents concurrent workflow runs from claiming the same alert, records the result of each send attempt, and makes ambiguous outcomes visible instead of blindly resending.

It does **not** provide exactly-once delivery. Telegram and Apps Script cannot participate in one atomic transaction. The implementation therefore uses at-most-one automatic send after a request has entered the ambiguous state, with explicit operator reconciliation.

## Durable key

- Watchlist: `watchlist|YYYY-MM-DD|STOCK_CODE`. One outbox row per stock per trading day. `delivered_levels_json` records thresholds already confirmed; a later -5% or -10% escalation queues only the new level.
- MainWatchlist: `mainwatchlist|ORIGINAL_CROSSING_DATE|STOCK_CODE`. The original weekly crossing date and value remain attached to the outbox row across retries. A later retry must reuse this key.
- A legacy MainWatchlist `ALERT_PENDING` record without a matching outbox row is returned as `LEGACY_UNRECONCILED`; it is not automatically recreated or resent.

## Sheet schema

The `Telegram_Outbox` tab is created only by the authenticated `telegram_outbox_init` route with the explicit confirmation string `CREATE_TELEGRAM_OUTBOX`.

Columns:
1. `alert_key`
2. `source`
3. `stock_code`
4. `event_date`
5. `message_text`
6. `status`
7. `attempt_count`
8. `delivered_levels_json`
9. `pending_levels_json`
10. `claim_token`
11. `claim_expires_at`
12. `telegram_message_id`
13. `created_at`
14. `updated_at`
15. `next_attempt_at`
16. `last_error`
17. `event_value`

All state transitions are protected by the Apps Script script lock. The Apps Script routes never call Telegram.

## State machine

| State | Meaning | Automatic handling |
|---|---|---|
| `PENDING` | Alert is queued and has not entered a Telegram request | May be claimed |
| `CLAIMED` | One worker owns a short pre-send lease | Another worker receives `IN_PROGRESS`; an expired claim can be reclaimed |
| `REQUEST_STARTED` | Worker durably recorded that it is about to call Telegram | No second worker may send; an expired request becomes `UNKNOWN` |
| `SENT` | Telegram returned success and Apps Script persisted the message ID | Duplicate requests return the existing result without sending |
| `RETRYABLE_FAILED` | Telegram explicitly rejected the request with a known retryable condition such as HTTP 429 | Retry only after `next_attempt_at`, up to three started attempts |
| `UNKNOWN` | Timeout, 5xx, lost completion, or expired in-flight request leaves delivery ambiguous | Never automatically resent; requires explicit reconciliation |
| `TERMINAL_FAILED` | Known permanent rejection or retry limit reached | No automatic retry |

The claim lease is two minutes. Once a send is marked `REQUEST_STARTED`, its ambiguity lease is ten minutes. Attempt count increments when the request-start transition is persisted, not when a pre-send claim is acquired.

## Manual reconciliation

Only `UNKNOWN` rows can be reconciled:
- `MARK_SENT` requires the Telegram message ID and moves pending threshold levels into delivered levels.
- `MARK_NOT_SENT` resets the item to `PENDING` and permits a fresh attempt.

The operator must verify the Telegram chat before choosing either decision. This is not an automatic retry mechanism.

## Staging acceptance

The staging acceptance runner:
- Initializes the staging outbox tab if needed.
- Exercises prepare, request-start, completion, read-back and duplicate suppression.
- Uses a synthetic message ID and never calls the Telegram API.
- Removes only the exact UUID-scoped staging test row and verifies it is absent.
- Leaves the staging outbox tab and its header intact.

## Release order

1. Deploy and validate the staging Apps Script code.
2. Run the staging acceptance workflow, including the outbox lifecycle.
3. Update production Apps Script only after the production release gate is explicitly approved.
4. Initialize the production `Telegram_Outbox` tab with the explicit confirmation route.
5. Deploy the Python sender changes only after the production Apps Script endpoint supports the new routes.
6. Verify one Watchlist and one MainWatchlist delivery path without sending uncontrolled test messages.

Production Apps Script and production sheet contents are unchanged by the current feature branch.
