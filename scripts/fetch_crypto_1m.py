"""Download Binance spot USDT 1-minute klines into the mobile minute store.

    uv run python scripts/fetch_crypto_1m.py [--symbols BTCUSDT,ETHUSDT,SOLUSDT]
                                             [--root DIR] [--refresh]

Past months come from data.binance.vision monthly zips; the current month from
daily zips up to yesterday (UTC). Months already on disk are skipped unless
``--refresh``; the current month is always rebuilt. Same source as
trading-ta-knowledge's crypto feed (Binance spot). docs/mobile-replay.md §3.3.
"""

import argparse
import csv
import io
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fractal_journal.minute_store import MinuteStore, Row, write_month
from fractal_journal.mobile_bank import daily_from_minutes

BASE = "https://data.binance.vision/data/spot"
DEFAULT_ROOT = Path.home() / ".cache/tradingview-fractal-replay-journal/minute_store"
FIRST_MONTH = {"BTCUSDT": (2017, 8), "ETHUSDT": (2017, 8), "SOLUSDT": (2020, 8)}
MICROSECOND_FLOOR = 10**14


def _get(url: str) -> bytes | None:
    request = urllib.request.Request(url, headers={"User-Agent": "replay-journal/1"})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:  # noqa: PLR2004
            return None
        raise


def _rows(blob: bytes) -> list[Row]:
    rows: list[Row] = []
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        for name in archive.namelist():
            text = archive.read(name).decode()
            for parts in csv.reader(io.StringIO(text)):
                if not parts or not parts[0].isdigit():
                    continue
                stamp = int(parts[0])
                stamp = (
                    stamp // 1_000_000 if stamp >= MICROSECOND_FLOOR else stamp // 1000
                )
                o, h, lo, c, v = (float(x) for x in parts[1:6])
                rows.append((stamp, o, h, lo, c, v))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    store = MinuteStore(args.root)
    today = datetime.now(UTC).date()
    for symbol in args.symbols.split(","):
        year, month = FIRST_MONTH.get(symbol, (2020, 1))
        directory = args.root / "crypto" / symbol
        while (year, month) < (today.year, today.month):
            key = f"{year:04d}-{month:02d}"
            if args.refresh or not (directory / f"{key}.bin").exists():
                blob = _get(f"{BASE}/monthly/klines/{symbol}/1m/{symbol}-1m-{key}.zip")
                if blob is None:
                    print(symbol, key, "없음", flush=True)
                else:
                    rows = _rows(blob)
                    write_month(args.root, "crypto", symbol, key, rows)
                    print(symbol, key, len(rows), flush=True)
            month += 1
            if month == 13:  # noqa: PLR2004
                year, month = year + 1, 1
        # current month: daily zips up to yesterday
        rows: list[Row] = []
        day = date(today.year, today.month, 1)
        while day < today:
            blob = _get(
                f"{BASE}/daily/klines/{symbol}/1m/{symbol}-1m-{day.isoformat()}.zip"
            )
            if blob is not None:
                rows.extend(_rows(blob))
            day += timedelta(days=1)
        if rows:
            write_month(
                args.root, "crypto", symbol, f"{today.year:04d}-{today.month:02d}", rows
            )
            print(symbol, "이번 달", len(rows), flush=True)
        store.write_coverage("crypto", symbol)
        meta = store.meta("crypto", symbol) or {}
        rows_all = store.read(
            "crypto",
            symbol,
            int(meta.get("first_s") or 0),
            int(meta.get("last_s") or 0) + 60,
        )
        daily = daily_from_minutes(rows_all, "crypto")
        write_month(
            args.root,
            "daily",
            symbol,
            "all",
            [
                (
                    int(datetime.combine(b.day, datetime.min.time(), UTC).timestamp()),
                    b.open,
                    b.high,
                    b.low,
                    b.close,
                    b.volume or 0.0,
                )
                for b in daily
            ],
        )
        print(symbol, "coverage·일봉 갱신", len(daily), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
