"""Binance history, against a made-up Binance: nothing here touches the network."""

import json

import httpx
import pandas as pd
import pytest

from tradingfeatures import CandleError, gap_report
from tradingfeatures.sources import binance
from tradingfeatures.sources.binance import (
    SourceError,
    candles_from_rows,
    fetch_rows,
    load,
    read_record,
    read_rows,
    update,
    verify,
)

T0 = pd.Timestamp("2026-03-01 00:00", tz="UTC")
HOUR_MS = 3_600_000
T0_MS = int(T0.timestamp()) * 1000
NOW = (T0 + pd.Timedelta(hours=10, minutes=30)).to_pydatetime()  # hours 0 to 9 have closed, hour 10 is open


def row(
    hour: int, close: str = "100.00000000", volume: str = "5.00000000", high: str = "101.00000000"
) -> list:
    """One hourly candle as Binance sends it, opening `hour` hours after T0."""
    start = T0_MS + hour * HOUR_MS
    return [start, "100.00000000", high, "99.00000000", close, volume, start + HOUR_MS - 1, "500.00000000", 12, "2.00000000", "200.00000000", "0"]  # fmt: skip


class FakeBinance:
    """Answers like Binance: the candles from startTime on, at most `limit` of them."""

    def __init__(self, rows: list[list]):
        self.rows = {r[0]: r for r in rows}
        self.requests: list[dict] = []
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.requests.append(params)
        if self.status != 200:
            return httpx.Response(self.status, text="slow down")
        start, limit = int(params["startTime"]), int(params["limit"])
        return httpx.Response(200, json=[self.rows[k] for k in sorted(self.rows) if k >= start][:limit])

    @property
    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def get(server, root, now=NOW):
    return update(root, "BTCUSDT", "1h", server.client, now=now, pause=0)


def test_rows_become_a_candle_table_with_every_column():
    candles = candles_from_rows("BTCUSDT", "1h", [row(0, close="100.10000000"), row(1, volume="0.00000000")])

    assert (candles.venue, candles.symbol, candles.interval) == ("binance", "BTCUSDT", "1h")
    assert list(candles.frame.columns) == [
        "open", "high", "low", "close", "volume", "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume",
    ]  # fmt: skip
    assert candles.frame.index.tolist() == [T0, T0 + pd.Timedelta(hours=1)]
    assert candles.frame["close"].tolist() == [100.1, 100.0]  # the float nearest to the text
    assert candles.frame["volume"].tolist() == [5.0, 0.0] and candles.frame["trades"].tolist() == [12.0, 12.0]
    assert len(candles_from_rows("BTCUSDT", "1h", [])) == 0


@pytest.mark.parametrize(
    ("rows", "interval", "message"),
    [
        ([row(0)[:6]], "1h", "does not have the expected layout"),
        (
            [[*row(0)[:4], 100.0, *row(0)[5:]]],
            "1h",
            "does not have the expected layout",
        ),  # a price as a number
        ([row(0)], "15m", "does not close within its own 15m"),
    ],
)
def test_rows_in_another_layout_are_refused(rows, interval, message):
    with pytest.raises(SourceError, match=message):
        candles_from_rows("BTCUSDT", interval, rows)


def test_a_candle_cut_short_by_a_stop_in_trading_is_kept_and_counted(tmp_path):
    halted = row(2, volume="1.50000000")
    halted[6] = halted[0] + 28 * 60_000 + 14_788  # trading stopped 28 minutes into the hour
    server = FakeBinance([row(0), row(1), halted, row(9), row(10)])  # and came back seven hours later

    result = get(server, tmp_path)

    assert binance.cut_short("1h", read_rows(tmp_path, "BTCUSDT", "1h")) == ["2026-03-01T02:00:00Z"]
    assert read_record(tmp_path, "BTCUSDT", "1h")["cut_short"] == 1
    assert result.candles.frame["volume"].tolist() == [5.0, 5.0, 1.5, 5.0]  # what traded in that part hour
    assert gap_report(result.candles).missing == 6


