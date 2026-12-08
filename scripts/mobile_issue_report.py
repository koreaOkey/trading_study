"""Count what the mobile random-leader mode can issue (docs/mobile-replay.md §4).

    uv run python scripts/mobile_issue_report.py [--market kr|us] [--json OUT]

For every market × theme × trading day with 1-minute coverage: recompute the
leaders as of the day before, and count the day as issuable when rank 1 (or 2,
3) has 1-minute bars for D0..D2. Prints per theme: issuable days, days won by
rank 1/2/3, distinct leader symbols.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fractal_journal.minute_store import MinuteStore
from fractal_journal.mobile_bank import SCALP_DAYS, MobileBank
from fractal_journal.theme_leaders import DailyData, leaders_on

ROOT = Path.home() / ".cache/tradingview-fractal-replay-journal/minute_store"
TOSS = Path.home() / "trading-ta-knowledge/out/toss_1m_cache"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market", choices=["kr", "us"], action="append")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    bank = MobileBank(MinuteStore(ROOT, TOSS), DailyData(ROOT))
    report: dict[str, dict] = {}
    for market in args.market or ["kr", "us"]:
        days = bank._eligible_days(market)  # noqa: SLF001
        per_theme: dict[str, dict] = {}
        any_day: set = set()
        for theme in bank.daily.themes():
            if not theme.members(market):
                continue
            ranks: Counter[int] = Counter()
            symbols: set[str] = set()
            years: Counter[int] = Counter()
            for day in days:
                span = bank.following(market, day, SCALP_DAYS)
                if span is None:
                    continue
                for row in leaders_on(bank.daily, theme, market, day):
                    if row.rank is None or row.rank > 3:  # noqa: PLR2004
                        continue
                    covered = bank.covered(market, row.member.code)
                    if all(d in covered for d in span):
                        ranks[row.rank] += 1
                        symbols.add(row.member.name)
                        years[day.year] += 1
                        any_day.add(day)
                        break
            per_theme[theme.key] = {
                "label": theme.label,
                "issuable_days": sum(ranks.values()),
                "by_rank": dict(sorted(ranks.items())),
                "leaders": len(symbols),
                "by_year": dict(sorted(years.items())),
            }
            print(market, theme.label, per_theme[theme.key], flush=True)
        report[market] = {
            "calendar_days": len(days),
            "first": str(days[0]) if days else None,
            "last": str(days[-1]) if days else None,
            "days_with_any_theme": len(any_day),
            "themes": per_theme,
        }
        total = sum(t["issuable_days"] for t in per_theme.values())
        print(
            market,
            "days",
            len(days),
            "with any theme",
            len(any_day),
            "theme-days",
            total,
        )
    for symbol in ("BTCUSDT", "ETHUSDT", "SOLUSDT"):
        covered = sorted(bank.covered("crypto", symbol))
        report.setdefault("crypto", {})[symbol] = {
            "days": len(covered),
            "first": str(covered[0]) if covered else None,
            "last": str(covered[-1]) if covered else None,
        }
    print("crypto", report["crypto"])
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
