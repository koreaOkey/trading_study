"""Server-replay data layer: Toss conversion, minute store, leaders, issuing."""

import gzip
import json
import math
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from fractal_journal.minute_store import (
    SEOUL,
    MinuteStore,
    _decode,  # pyright: ignore[reportPrivateUsage]
    _encode,  # pyright: ignore[reportPrivateUsage]
    _toss_rows,  # pyright: ignore[reportPrivateUsage]
    session_open_close,
    write_month,
)
from fractal_journal.mobile_bank import MobileBank, daily_from_minutes
from fractal_journal.theme_leaders import (  # pyright: ignore[reportPrivateUsage]
    DailyData,
    _pct_rank,
    leaders_on,
)


def _kr_line(day: date, hh: int, mm: int, price: float, volume: float) -> str:
    stamp = f"{day.isoformat()}T{hh:02d}:{mm:02d}:00.000+09:00"
    return f"{stamp},{price},{price + 1},{price - 1},{price},{volume}\n"


def test_toss_rows_shift_session_and_auction() -> None:
    day = date(2024, 8, 6)
    lines = ["timestamp,open,high,low,close,volume\n"]
    lines.append(_kr_line(day, 8, 59, 100, 0))  # pre-open filler
    lines.append(_kr_line(day, 9, 0, 100, 0))  # 08:59 bar after shift → outside
    lines.append(_kr_line(day, 9, 1, 101, 500))  # 09:00 bar (opening auction)
    lines.append(_kr_line(day, 9, 2, 102, 10))
    lines.append(_kr_line(day, 15, 20, 103, 7))  # 15:19 continuous
    for minute in range(21, 30):
        lines.append(_kr_line(day, 15, minute, 103, 0))  # auction fillers
    lines.append(_kr_line(day, 15, 30, 104, 999))  # closing auction → 15:30
    lines.append(_kr_line(day, 15, 31, 104, 0))  # after-close filler
    lines.append(_kr_line(day, 15, 45, 104, 50))  # after-hours trade → outside
    rows, coverage = _toss_rows(lines, "kr")
    stamps = [datetime.fromtimestamp(r[0], SEOUL).strftime("%H:%M") for r in rows]
    assert stamps == ["09:00", "09:01", "15:19", "15:30"]
    assert rows[0][1] == 101
    assert rows[-1][1] == 104
    assert rows[-1][5] == 999
    assert coverage[day.isoformat()][1] == 0  # first minute from open


def test_toss_rows_us_regular_session_only() -> None:
    # 2026-11-04 09:30 ET = 23:30 KST; Toss stamps the bar end (23:31).
    lines = [
        "2026-11-04T23:30:00.000+09:00,1,1,1,1,5\n",  # 09:29 ET → premarket
        "2026-11-04T23:31:00.000+09:00,2,2,2,2,5\n",  # 09:30 ET
        "2026-11-05T06:00:00.000+09:00,3,3,3,3,5\n",  # 15:59 ET
        "2026-11-05T06:01:00.000+09:00,4,4,4,4,5\n",  # 16:00 ET → after close
    ]
    rows, _ = _toss_rows(lines, "us")
    assert [r[1] for r in rows] == [2, 3]


def test_encode_roundtrip() -> None:
    rows = [(1_700_000_000 + i * 60, 1.5, 2.5, 0.5, 1.25, 10.0 + i) for i in range(5)]
    assert _decode(_encode(rows)) == rows


