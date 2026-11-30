"""The first features: returns and daily volatility, and the next-day target built from them.

Two rules hold for everything here.

Every value is indexed by `end`, the end of the window it used: the moment its last candle
closed. A candle table is indexed by open time, a feature table by `end`. A value at `end`
uses nothing after `end`, so adding later candles never changes it.

Nothing is filled in. A value that needs a missing candle is empty, and a value built
from several candles says how many of them it had.

`until` is the moment the features are built for. Only windows that end by then are
returned, and a window whose candles had not arrived by then is reported as it stood: thin
or empty. Left out, it is the close of the table's last candle, which suits a finished
history. A live caller passes its decision's cutoff.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from tradingfeatures.candles import CandleError, Candles, on_grid

DAY = pd.Timedelta(days=1)


def _ended(candles: Candles, until: pd.Timestamp | None) -> pd.DataFrame:
    """The candles on a complete grid, indexed by the moment each ended, up to `until`. Missing ones are empty rows."""
    step = candles.step
    empty = candles.frame.iloc[:0].set_axis(pd.DatetimeIndex([], tz="UTC", name="end").as_unit("ns"))
    if not len(candles):
        return empty
    first = candles.frame.index[0]
    if until is None:
        last = candles.frame.index[-1]
    else:
        until = pd.Timestamp(until)
        if until.tz is None:
            raise CandleError(f"{candles.name}: `until` needs a time zone")
        last = until.tz_convert("UTC").as_unit("ns").floor(step) - step  # the last candle that ended by then
    if last < first:
        return empty
    grid = on_grid(candles, first, last)
    grid.index = (grid.index + step).rename("end")
    return grid


def _closes(candles: Candles, until: pd.Timestamp | None) -> pd.Series:
    """Each candle's close on a complete grid, indexed by the moment the candle ended, up to `until`."""
    return _ended(candles, until)["close"].astype("float64")


def log_returns(candles: Candles, until: pd.Timestamp | None = None) -> pd.Series:
    """The log return of each candle: ln(close / previous close), indexed by when the candle ended.

    It is empty when the candle or the one before it is missing, so one missing candle
    leaves two empty returns. The first candle of the table has none.
    """
    close = _closes(candles, until)
    return np.log(close / close.shift(1)).rename("log_return")


def daily_volatility(candles: Candles, until: pd.Timestamp | None = None) -> pd.DataFrame:
    """Realized volatility of each UTC day: the square root of the sum of its squared log returns.

    With hourly candles a day has 24 returns. The first runs from the close at 00:00, which is
    the last candle of the day before, to the close at 01:00, and the last ends at 24:00. That
    takes 25 closes in a row. The value is for the day as it is and is not scaled to a year.

    One row per day that has ended, indexed by `end` (the midnight that ends it), with
      start        the midnight that starts the day
      volatility   from the returns that exist; empty when there is none
      returns      how many returns it was built from
      expected     how many a complete day has
    A missing return is left out of the sum and nothing is scaled up to make good for it,
    so a thin day reads low. Use a value as a training or scoring label only when
    `returns == expected`.
    """
    step = candles.step
    expected = DAY // step
    if expected < 2:
        raise CandleError(f"{candles.name}: daily volatility needs candles shorter than a day")
    returns = log_returns(candles, until)
    day_end = returns.index.ceil("D")  # a return that ends at midnight belongs to the day that midnight ends
    squared = (returns**2).groupby(day_end)
    out = pd.DataFrame(
        {
            "volatility": np.sqrt(squared.sum(min_count=1)),
            "returns": squared.count().astype("int64"),
            "expected": expected,
        }
    )
    out.index = out.index.rename("end")
    out.insert(0, "start", out.index - DAY)
    # A day that has not ended is left out: its value would change as its candles arrive.
    return out.loc[out.index <= returns.index[-1]] if len(returns) else out


