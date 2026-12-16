"""Strict one-shot sandbox management commands using the public TInvest lifecycle."""

import re
import sys
from argparse import Action, ArgumentParser, Namespace
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, Final, NoReturn

from tksbrokerapi import UniLogger as uLog
from tksbrokerapi.configuration import _TInvestToken, _TInvestTokenError
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.connectors.tinvest.sandbox_contract import (
    SandboxRejected,
    SandboxUnresolved,
    ValidateSandboxLifecycleMessage,
)
from tksbrokerapi.connectors.tinvest.sandbox_pay_in import PayInPayload, PayInRequest
from tksbrokerapi.tinvest import TInvest

HELP: Final = (
    "Sandbox accounts: --sandbox --accounts, --sandbox --open-account [--account-name NAME], "
    "--sandbox --account-id ID --pay-in AMOUNT (positive RUB, up to 30000000), "
    "--sandbox --account-id ID --close-account --confirm-close. "
    "Set TKS_SANDBOX_TOKEN or supply --token. Never repeat a write with an unresolved outcome."
)
FIELDS: Final = frozenset({"open_account", "account_name", "pay_in", "close_account", "confirm_close"})
_BOOLEAN_FIELDS: Final = frozenset({"open_account", "close_account", "confirm_close"})
_ALLOWED: Final = FIELDS | {
    "sandbox", "account_id", "token", "environ", "log_file", "debug_level", "more", "tag",
}


class _ManagementParser(ArgumentParser):
    """Never reproduce arbitrary option values in an argparse diagnostic."""

    supplied_options: set[str]

    def error(self, message: str) -> NoReturn:
        """Keep malformed input, tokens, account IDs and unknown options out of stderr."""

        super().error("Invalid sandbox account command. Use --help and specify exactly one action.")


def IsManagement(argv: Sequence[str]) -> bool:
    """Isolate account writes from legacy command precedence and long-option abbreviations."""

    return any(
        (entry != "--connectors" and entry.startswith(("--op", "--pa", "--account-n", "--co", "--close-ac")))
        or entry.partition("=")[0] in {"--close", "--close-", "--close-a", "--account-"}
        for entry in argv
    )


def HasManagement(options: Mapping[str, Any]) -> bool:
    """Select the isolated manager only for an active or invalid non-default field."""

    for field in FIELDS:
        value = options.get(field)

        if value is not None and (field not in _BOOLEAN_FIELDS or value is not False):
            return True

    return False


def ParseManagement(argv: Sequence[str], single: type[Action]) -> Namespace:
    """Parse only management and diagnostic flags, with the ordinary one-use action guard."""

    # The legacy updater uses -hu. Do not let argparse expand it into -h and ignore a conflict.
    parser = _ManagementParser(allow_abbrev=False, add_help=False, description=HELP)
    parser.add_argument("--help", action="help", help="Show sandbox account options and exit.")
    parser.supplied_options = set()
    parser.add_argument("--sandbox", action=single, nargs=0)
    parser.add_argument("--token", action=single)
    parser.add_argument("--account-id", action=single)
    parser.add_argument("--open-account", action=single, nargs=0)
    parser.add_argument("--account-name", action=single, metavar="NAME")
    parser.add_argument("--pay-in", action=single, metavar="AMOUNT")
    parser.add_argument("--close-account", action=single, nargs=0)
    parser.add_argument("--confirm-close", action=single, nargs=0)
    parser.add_argument("--log-file", action=single)
    parser.add_argument("--debug-level", "--log-level", "--verbosity", "-v", action=single, type=int)
    parser.add_argument("--more", "--more-debug", action=single, nargs=0)
    parser.add_argument("--tag", action=single)
    parsed = parser.parse_args(["--help" if word == "-h" else word for word in argv])

    try:
        _Validate(vars(parsed))

    except (TypeError, ValueError, ArithmeticError):
        parser.error("Invalid sandbox command")

    return parsed


