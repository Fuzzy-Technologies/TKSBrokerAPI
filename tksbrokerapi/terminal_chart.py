"""Keyboard chart over one immutable Deals projection. No terminal setup or I/O."""

import itertools
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import cast

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.cost_evidence import EvidenceScope
from tksbrokerapi.deals_series import DealInterval, DealsSeriesInput, QueryDealsSeries
from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.ledger import Ledger, Posting, PostingKind, ReconcileLedger
from tksbrokerapi.projections import Projection


@dataclass(frozen=True, slots=True)
class ChartBar:
    """Copy aligned candle fields without inferring sparse indexes or durations."""

    instrument: InstrumentRef
    interval: DealInterval
    open: Quotation
    high: Quotation
    low: Quotation
    close: Quotation
    volume: Decimal
    volume_unit: str

    def __post_init__(self) -> None:
        """Reject invalid prices, mixed units and missing volume before rendering."""

        prices = self.open, self.high, self.low, self.close
        if not all(isinstance(p, Quotation) and p.unit == self.open.unit for p in prices):
            raise ValueError("use one quotation unit per bar")
        if not all(0 < self.low.value <= p.value <= self.high.value for p in prices):
            raise ValueError("invalid price range")
        if not isinstance(self.volume, Decimal) or not self.volume.is_finite() or self.volume < 0:
            raise ValueError("expected finite nonnegative volume")
        if not self.volume_unit or self.volume_unit != self.volume_unit.strip():
            raise ValueError("volume unit required")


@dataclass(frozen=True, slots=True)
class Overlay:
    """Indicator in quotation units aligned to the full input, including explicit gaps."""

    name: str
    values: tuple[Decimal | None, ...]
    warmup: int = 0

    def __post_init__(self) -> None:
        """Distinguish warm-up from missing results after the expected start."""

        if not self.name.strip() or type(self.values) is not tuple or not 0 <= self.warmup <= len(self.values):
            raise ValueError("invalid overlay definition")
        for index, value in enumerate(self.values):
            if value is not None and (index < self.warmup or not isinstance(value, Decimal) or not value.is_finite()):
                raise ValueError("invalid overlay value")


@dataclass(frozen=True, slots=True)
class ChartSnapshot:
    """Bind the same indexed intervals to prices, executions and precomputed indicators."""

    session: int
    request: DealsSeriesInput = field(repr=False)
    ledger: Ledger = field(repr=False)
    bars: tuple[ChartBar, ...]
    overlays: tuple[Overlay, ...] = ()
    stale: bool = False
    deals: Projection = field(init=False, repr=False)
    markers: tuple[str, ...] = field(init=False)
    unmatched: int = field(init=False)

    def __post_init__(self) -> None:
        """Compute Deals once for the full selection, never again on pan or redraw."""

        if type(self.session) is not int or self.session < 0 or type(self.stale) is not bool:
            raise ValueError("invalid session or freshness")
        if type(self.bars) is not tuple or tuple(bar.interval for bar in self.bars) != self.request.bars:
            raise ValueError("chart intervals do not match Deals")
        for bar in self.bars:
            if bar.instrument != self.request.instrument or bar.interval.end > self.request.scope.observed_at:
                raise ValueError("foreign or future candle")
            if bar.open.unit != self.bars[0].open.unit or bar.volume_unit != self.bars[0].volume_unit:
                raise ValueError("chart unit changed")
        if type(self.overlays) is not tuple or any(len(row.values) != len(self.bars) for row in self.overlays):
            raise ValueError("expected one overlay slot per candle")
        if len({row.name for row in self.overlays}) != len(self.overlays):
            raise ValueError("duplicate overlay name")

        deals = QueryDealsSeries(self.ledger, self.request)
        sides: dict[object, set[str]] = {}
        unmatched = 0
        for fill in cast(tuple[Mapping[str, object], ...], deals.data["executions"]):
            if fill["bar_index"] is None:
                unmatched += 1
            else:
                marker = "B" if cast(int, fill["signed_units"]) > 0 else "S"
                sides.setdefault(fill["bar_index"], set()).add(marker)

        object.__setattr__(self, "deals", deals)
        object.__setattr__(self, "unmatched", unmatched)
        object.__setattr__(self, "markers", tuple(
            "".join(sorted(sides.get(bar.interval.index, set()))) for bar in self.bars
        ))