def test_the_whole_history_is_fetched_page_by_page_without_the_open_candle(monkeypatch):
    monkeypatch.setattr(binance, "LIMIT", 4)
    server = FakeBinance([row(h) for h in range(11)])  # hour 10 is still open

    rows = fetch_rows(server.client, "BTCUSDT", "1h", now=NOW, pause=0)

    assert [r[0] for r in rows] == [T0_MS + h * HOUR_MS for h in range(10)]
    assert [int(r["startTime"]) for r in server.requests] == [0, T0_MS + 4 * HOUR_MS, T0_MS + 8 * HOUR_MS]
    assert {(r["symbol"], r["interval"], r["limit"]) for r in server.requests} == {("BTCUSDT", "1h", "4")}


def test_the_first_update_stores_everything_and_the_next_one_continues(tmp_path):
    server = FakeBinance([row(h, close=f"100.{h}0000000") for h in range(11)])

    first = get(server, tmp_path)

    assert (first.added, first.revised, len(first.candles)) == (10, (), 10)
    assert (tmp_path / "binance" / "BTCUSDT" / "1h.parquet").exists()
    assert read_rows(tmp_path, "BTCUSDT", "1h") == [
        server.rows[T0_MS + h * HOUR_MS] for h in range(10)
    ]  # text kept
    record = read_record(tmp_path, "BTCUSDT", "1h")
    assert (record["rows"], record["first_open"], record["last_open"]) == (10, "2026-03-01T00:00:00Z", "2026-03-01T09:00:00Z")  # fmt: skip
    assert record["source"] == binance.URL and record["checked_at"] == "2026-03-01T10:30:00Z"
    assert record["downloads"] == [
        {
            "at": "2026-03-01T10:30:00Z",
            "added": 10,
            "revised": [],
            "first_added": "2026-03-01T00:00:00Z",
            "last_added": "2026-03-01T09:00:00Z",
        }
    ]

    server.rows |= {r[0]: r for r in (row(11), row(12), row(13))}
    server.requests.clear()
    later = get(server, tmp_path, now=NOW + pd.Timedelta(hours=3))

    assert int(server.requests[0]["startTime"]) == T0_MS + 9 * HOUR_MS  # reads the last stored candle again
    assert (later.added, later.revised, len(later.candles)) == (3, (), 13)
    assert load(tmp_path, "BTCUSDT", "1h") == later.candles
    assert len(read_record(tmp_path, "BTCUSDT", "1h")["downloads"]) == 2
    verify(tmp_path, "BTCUSDT", "1h")

    again = get(server, tmp_path, now=NOW + pd.Timedelta(hours=3, minutes=5))  # nothing new
    record = read_record(tmp_path, "BTCUSDT", "1h")
    assert (
        again.added == 0 and len(record["downloads"]) == 2 and record["checked_at"] == "2026-03-01T13:35:00Z"
    )


def test_a_gap_in_binances_own_history_stays_a_gap(tmp_path):
    server = FakeBinance([row(h) for h in range(11) if h not in (3, 4)])

    report = gap_report(get(server, tmp_path).candles)

    assert (report.present, report.missing, len(report.gaps)) == (8, 2, 1)


def test_a_stored_candle_that_binance_now_sends_differently_is_replaced_and_noted(tmp_path):
    server = FakeBinance([row(h) for h in range(11)])
    get(server, tmp_path)
    server.rows[T0_MS + 9 * HOUR_MS] = row(9, close="100.50000000")

    result = get(server, tmp_path)

    assert (result.added, result.revised) == (0, ("2026-03-01T09:00:00Z",))
    assert read_rows(tmp_path, "BTCUSDT", "1h")[-1][4] == "100.50000000"
    assert read_record(tmp_path, "BTCUSDT", "1h")["downloads"][-1]["revised"] == ["2026-03-01T09:00:00Z"]


