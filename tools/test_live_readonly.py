"""Rehearse the owner-only runner without an SDK, broker connection, user input or secrets."""

import getpass
import json
import runpy
import warnings
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tests/live_readonly.py"
SHA = "a" * 40
ACCOUNT = "synthetic-private-account"
TOKEN = "fixture-secret"
ARGS = ["--live-read-only", SHA]
TOTAL = {"currency": "rub", "units": "10", "nano": 0}
HOLDING = {"figi": "RUB000UTSTOM", "instrumentType": "currency", "quantity": TOTAL}


@pytest.fixture
def runner(monkeypatch, tmp_path):
    """Provide an isolated terminal with synthetic user input and no real network path."""

    monkeypatch.chdir(tmp_path)
    scope = runpy.run_path(str(SCRIPT))["Main"].__globals__
    terminal = Mock(isatty=lambda: True)
    flags = SimpleNamespace(isolated=True, dont_write_bytecode=True)
    scope.update(
        sys=SimpleNamespace(stdin=terminal, stdout=terminal, stderr=terminal, flags=flags),
        os=SimpleNamespace(environ={}, devnull=scope["os"].devnull),
        getpass=SimpleNamespace(getpass=Mock(side_effect=[ACCOUNT, TOKEN]), GetPassWarning=getpass.GetPassWarning),
        sysconfig=SimpleNamespace(get_path=lambda _: str(tmp_path)),
        _Reviewed=Mock(return_value=True), _Installed=Mock(return_value=tmp_path / "ca"),
        _Overview=Mock(return_value=True),
    )
    connection = Mock()
    scope["http"] = SimpleNamespace(client=SimpleNamespace(HTTPSConnection=connection))
    scope["ssl"] = Mock()

    def Reply(payload):
        """Return a real JSON body from one synthetic read."""

        return Mock(
            status=200, length=0, getheader=Mock(return_value=None), read=Mock(return_value=json.dumps(payload).encode()),
        )

    account = {"id": ACCOUNT, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}
    connection.return_value.getresponse.side_effect = [
        Reply({"accounts": [account]}),
        Reply({"accountId": ACCOUNT, "positions": [HOLDING], "totalAmountPortfolio": TOTAL}),
        Reply({"limitsLoadingInProgress": False, "money": [], "blocked": []}),
    ]

    return SimpleNamespace(**scope, scope=scope, connection=connection)


def test_RehearsalWithoutSecrets(runner):
    """The standalone dry run cannot use a terminal, credential, Git repository or broker."""

    assert runner.Main(["--dry-run"]) == "PASS_DRY_RUN_SCOPE", "The synthetic fixture did not pass"
    runner.getpass.getpass.assert_not_called()
    runner.connection.assert_not_called()
    runner._Reviewed.assert_not_called()
    runner._Installed.assert_not_called()


@pytest.mark.parametrize("matches", [True, False])
def test_InstalledRehearsalRequiresExactSplitCash(runner, tmp_path, matches):
    """The installed rehearsal sends split cash and requires independent exact holdings."""

    installed = tmp_path / "tksbrokerapi" / runner.OVERVIEW
    installed.parent.mkdir(parents=True)
    installed.touch()

    if not matches:
        runner._Overview.side_effect = runner._HoldingsMismatch

    assert runner.Main(["--dry-run"]) == ("PASS_DRY_RUN_OVERVIEW" if matches else "FAIL_DRY_RUN")
    runner._Overview.assert_called_once()
    account, portfolio, custody = runner._Overview.call_args.args
    assert account == portfolio["accountId"] == "fixture"
    assert portfolio["totalAmountPortfolio"] == {"currency": "rub", "units": "5000", "nano": 0}
    assert custody["money"] == [{"currency": "rub", "units": "4150", "nano": 775600000}]
    assert custody["blocked"] == [{"currency": "rub", "units": "849", "nano": 224400000}]
    assert runner._Overview.call_args.kwargs == {"expected": {("CASH", "RUB"): (Decimal(5000), Decimal("849.2244"))}}
    runner.getpass.getpass.assert_not_called()
    runner.connection.assert_not_called()


