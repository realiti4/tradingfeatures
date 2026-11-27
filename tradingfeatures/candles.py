"""The candle table: one layout for one market's candles, whatever the source.

A `Candles` holds only candles that exist. A missing candle is simply not there:
nothing is interpolated and nothing is carried forward. A real zero stays zero.
`gap_report` says what is missing and `on_grid` lays the table on a complete time
grid, where a missing candle is an empty row marked absent.

Units
-----
open, high, low, close    price of one unit of the base asset, in the quote asset
volume                    traded amount, in the base asset
quote_volume              traded amount, in the quote asset
trades                    number of trades
taker_buy_volume          the part of `volume` bought by takers, in the base asset
taker_buy_quote_volume    the part of `quote_volume` bought by takers, in the quote asset

The first five are required. The others are present only when the venue gives them.
A venue that counts volume in contracts has to convert it or leave the column out.
All values are 64-bit floats: this is for analysis, not for accounting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

PRICES = ("open", "high", "low", "close")
REQUIRED = (*PRICES, "volume")
OPTIONAL = ("quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume")
COLUMNS = (*REQUIRED, *OPTIONAL)

_INTERVAL = re.compile(r"([1-9]\d*)([mhd])")
_MINUTES = {"m": 1, "h": 60, "d": 1440}
_SHOWN = 3  # how many offending times an error message lists


class CandleError(ValueError):
    """The rows are not a valid candle table. The message says which rule they break."""


def interval_length(interval: str) -> pd.Timedelta:
    """The length of an interval such as "1h", "15m" or "1d".

    An interval is a whole number of minutes, hours or days that divides a day evenly,
    so every UTC day is made of the same candles. Weeks and months are not supported.
    """
    match = _INTERVAL.fullmatch(interval)
    minutes = int(match[1]) * _MINUTES[match[2]] if match else 0
    if not match or 1440 % minutes:
        raise CandleError(f'"{interval}" is not an interval that divides a day evenly, such as 1h, 15m or 1d')
    return pd.Timedelta(minutes=minutes)


@dataclass(frozen=True, eq=False)
class Candles:
    """One market's candles on one venue at one interval.

    `frame` has one row per candle, indexed by its open time in UTC, oldest first.
    Building one checks the rows and raises `CandleError` if they break a rule.
    The frame is a copy of what was passed in. Treat it as read-only.
    """

    venue: str
    symbol: str  # the market as the venue writes it, for example BTCUSDT
    interval: str
    frame: pd.DataFrame

    def __post_init__(self) -> None:
        interval_length(self.interval)
        object.__setattr__(self, "frame", _checked(self.frame, self))

    @property
    def name(self) -> str:
        return f"{self.venue} {self.symbol} {self.interval}"

    @property
    def step(self) -> pd.Timedelta:
        return interval_length(self.interval)

    def __len__(self) -> int:
        return len(self.frame)

    def between(self, first: pd.Timestamp, last: pd.Timestamp) -> Candles:
        """The candles that open from `first` to `last`, both included."""
        return Candles(self.venue, self.symbol, self.interval, self.frame.loc[first:last])

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Candles):
            return NotImplemented
        same_market = (self.venue, self.symbol, self.interval) == (other.venue, other.symbol, other.interval)
        return same_market and self.frame.equals(other.frame)

    __hash__ = None


def _times(index: pd.Index, where: np.ndarray) -> str:
    shown = ", ".join(str(t) for t in index[where][:_SHOWN])
    count = int(where.sum())
    return f"{count} candle{'s' if count != 1 else ''}, first at {shown}" if count > _SHOWN else shown


def _checked(frame: pd.DataFrame, candles: Candles) -> pd.DataFrame:
    """A sorted float copy of `frame` with a UTC index, after checking every rule."""

    def fail(problem: str) -> CandleError:
        return CandleError(f"{candles.name}: {problem}")

    if not isinstance(frame, pd.DataFrame):
        raise fail("the candles must be a pandas DataFrame")
    index = frame.index
    if not isinstance(index, pd.DatetimeIndex) or index.tz is None:
        raise fail("the index must be the candles' open times, with a time zone")
    missing = [c for c in REQUIRED if c not in frame.columns]
    unknown = [c for c in frame.columns if c not in COLUMNS]
    if missing:
        raise fail(f"missing column{'s' if len(missing) > 1 else ''} {', '.join(missing)}")
    if unknown:
        raise fail(f"unknown column{'s' if len(unknown) > 1 else ''} {', '.join(map(str, unknown))}")
    if frame.columns.has_duplicates:
        raise fail("a column appears twice")

    try:
        out = frame[[c for c in COLUMNS if c in frame.columns]].astype("float64")
    except (TypeError, ValueError) as exc:
        raise fail(f"a value is not a number: {exc}") from None
    out.index = index.tz_convert("UTC").as_unit("ns").rename("open_time")
    out = out.sort_index(kind="stable")
    index = out.index

    duplicated = index.duplicated(keep="first")
    if duplicated.any():
        raise fail(f"more than one candle for the same open time: {_times(index, duplicated)}")
    off_grid = index.asi8 % candles.step.as_unit("ns").value != 0
    if off_grid.any():
        raise fail(f"open times that are not on the {candles.interval} grid: {_times(index, off_grid)}")

    values = out.to_numpy()
    not_finite = ~np.isfinite(values).all(axis=1)
    if not_finite.any():
        raise fail(f"an empty or infinite value: {_times(index, not_finite)}")
    prices = out[list(PRICES)].to_numpy()
    if (bad := (prices <= 0).any(axis=1)).any():
        raise fail(f"a price that is zero or negative: {_times(index, bad)}")
    if (bad := (values < 0).any(axis=1)).any():
        raise fail(f"a negative amount: {_times(index, bad)}")
    high, low = out["high"].to_numpy(), out["low"].to_numpy()
    if (bad := (high < prices.max(axis=1)) | (low > prices.min(axis=1))).any():
        raise fail(f"a high or low that does not contain the other prices: {_times(index, bad)}")
    return out


@dataclass(frozen=True)
class Gap:
    """A run of missing candles between two that exist."""

    start: pd.Timestamp  # open time of the first missing candle
    end: pd.Timestamp  # open time of the last missing candle
    count: int


@dataclass(frozen=True)
class GapReport:
    name: str
    first: pd.Timestamp | None  # open time of the first candle; None for an empty table
    last: pd.Timestamp | None
    present: int
    missing: int  # candles absent between the first and the last
    zero_volume: int  # candles that exist with no trade in them: real zeros, kept as they are
    gaps: tuple[Gap, ...]

    @property
    def expected(self) -> int:
        return self.present + self.missing

    def __str__(self) -> str:
        if not self.present:
            return f"{self.name}: no candles"
        gaps = f"{len(self.gaps)} gap{'s' if len(self.gaps) != 1 else ''}"
        lines = [
            f"{self.name}: {self.present} candles from {self.first:%Y-%m-%d %H:%M} to {self.last:%Y-%m-%d %H:%M} UTC",
            f"  {gaps}, {self.missing} missing; {self.zero_volume} with zero volume",
        ]
        lines += [f"  {gap.count} missing from {gap.start:%Y-%m-%d %H:%M}" for gap in self.longest(5)]
        return "\n".join(lines)

    def longest(self, n: int) -> list[Gap]:
        return sorted(self.gaps, key=lambda gap: (-gap.count, gap.start))[:n]


def gap_report(candles: Candles) -> GapReport:
    """What is missing between the table's first and last candle."""
    index = candles.frame.index
    if not len(index):
        return GapReport(candles.name, None, None, 0, 0, 0, ())
    step = candles.step
    steps = np.diff(index.asi8) // step.as_unit("ns").value
    gaps = tuple(
        Gap(start=index[i] + step, end=index[i + 1] - step, count=int(steps[i]) - 1)
        for i in np.flatnonzero(steps > 1)
    )
    return GapReport(
        name=candles.name,
        first=index[0],
        last=index[-1],
        present=len(index),
        missing=sum(gap.count for gap in gaps),
        zero_volume=int((candles.frame["volume"] == 0).sum()),
        gaps=gaps,
    )


