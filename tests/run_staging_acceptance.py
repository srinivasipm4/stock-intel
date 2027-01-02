"""Live staging acceptance runner and shared, testable safety helpers.

This runner targets the confirmed staging deployment ID, which currently points
to immutable Apps Script version 9. Version 8 is retained as the rollback.
It never calls stock, news, AI, or Telegram providers.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Any

import requests


STAGING_DEPLOYMENT_ID = (
    "AKfycbyqVES8EuUD43cpVJBfzlFUDksjsDBeQTY-ISLIACp6lAEhnJHphE9x3-QRBC8M3_K1"
)
STAGING_ENDPOINT = (
    f"https://script.google.com/macros/s/{STAGING_DEPLOYMENT_ID}/exec"
)
TEST_ARTICLE_URL_PREFIX = "https://example.test/stock-intel-staging-write-test/"
TEST_SOURCE = "Staging Test"
TEST_HEADLINE = "Staging persistent write acceptance test"
REQUEST_TIMEOUT_SECONDS = 45


class StagingAcceptanceError(RuntimeError):
    """A safe-to-display failure that never includes request credentials."""


class RequestFailure(StagingAcceptanceError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code

    @property
    def cleanup_retryable(self) -> bool:
        if self.status_code == 429:
            return False
        if self.status_code is None:
            return True
        # Cleanup is idempotent for this UUID. A successful HTTP status with
        # an invalid JSON/body shape still needs one safe retry because the
        # caller cannot know whether the first deletion completed.
        return (
            self.status_code in (408, 425)
            or 200 <= self.status_code < 300
            or 500 <= self.status_code <= 599
        )


class CleanupFailure(StagingAcceptanceError):
    pass


def validate_staging_endpoint(value: str | None) -> str:
    """Return the canonical staging URL, rejecting every other URL silently."""
    if value != STAGING_ENDPOINT:
        raise StagingAcceptanceError(
            "ALERT_WEB_APP_URL must exactly match the confirmed staging deployment."
        )
    return STAGING_ENDPOINT


def validate_configuration(
    endpoint: str | None, secret: str | None
) -> tuple[str, str]:
    canonical_endpoint = validate_staging_endpoint(endpoint)
    if not isinstance(secret, str) or not secret:
        raise StagingAcceptanceError("ALERT_API_SECRET is missing.")
    return canonical_endpoint, secret


def validate_run_id(test_run_id: str) -> str:
    if not isinstance(test_run_id, str) or len(test_run_id) != 32:
        raise StagingAcceptanceError("The staging test-run UUID is invalid.")
    if any(char not in "0123456789abcdef" for char in test_run_id):
        raise StagingAcceptanceError("The staging test-run UUID is invalid.")
    return test_run_id


def staging_test_article_url(test_run_id: str) -> str:
    run_id = validate_run_id(test_run_id)
    return f"{TEST_ARTICLE_URL_PREFIX}{run_id}/article-1"


def _post_json(session: Any, endpoint: str, secret: str, payload: dict) -> dict:
    """Post once; errors are mapped to messages that cannot contain secrets."""
    body = dict(payload)
    body["secret"] = secret
    try:
        response = session.post(
            endpoint,
            json=body,
            timeout=REQUEST_TIMEOUT_SECONDS,
            allow_redirects=True,
        )
    except requests.RequestException:
        raise RequestFailure("The staging Apps Script request failed.") from None

    status_code = getattr(response, "status_code", None)
    if not isinstance(status_code, int):
        raise RequestFailure("The staging Apps Script returned an invalid HTTP status.")
    if status_code == 429:
        raise RequestFailure(
            "The staging Apps Script returned HTTP 429; no retry was made.", 429
        )
    if not 200 <= status_code < 300:
        raise RequestFailure(
            f"The staging Apps Script returned HTTP {status_code}.", status_code
        )
    try:
        result = response.json()
    except (ValueError, TypeError):
        raise RequestFailure("The staging Apps Script returned invalid JSON.", status_code) from None
    if not isinstance(result, dict):
        raise RequestFailure("The staging Apps Script returned an invalid response.", status_code)
    return result


def _inspect_test_rows(
    session: Any, endpoint: str, secret: str, test_run_id: str
) -> list[dict]:
    article_url = staging_test_article_url(test_run_id)
    result = _post_json(
        session,
        endpoint,
        secret,
        {"type": "staging_test_inspect", "testRunId": test_run_id},
    )
    if result.get("success") is not True or not isinstance(result.get("records"), list):
        raise StagingAcceptanceError("Staging test-record inspection failed.")
    records = result["records"]
    if any(not isinstance(record, dict) for record in records):
        raise StagingAcceptanceError("Staging test-record inspection returned malformed records.")
    if any(record.get("articleUrl") != article_url for record in records):
        raise StagingAcceptanceError("Staging inspection returned a record outside this test UUID.")
    return records


def cleanup_and_verify(
    session: Any, endpoint: str, secret: str, test_run_id: str
) -> int:
    """Delete only this UUID's exact article, retry safely once, then verify absence."""
    run_id = validate_run_id(test_run_id)
    last_status: int | None = None
    last_reason = "cleanup was not acknowledged"

    for attempt in (1, 2):
        cleanup_acknowledged = False
        response_retryable = True
        deleted = 0
        try:
            result = _post_json(
                session,
                endpoint,
                secret,
                {"type": "staging_test_cleanup", "testRunId": run_id},
            )
            deleted_value = result.get("deleted")
            if (
                result.get("success") is True
                and isinstance(deleted_value, int)
                and not isinstance(deleted_value, bool)
                and deleted_value >= 0
            ):
                cleanup_acknowledged = True
                deleted = deleted_value
            else:
                last_reason = "cleanup response was unsuccessful or malformed"
        except RequestFailure as error:
            last_reason = str(error)
            last_status = error.status_code
            response_retryable = error.cleanup_retryable
        except StagingAcceptanceError as error:
            last_reason = str(error)

        if last_status == 429:
            raise CleanupFailure(
                f"Cleanup for test-run UUID {run_id} received HTTP 429; no retry or verification request was made."
            )

        try:
            remaining = _inspect_test_rows(session, endpoint, secret, run_id)
        except StagingAcceptanceError as error:
            last_reason = str(error)
            response_retryable = response_retryable and not (
                isinstance(error, RequestFailure) and error.status_code == 429
            )
            if isinstance(error, RequestFailure) and error.status_code == 429:
                raise CleanupFailure(
                    f"Cleanup for test-run UUID {run_id} could not be verified after HTTP 429; no retry was made."
                ) from None
            remaining = None

        if cleanup_acknowledged and remaining == []:
            return deleted
        if remaining:
            last_reason = "test records remain after cleanup"
        elif remaining == [] and not cleanup_acknowledged:
            last_reason = "UUID absence was verified but cleanup was not acknowledged"

        if attempt == 2 or not response_retryable:
            break

    raise CleanupFailure(
        f"Cleanup failed for test-run UUID {run_id}: {last_reason}; removal was not confirmed after at most two safe attempts."
    )


