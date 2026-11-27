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

__version__ = "1.0.0.dev0"

__all__ = [
    "CandleError",
    "Candles",
    "Gap",
    "GapReport",
    "__version__",
    "gap_report",
    "interval_length",
    "on_grid",
]