@pytest.mark.parametrize("change", [
    "missing", "extra", "tty", "CI", "GITHUB_ACTIONS", "SSLKEYLOGFILE", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "PYTHONHTTPSVERIFY", "isolated", "dont_write_bytecode", "revision", "sdk",
])
def test_RefuseUnsafeLaunch(runner, change):
    """Reject automation, unsafe input, unreviewed code and SDK mismatch before prompting."""

    args = ARGS.copy()

    if change == "missing":
        args.clear()

    elif change == "extra":
        args.append("unexpected")

    elif change == "tty":
        runner.sys.stdin = Mock(isatty=lambda: False)

    elif change == "revision":
        runner._Reviewed.return_value = False

    elif change == "sdk":
        runner._Installed.side_effect = RuntimeError(TOKEN)

    elif change in ("isolated", "dont_write_bytecode"):
        setattr(runner.sys.flags, change, False)

    else:
        runner.os.environ[change] = "1"

    assert runner.Main(args).startswith("FAIL_"), "Unsafe launch accepted"
    runner.getpass.getpass.assert_not_called()
    runner.connection.assert_not_called()


@pytest.mark.parametrize("head, branch, dirty", [(SHA, "origin/master", ""), (SHA, "origin/develop", ""),
                                                ("b" * 40, "origin/develop", ""), (SHA, "origin/feature/example", ""),
                                                (SHA, "origin/develop", "M tests/live_readonly.py")])
def test_ReviewedTree(monkeypatch, head, branch, dirty):
    """Reject modified files, PR-only commits and stale or abbreviated approval."""

    scope = runpy.run_path(str(SCRIPT))["Main"].__globals__
    git = Mock(side_effect=[Mock(stdout=value.encode()) for value in (head, branch, "tracked", dirty)])
    monkeypatch.setitem(scope, "subprocess", SimpleNamespace(run=git))

    assert not scope["_Reviewed"](SHA[:7]), "Short SHA was accepted"
    git.assert_not_called()
    ok = head == SHA and branch in {"origin/master", "origin/develop"} and not dirty
    assert scope["_Reviewed"](SHA) is ok, "The approved checkout did not match the reviewed tree"


def test_NoVisibleInputFallback(runner):
    """Treat the getpass warning as a hard failure, even on an apparent terminal."""

    def Unsafe(*args):
        """Model the warning emitted before falling back to visible input."""

        warnings.warn("cannot conceal input", getpass.GetPassWarning)

        raise AssertionError("A visible read was attempted")

    runner.getpass.getpass.side_effect = Unsafe
    assert runner.Main(ARGS) == "FAIL_INPUT", "Unsafe input fallback was permitted"
    runner.connection.assert_not_called()


@pytest.mark.parametrize("status, raw", [
    (307, b"{}"), (429, b"{}"), (401, b"{}"), (200, b"[]"), (200, b"bad"),
    (200, b'{"a":1,"a":2}'), (200, b'{"n":1e9999}'), (200, b'{"n":NaN}'),
])
def test_NoRetryOrResponseLeak(runner, status, raw, capsys, tmp_path):
    """No HTTP failure, duplicate field or malformed body may trigger another request."""

    client = runner.connection.return_value
    client.getresponse.side_effect = [
        Mock(status=status, length=0, getheader=Mock(return_value=None), read=Mock(return_value=raw)),
    ]
    assert runner.Main(ARGS) == "FAIL_READ", "Invalid response accepted"
    client.request.assert_called_once()
    client.close.assert_called_once()
    runner._Overview.assert_not_called()
    assert capsys.readouterr() == ("", "") and not list(tmp_path.iterdir()), "Private diagnostics escaped"


def test_200PartialInventoryStopsBeforeHoldings(runner):
    """A partial response with one apparently authorized account cannot prove the scope."""

    client = runner.connection.return_value
    partial = next(client.getresponse.side_effect)
    partial.getheader.return_value = "items 0-0/2"
    client.getresponse.side_effect = [partial, *client.getresponse.side_effect]

    assert runner.Main(ARGS) == "FAIL_READ"
    partial.read.assert_not_called()
    client.request.assert_called_once()
    client.close.assert_called_once()
    runner._Overview.assert_not_called()


def test_SuppressPrivateErrors(runner, capsys, tmp_path):
    """Discard broker diagnostics, including exceptions containing the synthetic token."""

    def Reject(*args, **kwargs):
        """Emit a private diagnostic and raise before any response arrives."""

        print(ACCOUNT)

        raise RuntimeError(TOKEN)

    runner.connection.return_value.request.side_effect = Reject
    assert runner.Main(ARGS) == "FAIL_READ", "An exception escaped the read boundary"
    assert capsys.readouterr() == ("", "") and not list(tmp_path.iterdir()), "Private data escaped"


