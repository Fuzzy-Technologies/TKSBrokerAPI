"""Keep catalogue rows and resolve all explicit instrument selectors together."""

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy

from tksbrokerapi.TKSEnums import TKS_INSTRUMENTS


class InstrumentSelectionError(ValueError, RuntimeError):
    """Expose the failure reason and any candidates in stable display order."""

    def __init__(self, reason: str, candidates: tuple[dict, ...] = (), *, message: str = "") -> None:
        """Keep machine-readable reasons separate from the human diagnostic."""

        self.reason = reason
        self.candidates = candidates
        messages = {
            "NotFound": "Instrument not found",
            "Conflict": "Instrument selectors must refer to the same instrument",
            "Ambiguous": "Instrument selection is ambiguous",
        }
        super().__init__(message or messages[reason])


def _Identity(row: dict, fallback_ticker: str = "") -> tuple[str, str, str, str]:
    """Validate the raw fields shared by indexing and collision keys."""

    if not isinstance(row, dict):
        raise TypeError("Invalid instrument catalogue row")

    ticker = row.get("ticker", fallback_ticker)
    figi, uid, class_code = (row.get(field, "") for field in ("figi", "uid", "classCode"))

    for field, value in (("ticker", ticker), ("FIGI", figi), ("UID", uid), ("classCode", class_code)):
        if not isinstance(value, str) or value.strip() != value or (value and not value.isprintable()):
            raise ValueError(f"Invalid instrument catalogue {field}")

    if not ticker:
        raise ValueError("Missing instrument catalogue ticker")

    return ticker, figi, uid, class_code


def _Repeated(seen: dict, section: str, row: dict, figi: str, uid: str) -> bool:
    """Deduplicate by UID, or by FIGI when a legacy row has no UID."""

    field, value = ("UID", uid) if uid else ("FIGI", figi)
    entry = section, row

    if not value:
        return False

    previous = seen.setdefault((field, value), entry)
    if previous != entry:
        raise ValueError(f"Conflicting instrument catalogue records for {field} {value!r}")

    return previous is not entry


class _InstrumentIndex:
    """Hold row references with exact IDs and case-insensitive venue symbols."""

    def __init__(self, catalogue: dict) -> None:
        """Index native IDs separately from exchange tickers and board codes."""

        self.rows = []
        self.matches = defaultdict(set)
        self.sections = {}
        seen = {}

        for section, entries in catalogue.items():
            if not isinstance(entries, dict):
                raise TypeError("Invalid instrument catalogue section")

            self.sections[section] = entries, len(entries)

            for key, row in entries.items():
                identity = _Identity(row, key)
                ticker, figi, uid, class_code = identity

                if _Repeated(seen, section, row, figi, uid):
                    continue

                record = len(self.rows)
                self.rows.append((section, key, row, identity))

                IndexListing(self.matches, record, ticker=ticker, class_code=class_code, figi=figi, uid=uid)

    def CheckSections(self, catalogue: dict) -> None:
        """Detect added, removed and replaced sections without scanning rows."""

        if isinstance(catalogue, InstrumentCatalogue) and catalogue._changed[0]:
            raise InstrumentSelectionError("Conflict", message="Indexed ticker, FIGI, UID or class code changed")

        if len(catalogue) != len(self.sections) or any(
            catalogue.get(section) is not entries or len(entries) != count
            for section, (entries, count) in self.sections.items()
        ):
            raise InstrumentSelectionError("Conflict")

    def Row(self, catalogue: dict, record: int) -> dict:
        """Reject changes to a matching row made after it was indexed."""

        section, key, row, identity = self.rows[record]

        if catalogue[section].get(key) is not row or _Identity(row, key) != identity:
            raise InstrumentSelectionError("Conflict", message="Indexed ticker, FIGI, UID or class code changed")

        return row

    def Candidates(self, catalogue: dict, records: set[int]) -> tuple[dict, ...]:
        """Preserve diagnostic order across provider response permutations."""

        ordered = sorted(records, key=lambda record: (self.rows[record][3], self.rows[record][0]))
        return tuple(self.Row(catalogue, record) for record in ordered)


