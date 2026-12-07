"""Aggregate swing_backtest.py results into summary tables (CSV + markdown).

Run after scripts/swing_backtest.py:
  uv run --with pandas --with pyarrow --with tabulate python scripts/swing_backtest_report.py
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(
    "/home/lee/.local/share/tradingview-fractal-replay-journal/practice/swing_backtest"
)
KEYS = ["setup", "entry", "stop", "exit", "market", "period"]


def _period(year: pd.Series) -> pd.Series:
    return np.where(year <= 2014, "2005-2014", "2015-")


def summarize(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    g = df.groupby(keys, observed=True)
    out = g.agg(
        n=("r", "size"),
        win=("r", lambda x: float((x > 0).mean())),
        mean_r=("r", "mean"),
        median_r=("r", "median"),
        mean_ret=("ret", "mean"),
        mfe_p25=("mfe", lambda x: float(np.percentile(x, 25))),
        mfe_p50=("mfe", "median"),
        mfe_p75=("mfe", lambda x: float(np.percentile(x, 75))),
        mae_p50=("mae", "median"),
        mae_p75=("mae", lambda x: float(np.percentile(x, 75))),
        peak_p50=("peak_day", "median"),
        peak_p75=("peak_day", lambda x: float(np.percentile(x, 75))),
        stop3=("stop_day", lambda x: float(((x > 0) & (x <= 3)).mean())),
        stop5=("stop_day", lambda x: float(((x > 0) & (x <= 5)).mean())),
        stop10=("stop_day", lambda x: float(((x > 0) & (x <= 10)).mean())),
        stopped=("stopped", "mean"),
        hold_p50=("hold", "median"),
        hold_p75=("hold", lambda x: float(np.percentile(x, 75))),
        hold_p90=("hold", lambda x: float(np.percentile(x, 90))),
        capped=("capped", "mean"),
        amb2r=("amb2r", "mean"),
        risk_pct=("risk_pct", "median"),
    )
    return out.reset_index()


def percentile_vs_random(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Mean percentile of each signal trade's R among random trades of the same group."""
    rows = []
    for key, grp in df.groupby(keys, observed=True):
        rnd = np.sort(grp.loc[grp["sample"] == "random", "r"].to_numpy())
        sig = grp.loc[grp["sample"] == "signal", "r"].to_numpy()
        if len(rnd) < 30 or len(sig) == 0:
            continue
        lo = np.searchsorted(rnd, sig, side="left")
        hi = np.searchsorted(rnd, sig, side="right")
        pct = (lo + hi) / 2 / len(rnd) * 100
        rows.append(
            dict(
                zip(keys, key if isinstance(key, tuple) else (key,), strict=True),
                n_signal=len(sig),
                pct_mean=float(pct.mean()),
                pct_sd=float(pct.std()),
                share_top_half=float((pct > 50).mean()),
            ),
        )
    return pd.DataFrame(rows)


def path_peaks(npz_path: Path) -> pd.DataFrame:
    data = np.load(npz_path)
    rows = []
    pct_mean = {}
    for key in sorted({k.rsplit("|", 1)[0] for k in data.files}):
        pct_mean[key] = np.nanmean(data[f"{key}|pct"].astype(np.float64), axis=0)
    for key in sorted({k.rsplit("|", 1)[0] for k in data.files}):
        setup, sample = key.split("|")
        if sample == "signal" and f"{setup}|random" in pct_mean:
            edge = (pct_mean[key] - pct_mean[f"{setup}|random"]) * 100
            rows.append(
                {
                    "setup": setup,
                    "sample": "signal-random",
                    "path": "pct_edge",
                    "n": int(data[f"{key}|pct"].shape[0]),
                    "peak_day_mean": int(np.nanargmax(edge) + 1),
                    "peak_mean_r": float(np.nanmax(edge)),
                    **{
                        f"mean_d{d}": float(edge[d - 1])
                        for d in (3, 5, 10, 20, 40, 60, 90)
                    },
                },
            )
        for kind in ("raw", "stop", "pct"):
            m = data[f"{key}|{kind}"].astype(np.float64)
            mean = np.nanmean(m, axis=0)
            med = np.nanmedian(m, axis=0)
            rows.append(
                {
                    "setup": setup,
                    "sample": sample,
                    "path": kind,
                    "n": m.shape[0],
                    "peak_day_mean": int(np.nanargmax(mean) + 1),
                    "peak_mean_r": float(np.nanmax(mean)),
                    **{
                        f"mean_d{d}": float(mean[d - 1])
                        for d in (3, 5, 10, 20, 40, 60, 90)
                    },
                    **{
                        f"med_d{d}": float(med[d - 1])
                        for d in (3, 5, 10, 20, 40, 60, 90)
                    },
                },
            )
    return pd.DataFrame(rows)


