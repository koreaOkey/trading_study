"""Prepare data the mobile server replay reads with stdlib only.

    uv run --with pandas --with pyarrow --with pyyaml python scripts/build_mobile_data.py \
        [--root DIR] [--convert-toss] [--report]

Writes under ``--root`` (default ~/.cache/tradingview-fractal-replay-journal/minute_store):
- ``daily/<yahoo sym>/all.bin``: Yahoo daily bars (practice_daily_long.parquet,
  auto_adjust=False) as the same columnar format, time = 00:00 UTC of the day.
- ``calendar.json``: market trading days (≥25 % of that market's symbols traded).
- ``themes.json``: config/themes.yaml snapshot (members per market, frozen_at).
With ``--convert-toss`` every theme member's Toss csv.gz is converted to the
minute store (shift −1 min, regular session). ``--report`` prints how many
problems the random-leader mode can issue per market/theme.
docs/mobile-replay.md §3·§4.
"""

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fractal_journal.minute_store import MinuteStore, write_month

CACHE = Path.home() / ".cache/tradingview-fractal-replay-journal"
DEFAULT_ROOT = CACHE / "minute_store"
DAILY = CACHE / "practice_daily_long.parquet"
THEMES = Path.home() / "trading-ta-knowledge/config/themes.yaml"
TOSS = Path.home() / "trading-ta-knowledge/out/toss_1m_cache"
CALENDAR_SHARE = 0.25


def market_of(sym: str) -> str:
    return "kr" if sym.endswith((".KS", ".KQ")) else "us"


def build_daily(root: Path) -> None:
    frame = pd.read_parquet(DAILY)
    frame["day"] = pd.to_datetime(frame["date"])
    frame["mk"] = frame["sym"].map(market_of)
    calendars: dict[str, list[str]] = {}
    for mk, part in frame.groupby("mk"):
        traded = part[part["volume"] > 0]
        listed = part.groupby("day")["sym"].nunique()
        active = traded.groupby("day")["sym"].nunique()
        symbols = part["sym"].nunique()
        days = active[active >= CALENDAR_SHARE * symbols].index
        # A day must also have most of the listed symbols' rows present.
        days = [d for d in days if listed.get(d, 0) > 0]
        calendars[str(mk)] = [d.date().isoformat() for d in sorted(days)]
    for sym, part in frame.groupby("sym"):
        part = part.sort_values("day")
        rows = [
            (
                int(row.day.replace(tzinfo=UTC).timestamp()),
                float(row.open),
                float(row.high),
                float(row.low),
                float(row.close),
                float(row.volume),
            )
            for row in part.itertuples()
            if row.close == row.close and row.close > 0
        ]
        write_month(root, "daily", str(sym), "all", rows)
    (root / "calendar.json").write_text(json.dumps(calendars))
    print(
        "daily",
        frame["sym"].nunique(),
        "symbols",
        {k: len(v) for k, v in calendars.items()},
    )


def tv_symbols() -> dict[tuple[str, str], str]:
    """(market, id) → TradingView symbol from theme_watchlist.json."""
    path = Path.home() / "trading-ta-knowledge/out/scans/theme_watchlist.json"
    out: dict[tuple[str, str], str] = {}
    try:
        theme = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return out
    for market, watchlist in (theme.get("watchlists") or {}).items():
        for section in watchlist.get("sections") or []:
            for symbol in section.get("symbols") or []:
                if symbol.get("tv") and symbol.get("id"):
                    out[(market, str(symbol["id"]))] = str(symbol["tv"])
    return out


def build_themes(root: Path) -> list[dict]:
    raw = yaml.safe_load(THEMES.read_text())
    tv = tv_symbols()
    themes = []
    for theme in raw["themes"]:
        entry = {"key": theme["key"], "label": theme["label"], "kr": [], "us": []}
        for r in (theme.get("kr") or {}).get("stocks") or []:
            code = str(r["code"])
            entry["kr"].append(
                {
                    "sym": code + (".KS" if r["market"] == "KOSPI" else ".KQ"),
                    "code": code,
                    "name": r["name"],
                    "tv": tv.get(("kr", code), f"KRX:{code}"),
                },
            )
        for r in (theme.get("us") or {}).get("stocks") or []:
            sym = str(r["sym"])
            entry["us"].append(
                {
                    "sym": sym.replace("/", "-"),
                    "code": sym,
                    "name": r.get("name") or sym,
                    "tv": tv.get(
                        ("us", sym), tv.get(("us", sym.replace("/", "-")), f"US:{sym}")
                    ),
                },
            )
        themes.append(entry)
    snapshot = {
        "source": str(THEMES),
        "frozen_at": str(raw.get("frozen_at")),
        "generated_at": str(raw.get("generated_at")),
        "built_at": datetime.now(UTC).isoformat(),
        "themes": themes,
    }
    (root / "themes.json").write_text(json.dumps(snapshot, ensure_ascii=False))
    print("themes", len(themes))
    return themes


def convert_toss(root: Path, themes: list[dict]) -> None:
    store = MinuteStore(root, TOSS)
    seen: set[tuple[str, str]] = set()
    for theme in themes:
        for mk in ("kr", "us"):
            for member in theme[mk]:
                seen.add((mk, member["code"]))
    started = time.time()
    for i, (mk, code) in enumerate(sorted(seen)):
        ok = store.ensure_toss(mk, code)  # type: ignore[arg-type]
        if i % 50 == 0:
            print(
                "toss",
                i,
                len(seen),
                mk,
                code,
                ok,
                f"{time.time() - started:.0f}s",
                flush=True,
            )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--convert-toss", action="store_true")
    parser.add_argument("--skip-daily", action="store_true")
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    if not args.skip_daily:
        build_daily(args.root)
    themes = build_themes(args.root)
    if args.convert_toss:
        convert_toss(args.root, themes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
