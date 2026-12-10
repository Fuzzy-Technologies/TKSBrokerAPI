"""Verify user reports for partially populated and multiple margin accounts."""

import json
from pathlib import Path

import pytest

from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer


def test_UserReportKeepsMarginDataAccountScoped(tmp_path, monkeypatch):
    """Render missing fields, true zero, and information from the selected account independently."""

    monkeypatch.chdir(tmp_path)
    Path("cache.json").write_text(json.dumps({"Shares": {"DEMO": {}}}))
    client = TinkoffBrokerServer(token="test", accountId="first", defaultCache="cache.json", sandbox=True)
    client.userInfoFile = "report.md"
    fields = dict.fromkeys(("type", "name", "status", "access", "opened", "closed"), "test")
    accounts = {"first": fields, "second": fields}
    monkeypatch.setattr(client, "Overview", lambda **kw: {"stat": {"funds": {"rub": {"total": -42.5}}}})
    monkeypatch.setattr(client, "OverviewAccounts", lambda **kw: {"stat": accounts, "rawAccounts": {}})
    monkeypatch.setattr(client, "RequestUserInfo", lambda: {"qualStatus": False, "qualifiedForWorkWith": ["future-category"]})
    limits = {"unaryLimits": [{"limitPerMinute": 10, "methods": ["A"]}, {"limitPerMinute": 10, "methods": ["B"]}]}
    monkeypatch.setattr(client, "RequestTariffLimits", lambda: limits)
    monkeypatch.setattr(client, "RequestMarginStatus", lambda **kw: {"liquidPortfolio": {"currency": "rub", "units": "0"}})

    view = client.OverviewUserInfo(onlyFiles=True)
    assert view["stat"]["userInfo"] == {"premium": "n/a", "qualified": "No", "allowed": ["future-category"], "tariff": "n/a"}
    assert view["stat"]["limits"] == {"unary": {10: ["A", "B"]}, "stream": {}}
    assert view["rawTariffLimits"] == limits and limits["unaryLimits"][0]["methods"] == ["A"]
    first, second = view["stat"]["margins"].values()
    assert first["liquid"] == 0 and first["level"] is None
    assert first["missing"] == -42.5 and second["missing"] is None
    report = Path("report.md").read_text()
    assert report.count("-42.50 rub") == 1 and "None" not in report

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