def _Text(value: str) -> str:
    """Keep control characters and variable-width provider text out of the ASCII plot."""

    return "".join(char if char.isascii() and char.isprintable() else "?" for char in value)


class ChartViewer:
    """Own only the selection, zoom and overlay for one account and instrument."""

    def __init__(self, snapshot: ChartSnapshot) -> None:
        """Select the most recent complete candle and the first overlay."""

        self._snapshot = snapshot
        self._cursor = len(snapshot.bars) - 1
        self._zoom = 1
        self._overlay = 0

    @property
    def Snapshot(self) -> ChartSnapshot:
        """Return the exact immutable input, including bars outside the viewport."""

        return self._snapshot

    def Refresh(self, snapshot: ChartSnapshot) -> bool:
        """Accept newer evidence in the same scope. Preserve the selected instant where possible."""

        current = self._snapshot
        old, new = current.request, snapshot.request
        if (
            current.session != snapshot.session or old.scope.account != new.scope.account
            or old.instrument != new.instrument or new.scope.observed_at < old.scope.observed_at
        ):
            return False
        if new.scope.observed_at == old.scope.observed_at and not (
            snapshot.stale and new == old and snapshot.bars == current.bars and snapshot.ledger == current.ledger
            and snapshot.overlays == current.overlays
        ):
            return False

        self._snapshot = snapshot
        if current.bars and snapshot.bars:
            instant = current.bars[self._cursor].interval.start
            pos = bisect_left(snapshot.bars, instant, key=lambda bar: bar.interval.start)
            self._cursor = min(pos, len(snapshot.bars) - 1)
        else:
            self._cursor = len(snapshot.bars) - 1
        if self._overlay == len(current.overlays):
            self._overlay = len(snapshot.overlays)
        else:
            name = current.overlays[self._overlay].name
            self._overlay = next((i for i, row in enumerate(snapshot.overlays) if row.name == name), 0)
        return True

    def Handle(self, key: str) -> None:
        """Move by one bar, zoom around the cursor, cycle indicators or reset to the tail."""

        last = len(self._snapshot.bars) - 1
        match key.lower():
            case "left" | "h":
                self._cursor = min(last, max(0, self._cursor - 1))
            case "right" | "l":
                self._cursor = min(last, self._cursor + 1)
            case "home":
                self._cursor = min(0, last)
            case "end":
                self._cursor = last
            case "+":
                self._zoom = min(128, 2 * self._zoom)
            case "-":
                self._zoom = max(1, self._zoom // 2)
            case "i":
                self._overlay = (self._overlay + 1) % (len(self._snapshot.overlays) + 1)
            case "r":
                self._cursor, self._zoom, self._overlay = last, 1, 0

    def Render(self, width: int, height: int) -> tuple[str, ...]:
        """Draw a bounded ASCII OHLC range, close, volume, fills and exact cursor values."""

        data = self._snapshot
        state = "STALE" if data.stale else "CURRENT"
        title = f"{state} {data.request.instrument.primary.value} | {data.request.scope.observed_at.isoformat()}"
        if width <= 0 or height <= 0:
            return ()
        if not data.bars or width < 40 or height < 11:
            detail = "candles unavailable" if not data.bars else "resize to 40x11"
            return (_Text(f"{state} | {detail}")[:width],)

        overlay = data.overlays[self._overlay] if self._overlay < len(data.overlays) else None
        values = overlay.values if overlay else ()
        count = min(len(data.bars), max(1, (width - 7) // (2 * self._zoom)))
        start = min(max(0, self._cursor - count // 2), len(data.bars) - count)
        end = start + count
        bars = data.bars[start:end]
        levels = [v for v in values[start:end] if v is not None]
        high = max([bar.high.value for bar in bars] + levels)
        low = min([bar.low.value for bar in bars] + levels)
        volume = max(bar.volume for bar in bars)
        rows = min(14, height - 9)

        def Row(value: Decimal) -> int:
            """Scale exactly, even for prices separated by one nanounit."""

            if high == low:
                return 0
            return round((Fraction(high) - Fraction(value)) * (rows - 1) / (Fraction(high) - Fraction(low)))

        lines = [""] * rows
        marks, amounts, cursor = "Fill  ", "Vol   ", "      "
        for index, bar in enumerate(bars, start):
            top, bottom, close = Row(bar.high.value), Row(bar.low.value), Row(bar.close.value)
            level = values[index] if values else None
            point = Row(level) if level is not None else -1
            for y in range(rows):
                lines[y] += ("o" if y == close else "|" if top <= y <= bottom else " ") + ("*" if y == point else " ")
            gap = index > 0 and data.bars[index - 1].interval.end < bar.interval.start
            scale = round(9 * Fraction(bar.volume) / Fraction(volume)) if volume else 0
            amounts += " .:-=+*#%@"[scale] + ("?" if gap else " ")
            marks += data.markers[index].ljust(2)
            cursor += "^ " if index == self._cursor else "  "

        selected = data.bars[self._cursor]
        indicator = "off"
        if overlay:
            value = values[self._cursor]
            missing = "warm-up" if self._cursor < overlay.warmup else "unavailable"
            indicator = f"{overlay.name} {value if value is not None else missing}"
        labels = ["      "] * rows
        labels[0], labels[-1] = "High  ", "Low   "
        output = [
            title, f"{selected.interval.start.isoformat()}  [{self._cursor + 1}/{len(data.bars)}]",
            (f"O {selected.open.value} H {selected.high.value} "
            f"L {selected.low.value} C {selected.close.value} {selected.open.unit}"),
            f"V {selected.volume} {selected.volume_unit} | * {indicator} | unmatched fills {data.unmatched}",
            *(label + line for label, line in zip(labels, lines, strict=True)), amounts, marks, cursor,
            "B buy  S sell  ? gap before bar  o close  | range",
            "h/l move  +/- zoom  i overlay  r reset  Home/End",
        ]
        return tuple(_Text(line)[:width] for line in output)


def DemoChart() -> ChartViewer:
    """Build a reproducible sandbox fixture with nonconsecutive indexes and a gap."""

    start = datetime(2026, 1, 12, 9, tzinfo=UTC)
    step = timedelta(minutes=1)
    account = AccountRef("DEMO", Environment.SANDBOX, "synthetic-001")
    instrument = InstrumentRef("DEMO", NativeIdentifier("ticker", "AAA"))
    closes = (100, 103, 101, 105, 107, 103, 106, 108, 108, 110, 108, 109)
    bars = []
    for pos, close in enumerate(closes):
        instant = start + step * (pos + int(pos >= 6))
        opening, high, low, closing = (Quotation(value, "RUB") for value in (close - 1, close + 1, close - 2, close))
        bars.append(ChartBar(
            instrument, DealInterval(10 + pos * 2, instant, instant + step), opening, high, low, closing,
            Decimal((pos * 23) % 70), "units",
        ))

    postings = []
    for pos, side, cash in ((2, PostingKind.BUY, -101), (9, PostingKind.SELL, 110)):
        postings.append(Posting(
            account.account_id, side.value, "1", side.value, "ticker:AAA", bars[pos].interval.start,
            side, "RUB", Decimal(cash), 1, instrument_namespace="ticker",
        ))
        postings.append(Posting(
            account.account_id, side.value, "fee", side.value + "-fee", "ticker:AAA", bars[pos].interval.end,
            PostingKind.FEE, "RUB", Decimal("-0.50"), instrument_namespace="ticker",
        ))

    request = DealsSeriesInput(
        scope=EvidenceScope(account, "fixture", start + step * 14, "1"),
        instrument=instrument, currency="RUB", expected_units=0, history_complete=True,
        bars=tuple(bar.interval for bar in bars), bar_source="fixture",
    )
    average = Overlay("SMA2", (None,) + tuple(
        Decimal(left + right) / 2 if pos != 6 else None
        for pos, (left, right) in enumerate(itertools.pairwise(closes), 1)
    ), warmup=1)
    ledger = ReconcileLedger(account.account_id, postings)
    return ChartViewer(ChartSnapshot(1, request, ledger, tuple(bars), (average,)))