def run_persistent_acceptance(
    session: Any, endpoint: str, secret: str, test_run_id: str
) -> None:
    run_id = validate_run_id(test_run_id)
    article_url = staging_test_article_url(run_id)

    # Existing rows are never treated as cleanup candidates. The run aborts
    # before arming cleanup or issuing a write if this UUID already exists.
    if _inspect_test_rows(session, endpoint, secret, run_id):
        raise StagingAcceptanceError(
            f"Test-run UUID {run_id} already exists; refusing to alter pre-existing rows."
        )

    primary_failure: StagingAcceptanceError | None = None
    cleanup_needed = False
    try:
        # Arm cleanup before the write: a timeout can happen after Apps Script
        # accepted the append but before the client received its response.
        cleanup_needed = True
        first = _post_json(
            session,
            endpoint,
            secret,
            {
                "type": "news_batch",
                "articles": [{
                    "headline": TEST_HEADLINE,
                    "source": TEST_SOURCE,
                    "articleUrl": article_url,
                    "matchedStockCodes": "NSE:STAGINGTEST1",
                    "matchedStockNames": "Staging Test Stock One",
                    "relevanceScore": 1,
                    "alertStatus": "COLLECTED",
                }],
            },
        )
        if (
            first.get("success") is not True
            or first.get("appended") != 1
            or first.get("merged") != 0
            or first.get("rejected") != 0
        ):
            raise StagingAcceptanceError("The staging test article was not appended as expected.")

        first_records = _inspect_test_rows(session, endpoint, secret, run_id)
        if (
            len(first_records) != 1
            or first_records[0].get("isTestRecord") is not True
            or first_records[0].get("matchedStockCodes") != "NSE:STAGINGTEST1"
        ):
            raise StagingAcceptanceError("The first staging test record did not match the expected row.")

        second = _post_json(
            session,
            endpoint,
            secret,
            {
                "type": "news_batch",
                "articles": [{
                    "headline": "Staging persistent write acceptance test duplicate",
                    "source": TEST_SOURCE,
                    "articleUrl": article_url,
                    "matchedStockCodes": "NSE:STAGINGTEST2",
                    "matchedStockNames": "Staging Test Stock Two",
                    "relevanceScore": 2,
                    "alertStatus": "COLLECTED",
                }],
            },
        )
        if (
            second.get("success") is not True
            or second.get("appended") != 0
            or second.get("merged") != 1
            or second.get("rejected") != 0
        ):
            raise StagingAcceptanceError("The duplicate staging test article did not merge as expected.")

        merged_records = _inspect_test_rows(session, endpoint, secret, run_id)
        if (
            len(merged_records) != 1
            or merged_records[0].get("isTestRecord") is not True
            or merged_records[0].get("matchedStockCodes") != "NSE:STAGINGTEST1, NSE:STAGINGTEST2"
            or merged_records[0].get("matchedStockNames")
            != "Staging Test Stock One, Staging Test Stock Two"
        ):
            raise StagingAcceptanceError("The duplicate staging test record did not merge safely.")
    except StagingAcceptanceError as error:
        primary_failure = error
    except Exception:
        primary_failure = StagingAcceptanceError("The persistent staging acceptance check failed.")

    if cleanup_needed:
        try:
            cleanup_and_verify(session, endpoint, secret, run_id)
        except CleanupFailure as error:
            if primary_failure:
                raise CleanupFailure(
                    f"The acceptance check failed and cleanup could not be confirmed for test-run UUID {run_id}."
                ) from None
            raise error

    if primary_failure:
        raise StagingAcceptanceError(
            f"{primary_failure} Scoped cleanup completed and absence was verified for test-run UUID {run_id}."
        )


