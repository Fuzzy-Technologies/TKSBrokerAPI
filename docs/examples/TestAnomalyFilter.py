# Author: Timur Gilmullin

"""Generate a reproducible OHLCV series and mark Hampel anomalies in an offline chart.

See the companion HampelFilteringExample_EN.ipynb notebook for the derivation.
"""

# Copyright (c) 2022 Gilmillin Timur Mansurovich
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


import pandas as pd
from pricegenerator import Chart, Generate, GenerationConfig, WriteCSV

from tksbrokerapi.TradeRoutines import HampelFilter

# Generate reproducible daily candles with occasional large bodies and shadows.
config = GenerationConfig(
    seed=42,
    horizon=100,
    timeframe_seconds=86400,
    initial_price=175,
    price_floor=140,
    price_ceiling=240,
    volume_base=100000,
    volume_ceiling=400000,
    shock_probability=0.07,
    wick_outlier_probability=0.07,
)
prices = Generate(config)

# Measure each part of the candle and filter it across the full series.
body = (prices.close - prices.open).abs()
upper = prices.high - prices[["open", "close"]].max(axis=1)
lower = prices[["open", "close"]].min(axis=1) - prices.low
upper_anomalies = HampelFilter(upper, window=len(prices))
body_anomalies = HampelFilter(body, window=len(prices))
lower_anomalies = HampelFilter(lower, window=len(prices))

# The chart uses the same timestamps and an empty label for ordinary candles.
markers = pd.DataFrame({
    "datetime": prices.datetime,
    "markersUpper": upper_anomalies.map({True: "↓", False: ""}),
    "markersCenter": body_anomalies.map({True: "ⓧ", False: ""}),
    "markersLower": lower_anomalies.map({True: "↑", False: ""}),
})

Chart(
    prices,
    "hampel.html",
    view=False,
    analysis=True,
    markdown_report="hampel.html.md",
    markers=markers,
    title="Detect Anomalies With Hampel Method",
    theme="dark",
    price_precision=0,
)
WriteCSV(prices, "hampel.csv")
