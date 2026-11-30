"""Returns, daily volatility, the daily range and the next-day target: nothing invented, nothing changed by later candles."""

import numpy as np
import pandas as pd
import pytest

from tradingfeatures import (
    CandleError,
    Candles,
    daily_range,
    daily_volatility,
    har_inputs,
    log_returns,
    next_day_target,
)

HOUR = pd.Timedelta(hours=1)
DAY = pd.Timedelta(days=1)
MIDNIGHT = pd.Timestamp("2026-11-26 00:00", tz="UTC")


def hourly(closes: dict[pd.Timestamp, float]) -> Candles:
    """Made-up hourly candles with the given closes, keyed by open time."""
    close = pd.Series(closes, dtype="float64")
    frame = pd.DataFrame(
        {"open": close, "high": close * 1.01, "low": close * 0.99, "close": close, "volume": 1.0}
    )
    frame.index = pd.DatetimeIndex(frame.index, tz="UTC")
    return Candles("binance", "BTCUSDT", "1h", frame)


def steady(
    first_open: pd.Timestamp, hours: int, rate: float = 0.01, missing: tuple[int, ...] = ()
) -> Candles:
    """Candles whose close grows by `rate` in log terms every hour. `missing` hours are left out."""
    return hourly(
        {first_open + n * HOUR: 100 * float(np.exp(rate * n)) for n in range(hours) if n not in missing}
    )


def test_a_return_is_indexed_by_when_its_candle_ended():
    candles = hourly({MIDNIGHT: 100.0, MIDNIGHT + HOUR: 110.0, MIDNIGHT + 2 * HOUR: 99.0})

    returns = log_returns(candles)

    assert returns.index.tolist() == [MIDNIGHT + HOUR, MIDNIGHT + 2 * HOUR, MIDNIGHT + 3 * HOUR]
    assert returns.index.name == "end" and returns.name == "log_return"
    assert np.isnan(returns.iloc[0])  # the first candle has no close before it
    assert returns.iloc[1] == pytest.approx(np.log(1.1)) and returns.iloc[2] == pytest.approx(np.log(0.9))


def test_one_missing_candle_leaves_two_empty_returns():
    candles = steady(MIDNIGHT, 6, missing=(3,))

    returns = log_returns(candles)

    assert returns.isna().tolist() == [True, False, False, True, True, False]
    assert returns.dropna().tolist() == pytest.approx([0.01, 0.01, 0.01])  # no return spans the hole


def test_the_volatility_of_a_day_takes_25_closes_for_24_returns():
    # The worked example: the day 2026-11-26. Its first return starts from the close at 00:00,
    # which is the close of the candle that opened at 23:00 the day before.
    candles = steady(MIDNIGHT - HOUR, 25)

    day = daily_volatility(candles).loc[MIDNIGHT + DAY]

    assert (day["start"], day["returns"], day["expected"]) == (MIDNIGHT, 24, 24)
    assert day["volatility"] == pytest.approx(0.01 * np.sqrt(24))  # not scaled to a year


def test_without_the_close_before_midnight_the_day_has_23_returns():
    day = daily_volatility(steady(MIDNIGHT, 24)).loc[MIDNIGHT + DAY]

    assert day["returns"] == 23 and day["volatility"] == pytest.approx(0.01 * np.sqrt(23))


def test_a_missing_candle_costs_a_day_two_returns_and_nothing_is_scaled_up():
    candles = steady(MIDNIGHT - HOUR, 25, missing=(10,))

    day = daily_volatility(candles).loc[MIDNIGHT + DAY]

    assert (day["returns"], day["expected"]) == (22, 24)
    assert day["volatility"] == pytest.approx(0.01 * np.sqrt(22))


def test_a_day_with_no_return_is_empty_and_says_zero():
    candles = hourly({MIDNIGHT - HOUR: 100.0, MIDNIGHT + DAY: 101.0, MIDNIGHT + DAY + HOUR: 102.0})

    days = daily_volatility(candles, until=MIDNIGHT + 2 * DAY)

    assert days.loc[MIDNIGHT + DAY, "returns"] == 0 and np.isnan(days.loc[MIDNIGHT + DAY, "volatility"])
    assert days.loc[MIDNIGHT + 2 * DAY, "returns"] == 1


