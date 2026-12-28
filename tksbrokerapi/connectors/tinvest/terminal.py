"""Restricted T-Invest reads for an interactive, single-account terminal."""

import json
import ssl
from datetime import UTC, datetime, timedelta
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
_SANDBOX = "sandbox-invest-public-api.tbank.ru"
_TRADING_READS = {"OrdersService/GetMaxLots", "OrdersService/GetOrderState", "OrdersService/GetOrderPrice",
                  "MarketDataService/GetTradingStatus", "OperationsService/GetPositions"}
_WRITES = {"OrdersService/PostOrder", "OrdersService/CancelOrder", "OrdersService/ReplaceOrder",
           "StopOrdersService/PostStopOrder", "StopOrdersService/CancelStopOrder"}
_ROUTES = {
    *_TRADING_READS, "InstrumentsService/FindInstrument", "InstrumentsService/GetInstrumentBy",
    "InstrumentsService/BondBy", "MarketDataService/GetCandles", "InstrumentsService/GetBondCoupons",
    "StopOrdersService/GetStopOrders",
    "UsersService/GetInfo", "UsersService/GetUserTariff", "UsersService/GetMarginAttributes",
    "UsersService/GetAccountValues", "InstrumentsService/ShareBy", "InstrumentsService/EtfBy",
    "InstrumentsService/CurrencyBy", "InstrumentsService/GetAssetBy",
    ACCOUNTS_ROUTE, "OperationsService/GetPortfolio", "OrdersService/GetOrders",
    "OperationsService/GetOperationsByCursor", "MarketDataService/GetLastPrices", "MarketDataService/GetOrderBook",
}


class ScopeError(Exception):
    """Stop the session if its original read-only scope cannot be confirmed."""


