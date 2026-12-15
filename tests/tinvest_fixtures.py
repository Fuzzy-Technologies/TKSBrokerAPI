"""Shared synthetic payloads and recording adapters for T-Invest contract tests."""

import json
from pathlib import Path

import requests

SANDBOX = "https://sandbox-invest-public-api.tbank.ru/rest"
PREFIX = SANDBOX + "/tinkoff.public.invest.api.contract.v1."
ACCOUNT = {"accountId": "fixture-account"}


def Payload(method):
    """Read an independent copy so that mutations never change subsequent responses."""

    source = Path(__file__).with_name("fixtures") / "tinvest_unary.json"

    return json.loads(source.read_text(encoding="utf-8"))[method]


def Record(monkeypatch, payload, *, status=200, headers=None):
    """Replace the last HTTP boundary and record every prepared request before returning a fixture."""

    captured = []

    def Send(adapter, request, **kwargs):
        """Return the same synthetic response for every attempt, including unexpected retries."""

        captured.append(request)
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = status
        response.headers.update(headers or {})
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(payload).encode("utf-8")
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
