"""Replay the source example's Telegram delivery without broker or bot access."""

import importlib.util
import json
import logging
import runpy
import sys
import traceback
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker

ROOT = Path(__file__).resolve().parents[1]
DETECTOR = ROOT / "docs/examples/AnomalyVolumesDetector/TKSAVDetector.py"
TOKEN = "123456:example-token_test"
CHAT = -100000003
PRIVATE = "private-response-marker"

if not DETECTOR.is_file() and not (ROOT / ".git").exists() and not (ROOT / "docs/examples").exists():
    pytest.skip("Run the Telegram example tests from a checkout with docs/examples", allow_module_level=True)


@pytest.fixture
def delivery(tmp_path, monkeypatch):
    """Load the detector without broker startup and intercept fully prepared requests."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "__init__", lambda self, **kwargs: None)
    logger = Mock()
    monkeypatch.setattr(broker, "uLogger", logger)
    calls = []
    replies = []

    def Send(session, request, **kwargs):
        """Return synthetic Telegram replies, including a sensitive error body."""

        calls.append((request, kwargs))
        reply = replies.pop(0) if replies else (200, {"ok": True, "result": {"text": PRIVATE, "chat": {"id": CHAT}}})

        if isinstance(reply, Exception):
            raise reply

        status, data = reply
        response = requests.Response()
        response.status_code = status
        response.request = request
        response.url = request.url
        response._content = data if isinstance(data, bytes) else json.dumps(data).encode()
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.Session, "send", Send)
    spec = importlib.util.spec_from_file_location("detector", DETECTOR)
    detector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(detector)
    scenario = detector.TradeScenario(
        userToken="synthetic", userAccount="fixture", userName="demo", comment="", botToken=TOKEN, chatId=CHAT,
    )
    scenario.timeout = 7

    yield scenario, calls, replies, detector

    diagnostics = str(logger.mock_calls)

    for marker in (TOKEN, str(CHAT), PRIVATE, "api.telegram.org"):
        assert marker not in diagnostics, "Telegram credentials or private data escaped through logging"


@pytest.mark.parametrize(("text", "parts"), [
    ("A&B?chat_id=other&text=x#frag + %20 \\ `a` *_[]()~>#+-=|{}.! <tag>\n\U0001f680", 1),
    ("A" * 4096, 1),
    ("A" * 4097, 2),
    ("A" * 4095 + "\U0001f680", 2),
    ("\U0001f680" * 2048, 1),
    ("\u0426\u0435\u043d\u0430: 12.35 & 20? \U0001f4c8\n" * 500, 3),
])
def test_LiteralAlertText(delivery, text, parts):
    """Keep arbitrary text in one JSON parameter per bounded, ordered message."""

    scenario, calls, _, _ = delivery
    assert scenario._TGSender(text) is True, "A confirmed Telegram response was rejected"
    assert len(calls) == parts, "An alert was duplicated or split at the wrong boundary"
    received = []

    for request, options in calls:
        assert request.url == f"https://api.telegram.org/bot{TOKEN}/sendMessage", "Request data leaked into the URL"
        assert request.method == "POST", "Telegram must receive a JSON POST"
        assert request.headers["Content-Type"] == "application/json", "Missing JSON media type"
        assert options["timeout"] == 7 and not options["allow_redirects"], "Timeout or redirect policy changed"
        payload = json.loads(request.body)
        part = payload["text"]
        length = len(part.encode("utf-16-le")) // 2
        assert 0 < length <= 4096, "Invalid Telegram entity size"
        assert payload == {
            "chat_id": CHAT, "text": part, "entities": [{"type": "pre", "offset": 0, "length": length}],
        }, "Formatting must treat Markdown and backticks as literal text"
        received.append(part)

    assert "".join(received) == text, "Alert text was modified or lost"


@pytest.mark.parametrize("reply", [
    (200, {"ok": False, "description": PRIVATE}),
    (200, {"ok": "true"}),
    (200, [PRIVATE]),
    (200, b"not-json"),
    (302, {"ok": True}),
    (429, {"ok": False}),
    (500, {"ok": True}),
    requests.Timeout(f"bot{TOKEN}/sendMessage"),
    RuntimeError(f"{PRIVATE} {TOKEN} {CHAT}"),
])
def test_StopAfterUnconfirmedPart(delivery, reply):
    """Avoid resending a potentially delivered part or leaking the failed response."""

    scenario, calls, replies, _ = delivery
    replies.extend([(200, {"ok": True}), reply])
    assert scenario._TGSender("A" * 9000) is False, "A partially delivered alert was reported as complete"
    assert len(calls) == 2, "Unconfirmed delivery must stop the alert without retry"


@pytest.mark.parametrize(("token", "chat", "text"), [
    ("", CHAT, "alert"), (TOKEN + "?query", CHAT, "alert"), (TOKEN + "/redirect", CHAT, "alert"),
    (TOKEN, None, "alert"), (TOKEN, " ", "alert"), (TOKEN, False, "alert"), (TOKEN, 0, "alert"),
    (TOKEN, CHAT, ""), (TOKEN, CHAT, "  "), (TOKEN, CHAT, "A" * 4097 + "\ud800"),
])
def test_InvalidDeliverySkipsHTTP(delivery, token, chat, text):
    """Reject missing configuration and invalid text before any request."""

    scenario, calls, _, _ = delivery
    scenario.botToken = token
    scenario.chatId = chat
    assert scenario._TGSender(text) is False, "Invalid delivery was reported as successful"
    assert not calls, "An invalid delivery reached the transport"


@pytest.mark.parametrize(("language", "confirmed", "expected"), [("ru", True, "success"), ("en", False, "partial")])
def test_DetectorOutcomes(delivery, monkeypatch, language, confirmed, expected):
    """Generate an alert through the real localized workflow and check its result."""

    scenario, calls, replies, detector = delivery
    monkeypatch.setattr(detector, "HampelFilter", lambda series, window: [True])
    scenario.GetInstrumentFromPortfolio = Mock(return_value=None)
    scenario._curTicker = "DEMO"
    scenario._rawIData = {"type": "Shares", "name": PRIVATE + " A&B?`_*"}
    scenario._ordersBook = {"buy": [{"price": 5, "quantity": 100}], "sell": [{"price": 4, "quantity": 2}]}
    scenario._volumesOfBuyers = [2]
    scenario._volumesOfSellers = [100]
    scenario.msgLanguage = language
    scenario.chatId = "@test_channel"
    replies.append((200, {"ok": confirmed}))
    result = scenario.Steps()

    assert result["result"] == expected, "The detector lost its delivery status"
    payload = json.loads(calls[0][0].body)
    assert payload["chat_id"] == "@test_channel", "A string chat destination was lost"
    assert scenario._rawIData["name"] in payload["text"], "The company name was not preserved"


def test_MalformedCredentialsDoNotExposeSecret(delivery, tmp_path):
    """Reject malformed secret YAML without a parser excerpt in the traceback."""

    pytest.importorskip("yaml", reason="The detector configuration test needs the example's PyYAML dependency")
    _, calls, _, detector = delivery
    config = tmp_path / "config.yaml"
    secrets = tmp_path / "secrets.yaml"
    config.write_text("{}", encoding="utf-8")
    secrets.write_text(f"botToken: [{TOKEN}", encoding="utf-8")

    with pytest.raises(TypeError, match="credentials file") as error:
        detector.TradeManager(config=config, secrets=secrets)

    assert error.value.__context__ is None, "A secret-bearing parser error was retained"
    assert TOKEN not in "".join(traceback.format_exception(error.value)), "Secret YAML was printed in the traceback"
    assert not calls, "Invalid configuration must stop before HTTP"


@pytest.mark.parametrize("value", [
    f"!!bool {TOKEN}",
    f"!!int {TOKEN}",
    f"!!float {TOKEN}",
    f"!!timestamp {TOKEN}",
    '!!int ""',
    f"[{TOKEN}",
])
def test_InvalidSecretTagInCLI(value, tmp_path, monkeypatch):
    """Run the actual entry point and check the full diagnostic log, including parser tracebacks."""

    pytest.importorskip("yaml", reason="The detector configuration test needs the example's PyYAML dependency")
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "config.yaml"
    secrets = tmp_path / "secrets.yaml"
    config.write_text("{}", encoding="utf-8")
    secrets.write_text(f"userToken: {PRIVATE}\nbotToken: {value}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [str(DETECTOR), str(config), str(secrets)])
    send = Mock(side_effect=AssertionError("Unexpected HTTP call"))
    monkeypatch.setattr(requests.Session, "send", send)
    log = tmp_path / "detector.log"
    handler = logging.FileHandler(log, encoding="utf-8")
    monkeypatch.setattr(broker.uLogger, "handlers", [handler])
    monkeypatch.setattr(broker.uLogger, "level", logging.DEBUG)

    try:
        runpy.run_path(str(DETECTOR), run_name="__main__")

    finally:
        handler.close()

    diagnostics = log.read_text(encoding="utf-8")
    assert "TradeManager error: Invalid configuration or credentials file" in diagnostics
    assert TOKEN not in diagnostics and PRIVATE not in diagnostics, "Credential data reached the CLI log"
    send.assert_not_called()
