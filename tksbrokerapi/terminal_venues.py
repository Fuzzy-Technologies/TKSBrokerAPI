"""Local descriptions for MOEX ASTS boards and identity-preserving search groups."""

import re

from tksbrokerapi.terminal_positions import MISSING, Row, Text

# MOEX, ASTS markets and boards. A board name does not imply account access.
_BOARDS = {
    "TQBR": ("T+ stocks, DRs, funds", "Т+ акции, расписки, паи"),
    "TQTF": ("T+ funds", "Т+ фонды"),
    "TQCB": ("T+ bonds", "Т+ облигации"),
    "TQOB": ("T+ government bonds", "Т+ гособлигации"),
    "TQOD": ("T+ bonds, USD", "Т+ облигации, USD"),
    "TQOY": ("T+ bonds, CNY", "Т+ облигации, CNY"),
    "SMAL": ("Odd lots", "Неполные лоты"),
    "SPEQ": ("Stock futures delivery", "Поставка акций по фьючерсам"),
    "PTEQ": ("Negotiated stocks via CCP", "Адресные сделки с акциями через ЦК"),
    "PTOB": ("Negotiated bonds via CCP", "Адресные сделки с облигациями через ЦК"),
    "PSOB": ("Negotiated bonds", "Адресные сделки с облигациями"),
    "OCBR": ("OTC bonds via CCP", "Внебиржевые облигации через ЦК"),
    "OCTR": ("OTC bonds T+", "Внебиржевые облигации Т+"),
    "PSAU": ("Negotiated placement", "Адресное размещение"),
}
_KINDS = {
    "bond": ("Bond", "Облигация"), "share": ("Share", "Акция"), "etf": ("Fund", "Фонд"),
    "futures": ("Futures", "Фьючерс"), "option": ("Option", "Опцион"), "currency": ("FX", "Валюта"),
}


def VenueLabel(row: Row, ru: bool) -> str:
    """Keep unknown codes visible without guessing their meaning."""

    code = Text(row.get("classCode"))
    exchange = Text(row.get("exchange") or row.get("realExchange")).removeprefix("REAL_EXCHANGE_")
    if code == MISSING:
        return exchange
    if code in _BOARDS:
        return code + " · " + _BOARDS[code][ru]
    if exchange == MISSING:
        exchange = "Нет описания" if ru else "Unknown board"
    return code + " · " + exchange


def Comment(row: Row, ru: bool) -> str:
    """Describe the issue independently of the selected board."""

    kind = Text(row.get("instrumentType") or row.get("instrumentKind")).removeprefix("INSTRUMENT_TYPE_").lower()
    market = Text(row.get("realExchange") or row.get("exchange")).removeprefix("REAL_EXCHANGE_")
    parts = (_KINDS.get(kind, (kind, kind))[ru], market)
    return " · ".join(item for item in parts if item != MISSING) or VenueLabel(row, ru)


def Groups(rows: list[Row]) -> list[list[Row]]:
    """Fold listings by issue, keeping every underlying UID available for explicit selection."""

    groups: dict[tuple[str, str], list[Row]] = {}
    for index, row in enumerate(rows):
        isin = Text(row.get("isin")).strip().upper()
        figi = Text(row.get("figi"))
        if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
            key = ("isin", isin)
        elif figi != MISSING:
            key = ("figi", figi)
        else:
            key = ("row", str(index))
        groups.setdefault(key, []).append(row)
    for group in groups.values():
        group.sort(key=lambda item: Text(item.get("classCode")) not in ("TQBR", "TQCB", "TQOB", "TQTF"))
    return list(groups.values())
