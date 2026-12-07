import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from fractal_journal.practice_bank import (
    BankUnavailableError,
    DailyBar,
    FileProblemBank,
    Instrument,
    ProblemBank,
    atr_before,
    cap_per_day,
    classify_day,
    find_candidates,
    pick_problem,
    session_bounds,
    to_problem,
    to_public,
)
from fractal_journal.practice_models import DayType

STOCK = Instrument("kr", "stock", "KRX:005930", "005930.KS", "삼성전자")


def _flat_bars(start: date, count: int, price: float = 100.0) -> list[DailyBar]:
    bars: list[DailyBar] = []
    day = start
    while len(bars) < count:
        if day.weekday() < 5:
            bars.append(DailyBar(day, price, price + 1, price - 1, price, 1000))
        day += timedelta(days=1)
    return bars


def test_session_bounds_follow_exchange_time_and_dst() -> None:
    kr_open, kr_close = session_bounds("kr", date(2024, 8, 5))
    assert kr_open == datetime(2024, 8, 5, 0, 0, tzinfo=UTC)
    assert kr_close == datetime(2024, 8, 5, 6, 30, tzinfo=UTC)
    summer_open, _ = session_bounds("us", date(2024, 8, 5))
    winter_open, winter_close = session_bounds("us", date(2024, 12, 2))
    assert summer_open == datetime(2024, 8, 5, 13, 30, tzinfo=UTC)
    assert winter_open == datetime(2024, 12, 2, 14, 30, tzinfo=UTC)
    assert winter_close == datetime(2024, 12, 2, 21, 0, tzinfo=UTC)


def test_atr_uses_only_sessions_before_the_day() -> None:
    bars = _flat_bars(date(2023, 1, 2), 25)
    huge = DailyBar(bars[-1].day, 100, 200, 50, 150, 1000)
    bars[-1] = huge
    # true range is 2.0 on every earlier day; the huge day itself is excluded
    assert atr_before(bars, len(bars) - 1) == pytest.approx(2.0)
    assert atr_before(bars, 5) is None


def test_selection_by_size_not_direction() -> None:
    bars = _flat_bars(date(2023, 1, 2), 40)
    up_day = bars[30]
    down_day = bars[33]
    small_day = bars[36]
    bars[30] = DailyBar(up_day.day, 100, 106, 99.5, 105.5, 1000)  # range 6.5 → 3.25 ATR
    bars[33] = DailyBar(down_day.day, 100, 100.5, 94, 94.5, 1000)  # range 6.5 → down
    bars[36] = DailyBar(small_day.day, 100, 102, 98.5, 101, 1000)  # range 3.5
    found = find_candidates(STOCK, bars, earliest=date(2023, 1, 1))
    days = {candidate.bar.day for candidate in found}
    assert up_day.day in days
    assert down_day.day in days
    assert small_day.day not in days
    by_day = {candidate.bar.day: candidate for candidate in found}
    assert by_day[up_day.day].day_type is DayType.TREND_UP
    assert by_day[down_day.day].day_type is DayType.TREND_DOWN
    assert [f.close for f in by_day[up_day.day].followups] == [100.0, 100.0]
    assert [f.day for f in by_day[up_day.day].followups] == [bars[31].day, bars[32].day]


def test_days_without_d1_d2_are_excluded() -> None:
    bars = _flat_bars(date(2023, 1, 2), 40)
    bars[-2] = DailyBar(bars[-2].day, 100, 108, 99, 107, 1000)  # only D1 follows
    bars[-3] = DailyBar(bars[-3].day, 100, 108, 99, 107, 1000)  # D1 and D2 follow
    found = {c.bar.day for c in find_candidates(STOCK, bars, earliest=date(2023, 1, 1))}
    assert bars[-3].day in found
    assert bars[-2].day not in found


def test_irregular_kr_session_is_excluded() -> None:
    bars = _flat_bars(date(2023, 10, 2), 40)
    index = next(i for i, bar in enumerate(bars) if bar.day == date(2023, 11, 16))
    bars[index] = DailyBar(bars[index].day, 100, 110, 95, 108, 1000)
    found = find_candidates(STOCK, bars, earliest=date(2023, 1, 1))
    assert all(candidate.bar.day != date(2023, 11, 16) for candidate in found)


