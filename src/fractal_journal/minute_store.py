"""1-minute bar store for the server replay (mobile practice, docs/mobile-replay.md §3).

Layout: ``<root>/<feed>/<symbol>/<YYYY-MM>.bin`` — one columnar file per month
(little-endian: ``int64 count`` then ``int64 time_s[n]`` and ``float64``
open/high/low/close/volume ``[n]``), bar times = bar *start* in UTC seconds,
regular-session bars only. ``meta.json`` beside the months records the source
file's mtime/size and per-day coverage.

Sources:
- Toss 1-minute cache (trading-ta-knowledge, read only). Its timestamps are
  bar *end* times (09:01 = the 09:00~09:01 bar), so every bar is shifted one
  minute back. It also carries zero-volume filler bars 08:00~20:00 KST; only
  regular-session bars with volume are kept. KR's closing auction (stamped
  15:30 by Toss, 15:29 after the shift) and the quiet 15:20~15:29 fillers are
  merged into one 15:30 bar like TradingView's KRX feed.
- Binance spot USDT 1-minute klines (monthly zips, written by
  scripts/fetch_crypto_1m.py through :func:`write_month`).

Pure stdlib (the backend has no numpy/pandas).
"""

import gzip
import json
import os
import struct
import sys
import tempfile
import threading
from array import array
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

SEOUL = ZoneInfo("Asia/Seoul")
NEW_YORK = ZoneInfo("America/New_York")
FeedMarket = Literal["kr", "us", "crypto"]
Row = tuple[int, float, float, float, float, float]

_HEADER = struct.Struct("<q")
_LITTLE = sys.byteorder == "little"
TOSS_SHIFT_S = 60
KR_AUCTION_FROM = time(15, 20)
KR_CLOSE = time(15, 30)
# A day counts as covered when the source has at least this share of its
# regular-session minutes (fillers included) and rows near both ends.
COVERAGE_MIN_SHARE = 0.5
COVERAGE_EDGE_MIN = 15


@dataclass(frozen=True, slots=True)
class SessionSpec:
    market: FeedMarket
    tz: ZoneInfo
    open: time
    close: time  # last minute that may start a bar is close - 1 min (KR: close)

    @property
    def minutes(self) -> int:
        return (self.close.hour * 60 + self.close.minute) - (
            self.open.hour * 60 + self.open.minute
        )


SESSIONS: dict[FeedMarket, SessionSpec] = {
    "kr": SessionSpec("kr", SEOUL, time(9, 0), time(15, 30)),
    "us": SessionSpec("us", NEW_YORK, time(9, 30), time(16, 0)),
    "crypto": SessionSpec("crypto", ZoneInfo("UTC"), time(0, 0), time(0, 0)),
}


def session_open_close(market: FeedMarket, day: date) -> tuple[int, int]:
    """Regular session [open, close] in UTC seconds (crypto: UTC day)."""
    spec = SESSIONS[market]
    opening = datetime.combine(day, spec.open, tzinfo=spec.tz)
    if market == "crypto":
        closing = opening + timedelta(days=1)
    else:
        closing = datetime.combine(day, spec.close, tzinfo=spec.tz)
    return int(opening.timestamp()), int(closing.timestamp())


def trading_day(market: FeedMarket, time_s: int) -> date:
    return datetime.fromtimestamp(time_s, SESSIONS[market].tz).date()


# ── binary month files ─────────────────────────────────────────────────
def _encode(rows: Sequence[Row]) -> bytes:
    columns = [array("q", (int(r[0]) for r in rows))]
    columns.extend(array("d", (float(r[i]) for r in rows)) for i in range(1, 6))
    if not _LITTLE:
        for column in columns:
            column.byteswap()
    return _HEADER.pack(len(rows)) + b"".join(c.tobytes() for c in columns)


def _decode(blob: bytes) -> list[Row]:
    (count,) = _HEADER.unpack_from(blob, 0)
    offset = _HEADER.size
    columns: list[array[int] | array[float]] = []
    for code in ("q", "d", "d", "d", "d", "d"):
        column = array(code)
        size = count * column.itemsize
        column.frombytes(blob[offset : offset + size])
        if not _LITTLE:
            column.byteswap()
        offset += size
        columns.append(column)
    return list(zip(*columns, strict=True))  # type: ignore[return-value]


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_month(
    root: Path, feed: str, symbol: str, month: str, rows: Sequence[Row]
) -> None:
    ordered = sorted(rows, key=lambda r: r[0])
    _atomic_write(root / feed / symbol / f"{month}.bin", _encode(ordered))


def month_key(time_s: int) -> str:
    moment = datetime.fromtimestamp(time_s, UTC)
    return f"{moment.year:04d}-{moment.month:02d}"