def test_a_failed_request_leaves_the_stored_history_alone(tmp_path):
    server = FakeBinance([row(h) for h in range(11)])
    get(server, tmp_path)
    before = (read_rows(tmp_path, "BTCUSDT", "1h"), read_record(tmp_path, "BTCUSDT", "1h"))
    server.status = 429

    with pytest.raises(SourceError, match="binance BTCUSDT 1h: answered 429: slow down"):
        get(server, tmp_path, now=NOW + pd.Timedelta(hours=3))

    assert (read_rows(tmp_path, "BTCUSDT", "1h"), read_record(tmp_path, "BTCUSDT", "1h")) == before


def test_nothing_is_stored_when_the_candles_break_a_rule(tmp_path):
    server = FakeBinance([row(0), row(1, high="98.00000000")])  # a high below the low

    with pytest.raises(CandleError, match="a high or low that does not contain the other prices"):
        get(server, tmp_path)

    assert read_rows(tmp_path, "BTCUSDT", "1h") == [] and read_record(tmp_path, "BTCUSDT", "1h") is None


def test_verify_notices_rows_that_are_not_the_recorded_ones(tmp_path):
    with pytest.raises(SourceError, match="no history is stored"):
        verify(tmp_path, "BTCUSDT", "1h")
    get(FakeBinance([row(h) for h in range(11)]), tmp_path)
    verify(tmp_path, "BTCUSDT", "1h")

    rows = read_rows(tmp_path, "BTCUSDT", "1h")
    rows[2][4] = "100.90000000"
    binance._write(tmp_path, "BTCUSDT", "1h", rows, read_record(tmp_path, "BTCUSDT", "1h"))

    with pytest.raises(SourceError, match="do not match their record"):
        verify(tmp_path, "BTCUSDT", "1h")


def test_an_update_refuses_a_changed_file_instead_of_giving_it_a_new_fingerprint(tmp_path):
    server = FakeBinance([row(h) for h in range(11)])
    get(server, tmp_path)
    rows = read_rows(tmp_path, "BTCUSDT", "1h")
    rows[2][8] = 13  # someone, or a bad disk, changed a stored trade count
    binance._write(tmp_path, "BTCUSDT", "1h", rows, read_record(tmp_path, "BTCUSDT", "1h"))

    with pytest.raises(SourceError, match="do not match their record") as error:
        get(server, tmp_path)  # nothing new to fetch: before, this rewrote the fingerprint and hid the change
    assert "delete" in str(error.value) and "1h.parquet" in str(error.value)  # it says how to rebuild
    with pytest.raises(SourceError):
        verify(tmp_path, "BTCUSDT", "1h")  # and the damage is still visible afterwards

    for file in (tmp_path / "binance" / "BTCUSDT").iterdir():
        file.unlink()
    assert get(server, tmp_path).added == 10  # rebuilt from Binance
    verify(tmp_path, "BTCUSDT", "1h")


def test_a_write_interrupted_between_its_two_files_is_noticed_by_the_next_update(tmp_path, monkeypatch):
    server = FakeBinance([row(h) for h in range(11)])
    get(server, tmp_path)
    server.rows |= {r[0]: r for r in (row(11), row(12), row(13))}
    real_replace = binance.os.replace

    def fail_on_the_record(source, target):
        if str(target).endswith(".json"):
            raise OSError("the machine went down here")
        real_replace(source, target)

    monkeypatch.setattr(binance.os, "replace", fail_on_the_record)
    with pytest.raises(OSError):
        get(server, tmp_path, now=NOW + pd.Timedelta(hours=3))  # the rows were replaced, the record was not
    monkeypatch.setattr(binance.os, "replace", real_replace)

    assert (
        len(read_rows(tmp_path, "BTCUSDT", "1h")) == 13
        and read_record(tmp_path, "BTCUSDT", "1h")["rows"] == 10
    )
    with pytest.raises(SourceError, match="a write was interrupted"):
        get(server, tmp_path, now=NOW + pd.Timedelta(hours=3))


