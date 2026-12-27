"""Opt-in acceptance test against the T-Invest sandbox, using the installed wheel."""
import json
import logging
import os
import re
import runpy
import sys
import time
from collections.abc import Iterator
from contextlib import chdir, contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from decimal import Decimal
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import requests

from tksbrokerapi.connectors.tinvest.accounts import _Instant, _UNSET_CLOSE
from tksbrokerapi.connectors.tinvest.quotations import DecodeQuotation
from tksbrokerapi.connectors.tinvest.reads import _IsComplete
from tksbrokerapi.retry import READ_URLS
from tksbrokerapi.TKSBrokerAPI import Main, TinkoffBrokerServer, _CancellationConfirmed
from tksbrokerapi.transport_errors import ParseSuccessPayload, _ParseFiniteFloat, _RejectNonJSONNumber, _UniqueFields

SANDBOX = "https://sandbox-invest-public-api.tbank.ru/rest"
PREFIX = SANDBOX + "/tinkoff.public.invest.api.contract.v1."
WRITES = {
    "OrdersService/PostOrder", "OrdersService/CancelOrder",
    "StopOrdersService/PostStopOrder", "StopOrdersService/CancelStopOrder",
}
SUBMISSIONS = {"OrdersService/PostOrder": "orderId", "StopOrdersService/PostStopOrder": "stopOrderId"}
ACTIVE_ORDER_LISTS = {
    "OrdersService/GetOrders": ("orders", "orderId"),
    "StopOrdersService/GetStopOrders": ("stopOrders", "stopOrderId"),
}
FULL_ACCESS = "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS"
OPEN = "ACCOUNT_STATUS_OPEN"
CLOSED = "ACCOUNT_STATUS_CLOSED"
ACCOUNT_STATUSES = (OPEN, CLOSED, "ACCOUNT_STATUS_NEW")
SMOKE_FIGI = "BBG004730N88"  # SBER is also required by the CLI and strategy matrix.


@dataclass
class TradeEvidence:
    """Keep the verified request and exchange IDs for this disposable run."""

    request_ids: set[str] = field(default_factory=set)
    owned: dict[tuple[str, str], str] = field(default_factory=dict)
    unresolved: bool = False

    def CheckActive(self, rows: dict[str, dict], field: str) -> None:
        """Stop when an active record contradicts a confirmed request or has no owner."""

        for identifier, row in rows.items():
            request_id = self.owned.get((field, identifier))

            if request_id is None or row.get("orderRequestId", request_id) != request_id:
                self.unresolved = True

                raise RuntimeError("Sandbox order ownership unverified")