def cleanup_telegram_outbox_test(
    session: Any,
    endpoint: str,
    secret: str,
    test_run_id: str,
    event_date: str,
) -> None:
    run_id = validate_run_id(test_run_id)
    last_reason = "cleanup was not acknowledged"
    for attempt in (1, 2):
        acknowledged = False
        retryable = True
        try:
            result = _post_json(
                session,
                endpoint,
                secret,
                {
                    "type": "staging_test_outbox_cleanup",
                    "testRunId": run_id,
                    "eventDate": event_date,
                },
            )
            deleted = result.get("deleted")
            if (
                result.get("success") is True
                and isinstance(deleted, int)
                and not isinstance(deleted, bool)
                and deleted in (0, 1)
            ):
                acknowledged = True
            else:
                last_reason = "outbox cleanup response was malformed"
        except RequestFailure as error:
            last_reason = str(error)
            retryable = error.cleanup_retryable
            if error.status_code == 429:
                raise CleanupFailure(
                    f"Telegram outbox cleanup for test-run UUID {run_id} received HTTP 429; no retry was made."
                ) from None

        try:
            status = _post_json(
                session,
                endpoint,
                secret,
                {
                    "type": "telegram_outbox_get",
                    "alertKey": f"watchlist|{event_date}|NSE:STAGINGTEST-{run_id}",
                },
            )
        except RequestFailure as error:
            last_reason = str(error)
            if error.status_code == 429:
                raise CleanupFailure(
                    f"Telegram outbox cleanup verification for test-run UUID {run_id} received HTTP 429; no retry was made."
                ) from None
            retryable = retryable and error.cleanup_retryable
            status = None

        if acknowledged and isinstance(status, dict) and status.get("status") == "NOT_FOUND":
            return
        if isinstance(status, dict) and status.get("status") != "NOT_FOUND":
            last_reason = "staging outbox test row remains after cleanup"
        if attempt == 2 or not retryable:
            break

    raise CleanupFailure(
        f"Telegram outbox cleanup failed for test-run UUID {run_id}: {last_reason}; removal was not confirmed."
    )


