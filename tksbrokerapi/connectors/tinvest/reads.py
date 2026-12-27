"""Provider-shared, read-only T-Invest account queries.

Every request is bound to the immutable account and environment in
``SessionConfig``.  The module deliberately has no order, transfer or sandbox
lifecycle operation.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType

from tksbrokerapi.connectors.contract import Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.mapping import _Count, _Text, _Uid
from tksbrokerapi.connectors.tinvest.quotations import (
    DecodeMoneyRows,
    DecodeQuotation,
    EncodeQuotation,
)
from tksbrokerapi.cost_evidence import (
    Evidence,
    EvidenceScope,
    EvidenceStatus,
)
from tksbrokerapi.domain.money import Money, Quotation, _CurrencyCode
from tksbrokerapi.instrument_identity import BuildCatalogue, InstrumentCatalogue, ResolveInstrument
from tksbrokerapi.TKSEnums import TKS_INSTRUMENTS, TKS_LEGACY_OPERATION_LIMIT, TKS_OPERATION_STATES

type JSONValue = (
    None
    | bool
    | int
    | float
    | str
    | tuple["JSONValue", ...]
    | Mapping[str, "JSONValue"]
)
type Post = Callable[[str, Mapping[str, object]], Mapping[str, object]]

_PREFIX = "/tinkoff.public.invest.api.contract.v1."
_ROUTES = {
    "positions": {
        Environment.LIVE: "OperationsService/GetPositions",
        Environment.SANDBOX: "SandboxService/GetSandboxPositions",
    },
    "operations": {
        Environment.LIVE: "OperationsService/GetOperations",
        Environment.SANDBOX: "SandboxService/GetSandboxOperations",
    },
    "cursor": {
        Environment.LIVE: "OperationsService/GetOperationsByCursor",
        Environment.SANDBOX: "SandboxService/GetSandboxOperationsByCursor",
    },
    "withdraw": {
        Environment.LIVE: "OperationsService/GetWithdrawLimits",
        Environment.SANDBOX: "SandboxService/GetSandboxWithdrawLimits",
    },
    "max_lots": {
        Environment.LIVE: "OrdersService/GetMaxLots",
        Environment.SANDBOX: "SandboxService/GetSandboxMaxLots",
    },
}
_OPERATION_STATES = frozenset(TKS_OPERATION_STATES)
_FIGI = re.compile(r"[A-Z0-9]{12}")
_INSTRUMENT_UID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)
_OPERATION_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.([0-9]{1,9}))?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


def _Freeze(value: object) -> JSONValue:
    """Copy provider JSON into a recursively immutable diagnostic value."""

    if value is None or type(value) in (bool, int, float, str):
        return value  # type: ignore[return-value]
    if isinstance(value, list):
        return tuple(_Freeze(item) for item in value)
    if isinstance(value, Mapping) and all(isinstance(key, str) for key in value):
        return MappingProxyType({key: _Freeze(item) for key, item in value.items()})
    raise TypeError("T-Invest read response must contain JSON values")


def _Scope(config: SessionConfig, route: str) -> EvidenceScope:
    """Record the exact account, route and observation time for one read."""

    return EvidenceScope(config.account, route, datetime.now(UTC))


def _URL(config: SessionConfig, route: str) -> str:
    """Build one provider REST URL from the immutable session endpoint."""

    return f"{config.endpoint.rstrip('/')}{_PREFIX}{route}"


def _IsComplete(payload: Mapping[str, object], *, cursor_page: bool = False) -> bool:
    """Check explicit completeness markers while allowing cursor pagination when requested."""

    return (
        payload.get("isPartial", False) is False
        and payload.get("partial", False) is False
        and payload.get("isConsistent", True) is True
        and payload.get("nextPageToken", "") in ("", None)
        and (cursor_page or (
            payload.get("hasNext", False) is False and payload.get("nextCursor", "") in ("", None)
        ))
    )


def _Record(
    config: SessionConfig, payload: object, *, required_scope: str | None = None,
    cursor_page: bool = False, instrument_id: str | None = None,
) -> Mapping[str, object]:
    """Reject explicit errors, foreign scopes and incomplete envelopes."""

    if not isinstance(payload, Mapping) or "error" in payload or "code" in payload:
        raise ValueError("invalid T-Invest read response")
    if not _IsComplete(payload, cursor_page=cursor_page):
        raise ValueError("T-Invest read response is incomplete")

    if (
        payload.get("provider", config.account.provider) != config.account.provider
        or payload.get("environment", config.account.environment) != config.account.environment
    ):
        raise ValueError("T-Invest response belongs to another provider or environment")

    if instrument_id is not None and payload.get("instrumentId", instrument_id) != instrument_id:
        raise ValueError("T-Invest response belongs to another instrument")

    account = config.account.account_id
    if any(
        payload.get(field, account) != account
        for field in ("accountId", "brokerAccountId")
    ):
        raise ValueError("T-Invest response belongs to another account")
    if required_scope is not None and payload.get(required_scope) != account:
        raise ValueError("T-Invest response is missing its account scope")
    return payload


def ReadInstrumentCatalogue(
    config: SessionConfig, post: Post, *, sections: Iterable[str] = tuple(TKS_INSTRUMENTS),
) -> InstrumentCatalogue:
    """Fetch complete instrument groups and index distinct listings for this endpoint."""

    groups = tuple(sections)

    if not groups or len(set(groups)) != len(groups) or any(group not in TKS_INSTRUMENTS for group in groups):
        raise ValueError("Invalid T-Invest instrument catalogue groups")

    listing = []

    for section in groups:
        response = _Record(config, post(
            _URL(config, "InstrumentsService/" + section), {"instrumentStatus": "INSTRUMENT_STATUS_ALL"},
        ))
        rows = response.get("instruments")

        if not isinstance(rows, list):
            raise ValueError("Incomplete instrument catalogue")

        instruments = []

        for value in rows:
            row = dict(_Record(config, value))
            uid = _Uid(row)

            if "instrumentId" in row:
                CheckInstrumentAliases((row,), uid=uid, figi=_Text(row, "figi"))

            if uid:
                row["uid"] = uid

            instruments.append(row)

        listing.append((section, instruments))

    return BuildCatalogue(listing)


def CatalogueInstrumentUID(catalogue: InstrumentCatalogue, figi: str, *, uid: str = "") -> str:
    """Require positive UID evidence for the selected FIGI."""

    row = ResolveInstrument(catalogue, figi=figi, uid=uid)
    selected = _Uid(row)

    if selected is None:
        raise ValueError("Instrument catalogue has no UID for this FIGI")

    return selected


def ResolveReadingInstrument(config: SessionConfig, post: Post, instrument_id: str) -> tuple[str, str | None, str | None]:
    """Pin a canonical FIGI to its UID and preserve explicitly opaque read IDs."""

    if _FIGI.fullmatch(instrument_id):
        uid = CatalogueInstrumentUID(ReadInstrumentCatalogue(config, post), instrument_id)
        return uid, uid, instrument_id

    return instrument_id, instrument_id if _INSTRUMENT_UID.fullmatch(instrument_id) else None, None


def CheckInstrumentAliases(
    records: Iterable[Mapping[str, object]], *, uid: str | None, figi: str | None, instrument_id: str | None = None,
) -> None:
    """Check supplied aliases against the dispatch and each other across consumed records."""

    uids = {uid} if uid else set()
    figis = {figi} if figi else set()
    identifiers = set()

    for row in records:
        if reported_uid := _Uid(row):
            uids.add(reported_uid)

        if reported_figi := _Text(row, "figi"):
            figis.add(reported_figi)

        if reported_id := _Text(row, "instrumentId"):
            identifiers.add(reported_id)

    if len(uids) > 1 or len(figis) > 1 or identifiers - (uids | figis | {instrument_id}):
        raise ValueError("Conflicting T-Invest instrument identifiers")


def _SignedCount(row: Mapping[str, object], field: str) -> int | None:
    """Decode a signed int64 balance without accepting booleans or fractions."""

    value = row.get(field)

    if value is None:
        return None

    if isinstance(value, str):
        digits = value.removeprefix("-")

        if value.isascii() and digits.isdecimal() and len(digits) <= 19:
            value = int(value)

    if type(value) is not int or not -(2**63) <= value < 2**63:
        raise ValueError(f"invalid T-Invest {field}")

    return value


def _MoneyRows(
    config: SessionConfig, value: object, *, nonnegative: bool = False,
) -> tuple[Money, ...]:
    """Decode distinct currencies and optionally require available/reserved cash."""

    if not isinstance(value, list):
        raise TypeError("T-Invest money collection must be a list")
    return DecodeMoneyRows((_Record(config, raw) for raw in value), nonnegative=nonnegative)


@dataclass(frozen=True, slots=True)
class PositionBalance:
    """One exact non-cash position from GetPositions."""

    kind: str
    instrument_id: str
    figi: str | None
    balance: int
    blocked: int
    raw: Mapping[str, JSONValue]


@dataclass(frozen=True, slots=True)
class PositionsSnapshot:
    """Cash and instrument balances; an empty tuple is an observed empty set."""

    money: tuple[Money, ...]
    blocked_money: tuple[Money, ...]
    securities: tuple[PositionBalance, ...]
    futures: tuple[PositionBalance, ...]
    options: tuple[PositionBalance, ...]


@dataclass(frozen=True, slots=True)
class OperationHistory:
    """A complete immutable range or cursor window."""

    scope: EvidenceScope
    items: tuple[Mapping[str, JSONValue], ...]
    pages: int


@dataclass(frozen=True, slots=True)
class OperationsRequest:
    """A bounded history interval and optional provider filters."""

    from_time: datetime
    to_time: datetime
    state: str = "OPERATION_STATE_EXECUTED"
    instrument_id: str | None = None

    def __post_init__(self) -> None:
        """Require an increasing aware interval and valid provider filters."""

        for value in (self.from_time, self.to_time):
            if not isinstance(value, datetime) or value.utcoffset() is None:
                raise ValueError("operation interval requires timezone-aware datetimes")

            instant = value.astimezone(UTC)

            if instant.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
                raise ValueError("operation interval includes a nonexistent local time")

        if self.from_time.astimezone(UTC) >= self.to_time.astimezone(UTC):
            raise ValueError("operation interval must be increasing")
        if not isinstance(self.state, str) or self.state not in _OPERATION_STATES:
            raise ValueError("invalid operation state")
        if self.instrument_id is not None and (
            not isinstance(self.instrument_id, str)
            or not self.instrument_id
            or self.instrument_id != self.instrument_id.strip()
        ):
            raise ValueError("invalid operation instrument")


@dataclass(frozen=True, slots=True)
class CursorRequest:
    """A cursor history query with local page and provider-page bounds."""

    interval: OperationsRequest
    limit: int = 100
    max_pages: int = 100

    def __post_init__(self) -> None:
        """Require a typed interval and bounded positive page controls."""

        if not isinstance(self.interval, OperationsRequest):
            raise TypeError("cursor query requires an operations interval")
        OperationsRequest.__post_init__(self.interval)
        if type(self.limit) is not int or not 1 <= self.limit <= 1000:
            raise ValueError("cursor page limit must be from 1 to 1000")
        if type(self.max_pages) is not int or not 1 <= self.max_pages <= 1000:
            raise ValueError("cursor page bound must be from 1 to 1000")


@dataclass(frozen=True, slots=True)
class WithdrawalLimits:
    """Exact withdrawal balances, keeping observed zero distinct from absence."""

    scope: EvidenceScope
    available: tuple[Money, ...]
    blocked: tuple[Money, ...]
    blocked_guarantee: tuple[Money, ...]


@dataclass(frozen=True, slots=True)
class MaxLotsRequest:
    """Request provider lot ceilings for one instrument and optional price."""

    instrument_id: str
    price: Quotation | None = None

    def __post_init__(self) -> None:
        """Require an unpadded instrument ID and an optional positive price."""

        if (
            not isinstance(self.instrument_id, str)
            or not self.instrument_id
            or self.instrument_id != self.instrument_id.strip()
        ):
            raise ValueError("max-lots request requires an unpadded instrument ID")
        if self.price is not None and (
            not isinstance(self.price, Quotation) or self.price.value <= 0
        ):
            raise ValueError("max-lots price must be positive")

        if self.price is not None and self.price.unit not in ("percent", "points"):
            _CurrencyCode(self.price.unit)


@dataclass(frozen=True, slots=True)
class MaxLots:
    """Separate regular and margin limits; None means a field was unavailable."""

    scope: EvidenceScope
    buy_max_lots: int | None
    buy_max_market_lots: int | None
    sell_max_lots: int | None
    buy_money_amount: Money | None
    buy_margin_max_lots: int | None
    buy_margin_max_market_lots: int | None
    sell_margin_max_lots: int | None
    buy_margin_money_amount: Money | None


def ReadPositions(config: SessionConfig, post: Post) -> Evidence[PositionsSnapshot]:
    """Read exact cash and signed instrument balances for the bound account."""

    route = _ROUTES["positions"][config.account.environment]
    payload = _Record(
        config,
        post(_URL(config, route), {"accountId": config.account.account_id}),
        required_scope="accountId",
    )
    scope = _Scope(config, route)
    if type(payload.get("limitsLoadingInProgress")) is not bool:
        raise TypeError("T-Invest positions must expose loading status")
    if payload["limitsLoadingInProgress"]:
        return Evidence(
            EvidenceStatus.UNAVAILABLE,
            scope,
            reason="position limits are still loading",
        )

    def Holdings(field: str) -> tuple[PositionBalance, ...]:
        """Decode one identity-unique provider position collection."""

        values = payload.get(field, [])
        if not isinstance(values, list):
            raise TypeError(f"T-Invest {field} must be a list")
        rows: list[PositionBalance] = []
        seen: set[str] = set()
        for raw in values:
            row = _Record(config, raw)
            uid, figi = _Text(row, "instrumentUid"), _Text(row, "figi")
            identity = uid or figi
            if identity is None or identity in seen:
                raise ValueError("missing or duplicate T-Invest position identity")
            balance, blocked = _SignedCount(row, "balance"), _Count(row, "blocked")
            if balance is None or blocked is None:
                raise ValueError("T-Invest position requires balance and blocked units")
            seen.add(identity)
            frozen = _Freeze(row)
            assert isinstance(frozen, Mapping)
            rows.append(
                PositionBalance(field, identity, figi, balance, blocked, frozen)
            )
        return tuple(rows)

    value = PositionsSnapshot(
        _MoneyRows(config, payload.get("money", [])),
        _MoneyRows(config, payload.get("blocked", []), nonnegative=True),
        Holdings("securities"),
        Holdings("futures"),
        Holdings("options"),
    )
    return Evidence(EvidenceStatus.OBSERVED, scope, value)


def _Interval(request: OperationsRequest, *, cursor: bool) -> dict[str, object]:
    """Encode a validated UTC operation interval for either provider method."""

    OperationsRequest.__post_init__(request)
    body: dict[str, object] = {
        "from": request.from_time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "to": request.to_time.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "state": request.state,
    }
    if request.instrument_id is not None:
        body["instrumentId" if cursor else "figi"] = request.instrument_id
    return body


def _CheckCursorInstrument(row: Mapping[str, object], instrument: str) -> None:
    """Compare only identifiers in the requested namespace, without a catalogue lookup."""

    if _INSTRUMENT_UID.fullmatch(instrument):
        uid = _Text(row, "instrumentUid")

        if uid is not None and uid.lower() != instrument.lower():
            raise ValueError("T-Invest operation belongs to another instrumentUid")

    elif "_" in instrument:
        ticker, board = _Text(row, "ticker"), _Text(row, "classCode")

        if ticker and board and f"{ticker}_{board}" != instrument:
            raise ValueError("T-Invest operation belongs to another instrument or trading board")

    elif _Text(row, "figi") not in (None, instrument):
        raise ValueError("T-Invest operation belongs to another instrument (figi)")


def _OperationItem(
    config: SessionConfig, value: object, *, cursor: bool, interval: OperationsRequest,
) -> tuple[str, Mapping[str, JSONValue]]:
    """Check the supplied operation fields against the requested scope and interval."""

    # The v1 range Operation has no account field. Its request binds the
    # account, while cursor OperationItem must echo broker_account_id.
    row = _Record(
        config, value, required_scope="brokerAccountId" if cursor else None,
        instrument_id=interval.instrument_id if cursor else None,
    )
    identity = _Text(row, "id")

    if identity is None:
        raise ValueError("T-Invest operation requires an ID")

    if interval.instrument_id is not None:
        if cursor:
            _CheckCursorInstrument(row, interval.instrument_id)

        elif row.get("figi") not in (None, "", interval.instrument_id):
            raise ValueError("T-Invest operation belongs to another FIGI")

    if interval.state != "OPERATION_STATE_UNSPECIFIED" and row.get("state", interval.state) != interval.state:
        raise ValueError("T-Invest operation contradicts the requested state")

    date = row.get("date")

    if date is not None:
        stamp = _OPERATION_TIME.fullmatch(date) if isinstance(date, str) else None

        if stamp is None:
            raise ValueError("invalid T-Invest operation timestamp")

        instant = datetime.fromisoformat(stamp[0])
        start, end = interval.from_time.astimezone(UTC), interval.to_time.astimezone(UTC)
        # Protobuf timestamps have nanosecond precision; datetime retains only microseconds.
        submicroseconds = (stamp[1] or "")[6:].rstrip("0")

        if not start <= instant <= end or (instant == end and submicroseconds):
            raise ValueError("T-Invest operation lies outside the requested interval")

    frozen = _Freeze(row)
    assert isinstance(frozen, Mapping)

    return identity, frozen


def ReadOperations(
    config: SessionConfig, request: OperationsRequest, post: Post
) -> OperationHistory:
    """Read one legacy range and reject responses that hit the provider's 1000-row ceiling."""

    route = _ROUTES["operations"][config.account.environment]
    body = {"accountId": config.account.account_id, **_Interval(request, cursor=False)}
    payload = _Record(config, post(_URL(config, route), body))
    values = payload.get("operations")
    if not isinstance(values, list):
        raise TypeError("T-Invest operations must be a list")
    if len(values) >= TKS_LEGACY_OPERATION_LIMIT:
        raise ValueError("T-Invest operations reached the legacy limit; use ReadOperationsByCursor")
    items: list[Mapping[str, JSONValue]] = []
    seen: set[str] = set()
    for value in values:
        identity, item = _OperationItem(config, value, cursor=False, interval=request)
        if identity in seen:
            raise ValueError("duplicate T-Invest operation")
        seen.add(identity)
        items.append(item)
    return OperationHistory(_Scope(config, route), tuple(items), 1)


