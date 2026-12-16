"""Shared regular-order CLI. Supply the original ID again for read-only recovery."""

import sys
from argparse import Action, ArgumentParser, Namespace
from collections.abc import Sequence
from decimal import Decimal
from typing import Never

from tksbrokerapi.connectors.tinvest.order_controls import OrderState
from tksbrokerapi.tinvest import TInvest


class _Parser(ArgumentParser):
    """Keep unknown arguments and credential values out of parser errors."""

    def error(self, message: str) -> Never:
        """Return a fixed diagnostic for invalid arguments."""

        self.exit(2, "Invalid order arguments. See tksbrokerapi orders --help.\n")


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


def RunOrders(argv: Sequence[str]) -> int:
    """Run a single order command. Return nonzero for partial or uncertain evidence."""

    parser = _Parser(prog="tksbrokerapi orders", allow_abbrev=False)
    parser.add_argument("--sandbox", action="store_true", help="Use the sandbox host and token")
    parser.add_argument("--account-id", action=_Once, required=True)
    parser.add_argument("--token", action=_Once)
    commands = parser.add_subparsers(dest="action", required=True)
    submit = commands.add_parser("submit", allow_abbrev=False, help="Submit once asynchronously, then check state")
    submit.add_argument("request_id")
    submit.add_argument("direction", choices=("Buy", "Sell"))
    submit.add_argument("instrument_id", help="FIGI or instrument UID")
    submit.add_argument("lots", type=int)
    submit.add_argument("--limit", action=_Once, help="Settlement currency per instrument, omit for market")
    cancel = commands.add_parser("cancel", allow_abbrev=False, help="Cancel one to ten active regular orders in one batch")
    cancel.add_argument("idempotency_key")
    cancel.add_argument("direction", choices=("Buy", "Sell"))
    cancel.add_argument("id_type", choices=("exchange", "request"))
    cancel.add_argument("order_ids", nargs="+")
    cancel.add_argument("--instrument", action="append", help="Optional guard FIGI or UID, repeat for each instrument")
    read = commands.add_parser("state", allow_abbrev=False, help="Reconcile a regular order without writing")
    read.add_argument("id_type", choices=("exchange", "request"))
    read.add_argument("order_id")
    args = parser.parse_args(argv)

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
                state = result.states[0]
                success = result.acknowledged and state is not None and state.status in ("NEW", "PARTIALLYFILL", "FILL")

            else:
                result = client.CancelOrders(
                    idempotency_key=args.idempotency_key, order_ids=tuple(args.order_ids), id_type=args.id_type,
                    direction=args.direction, instrument_ids=tuple(args.instrument or ()),
                )
                success = result.AllCancelled

            for index, observed in enumerate(result.states, 1):
                _PrintState(index, observed)

            if not success:
                print("Order action unconfirmed. Verify state before any further action.", file=sys.stderr)

            return 0 if success else 1

    except (ValueError, TypeError, ArithmeticError, RuntimeError, PermissionError):
        print("Order command failed. Check scope and reconcile any attempted write.", file=sys.stderr)

        return 2