def test_classify_day_types() -> None:
    day = date(2024, 1, 3)
    assert classify_day(DailyBar(day, 100, 110, 99, 109)) is DayType.TREND_UP
    assert classify_day(DailyBar(day, 100, 101, 90, 91)) is DayType.TREND_DOWN
    assert classify_day(DailyBar(day, 108, 110, 100, 108)) is DayType.REBOUND
    assert classify_day(DailyBar(day, 101, 110, 100, 102)) is DayType.FADE
    assert classify_day(DailyBar(day, 104, 110, 100, 106)) is DayType.RANGE


def test_cap_per_day_keeps_largest_and_separate_etf_cap() -> None:
    bars = _flat_bars(date(2023, 1, 2), 40)
    base = bars[30]
    candidates = []
    for index, span in enumerate([7.0, 9.0, 6.0, 8.0]):
        instrument = Instrument(
            "kr", "stock", f"KRX:00000{index}", f"00000{index}.KS", ""
        )
        series = list(bars)
        series[30] = DailyBar(base.day, 100, 100 + span, 100, 100 + span, 1000)
        candidates.extend(
            find_candidates(instrument, series, earliest=date(2023, 1, 1))
        )
    etf = Instrument("kr", "etf", "KRX:069500", "069500.KS", "KODEX 200")
    series = list(bars)
    series[30] = DailyBar(base.day, 100, 106, 100, 106, 1000)
    candidates.extend(find_candidates(etf, series, earliest=date(2023, 1, 1)))
    kept = cap_per_day(candidates, per_day_cap=2, etf_per_day_cap=1)
    symbols = sorted(candidate.instrument.tv_symbol for candidate in kept)
    assert symbols == ["KRX:000001", "KRX:000003", "KRX:069500"]


def _bank(tmp_path: Path) -> tuple[FileProblemBank, ProblemBank]:
    bars = _flat_bars(date(2023, 1, 2), 40)
    problems = []
    for market, prefix in (("kr", "KRX"), ("us", "NASDAQ")):
        for index in range(3):
            instrument = Instrument(
                market, "stock", f"{prefix}:S{index}", f"S{index}", ""
            )
            series = list(bars)
            series[30] = DailyBar(series[30].day, 100, 108, 99, 107, 1000)
            problems.extend(
                to_problem(candidate)
                for candidate in find_candidates(
                    instrument, series, earliest=date(2023, 1, 1)
                )
            )
    bank = ProblemBank(
        generated_at_utc="2026-12-04T00:00:00+00:00",
        params={},
        problems=tuple(problems),
    )
    path = tmp_path / "bank.json"
    path.write_text(bank.model_dump_json(), encoding="utf-8")
    return FileProblemBank(path), bank


def test_bank_roundtrip_and_public_view_hides_outcome(tmp_path: Path) -> None:
    file_bank, bank = _bank(tmp_path)
    loaded = file_bank.load()
    assert loaded.problems == bank.problems
    public = to_public(loaded.problems[0]).model_dump()
    for hidden in ("day_type", "range_atr", "followups", "atr20_pct"):
        assert hidden not in public
    assert public["replay_start_ms"] == int(
        loaded.problems[0].windows[0].open_utc.timestamp() * 1000,
    )
    assert len(public["windows"]) == 3
    summary = file_bank.summary(played=1)
    assert summary.total == 6
    assert summary.by_market == {"kr": 3, "us": 3}


def test_missing_bank_raises(tmp_path: Path) -> None:
    with pytest.raises(BankUnavailableError):
        _ = FileProblemBank(tmp_path / "missing.json").load()
    assert FileProblemBank(tmp_path / "missing.json").summary(0).available is False


def test_pick_problem_balances_markets_and_skips_played(tmp_path: Path) -> None:
    _, bank = _bank(tmp_path)
    rng = random.Random(7)  # noqa: S311
    markets = [pick_problem(bank.problems, "any", frozenset(), rng) for _ in range(400)]
    kr = sum(1 for problem in markets if problem is not None and problem.market == "kr")
    assert 150 < kr < 250
    played = frozenset(p.problem_id for p in bank.problems if p.market == "kr")
    for _ in range(20):
        picked = pick_problem(bank.problems, "any", played, rng)
        assert picked is not None
        assert picked.market == "us"
    assert pick_problem(bank.problems, "kr", played, rng) is None
