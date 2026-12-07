"""Swing practice backtest: breakout / pullback / RSI(2) setups before fixing the swing design.

Reads (read-only):
  - trading-ta-knowledge big400 daily bars (KR KOSPI200 + US top200, 2005~, OHLC, no volume)
  - practice bank daily cache (theme stocks + ETFs, 2022-08~, OHLCV) for the volume check and
    the problem-count estimate.

Writes results to ~/.local/share/tradingview-fractal-replay-journal/practice/swing_backtest/.

Run:
  uv run --with pandas --with pyarrow --with pyyaml --with yfinance python scripts/swing_backtest.py
"""

from __future__ import annotations

import argparse
import json
import sys
import zlib
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

BIG400 = Path("/home/lee/trading-ta-knowledge/out/waves/big400/u")
PRACTICE_DAILY = (
    Path.home() / ".cache/tradingview-fractal-replay-journal/practice_daily.parquet"
)
OUT = Path(
    "/home/lee/.local/share/tradingview-fractal-replay-journal/practice/swing_backtest"
)

FWD = 90  # trading days after the signal day that must exist
WARMUP = 252
HOLDS = (5, 10, 20, 40, 60, 90)
COOLDOWN = 10  # same-setup signals on one symbol at least this many days apart
RANDOM_MULT = 3
SEED = 20261207
BOX_DAYS = 30
BOX_DEPTH_MAX = 0.15
RSI_MAX = 10.0
MIN_RISK_ATR = 0.5
MIN_ATR_PCT = 0.002
VOL_MULT = 1.5

SETUP_STOPS: dict[str, tuple[str, ...]] = {
    "breakout": ("pct8", "box"),
    "pullback": ("swing", "atr1"),
    "rsi2": ("none", "atr2"),
}
SETUP_EXITS: dict[str, tuple[str, ...]] = {
    "breakout": (
        *(f"hold{n}" for n in HOLDS),
        "ma10_c60",
        "ma20_c60",
        "ma10_c90",
        "ma20_c90",
    ),
    "pullback": (
        *(f"hold{n}" for n in HOLDS),
        "ma10_c60",
        "ma20_c60",
        "ma10_c90",
        "ma20_c90",
    ),
    "rsi2": (
        *(f"hold{n}" for n in HOLDS),
        "ma10_c60",
        "ma20_c60",
        "ma10_c90",
        "ma20_c90",
        "sma5_c90",
    ),
}
ENTRIES = ("open", "close")


@dataclass(frozen=True)
class Series:
    sym: str
    market: str
    kind: str
    dates: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    v: np.ndarray | None


def _shift(a: np.ndarray, k: int) -> np.ndarray:
    out = np.full_like(a, np.nan)
    out[k:] = a[:-k]
    return out


def indicators(s: Series) -> dict[str, np.ndarray]:
    c = pd.Series(s.c)
    h = pd.Series(s.h)
    lo = pd.Series(s.l)
    ind = {f"sma{n}": c.rolling(n).mean().to_numpy() for n in (5, 10, 20, 50, 150, 200)}
    prev = np.r_[np.nan, s.c[:-1]]
    tr = np.fmax(s.h - s.l, np.fmax(np.abs(s.h - prev), np.abs(s.l - prev)))
    ind["atr"] = pd.Series(tr).rolling(14).mean().to_numpy()
    d = np.diff(s.c, prepend=np.nan)
    up = pd.Series(np.where(d > 0, d, 0.0)).ewm(alpha=0.5, adjust=False).mean()
    dn = pd.Series(np.where(d < 0, -d, 0.0)).ewm(alpha=0.5, adjust=False).mean()
    with np.errstate(divide="ignore", invalid="ignore"):
        rsi = np.where(
            dn.to_numpy() == 0, 100.0, 100 - 100 / (1 + up.to_numpy() / dn.to_numpy())
        )
    rsi[:3] = np.nan
    ind["rsi2"] = rsi
    ind["hi252"] = h.rolling(252).max().to_numpy()
    ind["lo252"] = lo.rolling(252).min().to_numpy()
    ind["boxhi"] = h.shift(1).rolling(BOX_DAYS).max().to_numpy()
    ind["boxlo"] = lo.shift(1).rolling(BOX_DAYS).min().to_numpy()
    ind["hi60"] = h.rolling(60).max().to_numpy()
    ind["hi15prev"] = h.shift(1).rolling(15).max().to_numpy()
    ind["low5"] = lo.rolling(5).min().to_numpy()
    if s.v is not None:
        ind["v50prev"] = pd.Series(s.v).shift(1).rolling(50).mean().to_numpy()
    # bad bars: unadjusted splits / data glitches -> exclude windows that touch them
    with np.errstate(divide="ignore", invalid="ignore"):
        r = s.c / prev
    bad = (r > 1.8) | (r < 0.45)
    ind["badcum"] = np.cumsum(bad.astype(np.int64))
    return ind


