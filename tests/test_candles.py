"""The candle table keeps what it is given: holes stay holes and zeros stay zeros."""

import re

import numpy as np
import pandas as pd
import pytest

from tradingfeatures import CandleError, Candles, Gap, gap_report, interval_length, on_grid

T0 = pd.Timestamp("2026-03-01 00:00", tz="UTC")
HOUR = pd.Timedelta(hours=1)


def rows(hours, **columns) -> pd.DataFrame:
    """Made-up hourly candles opening `hours` after T0. Every candle is 100/101/99/100 with volume 5."""
    frame = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 5.0},
        index=pd.DatetimeIndex([T0 + h * HOUR for h in hours], tz="UTC").as_unit("ns"),
    )
    for name, values in columns.items():
        frame[name] = values
    return frame


def hourly(frame: pd.DataFrame) -> Candles:
    return Candles("binance", "BTCUSDT", "1h", frame)


# Hours 3, 4 and 7 are missing. Hour 5 exists and had no trade in it.
HOLED = rows(
    [0, 1, 2, 5, 6, 8], volume=[5.0, 7.5, 1.0, 0.0, 2.0, 3.0], close=[100.0, 100.5, 99.5, 99.5, 100.2, 100.0]
)


def test_a_table_with_holes_and_zeros_comes_back_unchanged():
    candles = hourly(HOLED)

    pd.testing.assert_frame_equal(candles.frame, HOLED, check_names=False, check_freq=False)
    assert len(candles) == 6  # no candle was invented for the missing hours
    assert candles.frame["volume"].tolist() == [5.0, 7.5, 1.0, 0.0, 2.0, 3.0]  # the zero is still a zero
    assert not candles.frame.isna().any().any()


def test_the_table_is_a_sorted_copy_in_utc():
    given = rows([2, 0, 1], close=[100.2, 100.0, 100.1])
    given.index = given.index.tz_convert("Europe/Istanbul").as_unit("us")  # another zone, another precision

    candles = hourly(given)
    given.loc[given.index[0], "close"] = 0.0  # a later change by the caller does not reach the table

    assert str(candles.frame.index.dtype) == "datetime64[ns, UTC]" and candles.frame.index.name == "open_time"
    assert candles.frame.index.tolist() == [T0, T0 + HOUR, T0 + 2 * HOUR]
    assert candles.frame["close"].tolist() == [100.0, 100.1, 100.2]


def test_numbers_sent_as_text_are_read_as_numbers():
    as_text = rows([0, 1]).astype(str)

    assert hourly(as_text).frame["close"].tolist() == [100.0, 100.0]
    assert hourly(as_text).frame.dtypes.eq("float64").all()


def test_the_extra_columns_a_venue_gives_are_kept():
    candles = hourly(rows([0, 1], quote_volume=[500.0, 0.0], trades=[12, 0], taker_buy_volume=[2.0, 0.0]))

    assert list(candles.frame.columns) == [
        "open", "high", "low", "close", "volume", "quote_volume", "trades", "taker_buy_volume",
    ]  # fmt: skip
    assert candles.frame["trades"].tolist() == [12.0, 0.0]


def naive(frame):
    frame.index = frame.index.tz_localize(None)
    return frame


def with_value(column, value, row=1):
    frame = rows([0, 1, 2])
    frame.loc[frame.index[row], column] = value
    return frame


@pytest.mark.parametrize(
    ("frame", "message"),
    [
        (naive(rows([0, 1])), "the index must be the candles' open times, with a time zone"),
        (rows([0, 1]).drop(columns="volume"), "missing column volume"),
        (rows([0, 1], vwap=[1.0, 2.0]), "unknown column vwap"),
        (rows([0, 1, 1]), "more than one candle for the same open time: 2026-03-01 01:00:00+00:00"),
        (rows([0, 0.5, 1]), "open times that are not on the 1h grid: 2026-03-01 00:30:00+00:00"),
        (with_value("close", np.nan), "an empty or infinite value: 2026-03-01 01:00:00+00:00"),
        (with_value("volume", np.inf), "an empty or infinite value"),
        (with_value("low", 0.0), "a price that is zero or negative"),
        (with_value("volume", -1.0), "a negative amount"),
        (with_value("high", 99.5), "a high or low that does not contain the other prices"),
        (with_value("low", 100.5), "a high or low that does not contain the other prices"),
        (rows([0, 1]).assign(close="n/a"), "a value is not a number"),
    ],
)
def test_rows_that_break_a_rule_are_refused_with_the_reason(frame, message):
    with pytest.raises(CandleError, match=re.escape(message)) as error:
        hourly(frame)
    assert str(error.value).startswith("binance BTCUSDT 1h: ")


