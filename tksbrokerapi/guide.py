"""Describe installed operations offline. Looking up an example never executes it."""

from annotationlib import Format
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, is_dataclass
from enum import StrEnum
from importlib.metadata import PackageNotFoundError, version
from inspect import Parameter, signature
from typing import Any, TypedDict

from tksbrokerapi._version import __version__
from tksbrokerapi.connectors.bonds import (
    LIST_BONDS,
    READ_BOND,
    READ_BOND_ASSET,
    BondSnapshot,
    ReadBondAsset,
    ReadBonds,
)
from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    READ_PORTFOLIO,
    ConnectorSession,
    Environment,
    Operation,
    PortfolioSnapshot,
)
from tksbrokerapi.connectors.discovery import TINVEST, AvailableConnectors
from tksbrokerapi.connectors.history import READ_HISTORY_PAGE, HistoryPage
from tksbrokerapi.connectors.options import READ_OPTION, ReadOption
from tksbrokerapi.connectors.order_book import READ_ORDER_BOOK, ReadOrderBook
from tksbrokerapi.connectors.schedules import READ_TRADING_SCHEDULE, ReadTradingSchedule
from tksbrokerapi.connectors.streams import CHECK_STREAM, SUBSCRIBE, Subscription
from tksbrokerapi.connectors.tinvest.order_controls import OrderResult
from tksbrokerapi.connectors.tinvest.sandbox_pay_in import SandboxPayInReceipt
from tksbrokerapi.depth import OrderBook
from tksbrokerapi.domain.market import Observation
from tksbrokerapi.domain.money import CleanBondValue, Money
from tksbrokerapi.domain.records import TradingCalendar
from tksbrokerapi.tinvest import TInvest


class GuideStatus(StrEnum):
    """A lookup result describes the installation, independently of account access."""

    AVAILABLE = "available"
    UNSUPPORTED = "unsupported"
    UNKNOWN_OPERATION = "unknown_operation"
    UNKNOWN_PROVIDER = "unknown_provider"


class Guide(TypedDict):
    """A JSON-compatible guide to one profile. Unknown topics never imply a missing API."""

    schema_version: int
    package_version: str
    provider: str | None
    environment: str
    account_permissions: str
    status: GuideStatus
    reason: str
    entries: list[dict[str, object]]


@dataclass(frozen=True, slots=True)
class _Recipe:
    """Pair a public callable with the semantics that its Python signature cannot express."""

    key: Operation[Any, Any] | str
    task: str
    function: Callable[..., object]
    result: type
    units: str
    example: str
    effect: str = "broker_read"
    cli: str | None = None
    errors: tuple[str, ...] = ("UnsupportedOperation", "TypeError", "ValueError", "TransportError", "RuntimeError")
    extra_imports: tuple[str, ...] = ()
    provider: str | None = None


