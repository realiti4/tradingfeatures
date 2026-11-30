# Development

For anyone changing the code, person or agent. Read [design.md](design.md) first: the rules there are what the code protects.

## Set up and check

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format .
```

The tests run offline on made-up candles. Nothing in them touches a network.

## Layout

| Path | What it holds |
|---|---|
| `tradingfeatures/candles.py` | `Candles`, its checks, `gap_report`, `on_grid`. The units of every column are in its docstring. |
| `tradingfeatures/features.py` | `log_returns`, `daily_volatility`, `daily_range`, `har_inputs`, `next_day_target`. |
| `tradingfeatures/sources/binance.py` | Reading Binance, the history file, `candles_from_rows`, and the `update` and `report` commands. |
| `tests/` | One file per module. |

The core (`candles.py`, `features.py`) needs only `numpy` and `pandas` and does no network or file access. A source may use `httpx` and `pyarrow`, which are the `history` extra, and imports `pyarrow` only inside the functions that need it.

## Conventions

- A candle table is indexed by `open_time`. A feature table is indexed by `end`. Do not mix them.
- A feature takes `candles` and `until`, returns only windows that ended by `until`, and never reads a candle that closed after it.
- A feature that combines several candles returns how many it had beside how many it expected. It does not scale a thin value up and does not drop it.
- Nothing fills a gap: no interpolation, no forward fill, no default value.
- An error says which market it is about, which rule was broken and the first few offending times.
- Times are UTC and nanosecond precision inside the library, whatever came in.
- A history file is read through `load`, which checks it against its record. There is no lock on a history file: an update compares the record with the one it read at its start, just before it writes, and stops if they differ.

## Adding a feature

1. Write it in `features.py` on top of `_closes` or `on_grid`, so missing candles are already empty rows.
2. Add it to the cut-off test in `tests/test_features.py` (`test_later_candles_never_change_a_value`). That test builds the feature with and without the future and compares.
3. Add a test with a missing candle that states the expected count by hand.

## Adding a source

1. One module in `tradingfeatures/sources/` that returns `Candles`.
2. Keep what the venue sent, and convert to numbers in one function. See `candles_from_rows`.
3. Convert the venue's units to the ones in `candles.py`, or leave a column out. A venue that counts volume in contracts must not put that number in `volume`.
4. Test it against a made-up server. `tests/test_binance.py` shows how with `httpx.MockTransport`.

## What the first real download taught

Made-up test data did not have candles cut short by an outage. Binance's real history does: a candle whose close time is earlier than the end of its interval. The first download was refused until the reader learned to accept and count them. After changing a source or a check, run a real download once.
