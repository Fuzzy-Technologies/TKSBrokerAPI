"""Shared regular-order CLI. Supply the original ID again for read-only recovery."""

import sys
from argparse import Action, ArgumentParser, Namespace
from collections.abc import Sequence
from decimal import Decimal

from tksbrokerapi import _cli_status
from tksbrokerapi._cli_status import CommandParser, ExitCode
from tksbrokerapi.account_discovery import AccountSelectionError, SelectionStatus
from tksbrokerapi.configuration import _TInvestTokenError
from tksbrokerapi.connectors.tinvest.order_controls import OrderEvidenceError, OrderResult, OrderState
from tksbrokerapi.tinvest import TInvest


class _Once(Action):
    """Reject duplicate scope, credential and price options without silently overriding them."""

    def __call__(self, parser: ArgumentParser, namespace: Namespace, values: object, option_string: str | None = None) -> None:
        """Preserve the first explicit setting."""

        if getattr(namespace, self.dest, None) is not None:
            parser.error("Repeated option")

        setattr(namespace, self.dest, values)


def _PrintState(index: int, state: OrderState | None) -> None:
    """Identify each result by its one-based input position without revealing private IDs."""

    if state is None:
        print(f"{index} UNRESOLVED", file=sys.stderr)

    else:
        print(f"{index} {state.status} {state.executed}/{state.requested} lots")


def _Outcome(result: OrderResult, submit: bool) -> ExitCode:
    """Prioritize missing evidence over partial results, including when a receipt was lost."""

    if not result.acknowledged or not result.states or any(state is None for state in result.states):
        return ExitCode.CONNECTOR_WRITE_UNRESOLVED

    statuses = {state.status for state in result.states if state is not None}

    if submit:
        if statuses == {"REJECTED"}:
            return ExitCode.BROKER_REJECTED

        if statuses <= {"NEW", "PARTIALLYFILL", "FILL"}:
            return ExitCode.OK

    elif result.AllCancelled:
        return ExitCode.OK

    elif statuses <= {"CANCELLED", "FILL"}:
        return ExitCode.CONNECTOR_PARTIAL

    return ExitCode.CONNECTOR_WRITE_UNRESOLVED


def RunOrders(argv: Sequence[str]) -> int:
    """Run a single order command. Return nonzero for partial or uncertain evidence."""

    parser = CommandParser(prog="tksbrokerapi orders", allow_abbrev=False)
    parser.add_argument("--sandbox", action="store_true", help="Use the sandbox host and token")
    parser.add_argument("--account-id", action=_Once, required=True)
    parser.add_argument("--token", action=_Once)
    commands = parser.add_subparsers(dest="action", required=True)
    submit = commands.add_parser("submit", allow_abbrev=False, help="Submit once asynchronously, then check state")
    submit.add_argument("request_id")
    submit.add_argument("direction", choices=("Buy", "Sell"))
    submit.add_argument("instrument_id", help="Instrument UID or uniquely resolved FIGI")
    submit.add_argument("lots", type=int)
    submit.add_argument("--limit", action=_Once, help="Settlement currency per instrument, omit for market")
    cancel = commands.add_parser("cancel", allow_abbrev=False, help="Cancel one to ten active regular orders in one batch")
    cancel.add_argument("idempotency_key")
    cancel.add_argument("direction", choices=("Buy", "Sell"))
    cancel.add_argument("id_type", choices=("exchange", "request"))
    cancel.add_argument("order_ids", nargs="+")
    cancel.add_argument("--instrument", action="append", help="Optional UID or unique FIGI guard, repeat per instrument")
    read = commands.add_parser("state", allow_abbrev=False, help="Reconcile a regular order without writing")
    read.add_argument("id_type", choices=("exchange", "request"))
    read.add_argument("order_id")
    args = parser.parse_args(argv)

    status = ExitCode.OK
    observed_write = False
    notice = ""

    try:
        with TInvest(sandbox=args.sandbox, token=args.token, accountId=args.account_id) as client:
            if args.action == "state":
                _PrintState(1, client.ReconcileOrder(args.order_id, id_type=args.id_type))

                return 0

            if args.action == "submit":
                result = client.PostOrderAsync(
                    request_id=args.request_id, direction=args.direction, instrument_id=args.instrument_id,
                    lots=args.lots, limit_price=None if args.limit is None else Decimal(args.limit),
                )

            else:
                result = client.CancelOrders(
                    idempotency_key=args.idempotency_key, order_ids=tuple(args.order_ids), id_type=args.id_type,
                    direction=args.direction, instrument_ids=tuple(args.instrument or ()),
                )

            observed_write = True
            status = _Outcome(result, args.action == "submit")

            for index, observed in enumerate(result.states, 1):
                _PrintState(index, observed)

    except Exception as error:  # noqa: BLE001 - Report only reviewed diagnostics, including during cleanup.
        if observed_write:
            notice = "Order evidence received. Reporting or cleanup failed. Reconcile state without repeating the write."

            if status == ExitCode.OK:
                status = ExitCode.PLATFORM_IO_ERROR

        elif status == ExitCode.OK:
            if isinstance(error, _TInvestTokenError):
                status = ExitCode.PLATFORM_CREDENTIALS_MISSING

            elif isinstance(error, AccountSelectionError):
                status = (
                    ExitCode.CONNECTOR_INVALID_RESPONSE if error.selection.status is SelectionStatus.UNVERIFIED
                    else ExitCode.PLATFORM_CONTEXT_INVALID
                )

            elif isinstance(error, OrderEvidenceError):
                status = ExitCode.CONNECTOR_INVALID_RESPONSE

            elif isinstance(error, PermissionError):
                status = ExitCode.BROKER_ACCESS_DENIED

            elif isinstance(error, (ValueError, TypeError, ArithmeticError)):
                status = ExitCode.PLATFORM_INVALID_DATA

            else:
                status = _cli_status.Failure(error)

    return _cli_status.Report(status, notice)
