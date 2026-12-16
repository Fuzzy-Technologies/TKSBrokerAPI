"""Close one explicitly identified sandbox account and reconcile that single attempt."""

from collections.abc import Callable
from time import sleep
from typing import Final

from tksbrokerapi.account_discovery import AccountAccess, AccountDirectory
from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.connectors.tinvest.sandbox_accounts import (
    ReadDirectory,
    ReadDirectoryWithStatuses,
)
from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    SandboxRejected,
    SandboxUnresolved,
    ValidateSandboxLifecycleMessage,
)
from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.TKSEnums import TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import TransportError

CLOSE_ACCOUNT_ROUTE: Final = "SandboxService/CloseSandboxAccount"
_CLOSE_URL: Final = f"{TKS_SANDBOX_REST_URL}/tinkoff.public.invest.api.contract.v1.{CLOSE_ACCOUNT_ROUTE}"
_MAX_READS: Final = 3
_READ_DELAY_SECONDS: Final = 0.1


def _OtherOpenAccounts(directory: AccountDirectory, target: AccountRef) -> dict[AccountRef, AccountAccess]:
    """Retain all other open accounts and their access levels for comparison after the write."""

    return {row.account: row.access for row in directory.entries if row.is_open and row.account != target}


def _SubmitClose(transport: HTTPTransport, payload: dict[str, str], attempted_ids: set[str]) -> bool:
    """Accept only the empty message decoded from HTTP 200. Reconcile ambiguous outcomes without replay."""

    account_id = payload["accountId"]
    attempted_ids.add(account_id)

    try:
        receipt = transport.Post(_CLOSE_URL, payload)
        ValidateSandboxLifecycleMessage("CloseSandboxAccount", receipt, response=True)

    except Exception as error:  # noqa: BLE001 - Keep the provider response and transport details private.
        status = error.status_code if type(error) is TransportError else None
        rejected = type(status) is int and 400 <= status < 500 and status not in (408, 499)

    else:
        return True

    if rejected:
        # A definite refusal leaves the existing portfolio binding usable.
        attempted_ids.discard(account_id)

        raise SandboxRejected("The broker rejected the sandbox account close request")

    return False


def _ReconcileClose(
    transport: HTTPTransport, target: AccountRef, before: AccountDirectory, seen_ids: set[str],
) -> tuple[bool, str]:
    """Poll only the directory. A lost permission or a NEW record cannot establish closure."""

    preserved = _OtherOpenAccounts(before, target)
    observation = "The account directory could not be verified."

    for attempt in range(_MAX_READS):
        if attempt:
            sleep(_READ_DELAY_SECONDS)

        try:
            after, closed_ids = ReadDirectoryWithStatuses(transport, target.environment, seen_ids=seen_ids)

        except RuntimeError:
            observation = "The account directory could not be verified."

            continue

        if not preserved.items() <= _OtherOpenAccounts(after, target).items():
            observation = "Other open accounts or their access levels changed."

            continue

        entry = next((row for row in after.entries if row.account == target), None)

        if entry is None:
            return True, "The account is absent from the verified directory."

        if entry.access is not AccountAccess.FULL:
            observation = "Full access could not be verified."

        elif target.account_id in closed_ids:
            return True, "The directory reports the account as closed."

        else:
            observation = "The account is still open." if entry.is_open else "The account status is pending."

    return False, observation


def CloseAccount(
    get_transport: Callable[[], HTTPTransport], environment: Environment, account_id: str, *,
    seen_ids: set[str], attempted_ids: set[str],
) -> None:
    """Verify the explicit sandbox ID before dispatch. Never replay a successful or uncertain close.

    Invalid input fails before I/O. Success requires both a valid receipt and a verified directory change.
    An unresolved outcome requires read-only reconciliation by the caller.
    """

    if environment is not Environment.SANDBOX:
        raise ValueError("Closing an account requires sandbox mode")

    if type(account_id) is not str:
        raise TypeError("Closing a sandbox account requires an explicit string ID")

    payload = {"accountId": account_id}
    ValidateSandboxLifecycleMessage("CloseSandboxAccount", payload, account_id=account_id)

    if account_id in attempted_ids:
        raise RuntimeError("Sandbox account close already attempted. Use GetAccounts() to verify the current status.")

    target = AccountRef("t-invest", environment, account_id)

    try:
        transport = get_transport()
        before = ReadDirectory(transport, environment, seen_ids=seen_ids)

    except Exception:  # noqa: BLE001 - Suppress private transport setup details before reporting the failure.
        before = None

    if before is None or not any(
        row.account == target and row.is_open and row.access is AccountAccess.FULL for row in before.entries
    ):
        raise RuntimeError("Unable to verify an open sandbox account with full access")

    acknowledged = _SubmitClose(transport, payload, attempted_ids)
    confirmed, observation = _ReconcileClose(transport, target, before, seen_ids)

    if not acknowledged or not confirmed:
        raise SandboxUnresolved(
            f"Sandbox account closure unresolved. {observation} "
            "Use GetAccounts() to check the directory before taking further action. Do not repeat the close request."
        )