def months_between(start_s: int, end_s: int) -> list[str]:
    first = datetime.fromtimestamp(start_s, UTC).replace(day=1)
    last = datetime.fromtimestamp(end_s, UTC)
    out: list[str] = []
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        out.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:  # noqa: PLR2004
            year, month = year + 1, 1
    return out


# ── Toss conversion ────────────────────────────────────────────────────
def _toss_rows(
    lines: Iterable[str],
    market: FeedMarket,
) -> tuple[list[Row], dict[str, list[int]]]:
    """Parse Toss CSV lines → regular-session bars (start times) + coverage.

    Coverage per local day: [raw rows incl. fillers, first minute, last minute]
    (minutes from the session open).
    """
    spec = SESSIONS[market]
    open_min = spec.open.hour * 60 + spec.open.minute
    close_min = spec.close.hour * 60 + spec.close.minute
    offsets: dict[str, int] = {}
    rows: list[Row] = []
    coverage: dict[str, list[int]] = {}
    pending_auction: list[Row] = []
    for line in lines:
        if not line or line[0] == "t":  # header
            continue
        parts = line.rstrip("\n").split(",")
        if len(parts) < 6:  # noqa: PLR2004
            continue
        stamp = parts[0]
        key = stamp[:13] + stamp[23:]  # hour + tz suffix → cached offset
        base = offsets.get(key)
        if base is None:
            moment = datetime.fromisoformat(stamp[:13] + ":00:00" + stamp[23:])
            base = int(moment.timestamp())
            offsets[key] = base
        start = base + int(stamp[14:16]) * 60 - TOSS_SHIFT_S
        local = datetime.fromtimestamp(start, spec.tz)
        minute = local.hour * 60 + local.minute
        rel = minute - open_min
        if market == "kr":
            inside = 0 <= rel <= close_min - open_min
        else:
            inside = 0 <= rel < close_min - open_min
        if not inside:
            continue
        day = local.date().isoformat()
        cov = coverage.get(day)
        if cov is None:
            coverage[day] = [1, rel, rel]
        else:
            cov[0] += 1
            cov[2] = max(cov[2], rel)
        try:
            o, h, lo, c, v = (float(x) for x in parts[1:6])
        except ValueError:
            continue
        if v <= 0 or min(o, h, lo, c) <= 0:
            continue
        row: Row = (start, o, h, lo, c, v)
        if market == "kr" and local.time() >= KR_AUCTION_FROM:
            pending_auction.append(row)
            continue
        if pending_auction:
            rows.append(_merge_auction(pending_auction, market))
            pending_auction = []
        rows.append(row)
    if pending_auction:
        rows.append(_merge_auction(pending_auction, market))
    rows.sort(key=lambda r: r[0])
    merged: list[Row] = []
    for row in rows:  # drop duplicate stamps (source overlap)
        if merged and merged[-1][0] == row[0]:
            continue
        merged.append(row)
    return merged, coverage


def _merge_auction(rows: list[Row], market: FeedMarket) -> Row:
    """KR 15:20~15:30 bars → one bar stamped at the 15:30 close."""
    spec = SESSIONS[market]
    day = datetime.fromtimestamp(rows[0][0], spec.tz).date()
    stamp = int(datetime.combine(day, KR_CLOSE, tzinfo=spec.tz).timestamp())
    by_day = [r for r in rows if datetime.fromtimestamp(r[0], spec.tz).date() == day]
    return (
        stamp,
        by_day[0][1],
        max(r[2] for r in by_day),
        min(r[3] for r in by_day),
        by_day[-1][4],
        sum(r[5] for r in by_day),
    )


