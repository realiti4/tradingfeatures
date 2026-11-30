# Usage

## Install

```bash
pip install "tradingfeatures[history] @ git+https://github.com/realiti4/tradingfeatures.git"
```

The `history` extra adds `httpx` and `pyarrow`, which only the download needs. Without it you get the candle table and the features, which need `numpy` and `pandas`.

Version 1 is not on PyPI yet. `pip install tradingfeatures` gives 0.8.0, which has a different interface.

## Download a market's history

```bash
python -m tradingfeatures.sources.binance update --root data BTCUSDT ETHUSDT
```

```
binance BTCUSDT 1h: 81220 candles from 2017-08-17 04:00 to 2026-11-27 15:00 UTC
  28 gaps, 128 missing; 4 with zero volume
  33 missing from 2018-02-08 01:00
  10 missing from 2018-06-26 02:00
  ...
  14 cut short by a stop in trading
  81220 new, 0 revised
```

- The first run fetches everything from the market's first candle. For hourly candles that takes about a minute per market. A later run continues from the last stored candle.
- `--interval` chooses another interval than `1h`: any whole number of minutes or hours that divides a day evenly, or `1d`.
- `report` in place of `update` checks a stored file against its record and prints the same summary without touching the network.

Each market is one Parquet file, `data/binance/BTCUSDT/1h.parquet`. It holds the rows exactly as Binance sent them, prices as text. Beside it is a JSON record with the source, each download, the number of rows and a fingerprint of them.

From Python:

```python
import httpx
from tradingfeatures.sources import binance

with httpx.Client(timeout=30) as client:
    result = binance.update("data", "BTCUSDT", "1h", client)  # result.candles, result.added, result.revised

candles = binance.load("data", "BTCUSDT", "1h")
binance.verify("data", "BTCUSDT", "1h")  # raises if the file is not the one its record describes
```

`revised` lists stored candles that Binance now sends differently. The new row replaces the old one and the record notes the open time.

Before it adds anything, an update checks the stored file against its record. If they do not match, because the file was changed or a write was interrupted, it stops and names the two files to delete. The next update then downloads the history again. `load` makes the same check, so features are never built from such a file.

Run one update of a market at a time. An update that finds another one finished while it was fetching writes nothing and asks to be run again.

## The candle table

A `Candles` is one market on one venue at one interval. Its `frame` has one row per candle, indexed by open time in UTC. It holds only candles that exist.

```python
from tradingfeatures import gap_report, on_grid

print(gap_report(candles))  # first and last candle, the gaps, the hours with zero volume
grid = on_grid(candles)  # a complete time grid; a missing candle is an empty row with present == False
part = candles.between(first, last)
```

### Your own candles

`Candles` takes any DataFrame in the standard layout, so candles from another exchange or your own database work the same way.

```python
import pandas as pd
from tradingfeatures import Candles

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
```

Building one checks that:

- the open times have a time zone, are on the interval's grid and appear once each;
- the columns are known: `open`, `high`, `low`, `close`, `volume`, and optionally `quote_volume`, `trades`, `taker_buy_volume`, `taker_buy_quote_volume`;
- no value is empty or infinite, no price is zero or negative, no amount is negative, and the high and low contain the other prices.

The units are written at the top of [`tradingfeatures/candles.py`](../tradingfeatures/candles.py).

If you store Binance's replies yourself, pass the stored rows to `binance.candles_from_rows(symbol, interval, rows)`. It is the function the history loader uses, so both give the same table.

## Features

```python
from tradingfeatures import daily_volatility, har_inputs, log_returns, next_day_target

returns = log_returns(candles)  # one value per candle, empty next to a missing candle
daily = daily_volatility(candles)  # one row per UTC day that has ended
target = next_day_target(daily)  # the day that followed each midnight
known = har_inputs(daily)  # at each midnight: yesterday's variance and its averages over a week and a month
```

A candle table is indexed by open time. A feature table is indexed by `end`, the moment its last candle closed. A value at `end` uses nothing after it.

`daily` has `start`, `volatility`, `returns` and `expected`. A day with one missing candle has 22 returns of 24, and its volatility is the sum over those 22 with nothing scaled up. When you need clean values, keep the rows where the two counts are equal. The target is already empty for a day that is not complete, so dropping empty targets is enough:

```python
complete = daily[daily["returns"] == daily["expected"]]
table = complete[["volatility"]].join(target, how="inner").dropna(subset="target")
# Each row: at midnight `end`, the day that just ended, beside the day that then followed.
```

`daily_range` measures each day from its candles' highs and lows:

```python
from tradingfeatures import daily_range

ranges = daily_range(candles)  # one row per UTC day that has ended
```

`range_variance` is the day's variance as the highs and lows show it. `late_share` is how busy the day's last six hours were against the day as a whole: 1 is an even day. Both are empty for a day with a missing candle, and `candles` and `expected` say how many it had.

### As of a moment

To build features as they stood at a moment, pass `until`. Only windows that had ended by then are returned. A day whose last candles had not arrived is reported with the returns it had.

```python
import pandas as pd

daily_volatility(candles, until=pd.Timestamp("2026-11-27 00:15", tz="UTC"))
```

Without `until`, the moment is the close of the table's last candle. That suits a finished history. For a live decision, give the library only the candles you had at the cutoff and pass the cutoff as `until`.

The exact definitions are in [design.md](design.md).