def signal_counts(path: Path) -> pd.DataFrame:
    rows = []
    for item in json.loads(path.read_text()):
        for setup in ("breakout", "pullback", "rsi2", "breakout_vol", "pullback_dry"):
            for d in item.get(setup, []):
                rows.append(
                    {
                        "sym": item["sym"],
                        "market": item["market"],
                        "kind": item["kind"],
                        "setup": setup,
                        "year": int(d[:4]),
                    },
                )
    return pd.DataFrame(rows)


def main() -> None:
    tables: dict[str, pd.DataFrame] = {}
    big = pd.read_parquet(OUT / "trades_big400.parquet")
    big["period"] = _period(big["year"])
    sig = big[big["sample"] == "signal"]
    rnd = big[big["sample"] == "random"]
    tables["big400_signal"] = summarize(sig, KEYS)
    tables["big400_signal_all"] = summarize(sig, ["setup", "entry", "stop", "exit"])
    tables["big400_random_all"] = summarize(rnd, ["setup", "entry", "stop", "exit"])
    tables["big400_random"] = summarize(rnd, KEYS)
    tables["big400_pct_vs_random"] = percentile_vs_random(
        big, ["setup", "entry", "stop", "exit", "market"]
    )
    tables["big400_paths"] = path_peaks(OUT / "paths_big400.npz")

    pr = pd.read_parquet(OUT / "trades_practice.parquet")
    pr["period"] = "2023-"
    tables["practice_signal"] = summarize(
        pr[pr["sample"] == "signal"],
        ["setup", "entry", "stop", "exit", "market", "kind"],
    )
    tables["practice_pct_vs_random"] = percentile_vs_random(
        pr, ["setup", "entry", "stop", "exit", "market"]
    )

    sc_big = signal_counts(OUT / "signals_big400.json")
    sc_pr = signal_counts(OUT / "signals_practice.json")
    tables["counts_big400_year"] = (
        sc_big.groupby(["setup", "market", "year"]).size().unstack(0).reset_index()
    )
    tables["counts_practice"] = (
        sc_pr.groupby(["setup", "market", "kind"]).size().unstack(0).reset_index()
    )
    tables["counts_practice_year"] = (
        sc_pr.groupby(["setup", "market", "year"]).size().unstack(0).reset_index()
    )
    meta_pr = pd.DataFrame(json.loads((OUT / "signals_practice.json").read_text()))
    tables["practice_universe"] = (
        meta_pr.groupby(["market", "kind"])
        .agg(symbols=("sym", "size"), eligible_days=("eligible_days", "sum"))
        .reset_index()
    )
    meta_big = pd.DataFrame(json.loads((OUT / "signals_big400.json").read_text()))
    tables["big400_universe"] = (
        meta_big.groupby(["market"])
        .agg(symbols=("sym", "size"), eligible_days=("eligible_days", "sum"))
        .reset_index()
    )

    md = []
    for name, t in tables.items():
        t.to_csv(OUT / f"summary_{name}.csv", index=False)
        md.append(f"## {name}\n\n{t.to_markdown(index=False, floatfmt='.3f')}\n")
    (OUT / "summary_all.md").write_text("\n".join(md), encoding="utf-8")
    print("wrote", len(tables), "tables")


if __name__ == "__main__":
    main()