def test_OnlyApprovedReads(runner, capsys, tmp_path):
    """Send exactly three scoped requests, then project the captured data without a transport."""

    assert runner.Main(ARGS) == "PASS_READ_ONLY_OVERVIEW", "The approved sequence failed"
    client = runner.connection.return_value
    assert client.close.call_count == runner.connection.call_count == 3, "Missing connection cleanup"
    assert all(c.args == ("invest-public-api.tbank.ru",) for c in runner.connection.call_args_list), "Wrong destination"
    prefix = "/rest/tinkoff.public.invest.api.contract.v1."
    assert [(c.args, json.loads(c.kwargs["body"])) for c in client.request.call_args_list] == [
        (("POST", prefix + "UsersService/GetAccounts"), {"status": "ACCOUNT_STATUS_ALL"}),
        (("POST", prefix + "OperationsService/GetPortfolio"), {"accountId": ACCOUNT}),
        (("POST", prefix + "OperationsService/GetPositions"), {"accountId": ACCOUNT}),
    ], "Unexpected account, RPC, redirect or retry"
    runner._Overview.assert_called_once()
    assert capsys.readouterr() == ("", "") and not list(tmp_path.iterdir()), "Private data retained"


@pytest.mark.parametrize("problem", [
    "closed", "extra", "trading", "foreign", "no_nav", "empty", "negative", "zero", "boolean", "custody", "loading", "nav",
])
def test_StopBeforeNextRead(runner, problem):
    """Account, portfolio and custody evidence must each pass before proceeding."""

    account = {"id": ACCOUNT, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}
    accounts = [account]
    portfolio = {"accountId": ACCOUNT, "positions": [HOLDING], "totalAmountPortfolio": TOTAL}
    custody = {"limitsLoadingInProgress": False, "money": [], "blocked": []}

    if problem == "closed":
        account["status"] = "ACCOUNT_STATUS_CLOSED"

    elif problem == "extra":
        accounts.append({"id": "other", "status": "ACCOUNT_STATUS_CLOSED"})

    elif problem == "trading":
        account["accessLevel"] = "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"

    elif problem == "foreign":
        portfolio["accountId"] = "other"

    elif problem == "no_nav":
        del portfolio["totalAmountPortfolio"]

    elif problem == "empty":
        portfolio["positions"] = []

    elif problem == "negative":
        portfolio["totalAmountPortfolio"] = dict(TOTAL, units="-1")

    elif problem == "zero":
        portfolio["totalAmountPortfolio"] = dict(TOTAL, units="0")

    elif problem == "boolean":
        portfolio["totalAmountPortfolio"] = dict(TOTAL, nano=True)

    elif problem == "custody":
        custody["money"] = [{"accountId": "other"}]

    elif problem == "loading":
        custody["limitsLoadingInProgress"] = True

    read = Mock(side_effect=[{"accounts": accounts}, portfolio, custody])
    runner._Overview.return_value = False
    result = runner._Audit(ACCOUNT, read, runner._Overview)
    assert result.startswith("FAIL_"), "Incomplete evidence accepted"
    count = 1 if problem in {"closed", "extra", "trading"} else 3 if problem in {"custody", "loading", "nav"} else 2
    assert read.call_args_list == [
        call(runner.ACCOUNTS, {"status": "ACCOUNT_STATUS_ALL"}), call(runner.PORTFOLIO, {"accountId": ACCOUNT}),
        call(runner.POSITIONS, {"accountId": ACCOUNT}),
    ][:count], "An unauthorized follow-up read was attempted"
    assert runner._Overview.call_count == int(problem == "nav"), "Unverified reads reached the SDK"


