"""Owner-only T-Invest read check. Never load credentials from arguments, files or the environment."""

import getpass
import http.client
import json
import math
import os
import re
import runpy
import ssl
import subprocess
import sys
import sysconfig
import warnings
from collections.abc import Callable, Mapping
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from functools import partial
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Literal

ROOT = Path(__file__).resolve().parents[1]
HOST = "invest-public-api.tbank.ru"
ENDPOINT = f"https://{HOST}/rest"
PREFIX = "/tinkoff.public.invest.api.contract.v1."
ACCOUNTS = "UsersService/GetAccounts"
PORTFOLIO = "OperationsService/GetPortfolio"
POSITIONS = "OperationsService/GetPositions"
CA = "certs/russian-trusted-root-ca.pem"
OVERVIEW = Path("connectors/tinvest/overview.py")
UNSAFE_ENV = ("CI", "GITHUB_ACTIONS", "SSLKEYLOGFILE", "SSL_CERT_FILE", "SSL_CERT_DIR", "PYTHONHTTPSVERIFY")
type Payload = dict[str, Any]
type Read = Callable[[str, dict[str, str]], Payload]
type Holdings = dict[tuple[str, str], tuple[Decimal, Decimal]]
type CheckResult = bool | Literal["below_minor_unit"]


class _HoldingsMismatch(Exception):
    """The projected positions cannot confirm the owner's independent reference."""


def _Reviewed(sha: str) -> bool:
    """Bind the runner to a reviewed commit already present on a fetched integration branch."""

    def Git(*args: str) -> str:
        """Use only the owner's checkout, without fetching or printing private paths."""

        return subprocess.run(
            ["git", "-C", str(ROOT), *args], check=True, capture_output=True, timeout=15,
        ).stdout.decode().strip()

    if not re.fullmatch("[0-9a-f]{40}", sha) or Git("rev-parse", "HEAD") != sha:
        return False

    branches = Git("branch", "--remotes", "--contains", sha, "--format=%(refname:short)").splitlines()

    if not {"origin/develop", "origin/master"}.intersection(branches):
        return False

    files = ("tests/live_readonly.py", "tests/contracts/access.py", "tksbrokerapi")
    Git("ls-files", "--error-unmatch", "--", *files)

    return not Git("status", "--porcelain", "--untracked-files=all", "--", *files)


def _Installed() -> Path:
    """Compare the SDK source and CA in site-packages with the reviewed tree, allowing Windows EOLs."""

    package = Path(sysconfig.get_path("purelib")) / "tksbrokerapi"
    source = ROOT / "tksbrokerapi"
    spec = find_spec("tksbrokerapi")

    if spec is None or not spec.origin or Path(spec.origin).resolve() != package / "__init__.py":
        raise ValueError("Unexpected SDK origin")

    paths = {path.relative_to(source) for path in source.rglob("*.py")}

    if OVERVIEW not in paths or paths != {
        path.relative_to(package) for path in package.rglob("*.py")
    }:
        raise ValueError("Missing or unexpected SDK modules")

    for path in paths | {Path(CA)}:
        if (source / path).read_text(encoding="utf-8") != (package / path).read_text(encoding="utf-8"):
            raise ValueError("SDK revision mismatch")

    import_module("tksbrokerapi.connectors.tinvest.overview")

    return package / CA


def _Hidden(prompt: str) -> str:
    """Abort if the terminal cannot suppress echo. Never retry with visible input."""

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass(prompt)

    if not value or not value.isascii() or not value.isprintable() or " " in value:
        raise ValueError("Invalid input")

    return value


def _Reference(value: str) -> Holdings:
    """Parse one short, hidden line with exact quantities and no implicit zeros."""

    if len(value) > 2048:
        raise ValueError("Reference too long")

    result: Holdings = {}

    for entry in value.split(","):
        kind, identifier, units, reserved = entry.split(":")
        key = kind, identifier
        pattern = r"(?:0|[1-9][0-9]{0,18})"

        if kind == "CASH" and re.fullmatch("[A-Z]{3}", identifier):
            pattern += r"(?:\.[0-9]{1,9})?"

        elif kind != "FIGI" or not re.fullmatch("[A-Z0-9]{12}", identifier):
            raise ValueError("Unsupported identity")

        if key in result or not all(re.fullmatch(pattern, amount) for amount in (units, reserved)):
            raise ValueError("Ambiguous quantity or identity")

        quantity, blocked = Decimal(units), Decimal(reserved)

        if quantity >= 2**63 or blocked > quantity:
            raise ValueError("Quantity or reservation out of range")

        result[key] = quantity, blocked

    return result