def test_a_day_that_has_not_ended_is_left_out():
    candles = steady(MIDNIGHT - HOUR, 25 + 15)  # the next day has run for 15 hours

    assert daily_volatility(candles).index.tolist() == [MIDNIGHT, MIDNIGHT + DAY]
    assert daily_volatility(candles, until=MIDNIGHT + DAY + 15 * HOUR).index.tolist() == [
        MIDNIGHT,
        MIDNIGHT + DAY,
    ]


def test_at_a_cutoff_a_day_is_reported_as_it_stood_with_the_candles_that_had_arrived():
    candles = steady(MIDNIGHT - HOUR, 25 - 3)  # the last three candles of the day never arrived

    assert MIDNIGHT + DAY not in daily_volatility(candles).index  # the table cannot tell that the day is over
    day = daily_volatility(candles, until=MIDNIGHT + DAY + pd.Timedelta(minutes=15)).loc[MIDNIGHT + DAY]
    assert (day["returns"], day["expected"]) == (21, 24)


def holed_walk(days: int = 12, seed: int = 7) -> Candles:
    """A made-up random walk of hourly candles with a tenth of them missing."""
    rng = np.random.default_rng(seed)
    hours = days * 24
    closes = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, hours)))
    kept = rng.random(hours) > 0.1
    start = MIDNIGHT - 3 * HOUR
    return hourly({start + n * HOUR: float(closes[n]) for n in range(hours) if kept[n]})


def cut(candles: Candles, moment: pd.Timestamp) -> Candles:
    """The candles that had closed by `moment`."""
    frame = candles.frame
    return Candles(
        candles.venue, candles.symbol, candles.interval, frame.loc[frame.index + candles.step <= moment]
    )


@pytest.mark.parametrize("hours_in", [1, 24, 27, 27.5, 96, 100, 171, 240])
def test_later_candles_never_change_a_value(hours_in):
    candles = holed_walk()
    moment = MIDNIGHT + hours_in * HOUR

    def same(build, known="end"):
        with_future, without = build(candles), build(cut(candles, moment), moment)
        when = with_future.index if known == "end" else with_future[known]
        expected = with_future.loc[when <= moment]
        tester = (
            pd.testing.assert_series_equal
            if isinstance(expected, pd.Series)
            else pd.testing.assert_frame_equal
        )
        tester(without, expected, check_freq=False)
        tester(
            build(candles, moment), expected, check_freq=False
        )  # the future is in the table and is not used
        return len(expected)

    assert same(lambda c, until=None: log_returns(c, until)) > 0
    assert same(lambda c, until=None: daily_volatility(c, until)) >= 0
    same(lambda c, until=None: next_day_target(daily_volatility(c, until)), known="target_end")
    same(lambda c, until=None: har_inputs(daily_volatility(c, until)))
    same(lambda c, until=None: daily_range(c, until))


def test_the_target_keeps_its_three_moments_apart():
    candles = steady(MIDNIGHT - HOUR, 1 + 48, rate=0.01)
    daily = daily_volatility(candles)

    target = next_day_target(daily)

    row = target.loc[MIDNIGHT]  # a forecast made at midnight on the 26th, for the 26th
    assert (row["target_start"], row["target_end"]) == (MIDNIGHT, MIDNIGHT + DAY)
    assert row["target"] == daily.loc[MIDNIGHT + DAY, "volatility"]
    assert (row["target_returns"], row["target_expected"]) == (24, 24)
    assert target.index.name == "end"


