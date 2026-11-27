"""Binance spot candles: read them, keep a market's whole history in a file, and turn rows into `Candles`.

    python -m tradingfeatures.sources.binance update --root DIR BTCUSDT ETHUSDT
    python -m tradingfeatures.sources.binance report --root DIR BTCUSDT

A history file holds the rows exactly as Binance sent them, prices as text. Numbers are
made only in `candles_from_rows`, which is the one way from Binance rows to a candle table.
Rows from anywhere else, such as your own archive of Binance replies, go through it too,
so both give the same table.

Needs the `history` extra: `pip install tradingfeatures[history]`.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from tradingfeatures.candles import Candles, gap_report, interval_length

VENUE = "binance"
URL = "https://api.binance.com/api/v3/klines"
LIMIT = 1000  # the most candles Binance returns for one request
PAUSE = 0.25  # seconds between requests
CLOSE_MARGIN_MS = 2000  # a candle counts as closed once its close time is this far in the past

# One row as Binance sends it. Times are integers in milliseconds, amounts are text.
FIELDS = (
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "trades",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
)
_INTEGERS = ("open_time", "close_time", "trades")
_KEPT = ("open", "high", "low", "close", "volume", "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume")  # fmt: skip


class SourceError(RuntimeError):
    """Binance did not answer as expected, or a history file does not match its record."""


def _step_ms(interval: str) -> int:
    return int(interval_length(interval).total_seconds()) * 1000


def check_rows(symbol: str, interval: str, rows: list[list]) -> None:
    """Raise unless every row has Binance's layout and closes within its own interval.

    A candle normally closes a millisecond before the next one opens. One that closes
    earlier is still a candle: trading stopped part of the way through it. See `cut_short`.
    """
    step = _step_ms(interval)
    for row in rows:
        ok = isinstance(row, list) and len(row) == len(FIELDS)
        ok = ok and all(
            isinstance(value, int) and not isinstance(value, bool)
            if name in _INTEGERS
            else isinstance(value, str)
            for name, value in zip(FIELDS, row, strict=True)
        )
        if not ok:
            raise SourceError(
                f"{VENUE} {symbol} {interval}: a row does not have the expected layout: {row!r}"
            )
        if not row[0] <= row[6] < row[0] + step:
            raise SourceError(
                f"{VENUE} {symbol} {interval}: the candle opening at {row[0]} does not close within its own {interval}"
            )


def cut_short(interval: str, rows: list[list]) -> list[str]:
    """Open times of candles that closed before their interval ended.

    Binance sends these when trading stopped part of the way through a candle, usually at the
    start of an outage. The prices and amounts are real, for the part of the interval that
    traded, so the candle is kept as it is.
    """
    step = _step_ms(interval)
    return [_iso(row[0]) for row in rows if row[6] != row[0] + step - 1]


def candles_from_rows(symbol: str, interval: str, rows: list[list]) -> Candles:
    """The candle table for rows as Binance sent them. The only place their text becomes numbers."""
    check_rows(symbol, interval, rows)
    columns = (
        dict(zip(FIELDS, zip(*rows, strict=True), strict=True)) if rows else {name: () for name in FIELDS}
    )
    # Python's own float() gives the float nearest to the text, the same on every machine.
    frame = pd.DataFrame(
        {name: np.fromiter(map(float, columns[name]), "float64", len(rows)) for name in _KEPT}
    )
    frame.index = pd.to_datetime(list(columns["open_time"]), unit="ms", utc=True)
    return Candles(VENUE, symbol, interval, frame)


def row_digest(row: list) -> str:
    """A fingerprint of one row. Two copies of a candle are the same reply when their fingerprints are."""
    return hashlib.sha256(json.dumps(row, separators=(",", ":")).encode()).hexdigest()


def rows_digest(rows: list[list]) -> str:
    whole = hashlib.sha256()
    for row in rows:
        whole.update(row_digest(row).encode())
    return whole.hexdigest()


def fetch_rows(
    client,
    symbol: str,
    interval: str,
    start_ms: int = 0,
    now: datetime | None = None,
    pause: float = PAUSE,
) -> list[list]:
    """Every closed candle opening at or after `start_ms`, oldest first. `client` is an `httpx.Client`.

    Starting at 0 gives the market's whole history. The candle that is still open is left out.
    """
    step = _step_ms(interval)
    closed_before = int((now or datetime.now(UTC)).timestamp() * 1000) - CLOSE_MARGIN_MS
    rows: list[list] = []
    while True:
        response = client.get(
            URL, params={"symbol": symbol, "interval": interval, "startTime": start_ms, "limit": LIMIT}
        )
        if response.status_code != 200:
            raise SourceError(
                f"{VENUE} {symbol} {interval}: answered {response.status_code}: {response.text[:200]}"
            )
        page = response.json()
        if not isinstance(page, list):
            raise SourceError(f"{VENUE} {symbol} {interval}: the answer is not a list of candles")
        check_rows(symbol, interval, page)
        opens = [row[0] for row in page]
        # Two candles for one open time would silently become one, and a page that does not
        # move forward would be asked for again without end.
        if any(later <= earlier for earlier, later in itertools.pairwise(opens)) or (
            opens and opens[0] < start_ms
        ):
            raise SourceError(
                f"{VENUE} {symbol} {interval}: the answer's candles are out of order, repeat an open time,"
                f" or start before the one asked for ({start_ms})"
            )
        rows += [row for row in page if row[6] < closed_before]
        if len(page) < LIMIT:
            return rows
        start_ms = page[-1][0] + step
        time.sleep(pause)


# --- the history file ---------------------------------------------------------------------------


def history_path(root: Path | str, symbol: str, interval: str) -> Path:
    return Path(root) / VENUE / symbol / f"{interval}.parquet"


def _record_path(path: Path) -> Path:
    return path.with_suffix(".json")


def read_rows(root: Path | str, symbol: str, interval: str) -> list[list]:
    """The stored rows, exactly as Binance sent them. An empty list when nothing is stored."""
    import pyarrow.parquet as pq

    path = history_path(root, symbol, interval)
    if not path.exists():
        return []
    columns = pq.read_table(path, columns=list(FIELDS)).to_pydict()
    return [list(row) for row in zip(*(columns[name] for name in FIELDS), strict=True)]


def read_record(root: Path | str, symbol: str, interval: str) -> dict | None:
    """What is known about a history file: its source, its size, its fingerprint and each download."""
    path = _record_path(history_path(root, symbol, interval))
    return json.loads(path.read_text()) if path.exists() else None


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(root: Path | str, symbol: str, interval: str, rows: list[list], record: dict) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = history_path(root, symbol, interval)
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = list(zip(*rows, strict=True)) if rows else [()] * len(FIELDS)
    table = pa.table(
        {
            name: pa.array(values, type=pa.int64() if name in _INTEGERS else pa.string())
            for name, values in zip(FIELDS, columns, strict=True)
        }
    )
    # Each file is written beside its place and then moved in, so a crash never leaves half a file.
    partial = path.with_suffix(".parquet.partial")
    pq.write_table(table, partial)
    os.replace(partial, path)
    partial = path.with_suffix(".json.partial")
    partial.write_text(json.dumps(record, indent=2) + "\n")
    os.replace(partial, _record_path(path))


@dataclass(frozen=True)
class Update:
    candles: Candles
    added: int  # candles that were not stored before
    revised: tuple[str, ...]  # open times of stored candles that Binance now sends differently


def update(
    root: Path | str,
    symbol: str,
    interval: str,
    client,
    now: datetime | None = None,
    pause: float = PAUSE,
) -> Update:
    """Download what is new and store it. The first run fetches the market's whole history.

    A later run starts at the last stored candle and reads it again. If Binance now sends a
    stored candle differently, the new row replaces it and the record notes the open time.
    Nothing is written unless the whole table passes the candle checks.

    What is already stored is checked against its record first. An update never gives a
    changed or half-written file a new fingerprint: it stops and says how to rebuild.
    """
    now = now or datetime.now(UTC)
    stored, known = read_rows(root, symbol, interval), read_record(root, symbol, interval)
    if stored or known is not None:
        _check_stored(root, symbol, interval, stored, known)
    fetched = fetch_rows(client, symbol, interval, stored[-1][0] if stored else 0, now, pause)
    by_open = {row[0]: row for row in stored}
    added = [row for row in fetched if row[0] not in by_open]
    revised = tuple(_iso(row[0]) for row in fetched if row[0] in by_open and by_open[row[0]] != row)
    by_open.update((row[0], row) for row in fetched)
    rows = [by_open[open_ms] for open_ms in sorted(by_open)]
    candles = candles_from_rows(symbol, interval, rows)

    # Two updates of one market at the same time would each write what it read at its start,
    # and the later one would undo the other. This is a check, not a lock: it catches an
    # update that finished while this one was fetching.
    if read_record(root, symbol, interval) != known:
        raise SourceError(
            f"{VENUE} {symbol} {interval}: another update changed the stored history while this one"
            " was running. Nothing was written. Run the update again."
        )

    record = known or {
        "venue": VENUE,
        "symbol": symbol,
        "interval": interval,
        "source": URL,
        "downloads": [],
    }
    at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if added or revised:
        download = {"at": at, "added": len(added), "revised": list(revised)}
        if added:
            download |= {"first_added": _iso(added[0][0]), "last_added": _iso(added[-1][0])}
        record["downloads"].append(download)
    record |= {
        "checked_at": at,
        "rows": len(rows),
        "first_open": _iso(rows[0][0]) if rows else None,
        "last_open": _iso(rows[-1][0]) if rows else None,
        "cut_short": len(cut_short(interval, rows)),
        "rows_sha256": rows_digest(rows),
    }
    _write(root, symbol, interval, rows, record)
    return Update(candles, len(added), revised)


def _stored(root: Path | str, symbol: str, interval: str) -> list[list]:
    """The stored rows, after checking that they are the ones their record describes."""
    rows, record = read_rows(root, symbol, interval), read_record(root, symbol, interval)
    if not rows and record is None:
        raise SourceError(f"{VENUE} {symbol} {interval}: no history is stored under {root}")
    _check_stored(root, symbol, interval, rows, record)
    return rows


def load(root: Path | str, symbol: str, interval: str) -> Candles:
    """The stored history as a candle table.

    The rows are checked against their record first, so features are never built from a
    file that was changed or half written. Raises if nothing is stored.
    """
    return candles_from_rows(symbol, interval, _stored(root, symbol, interval))


def _check_stored(
    root: Path | str, symbol: str, interval: str, rows: list[list], record: dict | None
) -> None:
    """Raise unless the stored rows and their record belong together."""
    path = history_path(root, symbol, interval)
    if record is not None and len(rows) == record["rows"] and rows_digest(rows) == record["rows_sha256"]:
        return
    raise SourceError(
        f"{VENUE} {symbol} {interval}: the stored rows do not match their record."
        f" The file was changed, or a write was interrupted. To rebuild it, delete {path}"
        f" and {_record_path(path)} and run the update again."
    )


def verify(root: Path | str, symbol: str, interval: str) -> None:
    """Raise unless the stored rows are the ones the record describes."""
    _stored(root, symbol, interval)


# --- the command ----------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tradingfeatures.sources.binance", description=__doc__.split("\n")[0]
    )
    parser.add_argument("command", choices=["update", "report"])
    parser.add_argument("symbols", nargs="+", metavar="SYMBOL")
    parser.add_argument("--root", required=True, help="the folder that holds the history files")
    parser.add_argument("--interval", default="1h")
    args = parser.parse_args(argv)

    if args.command == "report":
        for symbol in args.symbols:
            print(gap_report(load(args.root, symbol, args.interval)))  # load checks the file first
            print(
                f"  {read_record(args.root, symbol, args.interval)['cut_short']} cut short by a stop in trading"
            )
        return 0

    import httpx

    with httpx.Client(timeout=30) as client:
        for symbol in args.symbols:
            result = update(args.root, symbol, args.interval, client)
            print(gap_report(result.candles))
            print(
                f"  {read_record(args.root, symbol, args.interval)['cut_short']} cut short by a stop in trading"
            )
            print(f"  {result.added} new, {len(result.revised)} revised")
            for moment in result.revised:
                print(f"    revised: {moment}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