def _cooldown(mask: np.ndarray, gap: int) -> np.ndarray:
    out = np.zeros_like(mask)
    last = -(10**9)
    for i in np.flatnonzero(mask):
        if i - last >= gap:
            out[i] = True
            last = i
    return out


def eligible(s: Series, ind: dict[str, np.ndarray]) -> np.ndarray:
    n = len(s.c)
    idx = np.arange(n)
    ok = (idx >= WARMUP) & (idx + 1 + FWD <= n - 1)
    lo = np.clip(idx - WARMUP, 0, n - 1)
    hi = np.clip(idx + FWD + 1, 0, n - 1)
    ok &= ind["badcum"][hi] - ind["badcum"][lo] == 0
    with np.errstate(invalid="ignore"):
        ok &= np.isfinite(ind["sma200"]) & (ind["atr"] >= MIN_ATR_PCT * s.c)
    return ok


def detect(
    s: Series, ind: dict[str, np.ndarray], volume: bool = False
) -> dict[str, np.ndarray]:
    c, lo = s.c, s.l
    ok = eligible(s, ind)
    sma20, sma50, sma150, sma200 = (
        ind["sma20"],
        ind["sma50"],
        ind["sma150"],
        ind["sma200"],
    )
    with np.errstate(invalid="ignore"):
        trend = (
            (c > sma50)
            & (sma50 > sma150)
            & (sma150 > sma200)
            & (sma200 > _shift(sma200, 20))
            & (c >= 1.3 * ind["lo252"])
            & (c >= 0.75 * ind["hi252"])
        )
        depth = (ind["boxhi"] - ind["boxlo"]) / ind["boxhi"]
        breakout = (
            ok
            & trend
            & (depth <= BOX_DEPTH_MAX)
            & (c > ind["boxhi"])
            & (_shift(c, 1) <= _shift(ind["boxhi"], 1))
        )
        pullback = (
            ok
            & (c > sma50)
            & (sma50 > sma200)
            & (sma50 > _shift(sma50, 20))
            & (ind["hi15prev"] >= ind["hi60"])
            & (lo <= sma20 * 1.01)
            & (c >= sma20 * 0.98)
            & (ind["hi15prev"] - lo >= ind["atr"])
            & (_shift(lo, 1) > _shift(sma20, 1) * 1.01)
        )
        rsi = ind["rsi2"]
        rsi2 = ok & (c > sma200) & (rsi <= RSI_MAX) & (_shift(rsi, 1) > RSI_MAX)
    out = {
        "breakout": _cooldown(breakout, COOLDOWN),
        "pullback": _cooldown(pullback, COOLDOWN),
        "rsi2": rsi2,
    }
    if volume and s.v is not None:
        with np.errstate(invalid="ignore"):
            vol_up = s.v >= VOL_MULT * ind["v50prev"]
            vol_dry = s.v < ind["v50prev"]
        out["breakout_vol"] = out["breakout"] & vol_up
        out["pullback_dry"] = out["pullback"] & vol_dry
    return out