@pytest.mark.parametrize(("level", "change", "expected", "calls"), [
    ("accounts", {"brokerAccountId": "foreign"}, "FAIL_SCOPE", 1),
    ("account", {"accountId": ACCOUNT, "brokerAccountId": "foreign"}, "FAIL_SCOPE", 1),
    ("accounts", {"nextCursor": "more"}, "FAIL_ACCOUNTS", 1),
    ("portfolio", {"brokerAccountId": "foreign"}, "FAIL_PORTFOLIO", 2),
    ("portfolio", {"nextCursor": "more"}, "FAIL_PORTFOLIO", 2),
    ("portfolio", {"totalAmountPortfolio": dict(TOTAL, error={})}, "FAIL_PORTFOLIO", 2),
    ("position", {"brokerAccountId": None}, "FAIL_PORTFOLIO", 2),
    ("position", {"uid": "first", "instrumentUid": "different"}, "FAIL_PORTFOLIO", 2),
    ("position", {"figi": None, "ticker": "RUB"}, "FAIL_PORTFOLIO", 2),
    ("position", {"instrumentUid": False}, "FAIL_PORTFOLIO", 2),
    ("position", {"positionUid": " padded "}, "FAIL_PORTFOLIO", 2),
    ("position", {"quantity": dict(TOTAL, brokerAccountId="foreign")}, "FAIL_PORTFOLIO", 2),
    ("position", {"currentPrice": dict(TOTAL, code=0)}, "FAIL_PORTFOLIO", 2),
    ("custody", {"nextCursor": "more"}, "FAIL_CUSTODY", 3),
    ("custody", {"brokerAccountId": "foreign"}, "FAIL_CUSTODY", 3),
    ("custody", {"blocked": [dict(TOTAL, brokerAccountId="foreign")]}, "FAIL_CUSTODY", 3),
])
def test_RejectScopeOrContinuationBeforeAnotherRead(runner, level, change, expected, calls):
    """Stop at the first response with contradictory scope, error or a continuation."""

    account = {"id": ACCOUNT, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}
    position = dict(HOLDING)
    accounts = {"accounts": [account]}
    portfolio = {"accountId": ACCOUNT, "positions": [position], "totalAmountPortfolio": TOTAL}
    custody = {"limitsLoadingInProgress": False, "money": [TOTAL], "blocked": []}
    records = {"accounts": accounts, "account": account, "portfolio": portfolio, "position": position, "custody": custody}
    records[level].update(change)
    read = Mock(side_effect=[accounts, portfolio, custody])

    assert runner._Audit(ACCOUNT, read, runner._Overview) == expected, "Invalid evidence produced the wrong diagnostic"
    assert [entry.args[0] for entry in read.call_args_list] == [runner.ACCOUNTS, runner.PORTFOLIO, runner.POSITIONS][:calls]
    runner._Overview.assert_not_called()


@pytest.mark.parametrize("kind", ["securities", "futures", "options"])
@pytest.mark.parametrize("balance, blocked, expected", [("0", "0", True), ("1", "0", False), ("0", "1", False)])
def test_CustodyRequiresCompleteCoverage(runner, kind, balance, blocked, expected):
    """Extra holdings or reservations cannot silently disappear behind matching cash totals."""

    custody = {kind: [{"figi": "unknown", "balance": balance, "blocked": blocked}]}
    rows = ({"asset": "cash", "currency": "RUB", "quantity": 10, "reserved_units": 0},)
    assert runner._Covered(rows, custody) is expected, "The projection lost a nonzero custody row"


@pytest.mark.parametrize("reference", [
    "", "cash:RUB:10:0", "CASH:RUB:10", "CASH:RUB:10:", "CASH:RUB:0:1", "CASH:RUB:1:0,",
    "CASH:RUB:1:0,CASH:RUB:9:0", "CASH:\u0420\u0423\u0411:1:0", "CASH:rub:10:0", "CASH:RUB:1e1:0",
    "CASH:RUB:NaN:0", "CASH:RUB:1:Infinity", "CASH:RUB:1.1234567890:0", "CASH:RUB:10:-0",
    "CASH:RUB:-1:0", "CASH:RUB:10: 0", "CASH:RUB:01:0", "FIGI:SBER:1:0", "FIGI:BBG000000001:1.5:0",
    "FIGI:BBG000000001:2:0.1", "FIGI:BBG000000001:1:0,FIGI:BBG000000001:2:1",
    "CASH:RUB:9223372036854775808:0", "FIGI:BBG000000001:9223372036854775808:0",
    ",".join(f"FIGI:BBG{index:09}:1:0" for index in range(110)),
])
def test_RejectInvalidReferenceBeforeToken(runner, reference, capsys, tmp_path):
    """Refuse ambiguous input before requesting a credential and never echo the reference."""

    runner.getpass.getpass.side_effect = [ACCOUNT, reference, TOKEN]
    assert runner.Main([*ARGS, "--compare-holdings"]) == "FAIL_INPUT", "Unsafe reference accepted"
    assert runner.getpass.getpass.call_count == 2, "A credential was requested too soon"
    runner.connection.assert_not_called()
    assert capsys.readouterr() == ("", "") and not list(tmp_path.iterdir()), "Private input escaped"