class _IndexedFields(dict):
    """Invalidate a shared index on edits to a section or its identity fields.

    Checking only the selected row cannot detect another row gaining that
    ticker. Keep lookups constant-time even for large bond reports.
    """

    __slots__ = ("_changed", "_section")

    def __init__(self, values, changed: list[bool], *, section: bool = False) -> None:
        """Share a single invalidation flag across all sections and rows."""

        super().__init__(values)
        self._changed = changed
        self._section = section

    def _Invalidate(self, key):
        """Watch all section keys but only the indexed fields of each row."""

        if self._section or key in ("ticker", "figi", "uid", "classCode"):
            self._changed[0] = True

    def __setitem__(self, key, value):
        """Invalidate before replacing an indexed entry."""

        self._Invalidate(key)
        super().__setitem__(key, value)

    def __delitem__(self, key):
        """Invalidate before deleting an indexed entry."""

        self._Invalidate(key)
        super().__delitem__(key)

    def pop(self, key, *default):
        """Remove an entry and flag the change if it existed."""

        if key in self:
            self._Invalidate(key)
        return super().pop(key, *default)

    def popitem(self):
        """Remove the last entry and check its key."""

        key, value = super().popitem()
        self._Invalidate(key)
        return key, value

    def clear(self):
        """Mark a cleared mapping as requiring a new catalogue."""

        self._changed[0] = True
        super().clear()

    def setdefault(self, key, default=None):
        """Flag a potential insertion of a missing key."""

        if key not in self:
            self._Invalidate(key)
        return super().setdefault(key, default)

    def update(self, *args, **kwargs):
        """Apply all changes through the same key checks as single writes."""

        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def __ior__(self, other):
        """Track in-place mapping unions like updates."""

        self.update(other)
        return self

    def __deepcopy__(self, memo):
        """Return independent ordinary dictionaries for detached rows."""

        return deepcopy(dict(self), memo)


class InstrumentCatalogue(dict):
    """Legacy nested dictionary with a reusable index for one loaded snapshot."""

    def __init__(self, sections: dict[str, dict[str, dict]]) -> None:
        """Track edits to the compatibility view while reusing its index."""

        self._changed = [False]
        super().__init__({
            section: _IndexedFields(
                ((key, _IndexedFields(row, self._changed)) for key, row in rows.items()),
                self._changed, section=True,
            ) for section, rows in sections.items()
        })
        self._index = _InstrumentIndex(self)

    def __deepcopy__(self, memo):
        """Build a fresh index over the independent snapshot."""

        return InstrumentCatalogue(deepcopy(dict(self), memo))

    def CheckIdentities(self) -> None:
        """Verify the complete index before publishing this snapshot."""

        self._index.CheckSections(self)

        for record in range(len(self._index.rows)):
            self._index.Row(self, record)


def BuildCatalogue(listing: Iterable[tuple[str, list[dict]]]) -> InstrumentCatalogue:
    """Keep legacy keys for unique tickers and all rows for colliding tickers.

    Repeated identical rows in one group collapse. A conflicting UID or
    conflicting FIGI-only rows, missing identity, or invalid group rejects
    the snapshot. Distinct UIDs can share a FIGI. A reported lot of zero
    preserves the listing but supplies no executable size.
    """

    sections = {}
    seen = {}

    for section, rows in listing:
        if section not in TKS_INSTRUMENTS or section in sections or not isinstance(rows, list):
            raise ValueError(f"Invalid instrument catalogue section {section!r}")

        distinct = []

        for row in rows:
            ticker, figi, uid, _ = _Identity(row)

            if not (uid or figi):
                raise ValueError(f"Missing UID and FIGI for instrument {ticker!r}")

            if "lot" in row and (type(row["lot"]) is not int or row["lot"] < 0):
                raise ValueError("Invalid instrument sizing data")

            if not _Repeated(seen, section, row, figi, uid):
                native_key = ("UID", uid) if uid else ("FIGI", figi)
                distinct.append((ticker, native_key, row))

        counts = Counter(ticker.upper() for ticker, _, _ in distinct)
        reserved = {ticker for ticker, _, _ in distinct}
        entries = sections[section] = {}

        for ticker, native_key, row in distinct:
            key = ticker

            if counts[ticker.upper()] > 1:
                key = "@" + json.dumps((ticker, *native_key), ensure_ascii=False, separators=(",", ":"))

                while key in reserved:
                    key = "@" + key

            entries[key] = row

    return InstrumentCatalogue(sections)


def ResolveInstrument(
    catalogue: dict, *, ticker: str = "", figi: str = "", uid: str = "", class_code: str = "", symbol: str = "",
    aliases: dict[str, str] | None = None,
) -> dict:
    """Resolve the intersection of all supplied selectors to one row.

    An untyped symbol may denote a ticker, FIGI or UID. A ticker, native ID
    or symbol is required. A class code can further constrain the selection.
    """

    index = catalogue._index if isinstance(catalogue, InstrumentCatalogue) else _InstrumentIndex(catalogue)
    index.CheckSections(catalogue)
    record = ResolveListing(
        index.matches, ticker=ticker, figi=figi, uid=uid, class_code=class_code, symbol=symbol, aliases=aliases,
        describe=lambda records: index.Candidates(catalogue, records),
    )
    row = index.Row(catalogue, record)
    section, _, _, (_, selected_figi, selected_uid, _) = index.rows[record]
    CheckFallbackFIGI(index.matches, selected_figi, selected_uid, lambda records: index.Candidates(catalogue, records))

    return row if "type" in row else dict(row, type=section)


