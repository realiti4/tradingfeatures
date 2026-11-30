"""Turns exchange candles into model inputs without inventing data."""

from tradingfeatures.candles import (
    CandleError,
    Candles,
    Gap,
    GapReport,
    gap_report,
    interval_length,
    on_grid,
)
from tradingfeatures.features import (
    daily_range,
    daily_volatility,
    har_inputs,
    log_returns,
    next_day_target,
)

__version__ = "1.0.0.dev0"

__all__ = [
    "CandleError",
    "Candles",
    "Gap",
    "GapReport",
    "__version__",
    "daily_range",
    "daily_volatility",
    "gap_report",
    "har_inputs",
    "interval_length",
    "log_returns",
    "next_day_target",
    "on_grid",
]