def ReadOperationsByCursor(
    config: SessionConfig, request: CursorRequest, post: Post
) -> OperationHistory:
    """Read bounded cursor pages and deduplicate only identical overlaps."""

    CursorRequest.__post_init__(request)
    route = _ROUTES["cursor"][config.account.environment]
    base = {
        "accountId": config.account.account_id,
        **_Interval(request.interval, cursor=True),
        "limit": request.limit,
    }
    cursor = ""
    seen_cursors: set[str] = set()
    items: dict[str, Mapping[str, JSONValue]] = {}
    pages = 0
    # The ledger reconciler validates an already collected page stream against
    # independent posting evidence. This public reader must instead validate
    # each provider page before following its cursor, so reusing that consumer
    # would delay account-scope failures until after additional broker I/O.
    while True:
        if pages >= request.max_pages:
            raise ValueError("T-Invest operations exceeded the page bound")
        body = {**base, "cursor": cursor}
        payload = _Record(
            config, post(_URL(config, route), body), cursor_page=True, instrument_id=request.interval.instrument_id,
        )
        pages += 1
        values, has_next = payload.get("items"), payload.get("hasNext")

        if not isinstance(values, list) or type(has_next) is not bool:
            raise TypeError("T-Invest cursor page requires items and hasNext")

        if len(values) > request.limit:
            raise ValueError("T-Invest operations exceeded the requested page limit")

        for value in values:
            identity, item = _OperationItem(config, value, cursor=True, interval=request.interval)
            previous = items.get(identity)
            if previous is not None and previous != item:
                raise ValueError("T-Invest operation changed on overlapping pages")
            items.setdefault(identity, item)
        next_cursor = payload.get("nextCursor", "")
        if not has_next:
            if next_cursor not in ("", None):
                raise ValueError(
                    "terminated T-Invest cursor page exposes a continuation"
                )
            break
        if (
            not isinstance(next_cursor, str)
            or not next_cursor
            or next_cursor == cursor
            or next_cursor in seen_cursors
        ):
            raise ValueError("missing or repeated T-Invest operations cursor")
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    return OperationHistory(_Scope(config, route), tuple(items.values()), pages)