def test_a_long_list_of_bad_times_is_counted_not_printed():
    frame = rows(range(10))
    frame["volume"] = -1.0

    with pytest.raises(CandleError, match="a negative amount: 10 candles, first at 2026-03-01 00:00:00"):
        hourly(frame)


@pytest.mark.parametrize(
    ("interval", "length"),
    [("1m", "1min"), ("15m", "15min"), ("1h", "1h"), ("4h", "4h"), ("1d", "1D")],
)
def test_an_interval_divides_a_day_evenly(interval, length):
    assert interval_length(interval) == pd.Timedelta(length)


@pytest.mark.parametrize("interval", ["", "h", "0h", "7h", "2d", "1w", "1M", "1 h", "60"])
def test_other_intervals_are_refused(interval):
    with pytest.raises(CandleError, match="not an interval that divides a day evenly"):
        interval_length(interval)
    with pytest.raises(CandleError):
        Candles("binance", "BTCUSDT", interval, rows([0]))


def test_daily_candles_open_at_midnight_utc():
    days = rows([0, 24, 72])

    assert len(Candles("binance", "USDTTRY", "1d", days)) == 3
    with pytest.raises(CandleError, match="not on the 1d grid"):
        Candles("binance", "USDTTRY", "1d", rows([0, 25]))


def test_the_gap_report_lists_the_holes():
    report = gap_report(hourly(HOLED))

    assert (report.first, report.last) == (T0, T0 + 8 * HOUR)
    assert (report.present, report.missing, report.expected) == (6, 3, 9)
    assert report.zero_volume == 1
    assert report.gaps == (
        Gap(start=T0 + 3 * HOUR, end=T0 + 4 * HOUR, count=2),
        Gap(start=T0 + 7 * HOUR, end=T0 + 7 * HOUR, count=1),
    )
    assert str(report).splitlines() == [
        "binance BTCUSDT 1h: 6 candles from 2026-03-01 00:00 to 2026-03-01 08:00 UTC",
        "  2 gaps, 3 missing; 1 with zero volume",
        "  2 missing from 2026-03-01 03:00",
        "  1 missing from 2026-03-01 07:00",
    ]


def test_a_complete_table_and_an_empty_one_report_no_gaps():
    whole = gap_report(hourly(rows(range(48))))
    empty = gap_report(hourly(rows([])))

    assert (whole.present, whole.missing, whole.gaps) == (48, 0, ())
    assert (empty.present, empty.first, empty.gaps) == (0, None, ()) and str(empty).endswith("no candles")


def test_on_the_grid_a_missing_candle_is_an_empty_row_marked_absent():
    grid = on_grid(hourly(HOLED))

    assert grid.index.tolist() == [T0 + h * HOUR for h in range(9)]
    assert grid["present"].tolist() == [True, True, True, False, False, True, True, False, True]
    assert grid.loc[~grid["present"], ["open", "high", "low", "close", "volume"]].isna().all().all()
    assert grid.loc[T0 + 5 * HOUR, "volume"] == 0.0  # a real zero, not a hole
    pd.testing.assert_frame_equal(
        grid.loc[grid["present"]].drop(columns="present"), hourly(HOLED).frame, check_freq=False
    )


def test_the_grid_can_reach_beyond_the_candles():
    candles = hourly(rows([2, 3]))

    grid = on_grid(candles, start=T0, end=T0 + 5 * HOUR)

    assert grid["present"].tolist() == [False, False, True, True, False, False]
    assert on_grid(hourly(rows([])), start=T0, end=T0 + HOUR)["present"].tolist() == [False, False]
    with pytest.raises(CandleError, match="start is not on the 1h grid"):
        on_grid(candles, start=T0 + pd.Timedelta(minutes=10))
    with pytest.raises(CandleError, match="needs a start and an end"):
        on_grid(hourly(rows([])))


def test_a_stretch_of_the_table_is_a_table():
    part = hourly(HOLED).between(T0 + HOUR, T0 + 6 * HOUR)

    assert part.frame.index.tolist() == [T0 + h * HOUR for h in (1, 2, 5, 6)]
    assert (part.venue, part.symbol, part.interval) == ("binance", "BTCUSDT", "1h")


def test_two_tables_are_equal_when_market_and_candles_are():
    assert hourly(HOLED) == hourly(HOLED.copy())
    assert hourly(HOLED) != hourly(HOLED.iloc[:-1])
    assert hourly(HOLED) != Candles("binance", "ETHUSDT", "1h", HOLED)
