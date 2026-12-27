"""Translate typed operation evidence to the public 2.0 command-line contract."""

import sys
from argparse import ArgumentParser
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from enum import IntEnum, unique
from typing import Final, NoReturn

from tksbrokerapi.transport_errors import TransportError, TransportErrorKind


@unique
class ExitCode(IntEnum):
    """Only listed numbers are assigned. Keep 120 and above available to the runtime."""

    OK = 0
    PLATFORM_ERROR = 1
    PLATFORM_USAGE = 2
    PLATFORM_CREDENTIALS_MISSING = 5
    PLATFORM_CONTEXT_INVALID = 6
    PLATFORM_INVALID_DATA = 8
    PLATFORM_IO_ERROR = 9
    PLATFORM_PARTIAL = 10
    CONNECTOR_ERROR = 60
    CONNECTOR_NETWORK_ERROR = 61
    BROKER_REJECTED = 63
    CONNECTOR_WRITE_UNRESOLVED = 64
    BROKER_ACCESS_DENIED = 65
    CONNECTOR_TIMEOUT = 67
    CONNECTOR_INVALID_RESPONSE = 68
    BROKER_RATE_LIMITED = 69
    CONNECTOR_PARTIAL = 70
    BROKER_UNAVAILABLE = 71


HELP: Final = (
    "Exit codes: 0 success, 1-59 local, 60-119 external.\n"
    "64 means a write is unresolved. Reconcile before any further action.\n"
    "https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/develop/docs/exit-codes.md"
)
_ACTIONS: Final = {
    ExitCode.PLATFORM_ERROR: "Command failed. Inspect diagnostics before continuing.",
    ExitCode.PLATFORM_USAGE: "Check usage: tksbrokerapi --help.",
    ExitCode.PLATFORM_CREDENTIALS_MISSING: "Check the selected token source before connecting.",
    ExitCode.PLATFORM_CONTEXT_INVALID: "Check the account and environment.",
    ExitCode.PLATFORM_INVALID_DATA: "Check the local input and its format.",
    ExitCode.PLATFORM_IO_ERROR: "Check the file or output stream. Never repeat a write to recover a report.",
    ExitCode.PLATFORM_PARTIAL: "Inspect each completed step before recovery.",
    ExitCode.CONNECTOR_ERROR: "Check the connector and service configuration.",
    ExitCode.CONNECTOR_NETWORK_ERROR: "Check connectivity. Retry only safe reads.",
    ExitCode.BROKER_REJECTED: "The broker rejected the operation. Review the request.",
    ExitCode.CONNECTOR_WRITE_UNRESOLVED: "Write unresolved. Reconcile with read-only evidence. Do not retry.",
    ExitCode.BROKER_ACCESS_DENIED: "Check authentication and permissions.",
    ExitCode.CONNECTOR_TIMEOUT: "Timed out. Back off before retrying safe reads.",
    ExitCode.CONNECTOR_INVALID_RESPONSE: "Check incomplete or contradictory provider evidence.",
    ExitCode.BROKER_RATE_LIMITED: "Respect the provider delay before repeating safe reads.",
    ExitCode.CONNECTOR_PARTIAL: "Check completed and failed external steps before recovery.",
    ExitCode.BROKER_UNAVAILABLE: "Check service status before resuming safe reads.",
}


def Report(code: ExitCode, notice: str = "") -> int:
    """Emit only reviewed diagnostics. A failed error stream cannot change a write outcome."""

    if code != ExitCode.OK:
        status = f"{int(code)} {code.name}"
        if "\n" in notice:
            diagnostic = f"{status} {_ACTIONS[code]}\n{notice}"
            encoding = getattr(sys.stderr, "encoding", None)
            if encoding:
                diagnostic = diagnostic.encode(encoding, errors="replace").decode(encoding)

        else:
            diagnostic = f"{status} {notice} {_ACTIONS[code]}" if notice else f"{status} {_ACTIONS[code]}"

        try:
            print(diagnostic, file=sys.stderr)

        except (OSError, ValueError):
            pass

    return int(code)


class CommandParser(ArgumentParser):
    """Keep unknown arguments and user-controlled values out of the error channel."""

    def format_help(self) -> str:
        """Keep the reference link unbroken even on a narrow terminal."""

        return f"{super().format_help()}\n{HELP}\n"

    def Usage(self, hint: str) -> NoReturn:
        """Attach a trusted explanatory hint from a local validator."""

        status = Report(ExitCode.PLATFORM_USAGE, f"error: {hint}")

        raise SystemExit(status)

    def error(self, message: str) -> NoReturn:
        """Argparse may include arbitrary argument values in its own error message."""

        self.Usage("Invalid command arguments.")


def Failure(error: Exception) -> ExitCode:
    """Classify a failure category. Outstanding writes take priority separately."""

    if isinstance(error, TransportError):
        match error.kind:
            case TransportErrorKind.AUTHENTICATION | TransportErrorKind.AUTHORIZATION:
                return ExitCode.BROKER_ACCESS_DENIED

            case TransportErrorKind.NETWORK:
                return ExitCode.CONNECTOR_TIMEOUT if error.timed_out else ExitCode.CONNECTOR_NETWORK_ERROR

            case TransportErrorKind.RATE_LIMIT:
                return ExitCode.BROKER_RATE_LIMITED

            case TransportErrorKind.INVALID_PAYLOAD:
                return ExitCode.CONNECTOR_INVALID_RESPONSE

            case TransportErrorKind.SERVER if error.status_code == 503:
                return ExitCode.BROKER_UNAVAILABLE

            case TransportErrorKind.EXCLUDED:
                return ExitCode.PLATFORM_CONTEXT_INVALID

            case _:
                return ExitCode.CONNECTOR_ERROR

    if isinstance(error, TimeoutError):
        return ExitCode.CONNECTOR_TIMEOUT

    if isinstance(error, ConnectionError):
        return ExitCode.CONNECTOR_NETWORK_ERROR

    if isinstance(error, OSError):
        return ExitCode.PLATFORM_IO_ERROR

    return ExitCode.PLATFORM_ERROR


