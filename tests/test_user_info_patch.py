"""Verify user reports for partially populated and multiple margin accounts."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer


def test_TotalCashBalanceIsNotAMarginShortfall(tmp_path):
    """Keep broker margin difference and account cash separate in Python and Markdown."""

    client = Mock(spec=TinkoffBrokerServer)
    client.accountId = "selected"
    client.userInfoFile = str(tmp_path / "report.md")
    client.useHTMLReports = False
    fields = dict.fromkeys(("type", "name", "status", "access", "opened", "closed"), "test")
    client.OverviewAccounts.return_value = {"stat": {"selected": fields, "other": fields}, "rawAccounts": {}}
    client.Overview.return_value = {"stat": {"funds": {"rub": {"total": 100, "free": 80}}}}
    client.RequestUserInfo.return_value = {}
    client.RequestTariffLimits.return_value = {}
    client.RequestMarginStatus.return_value = {
        "liquidPortfolio": {"currency": "rub", "units": "100", "nano": 0},
        "startingMargin": {"currency": "rub", "units": "100", "nano": 0},
        "amountOfMissingFunds": {"currency": "rub", "units": "0", "nano": 0},
        "fundsSufficiencyLevel": {"units": "1", "nano": 0},
    }

    margins = TinkoffBrokerServer.OverviewUserInfo(client, onlyFiles=True)["stat"]["margins"]
    assert margins["selected"]["missing"] == 100, "The historical cash key must include reserved funds"
    assert margins["other"]["missing"] is None, "A foreign account inherited the selected balance"
    assert margins["selected"]["diff"] == 0, "A confirmed zero margin difference disappeared"
    report = Path(client.userInfoFile).read_text(encoding="utf-8")
    lines = [line.split("|")[2].strip() for line in report.splitlines() if "Total cash balance:" in line]
    assert lines == ["100.00 rub", "n/a"], "A positive cash balance was labelled as a deficit"
    assert "Not covered funds" not in report, "The legacy label still implies a margin shortfall"
    assert "Margin difference:" in report, "The broker's margin difference label changed"


def test_UserReportKeepsMarginDataAccountScoped(tmp_path, monkeypatch):
    """Render missing fields, true zero, and information from the selected account independently."""

    monkeypatch.chdir(tmp_path)
    WriteCatalogueCache(Path("cache.json"))
    client = TinkoffBrokerServer(token="test", accountId="first", defaultCache="cache.json", sandbox=True)
    client.userInfoFile = "report.md"
    fields = dict.fromkeys(("type", "name", "status", "access", "opened", "closed"), "test")
    # Discovery order must not decide which account owns the portfolio snapshot.
    accounts = {"second": fields, "first": fields}
    monkeypatch.setattr(client, "Overview", lambda **kw: {"stat": {"funds": {"rub": {"total": -42.5}}}})
    monkeypatch.setattr(client, "OverviewAccounts", lambda **kw: {"stat": accounts, "rawAccounts": {}})
    monkeypatch.setattr(client, "RequestUserInfo", lambda: {"qualStatus": False, "qualifiedForWorkWith": ["future-category"]})
    limits = {"unaryLimits": [{"limitPerMinute": 10, "methods": ["A"]}, {"limitPerMinute": 10, "methods": ["B"]}]}
    monkeypatch.setattr(client, "RequestTariffLimits", lambda: limits)
    responses = {
        "first": {"liquidPortfolio": {"currency": "rub", "units": "0"}},
        "second": {
            "liquidPortfolio": {"currency": "rub", "units": "87", "nano": 250_000_000},
            "amountOfMissingFunds": {"currency": "rub", "units": "7", "nano": 500_000_000},
        },
    }
    read_margin = Mock(side_effect=lambda **kw: responses[kw["accountId"]])
    monkeypatch.setattr(client, "RequestMarginStatus", read_margin)

    view = client.OverviewUserInfo(onlyFiles=True)
    assert view["stat"]["userInfo"] == {"premium": "n/a", "qualified": "No", "allowed": ["future-category"], "tariff": "n/a"}
    assert view["stat"]["limits"] == {"unary": {10: ["A", "B"]}, "stream": {}}
    assert view["rawTariffLimits"] == limits and limits["unaryLimits"][0]["methods"] == ["A"]
    assert read_margin.call_count == 2 and view["rawMargins"] == responses, "Each account needs its own margin read"
    first = view["stat"]["margins"]["first"]
    second = view["stat"]["margins"]["second"]
    assert first["liquid"] == 0 and first["level"] is None and first["diff"] is None, "Missing fields acquired values"
    assert second["liquid"] == 87.25 and second["diff"] == 7.5, "The selected account replaced another margin reply"
    assert first["missing"] == -42.5 and second["missing"] is None, "Cash followed discovery order"
    report = Path("report.md").read_text(encoding="utf-8")
    sections = dict(section.split("]", 1) for section in report.split("### ID: [")[1:])
    assert "-42.50 rub" in sections["first"] and report.count("-42.50 rub") == 1, "Cash appeared under the wrong ID"
    assert "87.25 rub" in sections["second"] and "7.5 rub" in sections["second"], "The other margin was lost"
    assert "87.25 rub" not in sections["first"] and "None" not in report, "The report leaked foreign or missing values"

    monkeypatch.setattr(client, "RequestMarginStatus", lambda **kw: {"code": 16, "message": "invalid token"})

    with pytest.raises(RuntimeError, match="GetMarginAttributes: invalid token"):
        client.OverviewUserInfo()


@pytest.mark.parametrize(("response", "expected"), [
    ({"code": 3, "message": "account margin status is disabled", "description": "30051"}, {}),
    ({"code": 3, "message": "30051", "description": "Margin disabled", "details": []}, {}),
    ({"code": 16, "message": "invalid token"}, {"code": 16, "message": "invalid token"}),
])
def test_MarginDisabledCodePreservesOtherErrors(monkeypatch, response, expected):
    """Recognize the broker's margin-disabled error in either REST envelope."""

    client = TinkoffBrokerServer.__new__(TinkoffBrokerServer)
    client.server = "https://sandbox-invest-public-api.tbank.ru/rest"
    client.moreDebug = False
    monkeypatch.setattr(client, "SendAPIRequest", lambda *args, **kwargs: response)
    assert client.RequestMarginStatus("test") == expected