def daily_range(candles: Candles, until: pd.Timestamp | None = None, late: int = 6) -> pd.DataFrame:
    """Each UTC day's variance measured from its candles' highs and lows, and how much of it came late in the day.

    A candle's high and low show how far the price went inside it, which its close does not.
    The measure of one candle is ln(high / low)² / (4 ln 2), Parkinson's estimate of its
    variance, and a day's is the sum over its candles.

    One row per day that has ended, indexed by `end` (the midnight that ends it), with
      start           the midnight that starts the day
      range_variance  the day's sum
      late_share      the part of that sum that came from the day's last `late` candles, against
                      what an even day gives them: 1 is an even day, above 1 a day that ended
                      busier than it ran, below 1 one that was calming down
      candles         how many of the day's candles it had
      expected        how many a complete day has
    Both values are empty unless the day has every candle (`candles == expected`): a
    share of a day with holes in it would say more about the holes than about the day.
    `late_share` is also empty for a day with no range at all.
    """
    step = candles.step
    expected = DAY // step
    if expected < 2:
        raise CandleError(f"{candles.name}: a daily range needs candles shorter than a day")
    if not 0 < late < expected:
        raise CandleError(f"{candles.name}: `late` has to be from 1 to {expected - 1} candles")
    ended = _ended(candles, until)
    per_candle = np.log(ended["high"].astype("float64") / ended["low"].astype("float64")) ** 2 / (
        4 * np.log(2)
    )
    day_end = ended.index.ceil("D")  # a candle that ends at midnight belongs to the day that midnight ends
    whole = per_candle.groupby(day_end)
    count = whole.count().astype("int64")
    total = whole.sum().where(count == expected)
    # The day's last `late` candles are those that end after `late` steps before its midnight.
    last = per_candle.where(ended.index > day_end - late * step).groupby(day_end)
    late_total = last.sum().where(last.count() == late)
    out = pd.DataFrame(
        {
            "range_variance": total,
            "late_share": ((late_total * expected / late) / total).where(total > 0),
            "candles": count,
            "expected": expected,
        }
    )
    out.index = out.index.rename("end")
    out.insert(0, "start", out.index - DAY)
    # A day that has not ended is left out: its value would change as its candles arrive.
    return out.loc[out.index <= ended.index[-1]] if len(ended) else out


def har_inputs(
    daily: pd.DataFrame, week: int = 7, month: int = 30, week_needs: int = 5, month_needs: int = 20
) -> pd.DataFrame:
    """What was known at each midnight for a forecast of the next day: yesterday, last week and last month.

    Takes `daily_volatility`'s table and returns one row per `end`, with
      day     the variance of the day that just ended
      week    the average variance of the last `week` days
      month   the average variance of the last `month` days
    Variance is volatility squared. These three are the inputs of the HAR regression, and
    `week` on its own is a plain forecast.

    Only complete days count (`returns == expected`). A thin day is no value for `day`
    and is left out of the averages, and an average needs `week_needs` of its `week` days
    or `month_needs` of its `month` days. Otherwise it is empty.
    """
    variance = (daily["volatility"] ** 2).where(daily["returns"] == daily["expected"])
    return pd.DataFrame(
        {
            "day": variance,
            "week": variance.rolling(week, min_periods=week_needs).mean(),
            "month": variance.rolling(month, min_periods=month_needs).mean(),
        }
    )


def next_day_target(daily: pd.DataFrame) -> pd.DataFrame:
    """The volatility of the day that follows each midnight, as a forecasting target.

    Takes `daily_volatility`'s table. Three moments are kept apart for every row:
      end             the index: the forecast's cutoff. Inputs may use candles that closed by then.
      target_start    where the target's day begins, which is the cutoff itself
      target_end      where it ends, and so when the label became known
    with `target`, `target_returns` and `target_expected` taken from that day. A feature
    table and this one line up on `end`: a feature's row and the target's row with the same
    `end` are what was known at a midnight and what the next 24 hours then did.

    A target is a label, so it is empty unless its day had every return. The two counts say
    why. The thin value itself stays in the daily table, where it describes the day.

    A forecast made some minutes after midnight still uses this target. Nothing from inside
    the day is among its inputs, so nothing leaks; the first minutes of the day have simply
    passed before the forecast is acted on.
    """
    complete = daily["returns"].to_numpy() == daily["expected"].to_numpy()
    return pd.DataFrame(
        {
            "target_start": daily["start"].to_numpy(),
            "target_end": daily.index,
            "target": np.where(complete, daily["volatility"].to_numpy(), np.nan),
            "target_returns": daily["returns"].to_numpy(),
            "target_expected": daily["expected"].to_numpy(),
        },
        index=pd.DatetimeIndex(daily["start"], name="end"),
    )
