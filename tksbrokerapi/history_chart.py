"""Adapt TKSBrokerAPI candle history to the PriceGenerator 2 renderer."""

import webbrowser
from datetime import timedelta
from html import escape
from pathlib import Path

import pandas as pd

PRICE_COLUMNS = ("open", "high", "low", "close", "volume")


class HistoryChart:
    """Keep the candle state used by the broker client's history methods."""

    def __init__(self) -> None:
        """Initialize an empty chart and the history CSV defaults."""

        self.prices = None
        self.ticker = "TEST"
        self.timeframe = timedelta(hours=1)
        self.horizon = None
        self.sep = ","
        self.precision = 2

    def LoadFromFile(self, file_path: str) -> pd.DataFrame:
        """Read the headerless split date/time CSV written by History()."""

        source = pd.read_csv(file_path, header=None, sep=self.sep)

        if source.shape[1] != len(PRICE_COLUMNS) + 2:
            raise ValueError("History CSV must contain date, time, open, high, low, close and volume")

        source.columns = ("date", "time", *PRICE_COLUMNS)
        self.SetPrices(source, Path(file_path).name, utc=False)

        return self.prices

    def SetPrices(self, candles: pd.DataFrame, ticker: str, *, utc: bool = True) -> None:
        """Normalize broker or chart-ready candle rows without mutating the caller's frame."""

        timestamp = candles["datetime"] if "datetime" in candles else candles["date"] + " " + candles["time"]
        timestamps = pd.to_datetime(timestamp, format="mixed", utc=utc).dt.as_unit("ns").reset_index(drop=True)
        prices = candles.loc[:, list(PRICE_COLUMNS)].reset_index(drop=True)
        prices.insert(0, "datetime", timestamps)
        recent_deltas = prices["datetime"].tail(3).diff().dropna()

        self.prices = prices
        self.horizon = len(prices)
        self.ticker = ticker
        self.timeframe = recent_deltas.min() if not recent_deltas.empty else timedelta(0)

    def Render(self, file_path: str, interact: bool, view: bool) -> None:
        """Write offline HTML in both modes and keep the chart's Markdown sidecar."""

        from pricegenerator.rendering import PrepareChart, RenderSVG
        from pricegenerator.rendering.adapters import SaveMarkdown
        from pricegenerator.rendering.interactive import RenderInteractive

        path = Path(file_path)
        spec = PrepareChart(
            self.prices, analysis=True, assume_timezone="UTC", title=f"Instrument: {self.ticker}",
            theme="light", price_precision=self.precision,
        )

        if interact:
            html = RenderInteractive(spec)

        else:
            html = (
                '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
                f'<title>{escape(spec.title)}</title></head><body>{RenderSVG(spec)}</body></html>\n'
            )

        path.write_text(html, encoding="UTF-8")
        SaveMarkdown(spec, f"{path}.md")

        if view:
            webbrowser.open(path.resolve().as_uri())