def stop_price(variant: str, t: np.ndarray, p: np.ndarray, ind: dict[str, np.ndarray]):
    """Stop for each trade. Structure stops keep at least MIN_RISK_ATR of room."""
    atr = ind["atr"][t]
    if variant == "pct8":
        return p * 0.92
    if variant == "atr1":
        return p - atr
    if variant == "atr2":
        return p - 2 * atr
    if variant == "none":
        return np.full_like(p, np.nan)
    level = ind["boxlo"][t] if variant == "box" else ind["low5"][t] - 0.1 * atr
    return np.minimum(level, p - MIN_RISK_ATR * atr)


def _armed_break(close: np.ndarray, ma: np.ndarray, armed0: np.ndarray) -> np.ndarray:
    """Close below the MA, counted only after a close at/above it (signal day included)."""
    above = close >= ma
    armed_before = np.concatenate(
        [
            armed0[:, None],
            np.logical_or.accumulate(above, axis=1)[:, :-1] | armed0[:, None],
        ],
        axis=1,
    )
    return (close < ma) & armed_before


def _first(mask: np.ndarray, default: int) -> np.ndarray:
    has = mask.any(axis=1)
    return np.where(has, mask.argmax(axis=1), default)


def simulate(
    s: Series,
    ind: dict[str, np.ndarray],
    setup: str,
    t: np.ndarray,
    sample: str,
    want_path: bool,
) -> tuple[list[pd.DataFrame], dict[str, np.ndarray]]:
    rows: list[pd.DataFrame] = []
    paths: dict[str, np.ndarray] = {}
    if len(t) == 0:
        return rows, paths
    cols = np.arange(1, FWD + 1)
    j = t[:, None] + cols[None, :]
    hh, ll, oo, cc = s.h[j], s.l[j], s.o[j], s.c[j]
    cmax = np.maximum.accumulate(hh, axis=1)
    cmin = np.minimum.accumulate(ll, axis=1)
    rule_masks = {
        "ma10": _armed_break(cc, ind["sma10"][j], s.c[t] >= ind["sma10"][t]),
        "ma20": _armed_break(cc, ind["sma20"][j], s.c[t] >= ind["sma20"][t]),
        "sma5": cc > ind["sma5"][j],
    }
    rule_first = {k: _first(m, FWD) for k, m in rule_masks.items()}
    dates = s.dates[t]
    years = pd.DatetimeIndex(dates).year.to_numpy()
    for entry in ENTRIES:
        p = s.o[t + 1] if entry == "open" else s.c[t]
        for variant in SETUP_STOPS[setup]:
            stop = stop_price(variant, t, p, ind)
            has_stop = np.isfinite(stop)
            risk = np.where(has_stop, p - stop, 2 * ind["atr"][t])
            valid = risk > 0
            hit = (ll <= stop[:, None]) & has_stop[:, None]
            stop_col = _first(hit, FWD)
            fill = np.minimum(oo, stop[:, None])
            if entry == "open":
                fill[:, 0] = stop  # the entry bar opened above the stop
            amb = (hit & (hh >= (p + 2 * risk)[:, None])).any(axis=1)
            if want_path and entry == "open" and variant == SETUP_STOPS[setup][0]:
                raw = (cc - p[:, None]) / risk[:, None]
                stopped_r = np.take_along_axis(
                    fill, np.minimum(stop_col, FWD - 1)[:, None], 1
                )[:, 0]
                stopped_r = (stopped_r - p) / risk
                after = cols[None, :] - 1 >= stop_col[:, None]
                withstop = np.where(after, stopped_r[:, None], raw)
                paths["raw"] = raw[valid].astype(np.float32)
                paths["pct"] = (cc / p[:, None] - 1)[valid].astype(np.float32)
                paths["stop"] = withstop[valid].astype(np.float32)
                paths["years"] = years[valid]
            for exit_name in SETUP_EXITS[setup]:
                capped = np.zeros(len(t), dtype=bool)
                if exit_name.startswith("hold"):
                    rule_col = np.full(len(t), int(exit_name[4:]) - 1)
                else:
                    key, cap = exit_name.split("_c")
                    cap_i = int(cap)
                    first = rule_first[key]
                    capped = first >= cap_i
                    rule_col = np.where(capped, cap_i - 1, first)
                stopped = stop_col <= rule_col
                exit_col = np.where(stopped, stop_col, rule_col)
                ridx = np.arange(len(t))
                price = np.where(stopped, fill[ridx, exit_col], cc[ridx, exit_col])
                with np.errstate(divide="ignore", invalid="ignore"):
                    r = (price - p) / risk
                with np.errstate(divide="ignore", invalid="ignore"):
                    mfe = (cmax[ridx, exit_col] - p) / risk
                    mae = (p - cmin[ridx, exit_col]) / risk
                masked = np.where(cols[None, :] - 1 <= exit_col[:, None], hh, -np.inf)
                peak_day = masked.argmax(axis=1) + 1
                v = valid
                rows.append(
                    pd.DataFrame(
                        {
                            "sym": s.sym,
                            "market": s.market,
                            "kind": s.kind,
                            "setup": setup,
                            "sample": sample,
                            "entry": entry,
                            "stop": variant,
                            "exit": exit_name,
                            "date": dates[v],
                            "year": years[v].astype(np.int16),
                            "r": r[v].astype(np.float32),
                            "ret": (price[v] / p[v] - 1).astype(np.float32),
                            "risk_pct": (risk[v] / p[v]).astype(np.float32),
                            "mfe": mfe[v].astype(np.float32),
                            "mae": mae[v].astype(np.float32),
                            "peak_day": peak_day[v].astype(np.int16),
                            "hold": (exit_col[v] + 1).astype(np.int16),
                            "stopped": stopped[v] & has_stop[v],
                            "stop_day": np.where(has_stop, stop_col + 1, 0)[v].astype(
                                np.int16
                            ),
                            "capped": capped[v] & ~stopped[v],
                            "amb2r": amb[v],
                        },
                    ),
                )
    return rows, paths


