"""Shared synthetic payloads and recording adapters for T-Invest contract tests."""

import json
from pathlib import Path
from typing import Any

import pytest
import requests

SANDBOX = "https://sandbox-invest-public-api.tbank.ru/rest"
PREFIX = SANDBOX + "/tinkoff.public.invest.api.contract.v1."
ACCOUNT = {"accountId": "fixture-account"}


def Payload(method: str) -> Any:
    """Read an independent copy so that mutations never change subsequent responses."""

    source = Path(__file__).with_name("fixtures") / "tinvest_unary.json"

    return json.loads(source.read_text(encoding="utf-8"))[method]


def AccountList(*identifiers: str) -> dict[str, list[dict[str, str]]]:
    """Create a token directory of open, read-only synthetic accounts."""

    return {"accounts": [
        {"id": account_id, "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY"}
        for account_id in identifiers
    ]}


def Record(
    monkeypatch: pytest.MonkeyPatch, payload: object, *, status: int = 200,
    headers: dict[str, str] | None = None, directory: object = None,
) -> list[requests.PreparedRequest]:
    """Replace the last HTTP boundary and record every prepared request before returning a fixture."""

    captured: list[requests.PreparedRequest] = []

    def Send(adapter: object, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        """Serve the directory only for its own route, recording every attempt."""

        captured.append(request)
        response = requests.Response()
        response.request = request
        response.url = request.url or ""
        response.status_code = status
        response.headers.update(headers or {})
        response.headers["Content-Type"] = "application/json"
        discovery = directory is not None and response.url.endswith(".UsersService/GetAccounts")
        response._content = json.dumps(directory if discovery else payload).encode("utf-8")
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

    return captured


def AssertRequest(captured, route, body):
    """Identify the exact RPC that changed its path, authorization or request shape."""

    assert len(captured) == 1, f"{route} expected one HTTP attempt, got {len(captured)}"
    request = captured[0]
    assert request.method == "POST", route
    assert request.url == PREFIX + route, route
    assert request.headers["Content-Type"] == "application/json", route
    assert request.headers["Authorization"] == "Bearer fixture-token", route
    assert json.loads(request.body) == body, route
