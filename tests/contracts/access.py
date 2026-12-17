"""Replay a manual read policy using synthetic workflow facts and a read-only probe.

This module has no network client, credential lookup, workflow dispatch or
trading implementation. Only a separate, trusted job can establish the facts
represented here. A passing replay does not grant access to any account.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, TypeGuard


class Result(StrEnum):
    """The entire allowed diagnostic surface. No values are sourced from the broker."""

    PASS = "PASS"
    JOB = "FAIL_JOB"
    SCOPE = "FAIL_SCOPE"
    ACCOUNTS = "FAIL_ACCOUNTS"
    ACCESS = "FAIL_ACCESS"
    PORTFOLIO = "FAIL_PORTFOLIO"
    TRANSPORT = "FAIL_TRANSPORT"
    RETENTION = "FAIL_RETENTION"


@dataclass(frozen=True, slots=True, repr=False)
class Identity:
    """An immutable provider account in exactly one environment, never a display alias."""

    provider: str
    environment: str
    account_id: str


@dataclass(frozen=True, slots=True, repr=False)
class ManualRun:
    """Trusted job metadata in a synthetic fixture. No defaults imply approval."""

    event: str
    ref: str
    checkout_sha: str
    reviewed_sha: str
    owner_approved: bool
    environment: str
    secret_source: str
    credential_access: str


class ReadProbe(Protocol):
    """The two allowed fixture responses with their bound account identity."""

    @property
    def revision(self) -> int:
        """Return a trusted counter incremented on every credential, session or route change."""

        ...

    @property
    def identity(self) -> Identity:
        """Return the resolved provider, environment and immutable account ID."""

        ...

    def GetAccounts(self, *, status: str) -> dict[str, object]:
        """Return every account, including closed entries."""

        ...

    def GetPortfolio(self, *, account_id: str) -> dict[str, object]:
        """Return a portfolio for the previously verified account."""

        ...


def _Approved(run: ManualRun) -> bool:
    """Reject pull requests, scheduled execution, unreviewed code and repository credentials."""

    return (
        isinstance(run, ManualRun)
        and run.event == "workflow_dispatch"
        and run.ref in ("refs/heads/master", "refs/heads/develop")
        and run.owner_approved is True
        and run.environment == "live-read-only"
        and run.secret_source == "environment"
        and run.credential_access == "read-only"
        and isinstance(run.reviewed_sha, str)
        and re.fullmatch(r"[a-f0-9]{40}", run.reviewed_sha) is not None
        and run.reviewed_sha == run.checkout_sha
    )


def _Bound(probe: ReadProbe, approved: Identity, revision: int) -> bool:
    """Detect transient scope changes even when the original account was restored."""

    identity = probe.identity
    current = probe.revision

    return identity == approved and type(current) is int and current == revision


def _MatchesAccount(record: Mapping[str, object], account_id: str) -> bool:
    """Reject contradictory explicit account aliases without requiring an echo."""

    return all(record.get(key, account_id) == account_id for key in ("accountId", "brokerAccountId"))


def _CompletePage(record: Mapping[str, object]) -> bool:
    """Reject any continuation before a scope check can accept a partial page."""

    return record.get("hasNext", False) is False and all(
        record.get(key, "") == "" for key in ("nextPageToken", "nextCursor")
    )


def _ValidRecord(record: object, account_id: str) -> TypeGuard[dict[str, object]]:
    """Require an object without a provider error or a contradictory account."""

    return isinstance(record, dict) and "code" not in record and "error" not in record and _MatchesAccount(record, account_id)


def _ScopedAmounts(record: Mapping[str, object], account_id: str, *fields: str) -> bool:
    """Reject error and account markers embedded in consumed amount objects."""

    return all(
        not isinstance(value, dict) or _ValidRecord(value, account_id)
        for value in (record.get(field) for field in fields)
    )


def CheckAccounts(response: object, account_id: str) -> Result:
    """Require one open, read-only account in the full inventory before a holdings query."""

    if not isinstance(response, dict) or "code" in response or "error" in response:
        return Result.ACCOUNTS

    if not _CompletePage(response):
        return Result.ACCOUNTS

    accounts = response.get("accounts")

    if not isinstance(accounts, list) or len(accounts) != 1 or not isinstance(accounts[0], dict):
        return Result.ACCOUNTS

    account = accounts[0]

    if "code" in account or "error" in account:
        return Result.ACCOUNTS

    if (
        account.get("id") != account_id or not _MatchesAccount(account, account_id)
        or not _MatchesAccount(response, account_id)
    ):
        return Result.SCOPE

    if (
        account.get("status") != "ACCOUNT_STATUS_OPEN"
        or account.get("closedDate") not in (None, "1970-01-01T00:00:00Z")
        or account.get("accessLevel") != "ACCOUNT_ACCESS_LEVEL_READ_ONLY"
    ):
        return Result.ACCESS

    return Result.PASS


def _IdentifiedHolding(position: Mapping[str, object]) -> bool:
    """Require a usable native identifier and reject conflicting UID aliases before custody."""

    identifiers = {}

    for key in ("uid", "instrumentUid", "figi", "positionUid"):
        value = position.get(key)

        if value is None or value == "":
            continue

        if not isinstance(value, str) or value.strip() != value:
            return False

        identifiers[key] = value

    return bool(identifiers) and (
        "uid" not in identifiers or "instrumentUid" not in identifiers
        or identifiers["uid"] == identifiers["instrumentUid"]
    )


def CheckPortfolio(portfolio: object, account_id: str) -> Result:
    """Reject missing, incomplete or foreign holdings before any further read."""

    if not _ValidRecord(portfolio, account_id):
        return Result.PORTFOLIO

    positions = portfolio.get("positions")

    if (
        portfolio.get("accountId") != account_id or not _CompletePage(portfolio)
        or not isinstance(positions, list) or not _ScopedAmounts(portfolio, account_id, "totalAmountPortfolio")
    ):
        return Result.PORTFOLIO

    for position in positions:
        if (
            not _ValidRecord(position, account_id) or not _IdentifiedHolding(position)
            or not _ScopedAmounts(position, account_id, "quantity", "quantityLots", "currentPrice", "currentNkd")
        ):
            return Result.PORTFOLIO

    return Result.PASS


def CheckCustody(custody: object, account_id: str) -> bool:
    """Require complete scoped custody before it can reach the local projection."""

    if (
        not _ValidRecord(custody, account_id) or not _CompletePage(custody)
        or custody.get("limitsLoadingInProgress") is not False
        or not isinstance(custody.get("money"), list) or not isinstance(custody.get("blocked"), list)
    ):
        return False

    for key in ("money", "blocked", "securities", "futures", "options"):
        rows = custody.get(key, [])

        if not isinstance(rows, list) or any(not _ValidRecord(row, account_id) for row in rows):
            return False

    return True


def CheckManualRead(run: ManualRun, approved: Identity, probe: ReadProbe) -> Result:
    """Check all accounts before requesting any holdings. Return fixed codes on every failure."""

    if not _Approved(run):
        return Result.JOB

    if (
        not isinstance(approved, Identity)
        or approved.provider != "t-invest" or approved.environment != "live"
        or not isinstance(approved.account_id, str) or not approved.account_id
        or approved.account_id != approved.account_id.strip()
    ):
        return Result.SCOPE

    try:
        revision = probe.revision

        if type(revision) is not int or revision < 0 or not _Bound(probe, approved, revision):
            return Result.SCOPE

        response = probe.GetAccounts(status="ACCOUNT_STATUS_ALL")

        if not _Bound(probe, approved, revision):
            return Result.SCOPE

        result = CheckAccounts(response, approved.account_id)

        if result is not Result.PASS:
            return result

        if not _Bound(probe, approved, revision):
            return Result.SCOPE

        portfolio = probe.GetPortfolio(account_id=approved.account_id)

        if not _Bound(probe, approved, revision):
            return Result.SCOPE

        return CheckPortfolio(portfolio, approved.account_id)

    except Exception:  # noqa: BLE001 - only fixed diagnostics may leave the synthetic acceptance boundary.
        return Result.TRANSPORT


def CheckRemoval(
    expected_jobs: frozenset[int],
    job_and_log_status: Mapping[int, tuple[int, int]],
    *,
    artifact_count: int,
    has_summary: bool,
) -> Result:
    """Require each expected job to remain visible while its log is unavailable after cleanup."""

    if not expected_jobs or expected_jobs != job_and_log_status.keys():
        return Result.RETENTION

    if type(artifact_count) is not int or artifact_count != 0 or has_summary is not False:
        return Result.RETENTION

    if any(status != (200, 404) for status in job_and_log_status.values()):
        return Result.RETENTION

    return Result.PASS