def CheckLots(reply: dict, quantity: str, *, readback: bool = False) -> None:
    """Compare order status and counts before allowing a subsequent operation."""

    status = reply.get("executionReportStatus")
    # Legacy fill receipts may omit execution counts. A later state read must prove them.
    default = quantity if not readback and status == "EXECUTION_REPORT_STATUS_FILL" else 0
    executed = str(reply.get("lotsExecuted", default))

    if (
        not isinstance(quantity, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", quantity)
        or str(reply.get("lotsRequested", None if readback else quantity)) != quantity
        or not re.fullmatch(r"[0-9]{1,19}", executed)
    ):
        raise RuntimeError("Invalid sandbox lot count")

    filled = int(executed)

    if not (
        (status == "EXECUTION_REPORT_STATUS_NEW" and filled == 0)
        or (status == "EXECUTION_REPORT_STATUS_FILL" and filled == int(quantity))
        or (status == "EXECUTION_REPORT_STATUS_PARTIALLYFILL" and 0 < filled < int(quantity))
        or (readback and status == "EXECUTION_REPORT_STATUS_CANCELLED" and filled == 0)
    ):
        raise RuntimeError("Inconsistent sandbox order state")


def _MatchesAccount(record: dict, account: str) -> bool:
    """Optional account echoes may be absent, but all supplied aliases must agree."""

    return all(record.get(key, account) == account for key in ("accountId", "brokerAccountId"))


def _CheckRecord(record: object, account: str) -> None:
    """Stop before a conflicting or failed observation can authorize a sandbox operation."""

    if (
        not isinstance(record, dict) or "code" in record or "error" in record
        or not _MatchesAccount(record, account) or not _IsComplete(record)
    ):
        raise RuntimeError("Unexpected sandbox account in response")


def _CheckEvidence(method: str, response: dict, body: dict) -> None:
    """Check account discovery and the observations used by both the smoke test and CLI matrix."""

    if method == "UsersService/GetAccounts":
        rows = response.get("accounts")

        if (
            set(response) - {"accounts", "hasNext", "nextPageToken", "nextCursor"}
            or not isinstance(rows, list)
            or any(not isinstance(row, dict) or row.get("status") not in ACCOUNT_STATUSES for row in rows)
        ):
            raise RuntimeError("Incomplete sandbox account inventory")

        for row in rows:
            _CheckRecord(row, Identifier(row.get("id")))

        return

    if method == "SandboxService/OpenSandboxAccount":
        _CheckRecord(response, Identifier(response.get("accountId")))

        return

    if "accountId" not in body:
        return

    account = body["accountId"]
    _CheckRecord(response, account)

    for key in ("balance", "totalAmountPortfolio"):
        if key in response:
            _CheckRecord(response[key], account)

    for key in ("orders", "stopOrders", "positions", "securities"):
        rows = response.get(key, [])

        if not isinstance(rows, list):
            raise RuntimeError("Incomplete sandbox response")

        for row in rows:
            _CheckRecord(row, account)

            for field in ("quantity", "blockedLots"):
                if isinstance(row.get(field), dict):
                    _CheckRecord(row[field], account)


def rpc(client, method, *, expected_figi: str = "", expected_side: str = "", expected_uid: str | None = None, **body):
    """Use the package transport against the sandbox only."""

    if client.server != SANDBOX:
        raise RuntimeError("Sandbox endpoint required")

    response = client.SendAPIRequest(
        PREFIX + method,
        reqType="POST", _internalBody=body, strict=True,
    )

    if not isinstance(response, dict) or "code" in response or "error" in response:
        raise RuntimeError("Sandbox RPC failed")

    if not _IsComplete(response) or any(
        response.get(key, "") != "" for key in ("nextPageToken", "nextCursor")
    ):
        raise RuntimeError("Incomplete sandbox response")

    _CheckEvidence(method, response, body)

    if method == "SandboxService/CloseSandboxAccount" and response:
        raise RuntimeError("Invalid sandbox account close acknowledgement")

    if method == "OrdersService/GetOrderState":
        if response.get("orderId") != body["orderId"]:
            raise RuntimeError("Unexpected sandbox order in response")

        if not expected_figi or response.get("figi") != expected_figi:
            raise RuntimeError("Sandbox fill belongs to another instrument")

        if "instrumentUid" in response and Identifier(response["instrumentUid"]) != expected_uid:
            raise RuntimeError("Unexpected sandbox instrument UID")

        direction = "ORDER_DIRECTION_" + expected_side

        if expected_side not in {"BUY", "SELL"} or response.get("direction") != direction:
            raise RuntimeError("Unexpected sandbox order direction")

        # All explicit order-state scenarios in this runner submit exactly one lot.
        CheckLots(response, "1", readback=True)

    return response


def Identifier(value) -> str:
    """Reject blank and decorated IDs before comparing bindings or issuing cancellations."""

    if not isinstance(value, str) or not value or value.strip() != value:
        raise RuntimeError("Invalid sandbox identifier")

    return value


def Accounts(client) -> dict:
    """Index the complete inventory, including old and closed accounts."""

    response = rpc(client, "UsersService/GetAccounts", status="ACCOUNT_STATUS_ALL")
    index = {}

    for row in response["accounts"]:
        key = row["id"]

        if key in index:
            raise RuntimeError("Ambiguous sandbox account inventory")

        index[key] = row

    return index


def CheckExisting(previous: dict, current: dict) -> None:
    """Do not fund or certify cleanup against an inconsistent inventory."""

    if any(
        key not in current or any(current[key].get(field) != row.get(field) for field in ("status", "accessLevel"))
        for key, row in previous.items()
    ):
        raise RuntimeError("Existing sandbox accounts changed during acceptance")


def CheckTemporary(current: dict, account: str, name: str) -> None:
    """Require the originally identified temporary account to be open and writable now."""

    named = [key for key, row in current.items() if row.get("name") == name]

    if named != [account]:
        raise RuntimeError("Unverified sandbox account ownership")

    row = current[account]

    try:
        closed_at = _Instant(row.get("closedDate"))

    except (TypeError, ValueError):
        raise RuntimeError("Unverified sandbox account ownership") from None

    if row.get("status") != OPEN or closed_at not in (None, _UNSET_CLOSE):
        raise RuntimeError("Unverified sandbox account ownership")

    if row.get("accessLevel") != FULL_ACCESS:
        raise RuntimeError("Unexpected sandbox account access")


def ActiveOrders(client, account: str) -> tuple[dict[str, dict], dict[str, dict]]:
    """Require two complete inventories and reject duplicates or cross-account orders."""

    regular = rpc(client, "OrdersService/GetOrders", accountId=account)
    stops = rpc(client, "StopOrdersService/GetStopOrders", accountId=account, status="STOP_ORDER_STATUS_ACTIVE")

    return OrderRows(regular, "orders", "orderId", account), OrderRows(stops, "stopOrders", "stopOrderId", account)


def OrderRows(response: dict, key: str, field: str, account: str) -> dict[str, dict]:
    """Index a complete active order list without accepting foreign or ambiguous rows."""

    _CheckRecord(response, account)
    rows = response.get(key, [])

    if (
        (response and key not in response)
        or set(response) - {
            key, "accountId", "brokerAccountId", "hasNext", "nextPageToken", "nextCursor", "partial", "isPartial", "isConsistent",
        }
        or response.get("hasNext", False) is not False
        or any(response.get(field, "") != "" for field in ("nextPageToken", "nextCursor"))
        or not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
    ):
        raise RuntimeError("Incomplete sandbox active order inventory")

    indexed = {}

    for row in rows:
        order_id = Identifier(row.get(field))

        _CheckRecord(row, account)

        if order_id in indexed:
            raise RuntimeError("Unverified sandbox active order")

        indexed[order_id] = row

    return indexed


def InstrumentKeys(row: dict, uid_field: str = "instrumentUid") -> tuple[str, str]:
    """Use instrument identities independently of the position, order or ticker identity."""

    figi, uid = row.get("figi", ""), row.get(uid_field, "")

    if figi == uid or any(
        type(key) is not str or (key and not re.fullmatch(r"[A-Za-z0-9-]+", key)) for key in (figi, uid)
    ):
        raise RuntimeError("Unverified sandbox instrument identity")

    return figi, uid


def ProtectedInstrumentScope(
    client, existing: dict, *, smoke_only: bool = False,
) -> dict[str, tuple[str, str]]:
    """Exclude occupied pairs for focused acceptance. The routine smoke run uses only shares and ETFs."""

    allowed = {}
    bindings = {}
    shared = set()
    catalogue_pairs = set()

    def Observe(row: dict, uid_field: str = "instrumentUid") -> tuple[str, str]:
        """Keep UID bindings strict. Exclude shared FIGIs from the manual trading sample."""

        keys = InstrumentKeys(row, uid_field)

        if all(keys):
            figi, uid = keys
            if bindings.setdefault(uid, keys) != keys:
                raise RuntimeError("Ambiguous sandbox instrument identity")

            previous = bindings.setdefault(figi, keys)
            if previous != keys:
                if previous[0] != figi or (uid_field != "uid" and keys not in catalogue_pairs):
                    raise RuntimeError("Ambiguous sandbox instrument identity")

                shared.add(figi)

        return keys

    classes = {}
    for group in ("Shares", "Etfs", "Bonds", "Futures"):
        for row in client.iList.get(group, {}).values():
            if row.get("figi") and row.get("uid"):
                figi, uid = Observe(row, "uid")
                catalogue_pairs.add((figi, uid))

                if classes.setdefault(figi, group) != group:
                    raise RuntimeError("Ambiguous sandbox instrument class")

                if group in ("Shares", "Etfs") or smoke_only is False:
                    allowed[figi] = allowed[uid] = (figi, uid)

    candidates = [
        row for key, row in client.iList.get("Shares", {}).items()
        if row.get("ticker", key) == "SBER" and row.get("figi") == SMOKE_FIGI
        and row.get("classCode", "TQBR") == "TQBR"
    ]
    if len(candidates) != 1 or SMOKE_FIGI in shared:
        raise RuntimeError("Unverified sandbox test instrument")

    primary = InstrumentKeys(candidates[0], "uid")
    reserved = set()

    if not primary[1]:
        raise RuntimeError("Unverified sandbox test instrument")

    for account, record in existing.items():
        if record["status"] == CLOSED:
            continue

        if record["status"] != OPEN:
            raise RuntimeError("Incomplete sandbox account inventory")

        portfolio = rpc(client, "OperationsService/GetPortfolio", accountId=account)
        positions = rpc(client, "OperationsService/GetPositions", accountId=account)
        regular = rpc(client, "OrdersService/GetOrders", accountId=account)
        stops = rpc(client, "StopOrdersService/GetStopOrders", accountId=account, status="STOP_ORDER_STATUS_ACTIVE")

        if positions.get("limitsLoadingInProgress", False) is not False:
            raise RuntimeError("Incomplete sandbox position inventory")

        for reply, key, required in (
            (portfolio, "positions", True), (portfolio, "virtualPositions", False),
            (positions, "securities", True), (positions, "futures", False), (positions, "options", False),
        ):
            rows = reply.get(key, None if required else [])

            if not isinstance(rows, list):
                raise RuntimeError("Incomplete sandbox position inventory")

            for row in rows:
                _CheckRecord(row, account)
                reserved.update(Observe(row))

        for row in (
            *OrderRows(regular, "orders", "orderId", account).values(),
            *OrderRows(stops, "stopOrders", "stopOrderId", account).values(),
        ):
            reserved.update(Observe(row))

    reserved.update(shared)
    if reserved.intersection(primary):
        raise RuntimeError("Sandbox test instrument overlaps an existing account")

    return {key: keys for key, keys in allowed.items() if not reserved.intersection(keys)}


def CheckCancellation(receipt: dict, field: str, order_id: str) -> None:
    """Require a successful cancellation with no conflicting identifier when echoed."""

    if not _CancellationConfirmed(receipt) or receipt.get(field, order_id) != order_id:
        raise RuntimeError("Unconfirmed sandbox cancellation")


def _NoCashReservation(rows: object) -> bool:
    """Match the isolated lifecycle probe's explicit empty or single zero RUB evidence."""

    if type(rows) is not list:
        return False

    if not rows:
        return True

    return (
        len(rows) == 1 and type(rows[0]) is dict
        and rows[0] == {"currency": "rub", "units": "0", "nano": 0}
        and type(rows[0]["nano"]) is int
    )


def CheckCashOnly(client, account: str, portfolio: dict) -> None:
    """Require usable account snapshots without noncash holdings or reservations."""

    positions = rpc(client, "OperationsService/GetPositions", accountId=account)

    if (
        not {"positions", "totalAmountPortfolio"}.intersection(portfolio)
        or positions.get("limitsLoadingInProgress", False) is not False
        or not _NoCashReservation(positions.get("blocked"))
        or any(positions.get(key, []) != [] for key in ("securities", "futures", "options"))
        or portfolio.get("virtualPositions", []) != []
        or any(
            row.get("instrumentType") != "currency" or row.get("blocked", False) is not False
            or ("blockedLots" in row and not DecodeQuotation(row["blockedLots"], unit="lots").value.is_zero())
            for row in portfolio.get("positions", [])
        )
    ):
        raise RuntimeError("Unverified sandbox holdings or reservations")


def Cleanup(client, account: str, name: str, previous: dict, attempts: set[tuple[str, str]], evidence: TradeEvidence) -> None:
    """Cancel confirmed run orders once and close only after verified absence of activity."""

    current = Accounts(client)
    CheckExisting(previous, current)
    CheckTemporary(current, account, name)

    def OwnedActive() -> set[tuple[str, str]]:
        """Keep the account open on uncertainty or on any order outside the run."""

        regular, stops = ActiveOrders(client, account)
        evidence.CheckActive(regular, "orderId")
        evidence.CheckActive(stops, "stopOrderId")

        if evidence.unresolved:
            raise RuntimeError("Sandbox order ownership unverified")

        return {("orderId", order) for order in regular} | {("stopOrderId", stop) for stop in stops}

    active = OwnedActive()

    try:
        for field, identifier in sorted(active - attempts, reverse=True):
            attempts.add((field, identifier))

            if field == "stopOrderId":
                receipt = rpc(client, "StopOrdersService/CancelStopOrder", accountId=account, stopOrderId=identifier)

            else:
                receipt = rpc(client, "OrdersService/CancelOrder", accountId=account, orderId=identifier)

            CheckCancellation(receipt, field, identifier)

    finally:
        current = Accounts(client)
        CheckExisting(previous, current)
        CheckTemporary(current, account, name)
        survivors = {key: row for key, row in current.items() if key != account}

        for attempt in range(5):
            if not OwnedActive():
                break

            if attempt < 4:
                time.sleep(0.5)

        else:
            raise RuntimeError("Sandbox orders remain active")

        portfolio = rpc(client, "OperationsService/GetPortfolio", accountId=account)
        CheckCashOnly(client, account, portfolio)

        try:
            rpc(client, "SandboxService/CloseSandboxAccount", accountId=account)

        finally:
            # A lost close acknowledgement permits readback only, never a repeated write.
            for attempt in range(5):
                current = Accounts(client)

                CheckExisting(survivors, current)

                row = current.get(account)

                if row is None or (
                    row.get("status") == CLOSED and row.get("name") == name and row.get("accessLevel") == FULL_ACCESS
                ):
                    break

                if attempt < 4:
                    time.sleep(0.5)

            else:
                raise RuntimeError("Sandbox account closure unconfirmed")


def CheckWrite(
    route: str, body: dict, response: requests.Response, *, allow_rejection: bool = False,
    listing: tuple[str, str] | None = None,
) -> dict:
    """Latch uncertain replies before callers can catch the transport error and continue."""

    stop = route == "StopOrdersService/PostStopOrder"

    if allow_rejection and stop and response.status_code == 400:
        # The marketable-stop case accepts this explicit rejection only.
        try:
            rejection = json.loads(
                response.content, object_pairs_hook=_UniqueFields,
                parse_constant=_RejectNonJSONNumber, parse_float=_ParseFiniteFloat,
            )

        except (TypeError, ValueError, RecursionError):
            raise RuntimeError("Ambiguous sandbox rejection") from None

        if (
            isinstance(rejection, dict)
            and rejection.keys() <= {"code", "accountId", "brokerAccountId", "orderRequestId", "message", "description", "details"}
            and body.get("direction") == "STOP_ORDER_DIRECTION_BUY" and body.get("quantity") == "1"
            and body.get("stopOrderType") == "STOP_ORDER_TYPE_STOP_LOSS"
            and type(rejection.get("code")) is int and rejection["code"] == 3
            and all(isinstance(rejection.get(field, ""), str) for field in ("message", "description"))
            and rejection.get("details", []) == []
            and rejection.get("orderRequestId", body.get("orderId")) == body.get("orderId")
            and _MatchesAccount(rejection, body["accountId"])
        ):
            return {}

        raise RuntimeError("Ambiguous sandbox rejection")

    reply = ParseSuccessPayload(response.content, status_code=response.status_code)

    if (
        "code" in reply or "error" in reply
        or reply.get("executionReportStatus") in {"EXECUTION_REPORT_STATUS_REJECTED", "EXECUTION_REPORT_STATUS_CANCELLED"}
        or not _MatchesAccount(reply, body["accountId"]) or not _IsComplete(reply)
    ):
        raise RuntimeError("Unverified sandbox acknowledgement")

    if route in {"OrdersService/CancelOrder", "StopOrdersService/CancelStopOrder"}:
        field = "orderId" if route == "OrdersService/CancelOrder" else "stopOrderId"
        CheckCancellation(reply, field, Identifier(body.get(field)))

        return reply

    Identifier(reply.get("stopOrderId" if stop else "orderId"))

    figi, uid = listing or (body.get("instrumentId"), None)
    if (
        reply.get("figi", figi) != figi
        or (uid and any(reply.get(key, uid) != uid for key in ("instrumentUid", "uid")))
        or reply.get("instrumentId", body.get("instrumentId")) != body.get("instrumentId")
    ):
        raise RuntimeError("Unrelated sandbox acknowledgement")

    for field, request_field in (("orderRequestId", "orderId"), ("direction", "direction")):
        if field in reply and reply[field] != body.get(request_field):
            raise RuntimeError("Unrelated sandbox acknowledgement")

    if not stop:
        CheckLots(reply, body.get("quantity", ""))

    return reply


@contextmanager
def SandboxAccountId(account: str) -> Iterator[None]:
    """Scope the account for the CLI and examples without reading or restoring unrelated variables."""

    key = "TKS_ACCOUNT_ID"
    previous = os.environ.get(key)
    os.environ[key] = account

    try:
        yield

    finally:
        if previous is None:
            os.environ.pop(key, None)

        else:
            os.environ[key] = previous


@contextmanager
def TradeScope(
    account: str, attempts: set[tuple[str, str]], instrument_scope: dict[str, tuple[str, str]] | None = None,
    *, evidence: TradeEvidence | None = None,
):
    """Constrain the package, its CLI and examples to one disposable account and sandbox route."""

    send = requests.Session.send
    failed = False
    allow_rejection = False

    @contextmanager
    def ExpectedRejection():
        """Allow exactly the next write to exercise the marketable-stop rejection path."""

        nonlocal allow_rejection
        allow_rejection = True

        try:
            yield

        finally:
            allow_rejection = False

    def BoundSend(session, request, **kwargs):
        """Block unknown destinations and prevent later trading after an interrupted write."""

        nonlocal allow_rejection, failed
        route = request.url.removeprefix(PREFIX)
        write = route in WRITES

        try:
            if request.method != "POST" or not request.url.startswith(PREFIX):
                raise RuntimeError("Unexpected sandbox destination")

            if not write and request.url not in READ_URLS and route != "MarketDataService/GetTradingStatuses":
                raise RuntimeError("Unexpected sandbox RPC")

            scoped = route == "UsersService/GetMarginAttributes" or route.startswith(
                ("OrdersService/", "StopOrdersService/", "OperationsService/", "SandboxService/")
            )
            try:
                body = json.loads(request.body, object_pairs_hook=_UniqueFields) if scoped else {}

            except (TypeError, ValueError, RecursionError):
                raise RuntimeError("Invalid sandbox request body") from None

            if not isinstance(body, dict):
                raise RuntimeError("Invalid sandbox request body")

            if scoped and (failed or body.get("accountId") != account or not _MatchesAccount(body, account)):
                raise RuntimeError("Sandbox account scope violation")

            listing = None
            if instrument_scope is not None and route in SUBMISSIONS:
                instrument = Identifier(body.get("instrumentId"))
                listing = instrument_scope.get(instrument)

                if (not listing or instrument not in listing or body.get("figi", listing[0]) != listing[0]
                        or any(body.get(key, listing[1]) != listing[1] for key in ("uid", "instrumentUid"))):
                    raise RuntimeError("Sandbox instrument scope violation")

            if route in {"OrdersService/CancelOrder", "StopOrdersService/CancelStopOrder"}:
                field = "orderId" if route == "OrdersService/CancelOrder" else "stopOrderId"
                allowed_fields = {"accountId", field}

                if field == "orderId" and body.get("orderIdType", "ORDER_ID_TYPE_EXCHANGE") == "ORDER_ID_TYPE_EXCHANGE":
                    allowed_fields.add("orderIdType")

                if body.keys() - allowed_fields:
                    raise RuntimeError("Invalid sandbox cancellation scope")

                key = field, Identifier(body.get(field))

                if evidence is not None and key not in evidence.owned:
                    raise RuntimeError("Sandbox order ownership unverified")

                if key in attempts:
                    raise RuntimeError("Repeated sandbox cancellation")

                # A stale order list is not permission to replay a write with an unknown outcome.
                attempts.add(key)

            if {"account_id", "broker_account_id", "order_id", "order_id_type", "stop_order_id", "instrument_id"}.intersection(body):
                raise RuntimeError("Invalid sandbox request body")

            allow = allow_rejection

            if write:
                allow_rejection = False

            submission = SUBMISSIONS.get(route)

            if evidence is not None and submission is not None:
                request_id = Identifier(body.get("orderId"))

                if request_id in evidence.request_ids:
                    raise RuntimeError("Repeated sandbox submission")

                evidence.request_ids.add(request_id)
                evidence.unresolved = True

            response = send(session, request, **kwargs)

            if scoped and ("Content-Range" in response.headers or 200 < response.status_code < 300):
                raise RuntimeError("Incomplete sandbox response")

            if write:
                reply = CheckWrite(route, body, response, allow_rejection=allow, listing=listing)

                if evidence is not None and submission is not None:
                    if reply:
                        exchange = submission, reply[submission]

                        if reply.get("orderRequestId") != request_id or exchange in evidence.owned:
                            raise RuntimeError("Sandbox order ownership unverified")

                        evidence.owned[exchange] = request_id

                    evidence.unresolved = False

            if evidence is not None and route in ACTIVE_ORDER_LISTS and response.status_code == 200:
                key, field = ACTIVE_ORDER_LISTS[route]
                reply = ParseSuccessPayload(response.content, status_code=response.status_code)
                evidence.CheckActive(OrderRows(reply, key, field, account), field)

            return response

        except Exception:
            failed = True

            raise

    with patch.object(requests.Session, "send", BoundSend), SandboxAccountId(account):
        yield ExpectedRejection

    if failed:
        raise RuntimeError("Sandbox request failed")


def market_round_trip(client, instrument):
    """Check both legacy market methods against broker-confirmed fills."""

    trading = rpc(client, "MarketDataService/GetTradingStatus", instrumentId=instrument.get("uid") or instrument["figi"])
    if not trading.get("marketOrderAvailableFlag"):
        raise RuntimeError("Instrument is currently unavailable for market orders")
    for submit, side in ((client.Buy, "BUY"), (client.Sell, "SELL")):
        receipt = submit(lots=1)
        if client._order_submission_failed or not receipt.get("orderId"):
            raise RuntimeError("Market order rejected")
        for attempt in range(10):
            state = rpc(client, "OrdersService/GetOrderState", accountId=client.accountId, orderId=receipt["orderId"],
                        expected_figi=instrument["figi"], expected_uid=instrument.get("uid"), expected_side=side)

            if state["executionReportStatus"] == "EXECUTION_REPORT_STATUS_FILL" and state["lotsExecuted"] == "1":
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"{submit.__name__} did not fill one lot")
        print(f"{submit.__name__}: broker confirmed one filled lot.", flush=True)