def run_symbol(
    args: tuple[Series, bool, bool],
) -> tuple[pd.DataFrame | None, dict[str, Any], dict]:
    s, volume, randoms = args
    ind = indicators(s)
    sig = detect(s, ind, volume=volume)
    rng = np.random.default_rng([SEED, zlib.crc32(s.sym.encode())])
    ok = np.flatnonzero(eligible(s, ind))
    rows: list[pd.DataFrame] = []
    paths: dict[str, Any] = {}
    counts: dict[str, Any] = {"sym": s.sym, "market": s.market, "kind": s.kind}
    for setup, mask in sig.items():
        t = np.flatnonzero(mask)
        counts[setup] = [str(d)[:10] for d in s.dates[t]]
        base = setup.split("_")[0]
        r1, p1 = simulate(s, ind, base, t, "signal", want_path=not volume)
        rows.extend(f.assign(setup=setup) for f in r1)
        if p1:
            paths[f"{setup}|signal"] = p1
        if randoms and len(t) and len(ok):
            tr = np.sort(rng.choice(ok, size=len(t) * RANDOM_MULT, replace=True))
            r2, p2 = simulate(s, ind, base, tr, "random", want_path=not volume)
            rows.extend(f.assign(setup=setup) for f in r2)
            if p2:
                paths[f"{setup}|random"] = p2
    counts["eligible_days"] = len(ok)
    counts["first"] = str(s.dates[0])[:10]
    counts["last"] = str(s.dates[-1])[:10]
    return (pd.concat(rows, ignore_index=True) if rows else None), paths, counts