def _write_toss(path: Path, days: list[date]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as handle:
        handle.write("timestamp,open,high,low,close,volume\n")
        for day in days:
            start = datetime.combine(day, datetime.min.time().replace(hour=9), SEOUL)
            for i in range(1, 392):
                moment = start + timedelta(minutes=i)
                stamp = moment.strftime("%Y-%m-%dT%H:%M:00.000+09:00")
                handle.write(f"{stamp},100,101,99,100,{1 if i % 7 else 0}\n")


def test_minute_store_converts_and_reports_coverage(tmp_path: Path) -> None:
    toss = tmp_path / "toss"
    days = [date(2024, 8, 5), date(2024, 8, 6)]
    _write_toss(toss / "kr" / "005930.csv.gz", days)
    store = MinuteStore(tmp_path / "store", toss)
    assert store.ensure_toss("kr", "005930")
    assert store.covered_days("kr", "005930") == set(days)
    open_s, close_s = session_open_close("kr", days[1])
    rows = store.read("kr", "005930", open_s, close_s + 60)
    assert rows[0][0] == open_s
    assert rows[-1][0] == close_s  # merged closing auction at 15:30
    assert all(r[5] > 0 for r in rows)


def test_pct_rank_matches_pandas_average_ties() -> None:
    # pandas: Series([3, 1, 3, 2]).rank(pct=True) → 0.875, 0.25, 0.875, 0.5
    assert _pct_rank({"a": 3, "b": 1, "c": 3, "d": 2}) == {
        "a": 0.875,
        "b": 0.25,
        "c": 0.875,
        "d": 0.5,
    }


def _daily_fixture(root: Path, n_days: int = 140) -> list[date]:
    """Theme with 4 members: H = 2× the others' move, L = 0.5×, value differs."""
    rng = random.Random(3)
    start = date(2024, 1, 1)
    days = [start + timedelta(days=i) for i in range(n_days)]
    base = [rng.gauss(0, 0.01) for _ in days]
    members = {
        "HHH.KS": (2.0, 1e6),
        "LLL.KS": (0.5, 5e6),
        "MMM.KS": (1.0, 2e6),
        "NNN.KS": (1.0, 3e6),
    }
    for sym, (k, vol) in members.items():
        price = 100.0
        rows = []
        for day, r in zip(days, base, strict=True):
            price *= math.exp(k * r + rng.gauss(0, 0.001))
            stamp = int(datetime.combine(day, datetime.min.time(), UTC).timestamp())
            rows.append((stamp, price, price, price, price, vol))
        write_month(root, "daily", sym, "all", rows)
    (root / "calendar.json").write_text(
        json.dumps({"kr": [d.isoformat() for d in days]})
    )
    theme = {
        "key": "t1",
        "label": "테마1",
        "kr": [
            {"sym": s, "code": s[:3], "name": s[:3], "tv": f"KRX:{s[:3]}"}
            for s in members
        ],
        "us": [],
    }
    (root / "themes.json").write_text(
        json.dumps({"frozen_at": "2026-09-24", "themes": [theme]})
    )
    return days


def test_leaders_use_only_days_before_d0(tmp_path: Path) -> None:
    days = _daily_fixture(tmp_path)
    data = DailyData(tmp_path)
    theme = data.themes()[0]
    rows = leaders_on(data, theme, "kr", days[130])
    ranked = {r.member.code: r for r in rows}
    assert ranked["HHH"].beta60 is not None
    assert ranked["HHH"].beta60 > ranked["MMM"].beta60 > ranked["LLL"].beta60  # type: ignore[operator]
    # Rewriting D0 and later bars must not change the table (point in time).
    for sym in ("HHH.KS", "LLL.KS"):
        series = data.by_day(sym)
        for day in days[130:]:
            row = series[day]
            series[day] = (
                row[0],
                row[1] * 9,
                row[2] * 9,
                row[3] * 9,
                row[4] * 9,
                row[5] * 50,
            )
    again = leaders_on(data, theme, "kr", days[130])
    assert [(r.member.code, r.score) for r in again] == [
        (r.member.code, r.score) for r in rows
    ]
    assert leaders_on(data, theme, "kr", days[20]) == []  # not enough history


def test_issue_random_crypto_and_problem(tmp_path: Path) -> None:
    store = MinuteStore(tmp_path)
    start = date(2024, 3, 1)
    rows = []
    price = 100.0
    rng = random.Random(1)
    for d in range(40):
        day = start + timedelta(days=d)
        base = int(datetime.combine(day, datetime.min.time(), UTC).timestamp())
        for m in range(1440):
            price *= math.exp(rng.gauss(0, 0.001))
            rows.append(
                (base + m * 60, price, price * 1.001, price * 0.999, price, 1.0)
            )
    by_month: dict[str, list] = {}
    for row in rows:
        key = datetime.fromtimestamp(row[0], UTC).strftime("%Y-%m")
        by_month.setdefault(key, []).append(row)
    for key, month_rows in by_month.items():
        write_month(tmp_path, "crypto", "BTCUSDT", key, month_rows)
    store.write_coverage("crypto", "BTCUSDT")
    (tmp_path / "calendar.json").write_text("{}")
    (tmp_path / "themes.json").write_text(json.dumps({"themes": []}))
    bank = MobileBank(store, DailyData(tmp_path))
    pick = None
    for seed in range(20):
        pick = bank.pick_random("crypto", random.Random(seed), frozenset())
        if pick is not None and pick.day >= start + timedelta(days=25):
            break
    assert pick is not None
    assert pick.code == "BTCUSDT"
    assert pick.days[1] - pick.days[0] == timedelta(days=1)
    problem = bank.to_problem(pick)
    assert problem is not None
    assert problem.market == "crypto"
    assert problem.price_source == "binance_spot_1m"
    assert problem.windows[0].open_utc.hour == 0
    assert len(problem.followups) == 2
    assert problem.problem_id == f"crypto-BTCUSDT-{pick.day.isoformat()}"
    daily = daily_from_minutes(rows[:2880], "crypto")
    assert [b.day for b in daily] == [start, start + timedelta(days=1)]


def test_leader_pick_is_random_among_top_three(tmp_path: Path) -> None:
    days = _daily_fixture(tmp_path)
    data = DailyData(tmp_path)
    theme = data.themes()[0]
    table = leaders_on(data, theme, "kr", days[130])
    leaders = {
        r.member.code
        for r in table
        if r.rank is not None and r.rank <= 3 and (r.score or 0) >= 0.5  # noqa: PLR2004
    }
    bank = MobileBank(MinuteStore(tmp_path), data)
    bank.covered = lambda market, code: set(days)  # type: ignore[method-assign]
    span = tuple(days[130:133])
    picked = set()
    for seed in range(30):
        pick = bank._leader_pick(theme, "kr", span, frozenset(), random.Random(seed))  # pyright: ignore[reportPrivateUsage]
        assert pick is not None
        assert pick.leader is not None
        assert pick.code in leaders
        rank = {r.member.code: r.rank for r in table}[pick.code]
        assert pick.leader.rank == rank
        picked.add(pick.code)
    assert picked == leaders
    assert len(leaders) >= 2  # noqa: PLR2004


def test_problem_needs_minutes_before_d0(tmp_path: Path) -> None:
    """A cache that (almost) starts on D0 would open an empty chart: not issued."""
    store = MinuteStore(tmp_path)
    start = date(2024, 3, 1)
    gap_day = start + timedelta(days=29)  # the day before D0 keeps 10 minutes only
    rows = []
    for d in range(40):
        day = start + timedelta(days=d)
        base = int(datetime.combine(day, datetime.min.time(), UTC).timestamp())
        for m in range(10 if day == gap_day else 1440):
            p = 100.0 + d + m / 1440
            rows.append((base + m * 60, p, p * 1.001, p * 0.999, p, 1.0))
    by_month: dict[str, list] = {}
    for row in rows:
        key = datetime.fromtimestamp(row[0], UTC).strftime("%Y-%m")
        by_month.setdefault(key, []).append(row)
    for key, month_rows in by_month.items():
        write_month(tmp_path, "crypto", "BTCUSDT", key, month_rows)
    store.write_coverage("crypto", "BTCUSDT")
    (tmp_path / "calendar.json").write_text("{}")
    (tmp_path / "themes.json").write_text(json.dumps({"themes": []}))
    bank = MobileBank(store, DailyData(tmp_path))
    pick = None
    for seed in range(200):
        pick = bank.pick_random("crypto", random.Random(seed), frozenset())
        if pick is not None and pick.day == gap_day + timedelta(days=1):
            break
    assert pick is not None
    assert pick.day == gap_day + timedelta(days=1)
    assert bank.to_problem(pick) is None
    ok = next(
        p
        for s in range(200)
        if (p := bank.pick_random("crypto", random.Random(s), frozenset())) is not None
        and p.day == gap_day + timedelta(days=4)
    )
    assert bank.to_problem(ok) is not None
