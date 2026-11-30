# Design

This page explains the rules the library follows and what real exchange data looks like, which is why the rules exist.

## What the library is for

One careful way of turning candles into model inputs, used unchanged in two places:

- **Research:** years of downloaded history, to train and compare models.
- **Live:** the candles you had at the moment of a decision.

If the two build a feature differently, a model is tested on one kind of data and run on another. Most of the rules below exist to keep the two the same.

## What real data looks like

Measured on Binance's hourly BTCUSDT history, 2017-08-17 to 2026-11-27, 81,220 candles:

| What | How many | What the library does |
|---|---|---|
| Missing hours, in 28 gaps | 128 | They stay missing. The longest gap is 33 hours, from 2018-02-08. |
| Hours with a volume of zero | 4 | They stay zero. |
| Candles cut short | 14 | They are kept, and counted by the Binance source. |

A candle is **cut short** when trading stopped part of the way through it, usually at the start of an outage. Binance sends it with a close time earlier than the end of the hour. Its prices and amounts are real, for the part of the hour that traded, so it is a candle like any other.

A day's volatility is still right with one in it: the day's moves are all counted, and one of the 24 steps is simply uneven. Three of Bitcoin's 3,359 complete days contain one. `binance.cut_short` lists them for a caller that wants strictly even hourly steps.

## The rules

### 1. One candle table, whatever the source

A `Candles` is one market on one venue at one interval, with one row per open time in UTC. The columns and their units are fixed and written at the top of [`tradingfeatures/candles.py`](../tradingfeatures/candles.py). Rows that break a rule are refused when the table is built, with a message that names the rule and the first few offending times.

### 2. A missing candle stays missing

A `Candles` holds only candles that exist. `on_grid` lays it on a complete time grid, where a missing candle is an empty row with `present` false. The library never interpolates and never carries a value forward.

A return next to a missing candle is empty. So one missing candle leaves two empty returns: its own, and the next candle's, which has no close before it.

### 3. A value never changes when later candles are added

Every feature value is indexed by `end`, the end of the window it used. A value at `end` uses nothing after `end`.

"Closed" and "available" are different moments. A candle that closed at 00:00 and reached you at 00:17 was not available to a decision at 00:15.

- **Live**, give the library only the candles you had at the cutoff, and pass `until=cutoff`. A window whose candles had not all arrived is reported as it stood.
- **For downloaded history**, a candle is taken as available when it closes. That is an assumption, and a slightly generous one.

A day that has not ended is never returned. Its value would change as its candles arrive.

### 4. A value says what it was built from

Daily volatility comes with `returns` and `expected`: 22 of 24, for a day with one missing candle. The library does not scale a thin value up and does not drop it. The caller decides.

### 5. The core does no network and no database access

The candle table and the features are functions on tables. A source is a separate small module that returns the candle table, and is the only code that touches a network. `tradingfeatures.sources.binance` is the first.

### 6. Text becomes a number in one place

A Binance history file holds the rows as Binance sent them, prices as text. `candles_from_rows` is the only place they become floats. If you keep your own archive of Binance's replies, pass its rows to the same function. Then both give the same table and the same features, by construction and not by luck.

### 7. Numbers are 64-bit floats

This is for analysis, not accounting. Do not use it to keep books.

## Daily volatility, exactly

The volatility of a UTC day is the square root of the sum of its squared log returns. It is not scaled to a year.

With hourly candles a day has 24 returns:

- The first runs from the close at 00:00 to the close at 01:00. The close at 00:00 belongs to the last candle of the day before.
- The last ends at 24:00.

That is 25 closes in a row for 24 returns.

## The daily range, exactly

`daily_range` measures a UTC day from the high and low of each of its candles, which show how far the price went inside a candle. A candle's measure is ln(high / low)² / (4 ln 2), Parkinson's estimate of its variance. The day's `range_variance` is the sum over its candles. It is a variance, on the same scale as the square of the daily volatility.

`late_share` says how the day was shaped. It is the part of the sum that came from the day's last candles (6 by default: 18:00 to 24:00 with hourly candles), divided by what an even day gives them. An even day is 1. A day that ended busier than it ran is above 1, and one that was calming down is below 1.

Both are empty unless the day has every candle, and the table says how many it had (`candles` of `expected`). A share of a day with holes would say more about the holes than about the day.

## The next-day target

`next_day_target` turns the daily table into a forecasting target and keeps three moments apart:

| Column | Meaning |
|---|---|
| `end` (the index) | The forecast's cutoff. Inputs may use candles that closed by then. |
| `target_start` | Where the target's day begins. It is the cutoff itself. |
| `target_end` | Where it ends, which is when the label became known. |

A feature table and the target line up on `end`. A row is what was known at a midnight, beside what the next 24 hours then did.

A target is a label, so it is empty unless its day had every return. The thin value stays in the daily table, where it describes the day.

A forecast made a few minutes after midnight still uses this target. Nothing from inside the day is among its inputs, so nothing leaks. The first minutes of the day have simply passed before the forecast is acted on.
