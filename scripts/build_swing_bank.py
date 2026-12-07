"""Build the swing practice bank (breakout / pullback / RSI(2) setup days).

Same universe as the scalp bank (theme watchlist stocks + ETFs, KR and US).
Setup definitions are imported from scripts/swing_backtest.py so the bank
uses exactly the rules the 12/7 backtest measured.

Steps:
  1. Yahoo daily bars from 2003-06 (one download, cached apart from the scalp
     cache: ~/.cache/tradingview-fractal-replay-journal/practice_daily_long.parquet).
     Same series as the scalp bank (auto_adjust=False).
  2. Signals with D0 >= --start (default 2005-01-01) and 90 sessions after.
  3. Reference rule on cache bars → outcome third (loss / flat / win), used
     only to stratify issuing (the score uses replay bars).
  4. Per (setup, market, day) at most 3 stocks + 1 ETF (scalp bank caps), then
     at most --cap per (setup, market, year, outcome third) to bound size.

Run:
  uv run --with yfinance --with pyarrow --with pyyaml --with pandas \\
    python scripts/build_swing_bank.py [--refresh] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from build_practice_bank import SEOUL, load_instruments  # noqa: E402
from swing_backtest import (  # noqa: E402
    FWD,
    MIN_RISK_ATR,
    Series,
    detect,
    indicators,
)

from fractal_journal.practice_bank import DailyBar, classify_day  # noqa: E402
from fractal_journal.practice_models import PracticeSetup, SwingDetail  # noqa: E402
from fractal_journal.practice_swing import (  # noqa: E402
    SwingBank,
    SwingBankEntry,
    default_stops,
)

CACHE = Path.home() / ".cache/tradingview-fractal-replay-journal/practice_daily_long.parquet"
DEFAULT_OUT = Path(
    "/home/lee/.local/share/tradingview-fractal-replay-journal/practice/problem_bank_swing_v1.json",
)
DOWNLOAD_START = "2003-06-01"
STOCK_PER_DAY = 3
ETF_PER_DAY = 1
DEFAULT_CAP = 60
SEED = 20261207
CALENDAR_SHARE = 0.25
REFERENCE_DAYS = {"breakout": 20, "pullback": 10, "rsi2": 90}
BUCKET_EDGE = 0.5


def load_daily(yahoo_symbols: list[str], refresh: bool) -> pd.DataFrame:
    if CACHE.exists() and not refresh:
        cached = pd.read_parquet(CACHE)
        missing = sorted(set(yahoo_symbols) - set(cached["sym"].unique()))
        if not missing:
            return cached
        frames = [cached]
    else:
        frames = []
        missing = sorted(set(yahoo_symbols))
    for start in range(0, len(missing), 100):
        chunk = missing[start : start + 100]
        print(f"download {start}/{len(missing)}", flush=True)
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
            frame = raw[symbol].dropna(subset=["Open", "High", "Low", "Close"]).reset_index()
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
    daily = pd.concat(frames, ignore_index=True).drop_duplicates(["sym", "date"], keep="last")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    daily.to_parquet(CACHE, index=False)
    return daily


def reference_r(setup: str, s: Series, ind: dict[str, np.ndarray], t: int) -> float | None:
    """The setup rule on cache bars: buy the D0 close (same as the app)."""
    p = s.c[t]
    atr = ind["atr"][t]
    if setup == "breakout":
        stop = min(ind["boxlo"][t], p - MIN_RISK_ATR * atr)
        risk = p - stop
    elif setup == "pullback":
        stop = p - atr
        risk = atr
    else:
        stop = None
        risk = 2 * atr
    if not risk > 0:
        return None
    last = t + REFERENCE_DAYS[setup]
    for j in range(t + 1, min(last, t + FWD) + 1):
        if stop is not None and s.l[j] <= stop:
            return (min(s.o[j], stop) - p) / risk
        if setup == "rsi2" and s.c[j] > ind["sma5"][j]:
            return (s.c[j] - p) / risk
    return (s.c[min(last, t + FWD)] - p) / risk


def bucket_of(r: float) -> str:
    if r <= -BUCKET_EDGE:
        return "loss"
    if r >= BUCKET_EDGE:
        return "win"
    return "flat"


def conditions(setup: str, s: Series, ind: dict[str, np.ndarray], t: int) -> tuple[str, ...]:
    c = s.c[t]
    if setup == "breakout":
        depth = (ind["boxhi"][t] - ind["boxlo"][t]) / ind["boxhi"][t] * 100
        return (
            "종가 > 50일선 > 150일선 > 200일선",
            "200일선이 20일 전보다 위",
            f"52주 저가 대비 +{(c / ind['lo252'][t] - 1) * 100:.0f}% (기준 +30% 이상)",
            f"52주 고가 대비 {(c / ind['hi252'][t] - 1) * 100:.0f}% (기준 −25% 이내)",
            f"직전 30일 박스 폭 {depth:.1f}% (기준 15% 이하)",
            "종가가 직전 30일 최고가를 처음 넘음",
        )
    if setup == "pullback":
        return (
            "종가 > 50일선 > 200일선, 50일선 상승",
            "최근 15일 안에 60일 신고가",
            f"저가가 20일선 부근 (20일선 대비 {(s.l[t] / ind['sma20'][t] - 1) * 100:+.1f}%)",
            f"종가 20일선 대비 {(c / ind['sma20'][t] - 1) * 100:+.1f}% (기준 −2% 이상)",
            "최근 고점에서 1ATR 이상 내려옴 · 20일선 첫 접촉",
        )
    return (
        f"RSI(2) {ind['rsi2'][t]:.1f} (기준 10 이하로 처음 내려감)",
        f"종가가 200일선 위 (+{(c / ind['sma200'][t] - 1) * 100:.0f}%)",
    )


def market_calendars(frames: dict[str, pd.DataFrame], market_of: dict[str, str]) -> dict[str, list[date]]:
    """Days most of a market's listed symbols traded (drops odd single-symbol days)."""
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    spans: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for sym, frame in frames.items():
        market = market_of[sym]
        days = frame["date"].tolist()
        counts[market].update(days)
        spans[market].append((days[0], days[-1]))
    calendars: dict[str, list[date]] = {}
    for market, counter in counts.items():
        firsts = sorted(first for first, _ in spans[market])
        lasts = sorted(last for _, last in spans[market])
        keep = []
        for day in sorted(counter):
            live = np.searchsorted(firsts, day, side="right") - np.searchsorted(lasts, day, side="left")
            if counter[day] >= max(1, CALENDAR_SHARE * live):
                keep.append(date.fromisoformat(day))
        calendars[market] = keep
    return calendars