def _Recipes(provider: str, sandbox: bool) -> tuple[_Recipe, ...]:
    """Keep connector keys separate from local calculations and T-Invest facade extensions."""

    mode = "--sandbox " if sandbox else ""
    client = f"with TInvest(sandbox={sandbox}, accountId=account_id) as client:\n    "
    holdings = "Signed instrument units, optional lots, UTC observation time"
    portfolio = _Recipe(
        READ_PORTFOLIO, "portfolio", ConnectorSession.Invoke, PortfolioSnapshot, holdings,
        "snapshot = session.Invoke(READ_PORTFOLIO, None)",
        extra_imports=("from tksbrokerapi.connectors.contract import READ_PORTFOLIO",),
    )

    if provider == TINVEST.provider:
        portfolio = _Recipe(
            READ_PORTFOLIO, "portfolio", TInvest.ReadPortfolio, PortfolioSnapshot, holdings,
            client + "snapshot = client.ReadPortfolio()",
            errors=("AccountSelectionError", "TransportError", "TypeError", "ValueError", "RuntimeError"),
        )

    return (
        _Recipe(LIST_BONDS, "bonds", ReadBonds, BondSnapshot, "One row per listing, cash per bond", "ReadBonds(session)"),
        _Recipe(READ_BOND, "bond", ReadBonds, BondSnapshot,
                "Cash per bond. Pass an InstrumentRef for one listing. The default selection requests list_bonds.",
                "ReadBonds(session, instrument)"),
        _Recipe(READ_BOND_ASSET, "asset", ReadBondAsset, BondSnapshot, "Zero or one asset",
                "ReadBondAsset(session, asset_id)"),
        portfolio,
        _Recipe(LIST_ACCOUNTS, "accounts", ConnectorSession.Invoke, tuple, "One AccountRef per account",
                "accounts = session.Invoke(LIST_ACCOUNTS, None)",
                extra_imports=("from tksbrokerapi.connectors.contract import LIST_ACCOUNTS",)),
        _Recipe(READ_HISTORY_PAGE, "history", ConnectorSession.Invoke, HistoryPage,
                "UTC bounds, price and volume units from the HistoryRequest query",
                "page = session.Invoke(READ_HISTORY_PAGE, request)",
                extra_imports=("from tksbrokerapi.connectors.history import READ_HISTORY_PAGE",)),
        _Recipe(READ_ORDER_BOOK, "book", ReadOrderBook, OrderBook, "BookRequest depth in levels per side",
                "book = ReadOrderBook(session, request)"),
        _Recipe(READ_OPTION, "option", ReadOption, Observation, "Strike per underlying unit, expiry in UTC", "ReadOption(session, instrument)"),
        _Recipe(READ_TRADING_SCHEDULE, "schedule", ReadTradingSchedule, TradingCalendar,
                "UTC instants and venue dates", "ReadTradingSchedule(session, request)"),
        _Recipe(CHECK_STREAM, "channel", ConnectorSession.Invoke, bool,
                "Local topic support", "session.Invoke(CHECK_STREAM, topic)", effect="local_computation",
                errors=("UnsupportedOperation", "RuntimeError"),
                extra_imports=("from tksbrokerapi.connectors.streams import CHECK_STREAM",)),
        _Recipe(SUBSCRIBE, "stream", ConnectorSession.Invoke, Subscription,
                "Queue capacity in frames, depth per side, interval as a duration",
                "listener = session.Invoke(SUBSCRIBE, Listen(topic))\nlistener.Close()",
                extra_imports=("from tksbrokerapi.connectors.streams import SUBSCRIBE, Listen",)),
        _Recipe("clean_bond_value", "valuation", CleanBondValue, Money, "Percent of face, bond count, major currency",
                'CleanBondValue(Quotation("98", "percent"), Money("1000", "RUB"), units=2)',
                effect="local_computation", errors=("ValueError",),
                extra_imports=("from tksbrokerapi.domain.money import Money, Quotation",)),
        _Recipe("sandbox_pay_in", "funding", TInvest.SandboxPayIn, SandboxPayInReceipt,
                "Virtual RUB, up to nine decimal places", client + "client.SandboxPayIn(accountId=account_id, amount=amount)",
                effect="sandbox_mutation", cli="tksbrokerapi --sandbox --account-id ID --pay-in AMOUNT",
                errors=("ValueError", "SandboxVerificationError", "SandboxRejected", "SandboxUnresolved", "RuntimeError"),
                provider=TINVEST.provider),
        _Recipe("post_order_async", "order", TInvest.PostOrderAsync, OrderResult,
                "Positive lots, optional settlement currency per share",
                client + 'client.PostOrderAsync(request_id=request_id, instrument_id=instrument_id, direction="Buy", lots=lots)',
                effect="sandbox_mutation" if sandbox else "live_order_submission",
                cli=f"tksbrokerapi orders {mode}--account-id ID submit REQUEST_ID Buy FIGI LOTS",
                errors=("ValueError", "AccountSelectionError", "PermissionError", "OrderEvidenceError", "RuntimeError"),
                provider=TINVEST.provider),
    )