def run_telegram_outbox_acceptance(
    session: Any,
    endpoint: str,
    secret: str,
    test_run_id: str,
) -> None:
    """Exercise outbox persistence and deduplication without calling Telegram."""
    run_id = validate_run_id(test_run_id)
    event_date = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
    stock_code = f"NSE:STAGINGTEST-{run_id}"
    alert_key = f"watchlist|{event_date}|{stock_code}"
    message = f"STAGING_OUTBOX_TEST:{run_id}"
    message_id = f"staging-test-{run_id}"
    cleanup_needed = False
    primary_failure: StagingAcceptanceError | None = None

    try:
        initialized = _post_json(
            session,
            endpoint,
            secret,
            {
                "type": "telegram_outbox_init",
                "confirm": "CREATE_TELEGRAM_OUTBOX",
            },
        )
        if initialized.get("success") is not True:
            raise StagingAcceptanceError("Telegram outbox initialization failed.")
        cleanup_needed = True

        prepared = _post_json(
            session,
            endpoint,
            secret,
            {
                "type": "telegram_outbox_prepare",
                "alertKey": alert_key,
                "source": "WATCHLIST",
                "stockCode": stock_code,
                "eventDate": event_date,
                "eventValue": -2.4,
                "message": message,
                "levels": ["-2%"],
                "allowCreate": True,
            },
        )
        if (
            prepared.get("success") is not True
            or prepared.get("status") != "CLAIMED"
            or not prepared.get("claimToken")
            or prepared.get("pendingLevels") != ["-2%"]
        ):
            raise StagingAcceptanceError("Telegram outbox did not create a valid staging claim.")

        claim_token = str(prepared["claimToken"])
        started = _post_json(
            session,
            endpoint,
            secret,
            {
                "type": "telegram_outbox_start",
                "alertKey": alert_key,
                "claimToken": claim_token,
            },
        )
        if started.get("success") is not True or started.get("status") != "REQUEST_STARTED":
            raise StagingAcceptanceError("Telegram outbox did not persist request-start state.")

        completed = _post_json(
            session,
            endpoint,
            secret,
            {
                "type": "telegram_outbox_complete",
                "alertKey": alert_key,
                "claimToken": claim_token,
                "messageId": message_id,
            },
        )
        if (
            completed.get("success") is not True
            or completed.get("status") != "SENT"
            or completed.get("messageId") != message_id
            or completed.get("deliveredLevels") != ["-2%"]
        ):
            raise StagingAcceptanceError("Telegram outbox did not persist the completed staging delivery.")

        inspected = _post_json(
            session,
            endpoint,
            secret,
            {"type": "telegram_outbox_get", "alertKey": alert_key},
        )
        if (
            inspected.get("success") is not True
            or inspected.get("status") != "SENT"
            or inspected.get("messageId") != message_id
            or inspected.get("deliveredLevels") != ["-2%"]
            or inspected.get("eventValue") != -2.4
        ):
            raise StagingAcceptanceError("Telegram outbox persisted state did not match the staging test.")

        duplicate = _post_json(
            session,
            endpoint,
            secret,
            {
                "type": "telegram_outbox_prepare",
                "alertKey": alert_key,
                "source": "WATCHLIST",
                "stockCode": stock_code,
                "eventDate": event_date,
                "eventValue": -2.4,
                "message": message,
                "levels": ["-2%"],
                "allowCreate": True,
            },
        )
        if (
            duplicate.get("success") is not True
            or duplicate.get("status") != "SENT"
            or duplicate.get("messageId") != message_id
        ):
            raise StagingAcceptanceError("Telegram outbox duplicate delivery was not suppressed.")
    except StagingAcceptanceError as error:
        primary_failure = error
    except Exception:
        primary_failure = StagingAcceptanceError("The Telegram outbox staging acceptance check failed.")

    if cleanup_needed:
        try:
            cleanup_telegram_outbox_test(
                session, endpoint, secret, run_id, event_date
            )
        except CleanupFailure:
            raise CleanupFailure(
                f"The Telegram outbox acceptance check failed or cleanup could not be confirmed for test-run UUID {run_id}."
            ) from None

    if primary_failure:
        raise StagingAcceptanceError(
            f"{primary_failure} The staging outbox test row was removed and absence was verified for test-run UUID {run_id}."
        )


