"""Verify the documented command boundary without external systems or user credentials."""

import json
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi._cli_status import ExitCode, Failure, Report, Summarize, WriteEvidence
from tksbrokerapi.transport_errors import TransportError, TransportErrorKind

_Invoke: Callable[..., int] = broker.Main


def test_AssignmentsAndPartitions(capsys: pytest.CaptureFixture[str]) -> None:
    """Preserve both range boundaries independently of the currently assigned slots."""

    assert {int(code) for code in ExitCode} == {
        0, 1, 2, 5, 6, 8, 9, 10, 60, 61, 63, 64, 65, 67, 68, 69, 70, 71,
    }, "Review new exit codes and document the migration"
    assert len(ExitCode.__members__) == len(ExitCode), "Exit code aliases are ambiguous"
    assert (ExitCode(0).name, ExitCode(1).name, ExitCode(60).name) == ("OK", "PLATFORM_ERROR", "CONNECTOR_ERROR")

    for number in (3, 4, 59, 119, 120, 124, 125, 126, 127, 130, 255):
        with pytest.raises(ValueError):
            ExitCode(number)

    for code in ExitCode:
        assert Report(code) == int(code)
        streams = capsys.readouterr()
        assert not streams.out, "Exit diagnostics reached the requested output"

        if code is ExitCode.OK:
            assert not streams.err, "Success must remain silent"

        else:
            assert code.name.startswith("PLATFORM_" if code < 60 else ("CONNECTOR_", "BROKER_"))
            assert streams.err.startswith(f"{int(code)} {code.name} ") and len(streams.err.splitlines()) == 1


@pytest.mark.parametrize("language", ["", "ru"])
def test_ExitCodeReference(language: str) -> None:
    """Compare every number and name in each guide with the installed command catalogue."""

    root = Path(__file__).resolve().parents[1]
    # The standalone package gate stages only the references under tests, without the source docs tree.
    directory = root / "docs" if (root / "docs").is_dir() else root / "tests" / "docs"
    reference = directory / language / "exit-codes.md"
    rows = [line.split("|")[1:-1] for line in reference.read_text(encoding="utf-8").splitlines() if line.startswith("| ")]
    assert len(rows) == len(ExitCode) + 2, "Unexpected reference table size"

    for code, row in zip(ExitCode, rows[2:], strict=True):
        assert len(row) == 7 and all(field.strip() for field in row), "Missing source, example, action or retry policy"
        assert row[0].strip() == str(int(code)) and row[1].strip() == f"`{code.name}`", "Published status disagrees with CLI"


@pytest.mark.parametrize(("kind", "status", "code"), [
    (TransportErrorKind.AUTHENTICATION, 401, 65),
    (TransportErrorKind.AUTHORIZATION, 403, 65),
    (TransportErrorKind.INVALID_PAYLOAD, 200, 68),
    (TransportErrorKind.NETWORK, None, 61),
    (TransportErrorKind.RATE_LIMIT, 429, 69),
    (TransportErrorKind.SERVER, 503, 71),
    (TransportErrorKind.SERVER, 500, 60),
    (TransportErrorKind.EXCLUDED, None, 6),
])
def test_ProviderIndependentFailures(
    kind: TransportErrorKind, status: int | None, code: int, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Never infer a business rejection from a generic HTTP failure or print private metadata."""

    for operation in ("provider-A/private-input", "provider-B/private-input"):
        client = Mock(side_effect=TransportError(kind, status_code=status, operation=operation))
        monkeypatch.setattr(broker, "TinkoffBrokerServer", client)
        result = _Invoke(account=True)
        client.assert_called_once()
        captured = capsys.readouterr()
        assert type(result) is int and result == code
        assert captured.err.startswith(f"{code} {ExitCode(code).name} ")
        assert not captured.out and "private-input" not in captured.err


@pytest.mark.parametrize(("steps", "expected"), [
    ([0, 6], 10), ([0, 63], 70), ([6, 0, 63], 70), ([63, 63], 63), ([0, 64, 9], 64), ([0, 70, 64], 64),
])
def test_MixedOutcomes(steps: list[int], expected: int) -> None:
    """Keep local and external partial results distinct. Unknown effects always win."""

    assert Summarize([ExitCode(step) for step in steps]) == expected


def test_ExportAfterMutation() -> None:
    """Only a confirmed write can report a subsequent output failure as the primary problem."""

    evidence = WriteEvidence()
    evidence.Begin()
    assert evidence.Result(ExitCode.PLATFORM_IO_ERROR) == 64
    evidence.Cancelled()
    assert evidence.Result(ExitCode.PLATFORM_IO_ERROR) == 9
    evidence.MissingTarget()
    assert evidence.Result() == 10


def test_UnexpectedFailure(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Preserve the application boundary and never forward an arbitrary exception to stderr."""

    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(side_effect=RuntimeError("private-input")))
    assert _Invoke(account=True) == 1
    captured = capsys.readouterr()
    assert not captured.out and "private-input" not in captured.err and "Traceback" not in captured.err
    assert Failure(ConnectionError()) == 61


