"""Check the account discovery CLI against synthetic account data without a transport."""

import os
import re
import sys
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import UniLogger

_UUID = "00000000-0000-4000-8000-000000000001"
_MIXED = ("7", _UUID, "123456789012")


def _Report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: tuple[str, ...], *, sandbox: bool, name: str = "Demo",
) -> str:
    """Run the actual argument parser, console handler and Markdown writer at a fixed instant."""

    console = StringIO()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--accounts"] + (["--sandbox"] if sandbox else []))
    monkeypatch.setattr(UniLogger.streamHandler, "stream", console)
    client = object.__new__(broker.TinkoffBrokerServer)
    client.server = broker.TKS_SANDBOX_REST_URL if sandbox else broker.TKS_PRODUCTION_REST_URL
    client.userAccountsFile = "accounts.md"
    client.useHTMLReports = name != "Demo"
    client._order_submission_failed = False
    accounts = [
        {
            "id": account_id, "type": "ACCOUNT_TYPE_TINKOFF", "name": name,
            "status": "ACCOUNT_STATUS_OPEN", "openedDate": "2026-03-01T10:15:00Z",
            "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS",
        } for account_id in ids
    ]

    with (
        patch.object(broker, "TinkoffBrokerServer", return_value=client) as factory,
        patch.object(client, "RequestAccounts", return_value={"accounts": accounts}) as request,
        patch.object(broker, "datetime") as clock,
    ):
        clock.now.return_value = datetime(2026, 3, 2, 12, 30, tzinfo=UTC)
        result = pytest.raises(SystemExit, broker.Main)
        assert result.value.code == 0, "account discovery failed"
        assert factory.call_args.kwargs["sandbox"] is sandbox, "CLI changed the selected environment"
        request.assert_called_once_with()

    source = (tmp_path / "accounts.md").read_text(encoding="utf-8")
    assert source in console.getvalue(), "console and Markdown reports differ"

    return source


@pytest.mark.parametrize(("ids", "width"), [
    ((), 12), (("7",), 12), ((_UUID,), 36), (_MIXED, 36), ((_UUID, _UUID + "-extra", "8"), 42),
])
def test_SandboxAccountColumns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: tuple[str, ...], width: int,
) -> None:
    """Every separator must align with the header and the full longest sandbox ID."""

    source = _Report(tmp_path, monkeypatch, ids, sandbox=True)
    rows = [line for line in source.splitlines() if line.startswith("|")]
    assert len(rows) == len(ids) + 2, "unexpected account row count"
    assert rows[0].split("|")[1].strip() == "Account ID", "missing ID heading"
    assert rows[1].split("|")[1] == "-" * (width + 2), "separator length differs from the ID field"
    assert tuple(row.split("|")[1].strip() for row in rows[2:]) == ids, "IDs were truncated or reordered"

    for row in rows:
        positions = [index for index, char in enumerate(row) if char == "|"]
        assert positions == [0, width + 3, width + 31, width + 59, width + 92], "account columns shifted"


def test_LiveAccountReportBytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze the legacy live table even when one synthetic ID exceeds its minimum width."""

    _Report(tmp_path, monkeypatch, _MIXED, sandbox=False)
    expected = (
        "# User accounts\n\n"
        "* **Actual date:** [2026-03-02 12:30:00 UTC]\n\n"
        "| Account ID   | Type                      | Status                    | Name                           |\n"
        "|--------------|---------------------------|---------------------------|--------------------------------|\n"
        "| 7            | Tinkoff brokerage account | Opened and active account | Demo                           |\n"
        "| 00000000-0000-4000-8000-000000000001 | Tinkoff brokerage account | Opened and active account | Demo                           |\n"
        "| 123456789012 | Tinkoff brokerage account | Opened and active account | Demo                           |\n"
    )
    actual = (tmp_path / "accounts.md").read_bytes()
    assert actual == expected.replace("\n", os.linesep).encode("utf-8"), "live account report changed"


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("name", ["Demo | Long", "A|B|C", "A\r\nB | C"])
def test_AccountNameStaysInOneCell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: bool, name: str,
) -> None:
    """Verify visible name and column boundaries in Markdown, console and rendered HTML."""

    source = _Report(tmp_path, monkeypatch, (_UUID if sandbox else "1",), sandbox=sandbox, name=name)
    rows = [line for line in source.splitlines() if line.startswith("|")]
    expected = " ".join(name.splitlines())
    assert len(rows) == 3, "A line break split an account row"
    columns = re.split(r"(?<!\\)\|", rows[-1])
    assert len(columns) == 6, "An account name inserted an extra column"
    assert columns[-2].strip().replace(r"\|", "|") == expected, "Account name changed"
    html = (tmp_path / "accounts.html").read_text(encoding="utf-8")
    assert html.count("<td>") == 4 and f"<td>{expected}</td>" in html, "HTML lost a cell or displayed escapes"
