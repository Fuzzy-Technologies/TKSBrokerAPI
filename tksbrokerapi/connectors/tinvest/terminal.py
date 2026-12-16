"""Restricted T-Invest reads for an interactive, single-account terminal."""

import json
import ssl
from datetime import UTC, datetime
from http.client import HTTPSConnection
from importlib import import_module
from importlib.resources import files
from typing import Any

import certifi

from tksbrokerapi.account_discovery import AccountAccess, AccountDirectory
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.connectors.tinvest.accounts import ACCOUNTS_ROUTE, DecodeAccounts

type Row = dict[str, Any]
_HOST = "invest-public-api.tbank.ru"
_SERVICE = "tinkoff.public.invest.api.contract.v1."
_ROUTES = {
    ACCOUNTS_ROUTE, "OperationsService/GetPortfolio", "OrdersService/GetOrders",
    "OperationsService/GetOperationsByCursor", "MarketDataService/GetLastPrices", "MarketDataService/GetOrderBook",
}


class ScopeError(Exception):
    """Stop the session if its original read-only scope cannot be confirmed."""


class ReadOnlyMarket:
    """Use one fixed TLS origin without redirects, file-backed tokens or a trading dispatcher."""

    def __init__(self, token: str, account_id: str) -> None:
        """Check configuration before contacting the service."""

        if not token or not token.isprintable() or token.strip() != token or not account_id.isdecimal():
            raise ScopeError
        self._account = account_id
        self._headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        self._tls = ssl.create_default_context(cafile=certifi.where())
        root = files("tksbrokerapi").joinpath("certs", "russian-trusted-root-ca.pem")
        self._tls.load_verify_locations(cadata=root.read_text(encoding="ascii"))
        self._verified = False

    def _Read(self, route: str, body: Row) -> Row:
        """Accept only a complete successful response from an allowlisted RPC."""

        if route not in _ROUTES or (route != ACCOUNTS_ROUTE and not self._verified):
            raise ScopeError
        conn = HTTPSConnection(_HOST, context=self._tls, timeout=5)
        try:
            conn.request("POST", "/rest/" + _SERVICE + route, json.dumps(body), self._headers)
            response = conn.getresponse()
            if response.status in (401, 403):
                raise ScopeError
            if response.status != 200 or "Content-Range" in response.headers:
                raise ValueError
            payload = json.loads(response.read())
            if not isinstance(payload, dict) or "error" in payload:
                raise ValueError
            return payload
        finally:
            conn.close()

    def Verify(self) -> AccountDirectory:
        """Require one visible, open, explicitly allowlisted READ_ONLY account."""

        self._verified = False
        raw = self._Read(ACCOUNTS_ROUTE, {"status": "ACCOUNT_STATUS_ALL"})
        try:
            directory = DecodeAccounts(raw, environment=Environment.LIVE, observed_at=datetime.now(UTC))
        except ValueError:
            raise ScopeError from None
        if len(directory.entries) != 1:
            raise ScopeError
        entry = directory.entries[0]
        if (not entry.is_open or entry.account.account_id != self._account
                or entry.access is not AccountAccess.READ_ONLY):
            raise ScopeError
        self._verified = True
        return directory

    def Portfolio(self) -> Row:
        """Check the account echo before publishing any positions."""

        result = self._Read("OperationsService/GetPortfolio", {"accountId": self._account})
        if result.get("accountId") != self._account:
            raise ScopeError
        if not isinstance(result.get("positions"), list):
            raise TypeError
        return result

    def Activity(self, view: str) -> list[Row]:
        """Read open orders or recent executed operations."""

        if view == "orders":
            rows = self._Read("OrdersService/GetOrders", {"accountId": self._account})["orders"]
        elif view == "history":
            rows = self._Read("OperationsService/GetOperationsByCursor", {
                "accountId": self._account, "limit": 50, "state": "OPERATION_STATE_EXECUTED", "withoutTrades": True,
            })["items"]
        else:
            raise ValueError
        if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
            raise TypeError
        if any(row.get(key, self._account) != self._account for row in rows for key in ("accountId", "brokerAccountId")):
            raise ScopeError
        return rows

    def Prices(self, ids: tuple[str, ...]) -> dict[str, Row]:
        """Read a single bounded batch using the instrument UID for association."""

        result = self._Read("MarketDataService/GetLastPrices", {"instrumentId": ids})
        return {row["instrumentUid"]: row for row in result["lastPrices"] if row.get("instrumentUid") in ids}

    def Book(self, uid: str) -> Row:
        """Reject a different instrument even if it shares a ticker."""

        book = self._Read("MarketDataService/GetOrderBook", {"instrumentId": uid, "depth": 10})
        if book.get("instrumentUid") != uid or book.get("isConsistent") is False:
            raise ValueError
        return book

    def Subscribe(self, ids: tuple[str, ...]) -> Any:
        """Open only the market data stream and request two public topics."""

        if not self._verified:
            raise ScopeError
        connect = import_module("websockets.sync.client").connect
        stream = connect(
            f"wss://{_HOST}/ws/{_SERVICE}MarketDataStreamService/MarketDataStream",
            ssl=self._tls, subprotocols=["json"], additional_headers={"Authorization": self._headers["Authorization"]},
            proxy=None, open_timeout=5, close_timeout=1, max_queue=64,
        )
        try:
            for topic, fields in (("OrderBook", {"depth": 10}), ("LastPrice", {})):
                stream.send(json.dumps({f"subscribe{topic}Request": {
                    "subscriptionAction": "SUBSCRIPTION_ACTION_SUBSCRIBE",
                    "instruments": [{"instrumentId": uid, **fields} for uid in ids],
                }}))
            return stream
        except Exception:
            stream.close()
            raise