def VerifyPortfolioClose(client, instrument):
    """Read a funded position from the installed CLI and verify that closing it flattens the account."""

    figi = instrument["figi"]
    account_id = client.accountId
    client.figi = figi
    receipt = client.Buy(lots=1)

    if client._order_submission_failed or not receipt.get("orderId"):
        raise RuntimeError("Portfolio test purchase rejected")

    def Quantity():
        """Read the number of securities directly from the sandbox portfolio."""

        positions = rpc(client, "OperationsService/GetPortfolio", accountId=account_id)["positions"]

        for position in positions:
            if position["figi"] == figi:
                quantity = position["quantity"]

                return Decimal(quantity["units"]) + Decimal(quantity.get("nano", 0)) / 10**9

        return Decimal(0)

    for _ in range(10):
        if Quantity() > 0:
            break
        time.sleep(1)

    else:
        raise RuntimeError("Sandbox portfolio never showed the purchased position")

    for action in (
        "--overview", "--overview-digest", "--overview-positions", "--overview-orders",
        "--overview-analytics", "--overview-calendar", "--close-trade",
    ):
        # Keep the installed entry point under the same request guard as the API calls.
        argv = ["tksbrokerapi", "--sandbox", "--account-id", account_id, "--figi", figi, action]

        with patch.object(sys, "argv", argv):
            try:
                Main()

            except SystemExit as result:
                if result.code != 0:
                    raise RuntimeError("Portfolio CLI failed") from None

            else:
                raise RuntimeError("Portfolio CLI returned no status")

    for _ in range(10):
        if Quantity() == 0:
            print("Portfolio reports completed and the sandbox confirmed zero securities after --close-trade.", flush=True)

            return

        time.sleep(1)

    raise RuntimeError("Sandbox position remained open after the CLI close command")