def SharedFIGI(catalogue: dict, figi: str) -> bool:
    """Return whether the FIGI labels multiple distinct rows in this snapshot."""

    index = catalogue._index if isinstance(catalogue, InstrumentCatalogue) else _InstrumentIndex(catalogue)
    index.CheckSections(catalogue)

    return len(index.matches.get(("figi", figi), ())) > 1


def CheckFallbackFIGI(
    matches: Mapping, figi: str, uid: str, describe: Callable[[set[int]], tuple[dict, ...]],
) -> None:
    """A FIGI-only row can be used only when the FIGI is unique across the snapshot."""

    if figi and not uid and len(records := matches.get(("figi", figi), ())) > 1:
        raise InstrumentSelectionError("Conflict", describe(records), message="FIGI-only listing shares its FIGI")


def IndexListing(
    matches: dict, record: int, *, ticker: str, class_code: str, figi: str, uid: str,
) -> None:
    """Index a trading record in separate namespaces shared by both client interfaces."""

    ticker, class_code = ticker.upper(), class_code.upper()
    for field, value in (("ticker", ticker), ("figi", figi), ("uid", uid), ("class_code", class_code)):
        if value:
            matches[field, value].add(record)

    if ticker and class_code:
        matches["ticker_class", (ticker, class_code)].add(record)


def TradingClass(class_code: str = "", classCode: str | None = None) -> str:
    """Accept Python and wire spellings only when both describe the same class."""

    if classCode is None:
        return class_code.upper()

    if not classCode or (class_code and class_code.upper() != classCode.upper()):
        raise InstrumentSelectionError("Conflict")

    return classCode.upper()


def ResolveListing(
    matches: Mapping, *, ticker: str = "", figi: str = "", uid: str = "", class_code: str = "",
    symbol: str = "", aliases: dict[str, str] | None = None, shorthand: bool = True,
    describe: Callable[[set[int]], tuple[dict, ...]] | None = None,
) -> int:
    """Return one row index from the complete intersection, before checking availability.

    TICKER:CLASS is user syntax only. A provider observation cannot introduce
    shorthand, and a typed FIGI or UID is always literal and case sensitive.
    """

    ticker, class_code = ticker.upper(), class_code.upper()
    if shorthand and ":" in (ticker or symbol):
        raw = ticker or symbol
        base, _, board_code = raw.partition(":")
        if (not base or not board_code or ":" in board_code or raw.split() != [raw]
                or ("ticker", raw.upper()) in matches
                or symbol and (("figi", raw) in matches or ("uid", raw) in matches)):
            raise InstrumentSelectionError("Conflict")

        ticker, symbol = base.upper(), ""
        class_code = TradingClass(class_code, board_code)

    if not (ticker or figi or uid or symbol):
        raise InstrumentSelectionError("NotFound")

    def TickerMatches(value: str, board: str = "") -> set[int]:
        """An alias can add candidates but cannot hide a literal ticker."""

        def Lookup(key: str) -> set[int]:
            """Use the composite index when a class code is supplied."""

            index_key = ("ticker_class", (key, board)) if board else ("ticker", key)
            return matches.get(index_key, set())

        direct = Lookup(value)
        return direct | Lookup(aliases[value]) if aliases and value in aliases else direct

    groups = [matches.get((field, value), set()) for field, value in (("figi", figi), ("uid", uid)) if value]

    if ticker:
        groups.append(TickerMatches(ticker))

    if symbol:
        groups.append(TickerMatches(symbol.upper()) | matches.get(("figi", symbol), set())
                      | matches.get(("uid", symbol), set()))

    board = matches.get(("class_code", class_code), set())

    if not all(groups) or (class_code and not board):
        message = "Instrument not found for the supplied Ticker and FIGI" if ticker and figi else ""
        raise InstrumentSelectionError("NotFound", message=message)

    criteria = groups.copy()

    if class_code:
        criteria.append(TickerMatches(ticker, class_code) if ticker else board)

    candidates = set.intersection(*sorted(criteria, key=len))

    if not candidates:
        message = "Ticker and FIGI must refer to the same instrument" if ticker and figi else ""
        rows = describe(set.union(*groups)) if describe else ()
        raise InstrumentSelectionError("Conflict", rows, message=message)

    if len(candidates) != 1:
        raise InstrumentSelectionError("Ambiguous", describe(candidates) if describe else ())

    record, = candidates
    return record