def test_CliReadTimeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Run a real read with a synthetic timeout below the HTTP client."""

    monkeypatch.chdir(tmp_path)
    (tmp_path / "dump.sandbox.json").write_text('{"Shares":{"DEMO":{}}}', encoding="utf-8")
    send = Mock(side_effect=requests.Timeout("private-input"))
    monkeypatch.setattr(requests.Session, "send", send)
    assert _Invoke(sandbox=True, token="fixture", overview=True, environ={}) == 67
    send.assert_called_once()
    captured = capsys.readouterr()
    assert "67 CONNECTOR_TIMEOUT" in captured.err and "private-input" not in captured.err


@pytest.mark.parametrize(("event", "expected"), [
    ("authentication", 65), ("permission", 65), ("rate-limit", 69), ("empty-denial", 65), ("connect-timeout", 67),
    ("read-timeout", 64), ("broken-connection", 64), ("unavailable", 64), ("generic-refusal", 64),
    ("interrupted-refusal", 64), ("contradictory-refusal", 64), ("malformed-refusal", 64), ("timeout-after-headers", 64),
    ("partial-denial", 64), ("duplicate-denial", 64), ("nested-receipt", 64), ("stage-denial", 64),
    ("rejected-empty-stages", 63), ("rejected-with-fill", 64), ("rejected-invalid-stages", 64),
])
def test_ClassicPostOrderFailureEvidence(
    event: str, expected: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capfd: pytest.CaptureFixture[str],
) -> None:
    """Use a real CLI request and separate pre-dispatch failure and explicit denial from uncertainty."""

    monkeypatch.chdir(tmp_path)
    catalogue = {kind: {} for kind in broker.TKS_INSTRUMENTS}
    catalogue["Shares"]["DEMO"] = {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": 1, "currency": "rub"}
    (tmp_path / "dump.sandbox.json").write_text(json.dumps(catalogue), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "--sandbox", "--token", "private-token", "--account-id", "private-account",
        "--ticker", "DEMO", "--buy", "2",
    ])
    calls = []

    def Send(adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **kwargs: object) -> requests.Response:
        """Provide market data and then exactly one transport event for the prepared mutation."""

        assert request.method == "POST" and request.url.startswith(broker.TKS_SANDBOX_REST_URL + "/")
        assert request.headers["Authorization"] == "Bearer private-token", "The provider scope changed"
        operation = request.url.rsplit("/", 1)[-1]
        calls.append(operation)
        payload = json.loads(request.body)
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        response.status_code = 200
        response._content_consumed = True

        if operation == "GetOrderBook":
            assert payload == {"depth": 1, "instrumentId": "TEST-FIGI"}
            response._content = b'{"asks":[],"bids":[],"lastPrice":{"units":"125","nano":0}}'

            return response

        assert operation == "PostOrder" and calls == ["GetOrderBook", "PostOrder"], "Unexpected mutation or replay"
        assert payload["accountId"] == "private-account" and payload["instrumentId"] == "TEST-FIGI"
        assert payload["direction"] == "ORDER_DIRECTION_BUY" and payload["quantity"] == "2"

        if event == "connect-timeout":
            raise requests.ConnectTimeout("private-input")

        if event == "read-timeout":
            raise requests.ReadTimeout("private-input")

        if event == "broken-connection":
            raise requests.ConnectionError("private-input")

        if event.startswith("rejected-"):
            stages = {"rejected-empty-stages": [], "rejected-with-fill": [{"tradeId": "private-fill", "quantity": "1"}],
                      "rejected-invalid-stages": None}
            response._content = json.dumps({
                "orderId": "private-order", "orderRequestId": payload["orderId"],
                "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "lotsExecuted": "0",
                "stages": stages[event],
            }).encode("utf-8")

            return response

        response.status_code = {
            "authentication": 401, "permission": 403, "rate-limit": 429, "empty-denial": 401, "unavailable": 503,
            "generic-refusal": 400, "interrupted-refusal": 403, "contradictory-refusal": 429, "malformed-refusal": 403,
            "timeout-after-headers": 200, "partial-denial": 403, "duplicate-denial": 401, "nested-receipt": 429, "stage-denial": 403,
        }[event]
        response._content = {
            "duplicate-denial": b'{"code":7,"code":8}', "nested-receipt": b'{"details":{"orderId":"private-order"}}',
            "stage-denial": b'{"stages":[{"tradeId":"private-fill"}]}',
            "empty-denial": b"", "malformed-refusal": b'{"orderId":"private-order"',
            "contradictory-refusal": b'{"orderId":"private-order","executionReportStatus":"EXECUTION_REPORT_STATUS_NEW"}',
        }.get(event, b'{"message":"private-input"}')

        if event == "partial-denial":
            response.headers["Content-Range"] = "bytes 0-26/57"

        if response.status_code == 429:
            response.headers["Retry-After"] = "1"

        if event == "interrupted-refusal":
            raise requests.exceptions.ChunkedEncodingError("private-input", response=response)

        if event == "timeout-after-headers":
            raise requests.ConnectTimeout("private-input", response=response)

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

    with pytest.raises(SystemExit) as result:
        _Invoke()

    assert calls == ["GetOrderBook", "PostOrder"], "The command did not make exactly one synthetic write attempt"
    assert result.value.code == expected, "The CLI misclassified the evidence of a write's effects"
    captured = capfd.readouterr()
    assert not captured.out and captured.err.startswith(f"{expected} {ExitCode(expected).name} ")
    assert "private-" not in captured.err and "Traceback" not in captured.err, "Private transport details escaped"


@pytest.mark.parametrize("args", [
    ["--unknown", "private-input"], ["--depth", "private-input"], ["--token", "private-input", "--buy", "0"],
    ["overview", "--unknown", "private-input"], [], ["--sandbox"], ["--close-trade"],
    ["--buy"], ["--history"], ["--price", "--ticker", "private-input", "--depth", "0"],
])
def test_NoInputEcho(
    args: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject arbitrary CLI values once and before client construction."""

    client = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", client)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *args])

    with pytest.raises(SystemExit) as result:
        _Invoke()

    client.assert_not_called()
    streams = capsys.readouterr()
    assert result.value.code == 2 and "2 PLATFORM_USAGE" in streams.err
    assert not streams.out and "private-input" not in streams.err