def test_a_day_that_is_not_complete_is_never_a_target():
    candles = steady(MIDNIGHT - HOUR, 1 + 48, missing=(10,))  # one candle of the 26th is missing
    daily = daily_volatility(candles)

    target = next_day_target(daily)

    assert daily.loc[MIDNIGHT + DAY, "volatility"] > 0  # the thin value still describes the day
    row = target.loc[MIDNIGHT]
    assert np.isnan(row["target"]) and (row["target_returns"], row["target_expected"]) == (22, 24)
    assert (
        target.loc[MIDNIGHT + DAY, "target"] == daily.loc[MIDNIGHT + 2 * DAY, "volatility"]
    )  # the 27th is whole
    assert target.dropna(subset="target").index.tolist() == [MIDNIGHT + DAY]  # so dropping empties is safe


def test_features_and_target_line_up_on_the_cutoff():
    candles = steady(MIDNIGHT - DAY - HOUR, 1 + 72)
    daily = daily_volatility(candles)

    # The stub of a day that the table starts in is dropped, and so is a day with no complete day after it.
    complete = daily.loc[daily["returns"] == daily["expected"]]
    table = complete[["volatility"]].join(next_day_target(daily), how="inner").dropna(subset="target")

    # At each midnight: the day that just ended, beside the day that then followed.
    assert table.index.tolist() == [MIDNIGHT, MIDNIGHT + DAY]
    assert (table["target_start"] == table.index).all() and (table["target_end"] == table.index + DAY).all()
    assert table.loc[MIDNIGHT, "volatility"] == daily.loc[MIDNIGHT, "volatility"]
    assert table.loc[MIDNIGHT, "target"] == daily.loc[MIDNIGHT + DAY, "volatility"]


def test_daily_candles_have_no_daily_volatility():
    frame = hourly({MIDNIGHT: 100.0, MIDNIGHT + DAY: 101.0}).frame

    with pytest.raises(CandleError, match="needs candles shorter than a day"):
        daily_volatility(Candles("binance", "USDTTRY", "1d", frame))


def test_an_empty_table_gives_empty_features():
    empty = hourly({})

    assert len(log_returns(empty)) == 0 and len(daily_volatility(empty)) == 0
    assert len(next_day_target(daily_volatility(empty))) == 0
    assert len(log_returns(steady(MIDNIGHT, 5), until=MIDNIGHT)) == 0  # nothing had closed by then
    with pytest.raises(CandleError, match="needs a time zone"):
        log_returns(steady(MIDNIGHT, 5), until=pd.Timestamp("2026-11-26 03:00"))


def test_the_regression_inputs_are_yesterday_last_week_and_last_month_over_complete_days():
    # 41 days whose hourly move grows by the day, so every day's variance is different and known.
    sizes = [0.001 * (n + 1) for n in range(41)]
    closes, price = {}, 100.0
    for n, size in enumerate(sizes):
        for hour in range(24):
            price *= float(np.exp(size if hour % 2 else -size))
            closes[MIDNIGHT + n * DAY + hour * HOUR] = price
    hole = MIDNIGHT + 38 * DAY + 5 * HOUR  # one candle of day 38 is missing
    daily = daily_volatility(hourly({t: c for t, c in closes.items() if t != hole}))

    known = har_inputs(daily)
    variance = [24 * size**2 for size in sizes]
    last = known.loc[MIDNIGHT + 41 * DAY]  # what is known at the midnight that ends day 40

    assert last["day"] == pytest.approx(variance[40])
    assert last["week"] == pytest.approx(
        np.mean([variance[n] for n in (34, 35, 36, 37, 39, 40)])
    )  # day 38 is thin
    assert last["month"] == pytest.approx(np.mean([variance[n] for n in range(11, 41) if n != 38]))
    assert np.isnan(known.loc[MIDNIGHT + 39 * DAY, "day"])  # the thin day itself is no "yesterday"
    assert np.isnan(
        known.loc[MIDNIGHT + 4 * DAY, "week"]
    )  # only three complete days so far: the first lacks a close
    assert known.loc[MIDNIGHT + 6 * DAY, "week"] == pytest.approx(np.mean(variance[1:6]))  # five are enough
    assert np.isnan(known.loc[MIDNIGHT + 20 * DAY, "month"]) and not np.isnan(
        known.loc[MIDNIGHT + 21 * DAY, "month"]
    )