def test_features_are_never_built_from_a_file_that_fails_its_check(tmp_path):
    with pytest.raises(SourceError, match="no history is stored"):
        load(tmp_path, "BTCUSDT", "1h")
    get(FakeBinance([row(h) for h in range(11)]), tmp_path)
    rows = read_rows(tmp_path, "BTCUSDT", "1h")
    rows[4][4] = "100.90000000"  # one stored close changed, the record left as it was
    binance._write(tmp_path, "BTCUSDT", "1h", rows, read_record(tmp_path, "BTCUSDT", "1h"))

    with pytest.raises(SourceError, match="do not match their record"):
        load(
            tmp_path, "BTCUSDT", "1h"
        )  # before, this loaded and the change became a return that never happened


def test_an_update_overtaken_by_another_writes_nothing(tmp_path):
    server = FakeBinance([row(h) for h in range(11)])
    get(server, tmp_path)
    server.rows |= {r[0]: r for r in (row(11), row(12), row(13))}
    later = NOW + pd.Timedelta(hours=3)
    overtaken = []

    def answer(request):
        if not overtaken:  # while this update waits for Binance, another one runs to its end
            overtaken.append(get(server, tmp_path, now=later))
        return server(request)

    with pytest.raises(SourceError, match="another update changed the stored history"):
        update(
            tmp_path, "BTCUSDT", "1h", httpx.Client(transport=httpx.MockTransport(answer)), now=later, pause=0
        )

    assert (
        overtaken[0].added == 3 and len(load(tmp_path, "BTCUSDT", "1h")) == 13
    )  # the other one's work stands


class Scripted:
    """A Binance that answers every request with the same rows, whatever is asked."""

    def __init__(self, rows):
        self.rows, self.requests = rows, 0

    def __call__(self, request):
        self.requests += 1
        return httpx.Response(200, json=self.rows)

    @property
    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


def test_two_candles_for_one_open_time_are_refused_not_merged(tmp_path):
    server = Scripted([row(0), row(1, close="100.20000000"), row(1, close="100.70000000"), row(2)])

    with pytest.raises(SourceError, match="repeat an open time"):
        update(tmp_path, "BTCUSDT", "1h", server.client, now=NOW, pause=0)

    assert (
        read_rows(tmp_path, "BTCUSDT", "1h") == []
    )  # before, one of the two was stored and two were counted


def test_a_server_that_keeps_sending_the_same_page_stops_the_download(monkeypatch):
    monkeypatch.setattr(binance, "LIMIT", 4)
    server = Scripted([row(h) for h in range(4)])  # a full page, again and again

    with pytest.raises(SourceError, match="start before the one asked for"):
        fetch_rows(server.client, "BTCUSDT", "1h", now=NOW, pause=0)

    assert server.requests == 2  # the second answer did not move forward, so it ended there


def test_the_fingerprint_of_a_row_is_of_its_compact_json():
    # A plain, repeatable rule, so a stored candle can be compared by fingerprint with a copy kept elsewhere.
    import hashlib

    assert (
        binance.row_digest(row(0))
        == hashlib.sha256(json.dumps(row(0), separators=(",", ":")).encode()).hexdigest()
    )


def test_the_report_command_prints_what_is_stored(tmp_path, capsys):
    get(FakeBinance([row(h) for h in range(11) if h != 5]), tmp_path)

    assert binance.main(["report", "--root", str(tmp_path), "BTCUSDT"]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "binance BTCUSDT 1h: 9 candles from 2026-03-01 00:00 to 2026-03-01 09:00 UTC",
        "  1 gap, 1 missing; 0 with zero volume",
        "  1 missing from 2026-03-01 05:00",
        "  0 cut short by a stop in trading",
    ]