def main() -> int:  # noqa: PLR0915
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--start", type=date.fromisoformat, default=date(2005, 1, 1))
    parser.add_argument("--cap", type=int, default=DEFAULT_CAP)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    instruments, _ = load_instruments()
    by_yahoo = {i.yahoo_symbol: i for i in instruments}
    daily = load_daily(sorted(by_yahoo), args.refresh)
    latest = datetime.now(SEOUL).date().isoformat()
    daily = daily[daily["date"] < latest]
    frames = {
        sym: frame.sort_values("date").reset_index(drop=True)
        for sym, frame in daily.groupby("sym")
        if sym in by_yahoo
    }
    calendars = market_calendars(frames, {s: str(by_yahoo[s].market) for s in frames})
    cal_index = {m: {d: i for i, d in enumerate(days)} for m, days in calendars.items()}
    rng = random.Random(SEED)

    raw: list[SwingBankEntry] = []
    skipped = Counter()
    for sym, frame in frames.items():
        instrument = by_yahoo[sym]
        frame = frame[(frame[["open", "high", "low", "close"]] > 0).all(axis=1)]
        if len(frame) < 252 + FWD + 2:
            continue
        s = Series(
            sym,
            str(instrument.market),
            instrument.kind,
            pd.to_datetime(frame["date"]).to_numpy(),
            frame["open"].to_numpy(float),
            frame["high"].to_numpy(float),
            frame["low"].to_numpy(float),
            frame["close"].to_numpy(float),
            None,
        )
        ind = indicators(s)
        days = [date.fromisoformat(d) for d in frame["date"]]
        for setup, mask in detect(s, ind).items():
            for t in np.flatnonzero(mask):
                day = days[t]
                if day < args.start:
                    continue
                market = str(instrument.market)
                position = cal_index[market].get(day)
                if position is None or position + FWD + 1 > len(calendars[market]):
                    skipped["calendar"] += 1
                    continue
                r = reference_r(setup, s, ind, t)
                if r is None or not np.isfinite(r):
                    skipped["reference"] += 1
                    continue
                c, atr = s.c[t], ind["atr"][t]
                box_ratio = min(ind["boxlo"][t], c - MIN_RISK_ATR * atr) / c
                seed = tuple(round(x / c, 6) for x in s.c[max(0, t - 19) : t])
                bar = DailyBar(day, s.o[t], s.h[t], s.l[t], s.c[t])
                code = instrument.tv_symbol.split(":")[-1]
                raw.append(
                    SwingBankEntry(
                        problem_id=f"sw-{setup}-{market}-{code}-{day.isoformat()}",
                        market=instrument.market,
                        kind="etf" if instrument.kind == "etf" else "stock",
                        tv_symbol=instrument.tv_symbol,
                        yahoo_symbol=sym,
                        name=instrument.name[:80],
                        day=day,
                        day_type=classify_day(bar),
                        daily_open=float(s.o[t]),
                        range_atr=round(float((s.h[t] - s.l[t]) / atr), 4),
                        excursion_atr=round(
                            float(max(s.h[t] - s.o[t], s.o[t] - s.l[t]) / atr), 4
                        ),
                        detail=SwingDetail(
                            setup=PracticeSetup(setup),
                            conditions=conditions(setup, s, ind, t),
                            atr_ratio=round(float(atr / c), 6),
                            stops=default_stops(
                                PracticeSetup(setup), float(box_ratio), float(atr / c)
                            ),
                            seed_ratios=seed,
                            reference_r=round(float(r), 4),
                            reference_bucket=bucket_of(float(r)),  # pyright: ignore[reportArgumentType]
                        ),
                    ),
                )
    # scalp-bank style day caps: 3 stocks + 1 ETF per setup x market x day
    by_day: dict[tuple[str, str, date, str], list[SwingBankEntry]] = defaultdict(list)
    for entry in raw:
        by_day[(entry.detail.setup.value, entry.market, entry.day, entry.kind)].append(entry)
    capped: list[SwingBankEntry] = []
    for key in sorted(by_day):
        group = sorted(by_day[key], key=lambda e: e.problem_id)
        rng.shuffle(group)
        capped.extend(group[: ETF_PER_DAY if key[3] == "etf" else STOCK_PER_DAY])
    # size cap per setup x market x year x outcome third
    cells: dict[tuple[str, str, int, str], list[SwingBankEntry]] = defaultdict(list)
    for entry in capped:
        cells[
            (entry.detail.setup.value, entry.market, entry.day.year, entry.detail.reference_bucket)
        ].append(entry)
    kept: list[SwingBankEntry] = []
    for key in sorted(cells):
        group = sorted(cells[key], key=lambda e: e.problem_id)
        rng.shuffle(group)
        kept.extend(group[: args.cap])
    kept.sort(key=lambda e: (e.day, e.problem_id))

    def table(entries: list[SwingBankEntry]) -> dict[str, int]:
        return dict(sorted(Counter(f"{e.detail.setup.value}:{e.market}" for e in entries).items()))

    print(f"symbols {len(frames)} · calendars " + ", ".join(f"{m} {len(d)}d" for m, d in calendars.items()))
    print(f"signals {len(raw)} {table(raw)}")
    print(f"after day caps {len(capped)} {table(capped)}")
    print(f"bank {len(kept)} {table(kept)}")
    print(f"skipped {dict(skipped)}")
    summary = {
        "by_setup_market_year": dict(
            sorted(
                Counter(f"{e.detail.setup.value}|{e.market}|{e.day.year}" for e in kept).items(),
            ),
        ),
        "by_setup_bucket": dict(
            sorted(Counter(f"{e.detail.setup.value}|{e.detail.reference_bucket}" for e in kept).items()),
        ),
        "by_setup_kind": dict(sorted(Counter(f"{e.detail.setup.value}|{e.market}|{e.kind}" for e in kept).items())),
        "intraday_eligible_2020_04": dict(
            sorted(
                Counter(
                    f"{e.detail.setup.value}|{e.market}" for e in kept if e.day >= date(2020, 4, 1)
                ).items(),
            ),
        ),
        "signals": table(raw),
        "after_day_caps": table(capped),
    }
    if args.dry_run:
        print(json.dumps(summary, ensure_ascii=False, indent=1)[:4000])
        return 0
    bank = SwingBank(
        generated_at_utc=datetime.now(UTC).isoformat(timespec="seconds"),
        params={
            "start": args.start.isoformat(),
            "cap_per_cell": args.cap,
            "stock_per_day": STOCK_PER_DAY,
            "etf_per_day": ETF_PER_DAY,
            "daily_source": "yahoo_auto_adjust_false",
            "setups": "scripts/swing_backtest.py detect()",
            "bucket_edge_r": BUCKET_EDGE,
        },
        calendars={m: tuple(d) for m, d in calendars.items()},
        problems=tuple(kept),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=args.out.parent, suffix=".tmp")
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(bank.model_dump_json())
    Path(temporary).replace(args.out)
    args.out.with_suffix(".summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(f"→ {args.out} ({args.out.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