def exercise_order(client, allowed_instruments: frozenset[tuple[str, str]] | None = None):
    """Require an accepted, cancelled stop before making any additional submission."""

    client.figi = SMOKE_FIGI
    instrument = client.SearchByFIGI(requestPrice=True)
    quote = instrument["currentPrice"]
    reference = Decimal(str(quote.get("lastPrice") or quote.get("closePrice") or 0))
    tick = Decimal(str(instrument["step"]))
    if reference <= 0 or tick <= 0:
        raise RuntimeError("No reference price or price increment for SBER")
    trading = rpc(client, "MarketDataService/GetTradingStatus", instrumentId=instrument.get("uid") or instrument["figi"])
    print(f"SBER: session={trading.get('tradingStatus')}, limit={trading.get('limitOrderAvailableFlag')}, "
          f"reference={reference}, tick={tick}.", flush=True)

    def verify_stop():
        """Confirm the exact submitted stop is listed and then removed by cancellation."""

        price = float(((reference * Decimal("1.02")) // tick) * tick)
        receipt = client.BuyStop(lots=1, targetPrice=price)

        if client._order_submission_failed or not receipt.get("stopOrderId"):
            raise RuntimeError("BuyStop rejected")

        account = client.accountId
        stop_id = Identifier(receipt["stopOrderId"])
        response = rpc(client, "StopOrdersService/GetStopOrders", accountId=account, status="STOP_ORDER_STATUS_ACTIVE")
        active = OrderRows(response, "stopOrders", "stopOrderId", account).get(stop_id)
        expected_uid = instrument.get("uid")
        expected_order_type = "STOP_ORDER_TYPE_STOP_LIMIT"  # BuyStop uses Limit by default.

        if (
            active is None or active.get("figi") != instrument["figi"]
            or active.get("direction") != "STOP_ORDER_DIRECTION_BUY" or str(active.get("lotsRequested")) != "1"
            or active.get("orderType", expected_order_type) != expected_order_type
            or (expected_uid and active.get("instrumentUid", expected_uid) != expected_uid)
        ):
            raise RuntimeError("New sandbox stop order unverified")

        client.CloseOrders([stop_id], allOrdersIDs=[], allStopOrdersIDs=[stop_id])

        if client._order_submission_failed:
            raise RuntimeError("Unconfirmed stop cancellation")

        response = rpc(client, "StopOrdersService/GetStopOrders", accountId=account, status="STOP_ORDER_STATUS_ACTIVE")

        if stop_id in OrderRows(response, "stopOrders", "stopOrderId", account):
            raise RuntimeError("Stop order still active after cancellation")
        print("BuyStop: one lot accepted, listed and cancelled.", flush=True)

    verify_stop()

    if not trading.get("limitOrderAvailableFlag"):
        # Some instruments may be tradeable outside the primary MOEX session.
        shares = [item for item in client.iList["Shares"].values()
                  if item.get("currency") == "rub" and item.get("apiTradeAvailableFlag")
                  and item.get("buyAvailableFlag") and item.get("lot", 0) > 0
                  and (allowed_instruments is None or (item.get("figi"), item.get("uid")) in allowed_instruments)]
        available = set()
        for start in range(0, len(shares), 100):
            ids = [item["uid"] for item in shares[start:start + 100]]
            statuses = rpc(client, "MarketDataService/GetTradingStatuses", instrumentId=ids)
            available.update(row["instrumentUid"] for row in statuses["tradingStatuses"]
                             if row.get("limitOrderAvailableFlag") and row.get("apiTradeAvailableFlag"))
        print(f"RUB shares flagged for limit orders: {len(available)} of {len(shares)}.", flush=True)
        for item in shares:
            if item["uid"] not in available:
                continue
            client.uid = item["uid"]
            candidate = client.SearchByFIGI(requestPrice=True)
            candidate_quote = candidate["currentPrice"]
            candidate_reference = Decimal(str(candidate_quote.get("lastPrice") or candidate_quote.get("closePrice") or 0))
            candidate_tick = Decimal(str(candidate["step"]))
            if 0 < candidate_reference * item["lot"] < 90000 and 0 < candidate_tick < candidate_reference:
                instrument, quote, reference, tick = candidate, candidate_quote, candidate_reference, candidate_tick
                print(f"Testing one sandbox lot of {item['ticker']}.", flush=True)
                break
        else:
            raise RuntimeError("No suitable sandbox instrument for limit orders")

    floor = Decimal(str(quote.get("limitDown") or 0))
    target = max(reference * Decimal("0.99"), floor + tick)
    target = (target // tick) * tick
    receipt = client.BuyLimit(lots=1, targetPrice=float(target))
    if client._order_submission_failed or not receipt.get("orderId"):
        raise RuntimeError("BuyLimit rejected")
    order_id = receipt["orderId"]
    print("BuyLimit: broker accepted one lot.", flush=True)

    def state():
        """Read the exact submitted order back from the sandbox."""

        return rpc(client, "OrdersService/GetOrderState", accountId=client.accountId, orderId=order_id,
                   expected_figi=instrument["figi"], expected_uid=instrument.get("uid"), expected_side="BUY")

    status = state()["executionReportStatus"]
    if status == "EXECUTION_REPORT_STATUS_NEW":
        client.CloseOrders([order_id], allOrdersIDs=[order_id], allStopOrdersIDs=[])

        if client._order_submission_failed:
            raise RuntimeError("Unconfirmed limit cancellation")

    for attempt in range(8):
        result = state()
        status = result["executionReportStatus"]
        executed = int(result["lotsExecuted"])
        if (status, executed) in {("EXECUTION_REPORT_STATUS_CANCELLED", 0), ("EXECUTION_REPORT_STATUS_FILL", 1)}:
            print(f"GetOrderState: {status}, executed lots: {executed}.", flush=True)
            market_round_trip(client, instrument)
            VerifyPortfolioClose(client, instrument)
            return
        time.sleep(1)
    raise RuntimeError(f"Unexpected final order state: {status}, executed lots: {executed}")


def RequireOptIn() -> None:
    """Do not allow the interpreter to remove the matrix assertions."""

    if not __debug__ or os.environ.get("SANDBOX_TRADE") != "true":
        raise RuntimeError("SANDBOX_TRADE=true and enabled assertions required")


def RunAcceptance(client) -> str:
    """Verify account ownership and report whether account-wide user info was in scope."""

    RequireOptIn()

    client.retry = 0
    client._strict_order_receipts = True
    existing = Accounts(client)
    instrument_scope = ProtectedInstrumentScope(client, existing, smoke_only=True)
    name = f"TKSBrokerAPI test {uuid4().hex[:12]}"
    created = rpc(client, "SandboxService/OpenSandboxAccount", name=name)
    account = Identifier(created.get("accountId"))

    if account in existing:
        raise RuntimeError("A fresh sandbox account ID was required")

    for attempt in range(5):
        current = Accounts(client)
        row = current.get(account)

        if row is not None:
            break

        if attempt < 4:
            time.sleep(0.5)

    CheckTemporary(current, account, name)
    CheckExisting(existing, current)

    attempts = set()
    evidence = TradeEvidence()

    try:
        if set(current) != {*existing, account}:
            raise RuntimeError("Sandbox account inventory changed during acceptance")

        client.accountId = account
        amount = {"currency": "rub", "units": "100000", "nano": 0}
        evidence.unresolved = True
        balance = rpc(client, "SandboxService/SandboxPayIn", accountId=account, amount=amount)["balance"]
        portfolio = rpc(client, "OperationsService/GetPortfolio", accountId=account)

        for value in (balance, portfolio["totalAmountPortfolio"]):
            if (
                value["units"] != amount["units"] or value["currency"].lower() != "rub"
                or type(value["nano"]) is not int or value["nano"] != 0
            ):
                raise RuntimeError("Virtual funding was not confirmed")

        CheckCashOnly(client, account, portfolio)

        if any(ActiveOrders(client, account)):
            raise RuntimeError("Unexpected orders on a new sandbox account")

        evidence.unresolved = False
        current = Accounts(client)
        CheckTemporary(current, account, name)
        CheckExisting(existing, current)

        if set(current) != {*existing, account}:
            raise RuntimeError("Sandbox account inventory changed during acceptance")

        current_scope = ProtectedInstrumentScope(client, existing, smoke_only=True)
        instrument_scope = {key: pair for key, pair in instrument_scope.items() if current_scope.get(key) == pair}

        if SMOKE_FIGI not in instrument_scope:
            raise RuntimeError("Sandbox test instrument identity changed during acceptance")

        allowed_instruments = frozenset(instrument_scope.values())

        with TradeScope(account, attempts, instrument_scope, evidence=evidence) as expected_rejection:
            exercise_order(client, allowed_instruments)
            matrix_path = Path(__file__).with_name("sandbox_matrix.py")
            run = runpy.run_path(str(matrix_path))["RunMatrix"]
            user_info = run(client, rpc, expected_rejection=expected_rejection, allowed_instruments=allowed_instruments)

    finally:
        Cleanup(client, account, name, existing, attempts, evidence)

    if type(user_info) is not bool:
        raise RuntimeError("Missing sandbox matrix result")

    return "PASS_SANDBOX" if user_info else "PASS_SANDBOX_SKIP_USER_INFO_MULTI_ACCOUNT"


def main():
    """Require manual opt-in, contain all report files and suppress private diagnostics."""

    RequireOptIn()

    # The two configured examples require PyYAML. Check before creating any broker resource.
    import_module("yaml")
    prior = logging.root.manager.disable
    logging.disable(logging.CRITICAL)

    try:
        with (
            TemporaryDirectory(prefix="tks-sandbox-") as work, chdir(work),
            open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink),
            SandboxAccountId(""),
        ):
            return RunAcceptance(TinkoffBrokerServer(token=None, sandbox=True))

    finally:
        logging.disable(prior)


if __name__ == "__main__":
    try:
        outcome = main()

    except (Exception, SystemExit):  # noqa: BLE001 - only fixed diagnostics may leave the manual runner.
        raise SystemExit("FAIL_SANDBOX") from None

    print(outcome)
