"""List token-visible T-Invest accounts and verify a single sandbox account creation.

The caller owns the unbound transport and a set of IDs observed in this
context. Prior observations can disprove novelty but never authorize a write
or select an account.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final, cast

from tksbrokerapi.account_discovery import AccountAccess, AccountDirectory
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.connectors.tinvest.accounts import ACCOUNTS_ROUTE, DecodeAccounts
from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    SandboxRejected,
    SandboxUnresolved,
    ValidateSandboxLifecycleMessage,
)
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import TransportError, TransportErrorKind

OPEN_ACCOUNT_ROUTE: Final = "SandboxService/OpenSandboxAccount"
_CONTRACT: Final = "tinkoff.public.invest.api.contract.v1"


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

    if type(environment) is not Environment:
        raise ValueError("Expected a T-Invest environment")

    endpoint = TKS_SANDBOX_REST_URL if environment is Environment.SANDBOX else TKS_PRODUCTION_REST_URL

    failure = TransportError(TransportErrorKind.INVALID_PAYLOAD)

    try:
        response = transport.Post(f"{endpoint}/{_CONTRACT}.{ACCOUNTS_ROUTE}", {"status": "ACCOUNT_STATUS_ALL"})
        directory = DecodeAccounts(response, environment=environment, observed_at=datetime.now(UTC))
        rows = cast(list[dict[str, str]], response["accounts"])
        closed_ids = frozenset(row["id"] for row in rows if row["status"] == "ACCOUNT_STATUS_CLOSED")

    except TransportError as error:
        failure = error
        directory = None

    except Exception:  # noqa: BLE001 - Drop private transport and provider details before raising.
        directory = None

    if directory is not None and directory.complete:
        identifiers = {entry.account.account_id for entry in directory.entries}

        if len(identifiers) == len(directory.entries):
            seen_ids.update(identifiers)

            return directory, closed_ids

    raise SandboxVerificationError("Unable to verify the T-Invest account directory", failure)


def _OpenPayload(environment: Environment, name: str | None) -> dict[str, str]:
    """Check the sandbox boundary and optional display name before acquiring a transport."""

    if environment is not Environment.SANDBOX:
        raise ValueError("Opening an account requires sandbox mode")

    payload = {} if name is None else {"name": name}
    ValidateSandboxLifecycleMessage("OpenSandboxAccount", payload)

    return payload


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

    ReadDirectory(transport, environment, seen_ids=seen_ids)
    rejected = None

    try:
        response = transport.Post(f"{TKS_SANDBOX_REST_URL}/{_CONTRACT}.{OPEN_ACCOUNT_ROUTE}", payload)
        ValidateSandboxLifecycleMessage("OpenSandboxAccount", response, response=True)
        account_id = cast(str, response["accountId"])
        is_new = account_id not in seen_ids

        # Even an unconfirmed receipt rules out treating this ID as new on a later attempt.
        seen_ids.add(account_id)
        after = ReadDirectory(transport, environment, seen_ids=seen_ids)

        for entry in after.entries:
            if (
                is_new and entry.account.account_id == account_id
                and entry.is_open and entry.access is AccountAccess.FULL
                and (name is None or entry.name is None or entry.name == name)
            ):
                return entry.account

    except Exception as error:  # noqa: BLE001 - Drop private failures before raising a safe diagnostic.
        # Only a definite client rejection can rule out creation. A timeout leaves the outcome unknown.
        rejected = SandboxRejected.FromError("The broker rejected the sandbox account request", error)

    if rejected is not None:
        raise rejected

    raise SandboxUnresolved("Sandbox account creation unresolved. Check the account directory before taking further action.")
