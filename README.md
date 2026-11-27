# tradingfeatures

Turns exchange candles into model inputs without inventing data.

**Version 1 is a rewrite and is in progress.** It does not keep the interface of 0.8, which downloaded candles from several exchanges and merged them. Version 0.8.0 stays on PyPI, and its code is in this repository's history.

## Why a rewrite

The old version filled every gap by interpolation and turned every zero into a gap. Both change the data. Binance's own hourly history for BTCUSDT has 28 gaps that add up to 128 missing hours, and a few hours with no trade at all. A model trained on invented candles is tested on something that never happened.

Version 1 follows a few rules:

- A missing candle stays missing. Nothing is interpolated and nothing is carried forward.
- A real zero stays zero.
- A value built from candles says how many of the candles it needed were there.
- A value never changes when later candles are added.
- The core does no network access. It is functions on tables, so the same code runs on downloaded history and on your own stored data.

## What is there today

The candle table, with its checks, a gap report and a complete time grid.

```python
import pandas as pd
from tradingfeatures import Candles, gap_report, on_grid

frame = pd.DataFrame(
    {
        "open": [100.0, 100.5, 99.8],
        "high": [101.0, 100.9, 100.4],
        "low": [99.5, 99.7, 99.6],
        "close": [100.5, 99.8, 100.2],
        "volume": [12.0, 0.0, 7.5],
    },
    index=pd.to_datetime(["2026-03-01 00:00", "2026-03-01 01:00", "2026-03-01 04:00"], utc=True),
)

candles = Candles("binance", "BTCUSDT", "1h", frame)  # raises CandleError if a rule is broken

print(gap_report(candles))
# binance BTCUSDT 1h: 3 candles from 2026-03-01 00:00 to 2026-03-01 04:00 UTC
#   1 gap, 2 missing; 1 with zero volume
#   2 missing from 2026-03-01 02:00

grid = on_grid(candles)  # five rows; the two missing hours are empty, with present == False
```

A `Candles` is one market on one venue at one interval. It holds only candles that exist. Building one checks that:

- the open times have a time zone, are on the interval's grid and appear once each;
- the columns are known: `open`, `high`, `low`, `close`, `volume`, and optionally `quote_volume`, `trades`, `taker_buy_volume`, `taker_buy_quote_volume`;
- no value is empty or infinite, no price is zero or negative, no amount is negative, and the high and low contain the other prices.

The units are written at the top of [`tradingfeatures/candles.py`](tradingfeatures/candles.py).

## Planned next

1. Binance history: download a market from its first candle, then update from the last stored one.
2. The first features: hourly returns and daily realized volatility.
3. Other exchanges and other inputs, such as funding rates, when there is a use for them.

## Develop

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format .
```

The tests run offline on made-up candles.