def _Matches(
    expected: Holdings, positions: tuple[Payload, ...], portfolio: Payload, custody: Payload,
) -> bool:
    """Compare every projected row once, refusing pooled balances or duplicate identities."""

    for field in ("money", "blocked"):
        codes = [item["currency"].upper() for item in custody[field]]

        if len(set(codes)) != len(codes):
            return False

    figis = [row["figi"] for row in portfolio["positions"] if row.get("figi")]

    if len(set(figis)) != len(figis) or len({row["instrument_id"] for row in positions}) != len(positions):
        return False

    remaining = expected.copy()

    for index, row in enumerate(positions):
        if row["asset"] == "cash":
            key = "CASH", row["currency"]

        else:
            # The SDK prefers a UID. Bind the independent FIGI to the same original holding.
            raw = portfolio["positions"][index]
            figi = raw.get("figi")
            instrument = raw.get("uid") or raw.get("instrumentUid") or figi

            if row["instrument_id"] != instrument or row["source_id"] != (raw.get("positionUid") or instrument):
                return False

            key = "FIGI", figi

        amounts = row["quantity"], row["reserved_units"]

        if not all(isinstance(value, Decimal) for value in amounts) or remaining.pop(key, None) != amounts:
            return False

    return not remaining and bool(positions)


def _Unique(fields: list[tuple[str, Any]]) -> Payload:
    """Reject duplicate wire fields before access scope or balances can be overwritten."""

    result = dict(fields)

    if len(result) != len(fields):
        raise ValueError("Ambiguous response")

    return result


def _Finite(value: str) -> float:
    """Reject infinities or invalid number literals without echoing the original value."""

    result = float(value)

    if not math.isfinite(result):
        raise ValueError("Non-finite number")

    return result


def _ReadOnly(account: str, token: str, ca: Path) -> Read:
    """Allow one ordered sequence on one fixed HTTPS origin. No redirects, retries or broker writes."""

    context = ssl.create_default_context()
    context.load_verify_locations(cafile=str(ca))
    expected = iter((
        (ACCOUNTS, {"status": "ACCOUNT_STATUS_ALL"}),
        (PORTFOLIO, {"accountId": account}),
        (POSITIONS, {"accountId": account}),
    ))

    def ReadOnce(route: str, body: dict[str, str]) -> Payload:
        """Send an approved request and return a bounded JSON object without response diagnostics."""

        if next(expected, None) != (route, body):
            raise ValueError("Unexpected read")

        connection = http.client.HTTPSConnection(HOST, timeout=15, context=context)

        try:
            connection.request(
                "POST", "/rest" + PREFIX + route, body=json.dumps(body).encode(),
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            )
            response = connection.getresponse()

            if response.status != 200 or response.getheader("Content-Range") is not None:
                raise ValueError("Unexpected status")

            limit = 16 * 1024 * 1024
            raw = response.read(limit + 1)

            if len(raw) > limit or response.length not in (0, None):
                raise ValueError("Oversized or incomplete response")

            payload = json.loads(raw, object_pairs_hook=_Unique, parse_constant=_Finite, parse_float=_Finite)

            if not isinstance(payload, dict):
                raise TypeError("Invalid response")

            return payload

        finally:
            connection.close()

    return ReadOnce