def load_big400() -> list[Series]:
    out = []
    for f in sorted((BIG400 / "bars").glob("*.json")):
        d = json.loads(f.read_text())
        df = pd.DataFrame({k: d[k] for k in ("d", "o", "h", "l", "c")}).dropna()
        df = df[(df[["o", "h", "l", "c"]] > 0).all(axis=1)]
        sym = f.stem
        market = "kr" if sym.endswith((".KS", ".KQ")) else "us"
        out.append(
            Series(
                sym,
                market,
                "stock",
                pd.to_datetime(df["d"]).to_numpy(),
                df["o"].to_numpy(float),
                df["h"].to_numpy(float),
                df["l"].to_numpy(float),
                df["c"].to_numpy(float),
                None,
            ),
        )
    return out


def load_practice_universe() -> list[Series]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from build_practice_bank import load_instruments  # type: ignore[import-not-found]

    instruments, _ = load_instruments()
    meta = {
        i.yahoo_symbol: (str(getattr(i.market, "value", i.market)), i.kind)
        for i in instruments
    }
    daily = pd.read_parquet(PRACTICE_DAILY)
    out = []
    for sym, df in daily.groupby("sym"):
        if sym not in meta:
            continue
        df = df.dropna(subset=["open", "high", "low", "close"]).sort_values("date")
        df = df[(df[["open", "high", "low", "close"]] > 0).all(axis=1)]
        if len(df) < WARMUP + FWD + 10:
            continue
        market, kind = meta[sym]
        out.append(
            Series(
                str(sym),
                market,
                kind,
                pd.to_datetime(df["date"]).to_numpy(),
                df["open"].to_numpy(float),
                df["high"].to_numpy(float),
                df["low"].to_numpy(float),
                df["close"].to_numpy(float),
                df["volume"].fillna(0).to_numpy(float),
            ),
        )
    return out


def run(series: list[Series], volume: bool, workers: int):
    rows: list[pd.DataFrame] = []
    paths: dict[str, list[dict[str, np.ndarray]]] = {}
    counts = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for r, p, c in ex.map(
            run_symbol, [(s, volume, True) for s in series], chunksize=4
        ):
            if r is not None:
                rows.append(r)
            for k, v in p.items():
                paths.setdefault(k, []).append(v)
            counts.append(c)
    df = pd.concat(rows, ignore_index=True)
    for col in ("sym", "market", "kind", "setup", "sample", "entry", "stop", "exit"):
        df[col] = df[col].astype("category")
    return df, paths, counts


def save_paths(paths: dict[str, list[dict[str, np.ndarray]]], target: Path) -> None:
    arrays = {}
    for key, parts in paths.items():
        for field in ("raw", "stop", "pct", "years"):
            arrays[f"{key}|{field}"] = np.concatenate([p[field] for p in parts])
    np.savez_compressed(target, **arrays)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--skip-big400", action="store_true")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if not args.skip_big400:
        series = load_big400()
        print(f"big400: {len(series)} symbols", flush=True)
        df, paths, counts = run(series, volume=False, workers=args.workers)
        df.to_parquet(OUT / "trades_big400.parquet", index=False)
        save_paths(paths, OUT / "paths_big400.npz")
        (OUT / "signals_big400.json").write_text(json.dumps(counts, ensure_ascii=False))
        print(f"big400 trades rows: {len(df)}", flush=True)
    series = load_practice_universe()
    print(f"practice universe: {len(series)} symbols", flush=True)
    df, _, counts = run(series, volume=True, workers=args.workers)
    df.to_parquet(OUT / "trades_practice.parquet", index=False)
    (OUT / "signals_practice.json").write_text(json.dumps(counts, ensure_ascii=False))
    print(f"practice trades rows: {len(df)}", flush=True)


if __name__ == "__main__":
    main()
