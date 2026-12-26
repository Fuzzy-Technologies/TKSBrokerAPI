"""List token-visible T-Invest accounts and verify a single sandbox account creation.

The caller owns the unbound transport and a set of IDs observed in this
context. Prior observations can disprove novelty but never authorize a write
or select an account.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from time import monotonic, sleep
from typing import Final, cast

from tksbrokerapi.account_discovery import AccountAccess, AccountDirectory
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.connectors.tinvest.accounts import (
    ACCOUNTS_ROUTE,
    DecodeAccounts,
)
from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    SandboxRejected,
    SandboxUnresolved,
    ValidateSandboxLifecycleMessage,
)
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.retry import RetryPolicy
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import TransportError, TransportErrorKind

OPEN_ACCOUNT_ROUTE: Final = "SandboxService/OpenSandboxAccount"
_CONTRACT: Final = "tinkoff.public.invest.api.contract.v1"
_CONFIRMATION_SECONDS: Final = 5.0
_CONFIRMATION_RETRIES: Final = 2
_CONFIRMATION_PAUSE_SECONDS: Final = 0.15
_Rows = dict[str, dict[str, object]]


class SandboxVerificationError(RuntimeError):
    """Distinguish unavailable local selection from a failed read without disclosing transport data."""

    def __init__(self, message: str, failure: TransportError | None = None) -> None:
        """Retain the category and HTTP status only, with no exception chain or request details."""

        super().__init__(message)
        self.failure = (
            TransportError(failure.kind, status_code=failure.status_code, timed_out=failure.timed_out)
            if failure else None
        )


def ReadDirectory(transport: HTTPTransport, environment: Environment, *, seen_ids: set[str]) -> AccountDirectory:
    """Read every status on the selected origin. Only an explicit empty array proves zero accounts."""

    directory, _ = ReadDirectoryWithStatuses(transport, environment, seen_ids=seen_ids)

    return directory


def ReadDirectoryWithStatuses(
    transport: HTTPTransport, environment: Environment, *, seen_ids: set[str],
) -> tuple[AccountDirectory, frozenset[str]]:
    """Keep explicit CLOSED evidence from the same verified response. NEW also maps to is_open=False."""

    directory, rows = _ReadDirectoryEvidence(transport, environment, seen_ids)
    closed_ids = frozenset(account_id for account_id, row in rows.items() if row["status"] == "ACCOUNT_STATUS_CLOSED")

    return directory, closed_ids


def _DirectoryURL(environment: Environment) -> str:
    """Select the complete directory route on the requested origin."""

    if type(environment) is not Environment:
        raise ValueError("Expected a T-Invest environment")

    endpoint = TKS_SANDBOX_REST_URL if environment is Environment.SANDBOX else TKS_PRODUCTION_REST_URL

    return f"{endpoint}/{_CONTRACT}.{ACCOUNTS_ROUTE}"


def _ReadObservation(
    transport: HTTPTransport, environment: Environment, *, deadline: float | None = None,
) -> tuple[Mapping[str, object], datetime]:
    """Read the entire directory and capture actual UTC after the response."""

    url = _DirectoryURL(environment)
    payload = {"status": "ACCOUNT_STATUS_ALL"}

    if deadline is None:
        return transport.Post(url, payload), datetime.now(UTC)

    remaining = deadline - monotonic()

    if remaining <= 0:
        raise TimeoutError("Sandbox opening confirmation deadline expired")

    response = transport.Post(url, payload, timeout=remaining)
    observed_at = datetime.now(UTC)

    if monotonic() >= deadline:
        raise TimeoutError("Sandbox opening confirmation deadline expired")

    return response, observed_at


def _IndexRows(response: Mapping[str, object]) -> _Rows:
    """Capture each explicit ID exactly once before comparing directory snapshots."""

    if set(response) != {"accounts"} or not isinstance(response["accounts"], list):
        raise ValueError("Expected a full T-Invest account directory")

    rows: _Rows = {}

    for row in response["accounts"]:
        account_id = row.get("id") if isinstance(row, Mapping) else None

        if not isinstance(account_id, str) or account_id in rows:
            raise ValueError("Invalid or duplicate T-Invest account ID")

        rows[account_id] = dict(row)

    return rows


def _VerifyObservation(
    response: Mapping[str, object], environment: Environment, observed_at: datetime, seen_ids: set[str],
) -> tuple[AccountDirectory, _Rows]:
    """Apply strict directory decoding before recording account identities."""

    directory = DecodeAccounts(response, environment=environment, observed_at=observed_at)
    rows = _IndexRows(response)

    if not directory.complete:
        raise ValueError("Expected a complete T-Invest account directory")

    seen_ids.update(rows)

    return directory, rows


def _ReadDirectoryEvidence(
    transport: HTTPTransport, environment: Environment, seen_ids: set[str],
) -> tuple[AccountDirectory, _Rows]:
    """Preserve the complete verified rows and the public read failure category."""

    if type(environment) is not Environment:
        raise ValueError("Expected a T-Invest environment")

    try:
        response, observed_at = _ReadObservation(transport, environment)

        return _VerifyObservation(response, environment, observed_at, seen_ids)

    except TransportError as error:
        failure = error

    except Exception:  # noqa: BLE001 - Drop private transport and provider details before raising.
        failure = TransportError(TransportErrorKind.INVALID_PAYLOAD)

    raise SandboxVerificationError("Unable to verify the T-Invest account directory", failure)


def _OpenPayload(environment: Environment, name: str | None) -> dict[str, str]:
    """Check the sandbox boundary and optional display name before acquiring a transport."""

    if environment is not Environment.SANDBOX:
        raise ValueError("Opening an account requires sandbox mode")

    payload = {} if name is None else {"name": name}
    ValidateSandboxLifecycleMessage("OpenSandboxAccount", payload)

    return payload


def _ConfirmOpen(
    transport: HTTPTransport, before: _Rows, target: AccountRef,
    name: str | None, seen_ids: set[str],
) -> AccountRef | None:
    """Verify broker opening evidence and refresh only an unchanged directory missing the receipt ID."""

    deadline = monotonic() + _CONFIRMATION_SECONDS
    policy = RetryPolicy(_DirectoryURL(target.environment), _CONFIRMATION_RETRIES, _CONFIRMATION_PAUSE_SECONDS)

    for attempt in range(1, policy.retries + 2):
        response, observed_at = _ReadObservation(transport, target.environment, deadline=deadline)
        directory, rows = _VerifyObservation(response, target.environment, observed_at, seen_ids)
        row = rows.pop(target.account_id, None)

        if rows != before or monotonic() >= deadline:
            return None

        if row is not None:
            return next((
                entry.account for entry in directory.entries
                if entry.account == target and entry.is_open and entry.access is AccountAccess.FULL
                and (name is None or entry.name == name) and row.get("openedDate") is not None
            ), None)

        delay = policy.Delay(attempt, True)

        if delay is None or delay >= deadline - monotonic():
            return None

        sleep(delay)

    return None


def OpenAccount(
    get_transport: Callable[[], HTTPTransport], environment: Environment, name: str | None, *, seen_ids: set[str],
) -> AccountRef:
    """Submit once and require the acknowledged ID to be new, open and fully accessible."""

    payload = _OpenPayload(environment, name)

    try:
        transport = get_transport()

    except Exception:  # noqa: BLE001 - Local transport setup can expose private file paths.
        transport = None

    if transport is None:
        raise RuntimeError("Unable to prepare the sandbox account request")

    _, before = _ReadDirectoryEvidence(transport, environment, seen_ids)
    rejected = None

    try:
        response = transport.Post(f"{TKS_SANDBOX_REST_URL}/{_CONTRACT}.{OPEN_ACCOUNT_ROUTE}", payload)
        ValidateSandboxLifecycleMessage("OpenSandboxAccount", response, response=True)

    except Exception as error:  # noqa: BLE001 - Drop private failures before raising a safe diagnostic.
        # Only a definite client rejection can rule out creation. A timeout leaves the outcome unknown.
        rejected = SandboxRejected.FromError("The broker rejected the sandbox account request", error)

    else:
        account_id = cast(str, response["accountId"])
        is_new = account_id not in seen_ids
        # A receipt rules out treating this ID as new even if directory confirmation fails.
        seen_ids.add(account_id)

        if is_new:
            try:
                target = AccountRef("t-invest", environment, account_id)
                confirmed = _ConfirmOpen(transport, before, target, name, seen_ids)

            except Exception:  # noqa: BLE001 - Keep all post-mutation failures private and unresolved.
                confirmed = None

            if confirmed is not None:
                return confirmed

    if rejected is not None:
        raise rejected

    raise SandboxUnresolved("Sandbox account creation unresolved. Check the account directory before taking further action.")