def _Audit(account: str, read: Read, check: Callable[[str, Payload, Payload], CheckResult]) -> str:
    """Use the same account and portfolio gates as the separate manual-job rehearsal."""

    policy = runpy.run_path(str(ROOT / "tests/contracts/access.py"))
    accounts = read(ACCOUNTS, {"status": "ACCOUNT_STATUS_ALL"})
    result = policy["CheckAccounts"](accounts, account)

    if result != "PASS":
        return str(result)

    portfolio = read(PORTFOLIO, {"accountId": account})
    result = policy["CheckPortfolio"](portfolio, account)

    if result != "PASS":
        return str(result)

    total = portfolio.get("totalAmountPortfolio")

    if not portfolio["positions"] or not isinstance(total, dict) or total.get("currency") not in ("rub", "RUB"):
        return "FAIL_PORTFOLIO"

    units, nano = total.get("units"), total.get("nano")

    if (
        not re.fullmatch("[0-9]{1,19}", str(units)) or int(str(units)) >= 2**63
        or type(nano) is not int or not 0 <= nano < 10**9 or not (int(str(units)) or nano)
    ):
        return "FAIL_PORTFOLIO"

    custody = read(POSITIONS, {"accountId": account})

    if not policy["CheckCustody"](custody, account):
        return "FAIL_CUSTODY"

    try:
        checked = check(account, portfolio, custody)

        if checked == "below_minor_unit":
            return "PASS_BELOW_MINOR_UNIT"

        return "PASS" if checked is True else "FAIL_OVERVIEW"

    except (ArithmeticError, KeyError, TypeError, ValueError):
        return "FAIL_OVERVIEW"


def _Covered(positions: tuple[Payload, ...], custody: Payload) -> bool:
    """Require one observed reservation per holding and account for every nonzero custody row."""

    def Active(row: Payload) -> bool:
        """Only explicit zero units and zero reservations can be ignored."""

        return any(type(row.get(key)) not in (int, str) or row[key] not in (0, "0") for key in ("balance", "blocked"))

    if any(Active(row) for key in ("futures", "options") for row in custody.get(key, [])):
        return False

    # The bridge sets reserved_units only after an unambiguous identity and quantity match.
    if any(not row["currency"] or row["reserved_units"] is None for row in positions):
        return False

    held = sum(1 for row in positions if row["asset"] != "cash" and (row["quantity"] or row["reserved_units"]))

    return held == sum(Active(row) for row in custody.get("securities", []))


def _Overview(account: str, portfolio: Payload, custody: Payload, *, expected: Holdings | None = None) -> CheckResult:
    """Reconcile the installed SDK projection with the captured reads, without another network call."""

    from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
    from tksbrokerapi.overview import QueryOverview
    from tksbrokerapi.projections import Projection

    replies = {ENDPOINT + PREFIX + PORTFOLIO: portfolio, ENDPOINT + PREFIX + POSITIONS: custody}

    class Captured:
        """Expose two one-use observations, with no credential or network transport."""

        def Post(self, url: str, body: Mapping[str, str]) -> Payload:
            """Only the account authorized by the owner may be projected."""

            if body != {"accountId": account}:
                raise ValueError("Unexpected account")

            return replies.pop(url)

        def Close(self) -> None:
            """No external resources are owned by the replay."""

    config = SessionConfig(AccountRef("t-invest", Environment.LIVE, account), ENDPOINT)
    bridge = import_module("tksbrokerapi.connectors.tinvest.overview")
    snapshot = bridge.ReadTInvestOverviewSnapshot(config, lambda _: Captured())
    report: Mapping[str, Any] = QueryOverview(snapshot.data, Projection).data

    totals = report["totals"]
    # ADR 0015 keeps valuation coverage separate from exact NAV equality.
    complete = (
        not replies and totals["data_complete"] is True and totals["nav"] > 0
        and totals["nav_reconciliation"] in ("exact", "below_minor_unit")
        and len(report["positions"]) >= len(portfolio["positions"])
        and all(row["source_id"] == "GetPositions:rub" for row in report["positions"][len(portfolio["positions"]):])
        and report["account"] == {"provider": "t-invest", "environment": "live", "account_id": account}
        and report["conflict"] == "unverified_revision"
        and not report.get("unallocated_cash_reservations") and not report.get("unallocated_cash_balances")
        and _Covered(report["positions"], custody)
    )

    if not complete:
        return False

    if expected is not None and not _Matches(expected, report["positions"], portfolio, custody):
        raise _HoldingsMismatch

    if totals["nav_reconciliation"] == "below_minor_unit":
        return "below_minor_unit"

    return totals["complete"] is True