class MinuteStore:
    """Reads/writes month files; converts Toss csv.gz lazily per symbol."""

    def __init__(
        self,
        root: Path,
        toss_root: Path | None = None,
        cache_months: int = 96,
    ) -> None:
        self.root: Path = root
        self.toss_root: Path | None = toss_root
        self._lock: threading.Lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str, str], list[Row]] = OrderedDict()
        self._cache_months: int = cache_months

    # paths
    def _dir(self, feed: str, symbol: str) -> Path:
        return self.root / feed / symbol

    def meta(self, feed: str, symbol: str) -> dict[str, object] | None:
        path = self._dir(feed, symbol) / "meta.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def toss_source(self, market: FeedMarket, symbol: str) -> Path | None:
        if self.toss_root is None or market == "crypto":
            return None
        path = self.toss_root / market / f"{symbol}.csv.gz"
        return path if path.exists() else None

    def ensure_toss(
        self, market: FeedMarket, symbol: str, *, force: bool = False
    ) -> bool:
        """Convert the Toss csv.gz when missing or the source changed."""
        source = self.toss_source(market, symbol)
        if source is None:
            return self.meta(market, symbol) is not None
        stat = source.stat()
        meta = self.meta(market, symbol)
        if (
            not force
            and meta is not None
            and meta.get("source_mtime") == int(stat.st_mtime)
            and meta.get("source_size") == stat.st_size
        ):
            return True
        if meta is not None and not force and _recent(meta):
            # Converted within the last 6 hours: good enough for past days.
            return True
        try:
            with gzip.open(source, "rt", encoding="utf-8") as handle:
                rows, coverage = _toss_rows(handle, market)
        except (OSError, EOFError, ValueError):
            return meta is not None
        self._write_symbol(market, symbol, rows, coverage, source_stat=stat)
        return True

    def _write_symbol(
        self,
        feed: str,
        symbol: str,
        rows: Sequence[Row],
        coverage: dict[str, list[int]],
        *,
        source_stat: os.stat_result | None = None,
    ) -> None:
        by_month: dict[str, list[Row]] = {}
        for row in rows:
            by_month.setdefault(month_key(row[0]), []).append(row)
        directory = self._dir(feed, symbol)
        for month, month_rows in by_month.items():
            write_month(self.root, feed, symbol, month, month_rows)
        meta: dict[str, object] = {
            "feed": feed,
            "symbol": symbol,
            "converted_at": int(datetime.now(UTC).timestamp()),
            "months": sorted(by_month),
            "coverage": coverage,
            "first_s": rows[0][0] if rows else None,
            "last_s": rows[-1][0] if rows else None,
        }
        if source_stat is not None:
            meta["source_mtime"] = int(source_stat.st_mtime)
            meta["source_size"] = source_stat.st_size
        _atomic_write(directory / "meta.json", json.dumps(meta).encode())
        with self._lock:
            for key in [k for k in self._cache if k[0] == feed and k[1] == symbol]:
                del self._cache[key]

    def write_coverage(self, feed: str, symbol: str) -> None:
        """Recompute meta.json from month files (crypto fetcher)."""
        directory = self._dir(feed, symbol)
        months = sorted(p.stem for p in directory.glob("*.bin"))
        coverage: dict[str, list[int]] = {}
        first = last = None
        for month in months:
            for row in self._read_month(feed, symbol, month):
                day = datetime.fromtimestamp(row[0], UTC).date().isoformat()
                rel = (row[0] % 86_400) // 60
                cov = coverage.get(day)
                if cov is None:
                    coverage[day] = [1, rel, rel]
                else:
                    cov[0] += 1
                    cov[2] = max(cov[2], rel)
                first = row[0] if first is None else first
                last = row[0]
        meta = {
            "feed": feed,
            "symbol": symbol,
            "converted_at": int(datetime.now(UTC).timestamp()),
            "months": months,
            "coverage": coverage,
            "first_s": first,
            "last_s": last,
        }
        _atomic_write(directory / "meta.json", json.dumps(meta).encode())

    # reading
    def _read_month(self, feed: str, symbol: str, month: str) -> list[Row]:
        key = (feed, symbol, month)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        path = self._dir(feed, symbol) / f"{month}.bin"
        try:
            rows = _decode(path.read_bytes())
        except (OSError, struct.error):
            rows = []
        with self._lock:
            self._cache[key] = rows
            while len(self._cache) > self._cache_months:
                self._cache.popitem(last=False)
        return rows

    def read_file(self, feed: str, symbol: str, name: str) -> list[Row]:
        """One whole file (daily bars live in ``all.bin``)."""
        return self._read_month(feed, symbol, name)

    def read(self, feed: str, symbol: str, start_s: int, end_s: int) -> list[Row]:
        """Bars with start_s <= time < end_s (sorted)."""
        out: list[Row] = []
        for month in months_between(start_s, max(start_s, end_s - 1)):
            rows = self._read_month(feed, symbol, month)
            if not rows:
                continue
            if rows[0][0] >= start_s and rows[-1][0] < end_s:
                out.extend(rows)
            else:
                out.extend(r for r in rows if start_s <= r[0] < end_s)
        return out

    def covered_days(self, feed: FeedMarket, symbol: str) -> set[date]:
        """Days whose regular session the source fully covers."""
        meta = self.meta(feed, symbol)
        if meta is None:
            return set()
        spec = SESSIONS[feed]
        minutes = 1440 if feed == "crypto" else spec.minutes
        last_rel = minutes - 1 if feed != "kr" else minutes
        coverage = meta.get("coverage")
        if not isinstance(coverage, dict):
            return set()
        days: set[date] = set()
        for day, value in coverage.items():
            count, first, last = value
            if (
                count >= COVERAGE_MIN_SHARE * minutes
                and first <= COVERAGE_EDGE_MIN
                and last >= last_rel - COVERAGE_EDGE_MIN
            ):
                days.add(date.fromisoformat(day))
        return days


def _recent(meta: dict[str, object]) -> bool:
    converted = meta.get("converted_at")
    if not isinstance(converted, int):
        return False
    return datetime.now(UTC).timestamp() - converted < 6 * 3600
