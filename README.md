# tradingfeatures

Turns exchange candles into model inputs without inventing data.

- A missing candle stays missing. Nothing is interpolated.
- A real zero stays zero.
- A value never changes when later candles arrive.

Version 1 is a rewrite and does not keep the 0.8 interface. Version 0.8.0 stays on PyPI.

## Install

```bash
pip install "tradingfeatures[history] @ git+https://github.com/realiti4/tradingfeatures.git"
```

## Use

Download a market's whole history from Binance. A later run fetches only what is new.

```bash
python -m tradingfeatures.sources.binance update --root data BTCUSDT
```

Then build features from it:

```python
from tradingfeatures import daily_volatility, gap_report
from tradingfeatures.sources import binance

candles = binance.load("data", "BTCUSDT", "1h")
print(gap_report(candles))  # what is missing, without filling it
daily = daily_volatility(candles)  # one row per UTC day
```

```
                                              start  volatility  returns  expected
end
2026-11-26 00:00:00+00:00 2026-11-25 00:00:00+00:00    0.029783       24        24
2026-11-27 00:00:00+00:00 2026-11-26 00:00:00+00:00    0.015135       24        24
```

`returns` and `expected` say how many of the day's 24 hourly returns were there.

## Docs

- [Usage](docs/usage.md): the candle table, your own candles, the features, and building them as of a moment.
- [Design](docs/design.md): the rules, and what real exchange data looks like.
- [Development](docs/development.md): how the code is laid out and how to change it.