def _Rehearse() -> str:
    """Check account scope and rehearse a split cash reservation with the installed bridge."""

    approved = {"id": "fixture", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}
    amount = {"currency": "rub", "units": "5000", "nano": 0}
    available = dict(amount, units="4150", nano=775600000)
    reserve = dict(amount, units="849", nano=224400000)
    cash = {"figi": "RUB000UTSTOM", "instrumentType": "currency", "quantity": amount}
    replies: dict[str, Payload] = {
        ACCOUNTS: {"accounts": [approved]},
        PORTFOLIO: {"accountId": "fixture", "positions": [cash], "totalAmountPortfolio": amount},
        POSITIONS: {"money": [available], "blocked": [reserve], "limitsLoadingInProgress": False},
    }

    def Replay(route: str, body: dict[str, str]) -> Payload:
        """Check exact request scope against synthetic data before returning a response."""

        if body != ({"status": "ACCOUNT_STATUS_ALL"} if route == ACCOUNTS else {"accountId": "fixture"}):
            raise ValueError("Wrong scope")

        return replies.pop(route)

    def ScopeOnly(account: str, portfolio: Payload, custody: Payload) -> bool:
        """Confirm the synthetic inputs reached the check intact without claiming SDK coverage."""

        return (
            account == "fixture" and portfolio["positions"] == [cash]
            and custody["money"] == [available] and custody["blocked"] == [reserve]
        )

    installed = (Path(sysconfig.get_path("purelib")) / "tksbrokerapi" / OVERVIEW).is_file()
    check = partial(_Overview, expected=_Reference("CASH:RUB:5000:849.2244")) if installed else ScopeOnly

    try:
        result = _Audit("fixture", Replay, check)

    except _HoldingsMismatch:
        return "FAIL_DRY_RUN"

    if result != "PASS" or replies:
        return "FAIL_DRY_RUN"

    return "PASS_DRY_RUN_OVERVIEW" if installed else "PASS_DRY_RUN_SCOPE"


def Main(args: list[str]) -> str:
    """Refuse automation and untrusted inputs before reading any owner credential."""

    failure = "FAIL_PREFLIGHT"

    try:
        if args == ["--dry-run"]:
            return _Rehearse()

        compare = len(args) == 3 and args[2] == "--compare-holdings"

        if (
            (len(args) != 2 and not compare) or args[0] != "--live-read-only"
            or not sys.flags.isolated or not sys.flags.dont_write_bytecode
            or any(key in os.environ for key in UNSAFE_ENV)
            or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
        ):
            return "FAIL_OPT_IN"

        failure = "FAIL_REVISION"

        if not _Reviewed(args[1]):
            return "FAIL_REVISION"

        failure = "FAIL_SDK"
        ca = _Installed()
        failure = "FAIL_INPUT"
        account = _Hidden("Approved account ID: ")
        check = _Overview

        if compare:
            reference = _Reference(_Hidden("Independent holdings (kind:id:total:reserved,...): "))
            check = partial(_Overview, expected=reference)

        token = _Hidden("Dedicated read-only token: ")
        failure = "FAIL_READ"

        with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
            result = _Audit(account, _ReadOnly(account, token, ca), check)

        if result == "PASS_BELOW_MINOR_UNIT":
            return "PASS_READ_ONLY_HOLDINGS_BELOW_MINOR_UNIT" if compare else "PASS_READ_ONLY_OVERVIEW_BELOW_MINOR_UNIT"

        if result != "PASS":
            return result

        return "PASS_READ_ONLY_HOLDINGS" if compare else "PASS_READ_ONLY_OVERVIEW"

    except _HoldingsMismatch:
        return "FAIL_HOLDINGS"

    except (Exception, KeyboardInterrupt, SystemExit):  # noqa: BLE001 - prevent private diagnostics
        return failure


if __name__ == "__main__":
    outcome = Main(sys.argv[1:])
    print(outcome)
    passed = {
        "PASS_DRY_RUN_SCOPE", "PASS_DRY_RUN_OVERVIEW", "PASS_READ_ONLY_OVERVIEW", "PASS_READ_ONLY_HOLDINGS",
        "PASS_READ_ONLY_OVERVIEW_BELOW_MINOR_UNIT", "PASS_READ_ONLY_HOLDINGS_BELOW_MINOR_UNIT",
    }
    sys.exit(0 if outcome in passed else 1)