class ReadOnlyMarket:
    """Use one fixed TLS origin without redirects, file-backed tokens or a trading dispatcher."""

    def __init__(self, token: str, account_id: str, *, mode: str = "readonly") -> None:
        """Check configuration before contacting the service."""

        if not token or not token.isascii() or not token.isprintable() or token.strip() != token:
            raise ScopeError
        if mode not in ("readonly", "sandbox", "live"):
            raise ScopeError
        if mode != "sandbox" and (not account_id.isascii() or not account_id.isdecimal()):
            raise ScopeError
        self._mode = mode
        self._host = _SANDBOX if mode == "sandbox" else _HOST
        self.directory: AccountDirectory | None = None
        self.account_fields: Row = {}
        self._account = account_id
        self._headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        self._tls = ssl.create_default_context(cafile=certifi.where())
        root = files("tksbrokerapi").joinpath("certs", "russian-trusted-root-ca.pem")
        self._tls.load_verify_locations(cadata=root.read_text(encoding="ascii"))
        self._verified = False

    @property
    def mode(self) -> str:
        """Return the immutable mode selected at startup."""

        return self._mode

    @property
    def account_id(self) -> str:
        """Return the pinned ID for binding. Only the opt-in account view may reveal it."""

        return self._account

    def _Read(self, route: str, body: Row) -> Row:
        """Accept only a complete successful response from an allowlisted RPC."""

        if route not in _ROUTES or (route != ACCOUNTS_ROUTE and not self._verified):
            raise ScopeError
        return self._Request(route, body)

    def _Request(self, route: str, body: Row) -> Row:
        """One exchange, without automatic retries. Writes require a separate profile."""

        if route not in _ROUTES and (route not in _WRITES or not isinstance(self, ExecutionMarket)
                                     or self.mode == "readonly" or not self._verified):
            raise ScopeError
        if "accountId" in body and body["accountId"] != self.account_id:
            raise ScopeError
        conn = HTTPSConnection(self._host, context=self._tls, timeout=5)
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
        """Pin the environment, access and account on first and subsequent reads."""

        self._verified = False
        self.account_fields = {}
        raw = self._Read(ACCOUNTS_ROUTE, {"status": "ACCOUNT_STATUS_ALL"})
        try:
            environment = Environment.SANDBOX if self.mode == "sandbox" else Environment.LIVE
            directory = DecodeAccounts(raw, environment=environment, observed_at=datetime.now(UTC))
        except ValueError:
            raise ScopeError from None
        if self.mode == "sandbox":
            rows = tuple(entry for entry in directory.entries if entry.is_open and entry.access is AccountAccess.FULL
                         and (not self._account or self._account == entry.account.account_id))
            if len(rows) != 1:
                raise ScopeError
            self._account = rows[0].account.account_id
            directory = AccountDirectory(directory.provider, environment, rows, directory.observed_at, True, ACCOUNTS_ROUTE)
        if len(directory.entries) != 1:
            raise ScopeError
        entry = directory.entries[0]
        expected = AccountAccess.READ_ONLY if self.mode == "readonly" else AccountAccess.FULL
        if not entry.is_open or entry.account.account_id != self._account or entry.access is not expected:
            raise ScopeError
        selected = next(row for row in raw["accounts"] if row["id"] == self._account)
        self.account_fields = {key: selected.get(key) for key in ("name", "type", "openedDate", "closedDate")}
        self.directory = directory
        self._verified = True
        return directory

    def AccountDetails(self, section: str) -> Row:
        """Fetch optional details for this profile without retaining user IDs or other accounts."""

        if section == "info":
            info = self._Read("UsersService/GetInfo", {})
            return {k: info.get(k) for k in ("premStatus", "qualStatus", "tariff", "qualifiedForWorkWith")}
        if section == "limits":
            result = self._Read("UsersService/GetUserTariff", {})
            return {k: result.get(k) for k in ("unaryLimits", "streamLimits")}
        if section == "margin":
            result = self._Read("UsersService/GetMarginAttributes", {"accountId": self._account})
            if result.get("accountId", self._account) != self._account:
                raise ValueError
            return result
        if section == "fees":
            params = {"accounts": [self._account], "values": [
                "ACCOUNT_VALUE_MARGIN_FEE", "ACCOUNT_VALUE_AMOUNT_WITHOUT_EXTRA_FEE",
            ]}
            accounts = self._Read("UsersService/GetAccountValues", params)["accounts"]
            if len(accounts) != 1 or accounts[0]["accountId"] != self._account:
                raise ValueError
            return {row["name"]: row["value"] for row in accounts[0]["values"]}
        raise ValueError

    def AllocationDetails(self, instrument: Row) -> Row:
        """Read type-specific grouping fields lazily. Do not mix in other instruments' terms."""

        kind = instrument.get("instrumentType", "")
        if kind == "bond":
            asset_id = instrument.get("assetUid")
            if not asset_id:
                return {}
            asset = self._Read("InstrumentsService/GetAssetBy", {"id": asset_id})["asset"]
            if asset.get("uid") != asset_id:
                raise ValueError
            return {"issuerName": asset["security"]["bond"].get("borrowName")}
        route = {"share": "ShareBy", "etf": "EtfBy", "currency": "CurrencyBy"}.get(kind)
        if not route:
            return {}
        uid = instrument["uid"]
        params = {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid}
        item = self._Read("InstrumentsService/" + route, params)["instrument"]
        if item.get("uid") != uid:
            raise ValueError
        fields = ("sector", "countryOfRisk", "countryOfRiskName", "nominal")
        return {key: item[key] for key in fields if item.get(key)}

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
        elif view == "stops":
            rows = self._Read("StopOrdersService/GetStopOrders", {"accountId": self._account})["stopOrders"]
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
            f"wss://{self._host}/ws/{_SERVICE}MarketDataStreamService/MarketDataStream",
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

    def Instrument(self, uid: str, kind: str = "") -> Row:
        """Fetch current contract terms by UID. Bonds need their outstanding nominal."""

        params = {"idType": "INSTRUMENT_ID_TYPE_UID", "id": uid}
        item: Row = self._Read("InstrumentsService/GetInstrumentBy", params)["instrument"]
        if item.get("uid") != uid:
            raise ValueError
        if kind == "bond" or item.get("instrumentType") == "bond":
            bond = self._Read("InstrumentsService/BondBy", params)["instrument"]
            if bond.get("uid") != uid:
                raise ValueError
            item = {**item, **bond, "instrumentType": "bond"}
        if item.get("instrumentType") in ("share", "etf"):
            item = {**item, "companyName": item.get("name")}
        return item

    def Find(self, text: str) -> list[Row]:
        """Run explicit, bounded catalogue searches only."""

        if not text or len(text) > 80 or not text.isprintable():
            raise ValueError
        ticker, separator, venue = text.upper().partition(":")
        if separator:
            if not ticker or not venue or ":" in venue:
                return []
            params = {"idType": "INSTRUMENT_ID_TYPE_TICKER", "id": ticker, "classCode": venue}
            match = self._Read("InstrumentsService/GetInstrumentBy", params)["instrument"]
            if match.get("uid") and match.get("ticker") == ticker and match.get("classCode") == venue:
                return [match]
            return []
        results = self._Read("InstrumentsService/FindInstrument", {"query": text})["instruments"]
        rows = [row for row in results if row.get("uid") and row.get("ticker")]
        # A derivative-heavy search may return the primary listing well below the visible window.
        rows.sort(key=lambda row: row["ticker"].upper() != ticker)
        return rows[:100]

    def Daily(self, uid: str) -> Row:
        """Compare with the preceding completed trading bar. Volume is in lots."""

        now = datetime.now(UTC)
        data = self._Read("MarketDataService/GetCandles", {
            "instrumentId": uid, "from": (now - timedelta(days=21)).isoformat(), "to": now.isoformat(),
            "interval": "CANDLE_INTERVAL_DAY",
        })
        bars = sorted(data["candles"], key=lambda item: item["time"])
        if not bars:
            return {}
        result = {"time": bars[-1]["time"], "volume": bars[-1].get("volume")}
        if len(bars) > 1 and bars[-2].get("isComplete") and bars[-2]["time"] < bars[-1]["time"]:
            result["closePrice"] = bars[-2]["close"]
        return result

    def Coupons(self, uid: str) -> list[Row]:
        """Read the next year of scheduled coupon payments, including unknown amounts."""

        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        data = self._Read("InstrumentsService/GetBondCoupons", {
            "instrumentId": uid, "from": today.isoformat(), "to": (today + timedelta(days=365)).isoformat(),
        })
        return [event for event in data["events"] if event.get("instrumentUid", uid) == uid]