def _Validate(options: Mapping[str, Any]) -> Decimal | None:
    """Require explicit consent and reuse connector input contracts before client or log startup."""

    if options.get("sandbox") is not True or not _ALLOWED.issuperset(options):
        raise ValueError("Use sandbox mode and one account command")

    for flag in ("open_account", "close_account", "confirm_close"):
        if options.get(flag) is not None and type(options[flag]) is not bool:
            raise TypeError("Invalid account action flag")

    opening = options.get("open_account") is True
    closing = options.get("close_account") is True
    raw = options.get("pay_in")
    account_id = options.get("account_id")
    name = options.get("account_name")

    if sum((opening, closing, raw is not None)) != 1 or (options.get("confirm_close") is True) != closing:
        raise ValueError("Choose one account action and explicitly confirm closure")

    if opening:
        if account_id is not None:
            raise ValueError("Opening a sandbox account cannot select an existing ID")

        ValidateSandboxLifecycleMessage("OpenSandboxAccount", {} if name is None else {"name": name})

        return None

    if name is not None or type(account_id) is not str:
        raise ValueError("Specify an existing sandbox account by ID")

    if closing:
        ValidateSandboxLifecycleMessage("CloseSandboxAccount", {"accountId": account_id}, account_id=account_id)

        return None

    if type(raw) is str and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
        raw = Decimal(raw)

    if type(raw) is not Decimal:
        raise ValueError("Use an exact decimal RUB amount")

    PayInPayload(Environment.SANDBOX, PayInRequest(account_id, raw, "RUB"))

    return raw


def _Execute(client: TInvest, options: Mapping[str, Any], amount: Decimal | None) -> str:
    """Use the explicit target for each mutation. Return only the requested user-facing result."""

    if amount is not None:
        receipt = client.SandboxPayIn(accountId=options["account_id"], amount=amount)

        if receipt.delta_matches is False:
            print("Balance discrepancy. Check recent activity before another deposit.", file=sys.stderr)

        elif receipt.delta_matches is None:
            print("Balance change unverified. Check the account before another deposit.", file=sys.stderr)

        value = format(receipt.balance.amount, "f")

        if "." in value:
            value = value.rstrip("0").rstrip(".")

        return f"{value} {receipt.balance.currency}"

    if options.get("open_account"):
        return client.OpenSandboxAccount(name=options.get("account_name")).account_id

    client.CloseSandboxAccount(accountId=options["account_id"])

    return f"Closed sandbox account {options['account_id']}"


def RunManagement(options: Mapping[str, Any], client_type: type[TInvest]) -> int:
    """Keep validation, broker refusal, unknown outcome and setup failures distinct."""

    try:
        amount = _Validate(options)
        token = _TInvestToken(True, options.get("token"), options.get("environ")).Value()
        logging = uLog._StartCommand(options.get("log_file"), options.get("debug_level"), options.get("tag"))

    except _TInvestTokenError:
        print("Invalid sandbox credential. Check TKS_SANDBOX_TOKEN or --token.", file=sys.stderr)

        return 255

    except (ValueError, TypeError, ArithmeticError, OSError):
        print("Invalid sandbox account command. Check --help and the requested log.", file=sys.stderr)

        return 2

    reported = False

    try:
        # No portfolio binding is needed. Never import a configured live ID into a management command.
        with client_type(sandbox=True, token=token, environ={}) as client:
            result = _Execute(client, options, amount)
            print(result)
            reported = True

    except SandboxRejected:
        print("The broker rejected the sandbox request.", file=sys.stderr)

        return 3

    except SandboxUnresolved:
        print("Sandbox outcome unresolved. Verify the account before any further action. Do not retry.", file=sys.stderr)

        return 4

    except Exception:  # noqa: BLE001 - Errors can contain provider bodies, paths or account identifiers.
        if reported:
            print("Sandbox action confirmed. Local client cleanup failed.", file=sys.stderr)

        else:
            print("Sandbox command failed. Verify account access and current state before proceeding.", file=sys.stderr)

            return 255

    finally:
        try:
            uLog._EndCommand(logging)

        except OSError:
            print("Sandbox command log cleanup failed.", file=sys.stderr)

    return 0
