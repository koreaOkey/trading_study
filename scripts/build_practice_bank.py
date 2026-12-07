"""Build the replay-practice problem bank (big intraday moves vs ATR20).

Run (network: one Yahoo daily download, cached afterwards):

    uv run --with yfinance --with pyarrow --with pyyaml \
        python scripts/build_practice_bank.py [--min-range-atr 2.5] [--per-day-cap 3]

Universe (read-only from ~/trading-ta-knowledge):
  * theme stocks   out/scans/theme_watchlist.json (TradingView symbols, KR+US)
                   + out/theme_cache/universe.parquet (Yahoo symbols, names)
  * ETFs           out/scans/etf_watchlist.json (theme ETFs with TV symbols)
                   + config/sector_etfs.yaml (KR codes → KRX:<code>; US only
                   when the TV symbol is already known from the ETF watchlist)

Daily bars: Yahoo (unadjusted OHLC, split-adjusted) from 2022-08-01, cached in
~/.cache/tradingview-fractal-replay-journal/practice_daily.parquet. Only the
ATR20 ratio, day type and next-day close ratio are kept, so a different price
basis than TradingView does not move the selection.

Output: ~/.local/share/tradingview-fractal-replay-journal/practice/problem_bank_v2.json
(atomic replace; outside the auto-synced data dir because it is regenerable).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import yaml
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fractal_journal.practice_bank import (  # noqa: E402
    DEFAULT_ETF_PER_DAY_CAP,
    DEFAULT_MIN_RANGE_ATR,
    DEFAULT_PER_DAY_CAP,
    EARLIEST_PRACTICE_DAY,
    SEOUL,
    DailyBar,
    Instrument,
    ProblemBank,
    cap_per_day,
    find_candidates,
    to_problem,
)

TTK = Path("/home/lee/trading-ta-knowledge")
THEME_WATCHLIST = TTK / "out/scans/theme_watchlist.json"
ETF_WATCHLIST = TTK / "out/scans/etf_watchlist.json"
UNIVERSE = TTK / "out/theme_cache/universe.parquet"
SECTOR_ETFS = TTK / "config/sector_etfs.yaml"
CACHE = Path.home() / ".cache/tradingview-fractal-replay-journal/practice_daily.parquet"
DEFAULT_OUT = Path(
    "/home/lee/.local/share/tradingview-fractal-replay-journal/practice/problem_bank_v2.json",
)
DOWNLOAD_START = "2022-08-01"


def load_instruments() -> tuple[list[Instrument], list[str]]:
    universe = pd.read_parquet(UNIVERSE)
    yahoo_by_key = {
        (str(row.market), str(row.id)): (str(row.sym), str(row.name))
        for row in universe.itertuples()
    }
    instruments: dict[str, Instrument] = {}
    skipped: list[str] = []
    theme = json.loads(THEME_WATCHLIST.read_text(encoding="utf-8"))
    for market, watchlist in (theme.get("watchlists") or {}).items():
        for section in watchlist.get("sections") or []:
            for symbol in section.get("symbols") or []:
                tv = symbol.get("tv")
                found = yahoo_by_key.get((market, str(symbol.get("id"))))
                if not tv or found is None:
                    skipped.append(f"theme:{market}:{symbol.get('id')}")
                    continue
                yahoo, name = found
                instruments[tv] = Instrument(market, "stock", tv, yahoo, name)
    etf = json.loads(ETF_WATCHLIST.read_text(encoding="utf-8"))
    tv_by_yahoo: dict[str, str] = {}
    for section in etf["watchlist"].get("sections") or []:
        for symbol in section.get("symbols") or []:
            tv, yahoo = symbol.get("tv"), symbol.get("sym")
            if not tv or not yahoo:
                continue
            tv_by_yahoo[yahoo] = tv
            market = "kr" if tv.startswith("KRX:") else "us"
            instruments.setdefault(
                tv, Instrument(market, "etf", tv, yahoo, symbol.get("name", ""))
            )
    sector = yaml.safe_load(SECTOR_ETFS.read_text(encoding="utf-8"))
    for block in (sector.get("us") or {}, sector.get("kr") or {}):
        items = [block.get("benchmark"), block.get("benchmark_ew")]
        for group in block.get("groups") or []:
            items.extend(group.get("items") or [])
        for item in items:
            if not item or not item.get("sym"):
                continue
            yahoo = str(item["sym"])
            if yahoo.endswith((".KS", ".KQ")):
                tv = f"KRX:{yahoo.split('.')[0]}"
                market = "kr"
            else:
                tv = tv_by_yahoo.get(yahoo, "")
                market = "us"
            if not tv:
                skipped.append(f"sector_etf_no_tv:{yahoo}")
                continue
            instruments.setdefault(
                tv, Instrument(market, "etf", tv, yahoo, str(item.get("name", "")))
            )
    return list(instruments.values()), skipped


def load_daily(yahoo_symbols: list[str], refresh: bool) -> pd.DataFrame:
    if CACHE.exists() and not refresh:
        cached = pd.read_parquet(CACHE)
        missing = sorted(set(yahoo_symbols) - set(cached["sym"].unique()))
        if not missing:
            return cached
    else:
        cached = None
        missing = sorted(set(yahoo_symbols))
    frames = [] if cached is None else [cached]
    for start in range(0, len(missing), 200):
        chunk = missing[start : start + 200]
        raw = yf.download(
            chunk,
            start=DOWNLOAD_START,
            interval="1d",
            auto_adjust=False,
            progress=False,
            group_by="ticker",
            threads=True,
        )
        for symbol in chunk:
            if symbol not in raw.columns.get_level_values(0):
                continue
            frame = (
                raw[symbol]
                .dropna(subset=["Open", "High", "Low", "Close"])
                .reset_index()
            )
            if frame.empty:
                continue
            frames.append(
                pd.DataFrame(
                    {
                        "sym": symbol,
                        "date": pd.to_datetime(frame["Date"]).dt.date.astype(str),
                        "open": frame["Open"].astype(float),
                        "high": frame["High"].astype(float),
                        "low": frame["Low"].astype(float),
                        "close": frame["Close"].astype(float),
                        "volume": frame["Volume"].astype(float),
                    },
                ),
            )
    daily = pd.concat(frames, ignore_index=True).drop_duplicates(
        ["sym", "date"], keep="last"
    )
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    daily.to_parquet(CACHE, index=False)
    return daily


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--min-range-atr", type=float, default=DEFAULT_MIN_RANGE_ATR)
    parser.add_argument("--per-day-cap", type=int, default=DEFAULT_PER_DAY_CAP)
    parser.add_argument("--etf-per-day-cap", type=int, default=DEFAULT_ETF_PER_DAY_CAP)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--refresh", action="store_true", help="re-download Yahoo bars")
    parser.add_argument("--dry-run", action="store_true", help="print counts only")
    args = parser.parse_args()

    instruments, skipped = load_instruments()
    daily = load_daily(
        sorted({item.yahoo_symbol for item in instruments}), args.refresh
    )
    grouped = dict(iter(daily.groupby("sym")))
    # Exclude today (KST) — its candle may still be forming somewhere.
    latest = datetime.now(SEOUL).date()
    candidates = []
    no_bars: list[str] = []
    for instrument in instruments:
        frame = grouped.get(instrument.yahoo_symbol)
        if frame is None:
            no_bars.append(instrument.yahoo_symbol)
            continue
        bars = [
            DailyBar(
                day=date.fromisoformat(row.date),
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=None if pd.isna(row.volume) else row.volume,
            )
            for row in frame.itertuples()
            # today's candle may still be forming: never a D0, D1 or D2
            if date.fromisoformat(row.date) < latest
        ]
        candidates.extend(
            find_candidates(
                instrument, bars, min_range_atr=args.min_range_atr, latest=latest
            ),
        )
    candidates = [c for c in candidates if c.bar.day < latest]
    raw_counts = Counter(c.instrument.market for c in candidates)
    kept = cap_per_day(candidates, args.per_day_cap, args.etf_per_day_cap)
    problems = tuple(
        sorted((to_problem(c) for c in kept), key=lambda p: (p.day, p.problem_id))
    )
    counts = Counter(p.market for p in problems)
    kinds = Counter(f"{p.market}:{p.kind}" for p in problems)
    types = Counter(f"{p.market}:{p.day_type.value}" for p in problems)
    by_market = Counter(i.market for i in instruments)
    print(f"instruments {len(instruments)} {dict(by_market)}")
    print(f"skipped {len(skipped)}, no bars {len(no_bars)}")
    print(f"candidates before cap {dict(raw_counts)} → bank {dict(counts)}")
    print(f"kinds {dict(kinds)}")
    print(f"day types {dict(sorted(types.items()))}")
    if problems:
        distinct = len({p.day for p in problems})
        print(f"days {problems[0].day} ~ {problems[-1].day}, distinct days {distinct}")
    if skipped:
        print("skipped:", ", ".join(skipped[:40]))
    if no_bars:
        print("no yahoo bars:", ", ".join(no_bars[:40]))
    if args.dry_run:
        return 0
    bank = ProblemBank(
        generated_at_utc=datetime.now(UTC).isoformat(timespec="seconds"),
        params={
            "min_range_atr": args.min_range_atr,
            "per_day_cap": args.per_day_cap,
            "etf_per_day_cap": args.etf_per_day_cap,
            "earliest_day": EARLIEST_PRACTICE_DAY.isoformat(),
            "daily_source": "yahoo_unadjusted_ohlc",
            "atr_window": 20,
        },
        problems=problems,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(bank.model_dump_json())
    Path(temporary).replace(args.out)
    print(f"→ {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