class ExecutionMarket(ReadOnlyMarket):
    """Separate, single-use write authority for the confirmed ticket worker only."""

    def __init__(self, token: str, account_id: str, *, mode: str) -> None:
        """Do not grant write capability to a session started for viewing."""

        if mode not in ("live", "sandbox") or not account_id:
            raise ScopeError
        super().__init__(token, account_id, mode=mode)

        self._armed = False

    def Verify(self) -> AccountDirectory:
        """Only arm this client's next operation after successful rediscovery."""

        self._armed = False
        directory = super().Verify()
        self._armed = True
        return directory

    def Check(self, route: str, body: Row) -> Row:
        """Pin preflight reads to the selected scope."""

        if route not in _TRADING_READS or body.get("accountId", self.account_id) != self.account_id:
            raise ScopeError
        if not route.startswith("MarketDataService/"):
            body = {**body, "accountId": self.account_id}
        return self._Read(route, body)

    def Submit(self, route: str, body: Row) -> Row:
        """Perform exactly one request and consume the access verification even on timeout."""

        if (route not in _WRITES or not self._armed or not self._verified or body.get("accountId", self.account_id) != self.account_id
                or self._host != (_SANDBOX if self.mode == "sandbox" else _HOST)):
            raise ScopeError
        try:
            return self._Request(route, {**body, "accountId": self.account_id})
        finally:
            self._armed = False