@pytest.mark.parametrize("account", [None, "", " private-input "])
@pytest.mark.parametrize("with_log", [False, True])
def test_WriteNeedsConfiguredAccount(
    account: str | None, with_log: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Reject an absent or invalid account before discovering accounts or creating an order."""

    client = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", client)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture")
    selector = [] if account is None else ["--account-id", account]
    logging = ["--log-file", str(tmp_path / "command.log")] if with_log else []
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--ticker", "DEMO", "--buy", *selector, *logging])

    with pytest.raises(SystemExit) as result:
        _Invoke()

    assert result.value.code == 6, "A write without a valid explicit account escaped local validation"
    client.assert_not_called()
    streams = capsys.readouterr()
    assert not streams.out and streams.err.startswith("6 PLATFORM_CONTEXT_INVALID ")
    assert "private-input" not in streams.err, "The diagnostic exposed an account selector"


def test_DisabledMarginResponse(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A disabled margin service remains an expected empty result on a read-only command."""

    monkeypatch.chdir(tmp_path)
    (tmp_path / "dump.sandbox.json").write_text('{"Shares":{"DEMO":{}}}', encoding="utf-8")
    client = broker.TinkoffBrokerServer(token="fixture", sandbox=True, accountId="demo")
    client._cli_writes = WriteEvidence()
    response = requests.Response()
    response.status_code = 400
    response._content = b'{"code":3,"description":"30051"}'
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", send)
    assert client.RequestMarginStatus() == {}, "A disabled service became a CLI failure"
    send.assert_called_once()