def _Describe(recipe: _Recipe) -> dict[str, object]:
    """Derive imports, defaults, signatures and result fields from the installed contracts."""

    function = recipe.function
    name = function.__qualname__
    parameters = signature(function, annotation_format=Format.STRING)
    defaults = {
        item.name: asdict(item.default) if is_dataclass(item.default) and not isinstance(item.default, type) else item.default
        for item in parameters.parameters.values() if item.default is not Parameter.empty
    }
    result = recipe.result
    names = [item.name for item in fields(result)] if is_dataclass(result) else [
        key for key, value in vars(result).items() if isinstance(value, property)
    ]
    key = recipe.key
    scope = "connector" if isinstance(key, Operation) else "facade" if recipe.provider else "local"

    return {
        "operation": key.name if isinstance(key, Operation) else key,
        "capability": key.capability.value if isinstance(key, Operation) else None,
        "task": recipe.task, "scope": scope, "effect": recipe.effect,
        "installed_api": True, "connector_support": True if isinstance(key, Operation) else None,
        "imports": [f"from {function.__module__} import {name.split('.')[0]}", *recipe.extra_imports],
        "signature": name + parameters.format(quote_annotation_strings=False), "defaults": defaults,
        "cli": recipe.cli, "units": recipe.units, "result_type": result.__name__, "result_fields": names,
        "errors": list(recipe.errors), "example": recipe.example,
    }


def OperationIndex(provider: str, environment: Environment, topic: str | None = None) -> Guide:
    """Return the versioned index or one exact task or operation. No credentials, sessions or I/O to a broker.

    The catalog describes the declared connector bindings and selected examples from the local and facade APIs.
    A successful lookup leaves permissions unknown. Only the application may choose to execute an example.
    """

    if type(provider) is not str or not isinstance(environment, Environment):
        raise TypeError("Select a provider and an explicit Environment")

    if topic is not None and type(topic) is not str:
        raise TypeError("A guide topic must be text")

    if not provider.strip() or topic is not None and not topic.strip():
        raise ValueError("Empty provider or topic")

    try:
        package = version("tksbrokerapi")

    except PackageNotFoundError:
        package = __version__ + ".dev0"

    descriptor = next((item for item in AvailableConnectors() if item.provider == provider), None)
    guide = Guide(
        schema_version=1, package_version=package, provider=provider if descriptor else None,
        environment=environment.value, account_permissions="unknown", status=GuideStatus.AVAILABLE,
        reason="", entries=[],
    )

    if descriptor is None:
        guide["status"], guide["reason"] = GuideStatus.UNKNOWN_PROVIDER, "No installed connector has this provider ID."

        return guide

    profile = next((item for item in descriptor.profiles if item.environment is environment), None)

    if profile is None:
        guide["status"], guide["reason"] = GuideStatus.UNSUPPORTED, "This environment is unavailable for the selected provider."

        return guide

    sandbox = environment is Environment.SANDBOX
    known = False
    selected: dict[Operation[Any, Any] | str, _Recipe] = {}

    for recipe in _Recipes(provider, sandbox):
        key = recipe.key
        operation = key.name if isinstance(key, Operation) else key

        if topic is not None and topic not in (operation, recipe.task):
            continue

        known = True

        if recipe.provider is not None and recipe.provider != provider:
            continue

        if recipe.effect == "sandbox_mutation" and not sandbox:
            continue

        selected[key] = recipe

    # Only identical keys qualify, in the connector's own declaration order.
    guide["entries"] = [_Describe(selected[key]) for key in profile.operations if key in selected]
    guide["entries"].extend(_Describe(item) for key, item in selected.items() if isinstance(key, str))

    if not guide["entries"]:
        if known:
            guide["status"] = GuideStatus.UNSUPPORTED
            guide["reason"] = "The API is installed but this profile does not support the requested operation."

        else:
            guide["status"], guide["reason"] = GuideStatus.UNKNOWN_OPERATION, "This name is outside the installed guide."

    return guide