def ranged(widths: dict[pd.Timestamp, float]) -> Candles:
    """Made-up hourly candles at a price of 100 whose high over low is exp(width), keyed by open time."""
    width = pd.Series(widths, dtype="float64")
    frame = pd.DataFrame(
        {
            "open": 100.0,
            "high": 100 * np.exp(width / 2),
            "low": 100 * np.exp(-width / 2),
            "close": 100.0,
            "volume": 1.0,
        }
    )
    frame.index = pd.DatetimeIndex(frame.index, tz="UTC")
    return Candles("binance", "BTCUSDT", "1h", frame)


PER_CANDLE = 1 / (4 * np.log(2))  # Parkinson's estimate for a candle whose ln(high / low) is 1


def test_the_daily_range_sums_each_candles_high_and_low_over_the_day():
    candles = ranged({MIDNIGHT + n * HOUR: 0.01 for n in range(24)})

    day = daily_range(candles).loc[MIDNIGHT + DAY]

    assert (day["start"], day["candles"], day["expected"]) == (MIDNIGHT, 24, 24)
    assert day["range_variance"] == pytest.approx(24 * 0.01**2 * PER_CANDLE)
    assert day["late_share"] == pytest.approx(1.0)  # an even day


def test_the_late_share_is_above_one_for_a_day_that_ended_busier_than_it_ran():
    # 18 quiet hours, then 6 hours with twice the range: four times the variance each.
    candles = ranged({MIDNIGHT + n * HOUR: 0.01 if n < 18 else 0.02 for n in range(24)})

    day = daily_range(candles).loc[MIDNIGHT + DAY]

    assert day["late_share"] == pytest.approx((6 * 4 * 24 / 6) / (18 + 6 * 4))
    assert daily_range(candles, late=1).loc[MIDNIGHT + DAY, "late_share"] == pytest.approx(4 * 24 / (18 + 24))


def test_a_day_with_a_missing_candle_has_no_range_and_says_how_many_it_had():
    candles = ranged({MIDNIGHT + n * HOUR: 0.01 for n in range(48) if n != 30})

    days = daily_range(candles)

    assert days.loc[MIDNIGHT + DAY, "range_variance"] > 0  # the first day is whole
    hole = days.loc[MIDNIGHT + 2 * DAY]
    assert (hole["candles"], hole["expected"]) == (23, 24)
    assert np.isnan(hole["range_variance"]) and np.isnan(hole["late_share"])


def test_a_day_without_any_range_has_no_late_share():
    candles = ranged({MIDNIGHT + n * HOUR: 0.0 for n in range(24)})

    day = daily_range(candles).loc[MIDNIGHT + DAY]

    assert day["range_variance"] == 0 and np.isnan(day["late_share"])


def test_the_daily_range_leaves_out_a_day_that_has_not_ended_and_reports_a_cutoff_as_it_stood():
    candles = ranged({MIDNIGHT + n * HOUR: 0.01 for n in range(24 + 15)})  # the next day has run for 15 hours

    assert daily_range(candles).index.tolist() == [MIDNIGHT + DAY]
    late = daily_range(
        ranged({MIDNIGHT + n * HOUR: 0.01 for n in range(21)}),
        until=MIDNIGHT + DAY + 15 * pd.Timedelta(minutes=1),
    )
    assert (late.loc[MIDNIGHT + DAY, "candles"], late.loc[MIDNIGHT + DAY, "expected"]) == (21, 24)
    assert np.isnan(late.loc[MIDNIGHT + DAY, "range_variance"])


def test_the_daily_range_refuses_a_late_part_that_is_not_part_of_a_day():
    candles = ranged({MIDNIGHT + n * HOUR: 0.01 for n in range(24)})

    for late in (0, 24, 30):
        with pytest.raises(CandleError, match="late"):
            daily_range(candles, late=late)