def on_grid(
    candles: Candles, start: pd.Timestamp | None = None, end: pd.Timestamp | None = None
) -> pd.DataFrame:
    """The candles on a complete time grid, with a `present` column.

    A candle that does not exist is a row of empty values with `present` false. The grid
    runs from the first candle to the last unless `start` and `end` (open times, inclusive)
    say otherwise. Nothing is filled in.
    """
    frame, step = candles.frame, candles.step
    start = _bound(candles, start, frame.index[0] if len(frame) else None, "start")
    end = _bound(candles, end, frame.index[-1] if len(frame) else None, "end")
    if start is None or end is None:
        raise CandleError(f"{candles.name}: an empty table needs a start and an end to be laid on a grid")
    grid = pd.date_range(start, end, freq=step, name="open_time").as_unit("ns")
    out = frame.reindex(grid)
    out["present"] = grid.isin(frame.index)
    return out


def _bound(
    candles: Candles, given: pd.Timestamp | None, default: pd.Timestamp | None, which: str
) -> pd.Timestamp | None:
    if given is None:
        return default
    given = pd.Timestamp(given)
    if given.tz is None:
        raise CandleError(f"{candles.name}: the grid's {which} needs a time zone")
    given = given.tz_convert("UTC").as_unit("ns")
    if given.value % candles.step.as_unit("ns").value:
        raise CandleError(f"{candles.name}: the grid's {which} is not on the {candles.interval} grid")
    return given