@pytest.mark.parametrize("args", [
    ["--compare-holdings"], ["--dry-run", "--compare-holdings"], [*ARGS, "--compare-holdings", "CASH:RUB:1:0"],
    [*ARGS, "--compare-holdings", "--compare-holdings"], [*ARGS, "--compare-holdings=CASH:RUB:1:0"],
])
def test_ComparisonRequiresExplicitOptIn(runner, args):
    """A reference may never travel through process arguments or a standalone comparison."""

    assert runner.Main(args) == "FAIL_OPT_IN", "Unexpected comparison arguments accepted"
    runner.getpass.getpass.assert_not_called()
    runner.connection.assert_not_called()


def test_MaximumReferenceUnits(runner):
    """Keep billionths exact even at the positive wire limit."""

    value = "9223372036854775807.999999999"
    expected = runner._Reference(f"CASH:RUB:{value}:{value}")
    assert expected == {("CASH", "RUB"): (Decimal(value), Decimal(value))}, "Precision lost at the int64 limit"


@pytest.mark.parametrize("reference, change, matches", [
    ("FIGI:BBG000000001:10:2,CASH:RUB:5.000000001:1", "", True),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "", True),
    ("CASH:RUB:5.000000001:1", "", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2,CASH:EUR:0:0", "", False),
    ("CASH:USD:5.000000001:1,FIGI:BBG000000001:10:2", "", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000002:10:2", "", False),
    ("CASH:RUB:5.000000000:1,FIGI:BBG000000001:10:2", "", False),
    ("CASH:RUB:5.000000001:1.000000001,FIGI:BBG000000001:10:2", "", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:1", "", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:9:2", "", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "money", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "blocked", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "instrument", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "source", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "figi", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "alias", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "pool", False),
    ("CASH:RUB:5.000000001:1,FIGI:BBG000000001:10:2", "rounded", False),
])
def test_ExactHoldings(runner, reference, change, matches):
    """Match immutable identities, unit quantities and reservations without rounding or netting."""

    cash = {
        "asset": "cash", "currency": "RUB", "instrument_id": "rub",
        "quantity": Decimal("5.000000001"), "reserved_units": Decimal(1),
    }
    security = {
        "asset": "share", "source_id": "pool", "instrument_id": "uid",
        "quantity": Decimal(10), "reserved_units": Decimal(2),
    }
    raw = {"figi": "BBG000000001", "instrumentUid": "uid", "positionUid": "pool"}
    positions = [security, cash]
    portfolio = {"positions": [raw]}
    custody = {"money": [TOTAL], "blocked": [TOTAL]}

    if change in custody:
        custody[change].append(dict(TOTAL, currency="RUB"))

    elif change == "instrument":
        raw["instrumentUid"] = "other"

    elif change == "source":
        raw["positionUid"] = "other"

    elif change == "figi":
        del raw["figi"]

    elif change == "alias":
        cash["instrument_id"] = "uid"

    elif change == "pool":
        positions.insert(1, dict(security, instrument_id="other", source_id="another"))
        portfolio["positions"].append(dict(raw, instrumentUid="other", positionUid="another"))

    elif change == "rounded":
        security["reserved_units"] = 2.0

    expected = runner._Reference(reference)
    assert runner._Matches(expected, tuple(positions), portfolio, custody) is matches, "Incorrect reference comparison"


@pytest.mark.parametrize("result", ["PASS_READ_ONLY_HOLDINGS", "FAIL_HOLDINGS", "FAIL_OVERVIEW"])
def test_PrivateComparison(runner, result, capsys, tmp_path):
    """Keep the reference local and preserve the original three calls on success or mismatch."""

    reference = "CASH:RUB:10:2"
    runner.getpass.getpass.side_effect = [ACCOUNT, reference, TOKEN]

    if result == "FAIL_HOLDINGS":
        runner._Overview.side_effect = runner._HoldingsMismatch(reference)

    elif result == "FAIL_OVERVIEW":
        runner._Overview.return_value = False

    assert runner.Main([*ARGS, "--compare-holdings"]) == result, "The comparison result was misclassified"
    assert runner.getpass.getpass.call_count == 3, "The reference was not entered before the token"
    assert runner._Overview.call_args.kwargs == {"expected": runner._Reference(reference)}, "Missing reference"
    requests = runner.connection.return_value.request.call_args_list
    assert len(requests) == 3 and reference not in str(requests), "The reference changed the broker request"
    assert capsys.readouterr() == ("", "") and not list(tmp_path.iterdir()), "Private evidence escaped"
