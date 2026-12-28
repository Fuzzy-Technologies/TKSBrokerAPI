"""On-demand, account-scoped detail views. Never display raw user or token data."""

from math import ceil
from textwrap import wrap

from tksbrokerapi._portfolio import _CashNanos
from tksbrokerapi.connectors.tinvest.terminal import ReadOnlyMarket, Row
from tksbrokerapi.terminal_catalogue import Box, _Stamp
from tksbrokerapi.terminal_positions import Rows, Text
from tksbrokerapi.terminal_tables import _Money, _Number

PAGES = ("summary", "access", "margin", "limits")
_TITLES = (("Summary", "Обзор"), ("Access", "Доступ"), ("Margin", "Маржа"), ("API limits", "Лимиты API"))
_TYPES = {"TINKOFF": ("Brokerage", "Брокерский"), "TINKOFF_IIS": ("IIS", "ИИС"),
          "INVEST_BOX": ("Invest Box", "Инвесткопилка"), "INVEST_FUND": ("Money market fund", "Фонд денежного рынка")}
_CASH = (
    ("liquidPortfolio", "Liquid portfolio", "Ликвидный портфель"),
    ("startingMargin", "Initial margin", "Начальная маржа"),
    ("minimalMargin", "Minimum margin", "Минимальная маржа"),
    ("correctedMargin", "Adjusted margin", "Скорр. маржа"),
    ("amountOfMissingFunds", "Funding shortfall", "Дефицит средств"),
    ("guaranteeForFutures", "Futures collateral", "Гарант. обеспечение"),
)
_FEES = (
    ("ACCOUNT_VALUE_MARGIN_FEE", "Margin fee", "Комиссия за плечо"),
    ("ACCOUNT_VALUE_AMOUNT_WITHOUT_EXTRA_FEE", "Same-fee balance", "Остаток без доплаты"),
)


def _Integer(value: object) -> str:
    return str(value) if type(value) is int and value >= 0 else "—"


def _Methods(items: object) -> str:
    if not isinstance(items, list):
        return "—"
    return ", ".join(Text(name).rsplit("/", 1)[-1] for name in items) or "—"


def Account(
    market: ReadOnlyMarket, portfolio: Row, data: dict[str, Row | None], page: str,
    remaining: float, offset: int, width: int, height: int, ru: bool, local: bool,
) -> tuple[tuple[str, ...], int]:
    """Build scrollable account sections, keeping the navigation row visible."""

    directory = market.directory
    if not directory or len(directory.entries) != 1:
        return (), 0
    selected = directory.entries[0]
    identifier = selected.account.account_id
    fields = market.account_fields
    info = data.get("info") or {}
    masked = "***" + (identifier[-3:] if len(identifier) > 3 and identifier[-3:].isalnum() else "")
    show = remaining > 0 and page == "summary" and len(identifier) + 26 <= width
    tabs = [f"[{pair[ru]}]" if key == page else pair[ru] for key, pair in zip(PAGES, _TITLES, strict=True)]
    title = "← " + "   ".join(tabs) + " →"
    rows: list[str] = []

    def Field(name: str, value: str) -> None:
        safe = value.replace(identifier, masked) if len(identifier) >= 4 else value
        wrapped = wrap(safe, max(10, width - 27)) or ["—"]
        rows.extend(f"{(name if not index else ''):<21} {line}" for index, line in enumerate(wrapped))

    def Pending(key: str) -> str:
        if key not in data:
            return "Загрузка…" if ru else "Loading…"
        return "Недоступно" if ru else "Unavailable"

    def Flag(key: str) -> str:
        value = info.get(key)
        if type(value) is bool:
            return ("Нет" if ru else "No", "Да" if ru else "Yes")[value]
        return "—"

    if page == "summary":
        kind = Text(fields.get("type")).removeprefix("ACCOUNT_TYPE_")
        hint = ("I скрыть" if ru else "I hide") + f" · {ceil(remaining)}s" if show else (
            "I показать на 15 с" if ru else "I reveal for 15s")
        number = identifier if show else masked
        label = "Номер счёта" if ru else "Account ID"
        rows.append(f"{label:<21} {number}   {hint}" if len(number) + len(hint) + 29 <= width
                    else f"{label:<21} {number}")
        Field("Счёт" if ru else "Account", Text(fields.get("name")) + "  ·  " + _TYPES.get(kind, (kind, kind))[ru])
        opened = _Stamp(fields.get("openedDate", ""), local)
        Field("Открыт" if ru else "Open since", opened + ("  UTC" if not local else ""))
        status = "READ ONLY" if market.mode == "readonly" else ("VIRTUAL" if market.mode == "sandbox" else "REAL ORDERS")
        Field("Режим" if ru else "Mode", f"T-Invest  ·  {directory.environment.name}  ·  {status}")
        Field("Тариф" if ru else "Plan", Text(info.get("tariff")) if info else Pending("info"))
        Field("Портфель" if ru else "Portfolio", _Money(portfolio.get("totalAmountPortfolio")))
        Field("Все валюты" if ru else "All cash", _Money(portfolio.get("totalAmountCurrencies")))
        Field("Позиций" if ru else "Positions", str(len(portfolio["positions"])) if "positions" in portfolio else "—")
        rows += ["", "mode   Сменить режим     token   Заменить ключ" if ru else
                 "mode   Switch profile     token   Replace token"]
    elif page == "access":
        Field("Права токена" if ru else "Token access", selected.access.value.upper())
        Field("Переменная" if ru else "Variable", {
            "readonly": "TKS_READONLY_TOKEN", "sandbox": "TKS_SANDBOX_TOKEN", "live": "TKS_TRADING_TOKEN",
        }[market.mode])
        Field("Премиум" if ru else "Premium", Flag("premStatus"))
        Field("Квал. инвестор" if ru else "Qualified investor", Flag("qualStatus"))
        rows.append("Доступ к инструментам" if ru else "Instrument permissions")
        rights = info.get("qualifiedForWorkWith")
        if isinstance(rights, list):
            rows.extend("  · " + Text(right) for right in rights)
            if not rights:
                rows.append("  —")
        else:
            rows.append(Pending("info"))
    elif page == "margin":
        for key, cash in (("margin", _CASH), ("fees", _FEES)):
            details = data.get(key)
            if not details:
                Field((("Маржа" if ru else "Margin") if key == "margin" else ("Комиссия" if ru else "Fee")), Pending(key))
                continue
            for field, en, name in cash:
                Field(name if ru else en, _Money(details[field]) if field in details else "—")
            if key == "margin":
                level = _Number(_CashNanos(details.get("fundsSufficiencyLevel")))
                Field("Достаточность" if ru else "Sufficiency ratio", level)
    else:
        limits = data.get("limits") or {}
        if not limits:
            rows.append(Pending("limits"))
        for item in Rows(limits.get("streamLimits")):
            Field("Потоки" if ru else "Streams",
                  f"{_Integer(item.get('open'))} / {_Integer(item.get('limit'))}   " + _Methods(item.get("streams")))
        for item in Rows(limits.get("unaryLimits")):
            rate = _Integer(item.get("limitPerMinute")) + ("/мин" if ru else "/min")
            if item.get("limitPerSecond"):
                rate += "  " + _Integer(item["limitPerSecond"]) + ("/с" if ru else "/s")
            Field(rate, _Methods(item.get("methods")))
    count = max(1, height - 4)
    last = max(0, len(rows) - count)
    start = min(offset, last)
    note = f"↑ ↓   {start + 1}–{min(len(rows), start + count)} / {len(rows)}" if last else ""
    return Box([title, *rows[start:start + count], note], width, height), last