def ReadWithdrawLimits(config: SessionConfig, post: Post) -> WithdrawalLimits:
    """Read exact nonnegative available and reserved currency balances."""

    route = _ROUTES["withdraw"][config.account.environment]
    payload = _Record(
        config, post(_URL(config, route), {"accountId": config.account.account_id})
    )
    return WithdrawalLimits(
        _Scope(config, route),
        _MoneyRows(config, payload.get("money"), nonnegative=True),
        _MoneyRows(config, payload.get("blocked"), nonnegative=True),
        _MoneyRows(config, payload.get("blockedGuarantee"), nonnegative=True),
    )


def ReadMaxLots(config: SessionConfig, request: MaxLotsRequest, post: Post) -> MaxLots:
    """Read distinct regular and margin lot ceilings without placing an order."""

    MaxLotsRequest.__post_init__(request)
    route = _ROUTES["max_lots"][config.account.environment]
    instrument_id, uid, figi = ResolveReadingInstrument(config, post, request.instrument_id)
    body: dict[str, object] = {
        "accountId": config.account.account_id,
        "instrumentId": instrument_id,
    }
    if request.price is not None:
        body["price"] = EncodeQuotation(request.price)

    records = []

    def Record(value: object) -> Mapping[str, object]:
        """Bind every reported limit and amount to the requested instrument."""

        row = _Record(config, value, instrument_id=instrument_id)
        records.append(row)
        return row

    payload = Record(post(_URL(config, route), body))
    raw_currency = payload.get("currency")

    if not isinstance(raw_currency, str):
        raise TypeError("T-Invest maximum lots require a currency")

    currency = _CurrencyCode(raw_currency)

    if request.price is not None:
        price = request.price

        if price.unit not in ("percent", "points") and _CurrencyCode(price.unit) != currency:
            raise ValueError("T-Invest maximum-lots currency differs from the limit")

        if "price" in payload and DecodeQuotation(Record(payload["price"]), unit=price.unit) != price:
            raise ValueError("T-Invest maximum-lots response changed the requested price")

    buy = Record(payload.get("buyLimits", {}))
    buy_margin = Record(payload.get("buyMarginLimits", {}))
    sell = Record(payload.get("sellLimits", {}))
    sell_margin = Record(payload.get("sellMarginLimits", {}))

    def BuyingPower(row: Mapping[str, object]) -> Money | None:
        """Apply the response currency to the quotation-valued buying power."""

        raw = row.get("buyMoneyAmount")

        if raw is None:
            return None

        quotation = DecodeQuotation(Record(raw), unit=currency)

        if quotation.value < 0:
            raise ValueError("T-Invest maximum-lots buying power must be nonnegative")

        return Money(quotation.value, currency)

    result = MaxLots(
        _Scope(config, route),
        _Count(buy, "buyMaxLots"),
        _Count(buy, "buyMaxMarketLots"),
        _Count(sell, "sellMaxLots"),
        BuyingPower(buy),
        _Count(buy_margin, "buyMaxLots"),
        _Count(buy_margin, "buyMaxMarketLots"),
        _Count(sell_margin, "sellMaxLots"),
        BuyingPower(buy_margin),
    )
    CheckInstrumentAliases(records, uid=uid, figi=figi, instrument_id=instrument_id)
    return result