def Summarize(steps: Sequence[ExitCode]) -> ExitCode:
    """Summarize required operations without hiding an unresolved write behind later failures."""

    if ExitCode.CONNECTOR_WRITE_UNRESOLVED in steps:
        return ExitCode.CONNECTOR_WRITE_UNRESOLVED

    errors = [status for status in steps if status != ExitCode.OK]

    if not errors:
        return ExitCode.OK

    if len(errors) == len(steps):
        return errors[0]

    if any(error >= ExitCode.CONNECTOR_ERROR for error in errors):
        return ExitCode.CONNECTOR_PARTIAL

    return ExitCode.PLATFORM_PARTIAL


def _UnfilledOrderDetailMatches(receipt: Mapping[str, object]) -> bool:
    """Detect execution evidence inconsistent with an acknowledgement for zero filled lots."""

    return receipt.get("stages", []) == [] and not any(field in receipt for field in ("executions", "trades", "orderTrades"))


def _Rejected(receipt: object, request: Mapping[str, object]) -> bool:
    """Require a matching, zero-effect order refusal. A generic error envelope is inconclusive."""

    if not isinstance(receipt, dict) or receipt.get("executionReportStatus") != "EXECUTION_REPORT_STATUS_REJECTED":
        return False

    identifier = receipt.get("orderId")

    if (
        not isinstance(identifier, str) or not identifier or identifier.strip() != identifier
        or "error" in receipt or "code" in receipt or "stopOrderId" in receipt
        or receipt.get("stages", []) != []
        or str(receipt.get("lotsExecuted", "0")) != "0"
        or str(receipt.get("lotsRequested", request["quantity"])) != request["quantity"]
        or not _UnfilledOrderDetailMatches(receipt)
    ):
        return False

    identity = {
        "orderRequestId": request["orderId"], "accountId": request["accountId"], "brokerAccountId": request["accountId"],
        "figi": request.get("figi", request["instrumentId"]), "direction": request["direction"], "orderType": request["orderType"],
    }

    return all(receipt.get(key, expected) == expected for key, expected in identity.items())


class WriteEvidence:
    """Keep a separate outcome for each mutation during one sequential classic CLI invocation."""

    def __init__(self) -> None:
        """Start without any dispatched operation or account data."""

        self.steps: list[ExitCode] = []
        self.preflight_notice = ""

    def Begin(self) -> None:
        """Treat every outbound mutation as unresolved until the receipt is checked."""

        self.steps.append(ExitCode.CONNECTOR_WRITE_UNRESOLVED)

    def DefiniteFailure(self, error: TransportError | TimeoutError) -> None:
        """Record proof that the current mutation failed without affecting any earlier outcome."""

        if self.steps and self.steps[-1] == ExitCode.CONNECTOR_WRITE_UNRESOLVED:
            self.steps[-1] = Failure(error)

    def Order(self, accepted: bool, receipt: object, request: Mapping[str, object]) -> None:
        """Keep mismatched rejections, lost replies and invalid receipts unresolved."""

        if accepted:
            self.steps[-1] = ExitCode.OK

        elif request.get("orderType") is not None and _Rejected(receipt, request):
            self.steps[-1] = ExitCode.BROKER_REJECTED

    def Cancelled(self) -> None:
        """Record a validated cancellation timestamp."""

        self.steps[-1] = ExitCode.OK

    def MissingTarget(self) -> None:
        """The requested order or position could not be closed in the current context."""

        self.steps.append(ExitCode.PLATFORM_CONTEXT_INVALID)

    def IncompleteSequence(self) -> None:
        """Record a partially filled close or a remaining close skipped after a confirmed write."""

        if self.steps and self.steps[-1] == ExitCode.OK:
            self.steps.append(ExitCode.CONNECTOR_PARTIAL)

    def IncompleteProtection(self) -> None:
        """A protection request could cover only the confirmed portion of an entry."""

        self.steps.append(ExitCode.CONNECTOR_PARTIAL)

    def Describe(self) -> str:
        """Show confirmed and failed steps in dispatch order without naming an account or order."""

        statuses = ", ".join(status.name for status in self.steps)

        return f"Ordered results [{statuses}]."

    def Result(self, failure: ExitCode = ExitCode.OK) -> ExitCode:
        """Preserve confirmed writes across a separate report or logging failure."""

        if failure is ExitCode.PLATFORM_IO_ERROR and all(code == ExitCode.OK for code in self.steps):
            return failure

        return Summarize(self.steps if failure == ExitCode.OK else [*self.steps, failure])


COMMAND_WRITES: ContextVar[WriteEvidence | None] = ContextVar("command_writes", default=None)
# The classic client loads its catalogue on worker threads during construction.
# Snapshot the command scope on that client before the first worker starts.
STARTING_CLIENT: ContextVar[WriteEvidence | None] = ContextVar("starting_cli_client", default=None)