def run_acceptance(session: Any, endpoint: str | None, secret: str | None) -> None:
    canonical_endpoint, secret = validate_configuration(endpoint, secret)

    invalid = _post_json(
        session,
        canonical_endpoint,
        "staging-acceptance-invalid-secret",
        {"type": "news_batch", "articles": []},
    )
    if invalid.get("success") is not False or invalid.get("error") != "Unauthorized":
        raise StagingAcceptanceError("The invalid-secret rejection check failed.")

    empty = _post_json(
        session,
        canonical_endpoint,
        secret,
        {"type": "news_batch", "articles": []},
    )
    if (
        empty.get("success") is not True
        or empty.get("appended") != 0
        or empty.get("merged") != 0
        or empty.get("rejected") != 0
    ):
        raise StagingAcceptanceError("The authenticated empty-batch check failed.")

    dry_run = _post_json(
        session,
        canonical_endpoint,
        secret,
        {
            "type": "news_batch",
            "dryRun": True,
            "articles": [{
                "headline": "Staging dry-run acceptance check",
                "source": TEST_SOURCE,
                "articleUrl": "https://example.test/stock-intel-staging-dry-run-20261231",
                "matchedStockCodes": "NSE:DRYRUN",
                "matchedStockNames": "Dry Run Test",
                "relevanceScore": 1,
            }],
        },
    )
    if (
        dry_run.get("success") is not True
        or dry_run.get("dryRun") is not True
        or dry_run.get("appended") != 1
        or dry_run.get("merged") != 0
        or dry_run.get("rejected") != 0
    ):
        raise StagingAcceptanceError("The bulk news dry-run check failed.")

    quota_dry_run = _post_json(
        session,
        canonical_endpoint,
        secret,
        {
            "type": "provider_usage_reserve",
            "provider": "NewsData.io",
            "purpose": "STAGING_ACCEPTANCE_DRY_RUN",
            "credits": 1,
            "dryRun": True,
        },
    )
    if (
        quota_dry_run.get("success") is not True
        or quota_dry_run.get("allowed") is not True
        or quota_dry_run.get("dryRun") is not True
    ):
        raise StagingAcceptanceError("The provider quota dry-run check failed.")

    test_run_id = uuid.uuid4().hex
    run_persistent_acceptance(session, canonical_endpoint, secret, test_run_id)
    run_telegram_outbox_acceptance(
        session, canonical_endpoint, secret, test_run_id
    )

    oversized = _post_json(
        session,
        canonical_endpoint,
        secret,
        {
            "type": "news_batch",
            "articles": [
                {
                    "headline": "oversized acceptance item",
                    "source": TEST_SOURCE,
                    "articleUrl": f"https://example.test/oversized/{index}",
                }
                for index in range(101)
            ],
        },
    )
    if (
        oversized.get("success") is not False
        or "at most 100 articles" not in str(oversized.get("error", ""))
    ):
        raise StagingAcceptanceError("The oversized-batch rejection check failed.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("validate", "accept"))
    args = parser.parse_args(argv)
    endpoint = os.environ.get("ALERT_WEB_APP_URL")
    secret = os.environ.get("ALERT_API_SECRET")
    try:
        canonical_endpoint, secret = validate_configuration(endpoint, secret)
        if args.mode == "validate":
            print("PASS: configured endpoint matches the confirmed staging deployment.")
            return 0
        with requests.Session() as session:
            run_acceptance(session, canonical_endpoint, secret)
        print("PASS: staging acceptance checks completed; test UUID cleanup was verified.")
        return 0
    except StagingAcceptanceError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
