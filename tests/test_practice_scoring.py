import pytest

from fractal_journal.practice_models import (
    PlanSide,
    ReplayBar,
    TodayView,
)
from fractal_journal.practice_scoring import (
    merge_bars,
    score_level,
    score_session,
)
from practice_fixtures import (
    NOW,
    OPENS,
    WINDOWS,
    day_bars,
    flat,
    intent,
    plan,
    session,
)


def test_merge_bars_keeps_regular_sessions_only() -> None:
    rows = [
        [(OPENS[0] + 60) * 1000, 1, 2, 0.5, 1.5, 10],  # ms
        [OPENS[0], 1, 2, 0.5, 1.0, None],
        [OPENS[0], 1, 2, 0.5, 1.2, 5],  # duplicate: later wins
        [OPENS[0] - 3600, 1, 2, 0.5, 1.0, 1],  # pre-market
        [OPENS[1] + 120, 1, 2, 0.5, 1.0, 1],  # D1
        [OPENS[0] + 120, None, 2, 0.5, 1.0, 1],  # incomplete
    ]
    bars = merge_bars((), rows, WINDOWS)
    assert [bar.time_s for bar in bars] == [OPENS[0], OPENS[0] + 60, OPENS[1] + 120]
    assert bars[0].close == 1.2


def test_plan_score_vs_actual_and_execution_counts() -> None:
    trade_plan = plan(entries=((100.0, 100.0),), stop=99.0, targets=((103.0, 100.0),))
    bars = day_bars(
        0,
        [
            (100, 100.1, 99.9, 100),  # E1 fills at 100
            *flat(5, 101.5),
            (101.5, 103.5, 101.4, 103),  # target 103 → plan +3R
            *flat(20, 102),
        ],
    )
    # the user sells everything early at 101.5
    actual = session(trade_plan, (intent(0, bars[3], "sell", fraction=1.0),), bars)
    score = score_session(actual, bars, NOW)
    assert score.execution.plan_r == pytest.approx(3.0)
    assert score.execution.actual_r == pytest.approx(1.5)
    assert score.execution.diff_r == pytest.approx(-1.5)
    assert score.execution.off_plan_fills == 1
    assert score.execution.adherent is False
    assert score.execution.hold_sessions == 1
    assert score.execution.overnight is False
    assert score.plan_live is not None
    assert [f.source for f in score.plan_live.fills] == ["plan_entry", "target"]


def test_split_scoring_average_and_improvement() -> None:
    trade_plan = plan(entries=((100.0, 50.0), (98.0, 50.0)), stop=96.0)
    bars = day_bars(
        0,
        [
            (100, 100.1, 99.9, 100),  # E1 100
            (99, 99, 97.9, 98.2),  # E2 98
            *flat(10, 99),
        ],
    )
    score = score_session(session(trade_plan, (), bars), bars, NOW)
    split = score.split
    assert split is not None
    assert split.entry_fills == 2
    assert split.average_entry == pytest.approx(99.0)
    assert split.improvement_vs_first_r == pytest.approx(1 / 3, abs=1e-4)
    assert split.improvement_vs_last_r == pytest.approx(-1 / 3, abs=1e-4)
    assert score.warnings == ("hold_end_not_reached",)


def test_big_picture_three_day_conclusion_uses_followups() -> None:
    trade_plan = plan(today=TodayView.UP)
    bars = day_bars(0, [(100, 100.2, 99.5, 100), *flat(20, 101)])
    score = score_session(session(trade_plan, (), bars), bars, NOW)
    big = score.big_picture
    assert big.d0.correct is True
    assert big.followups[0].actual_move_atr == pytest.approx(
        1.0
    )  # 102/100 - 1 = 2 % / 2 %
    assert big.followups[1].actual_move_atr == pytest.approx(1.5)
    assert big.conclusion_days == 3
    assert big.conclusion_held is True
    assert big.alignment == "aligned"


def test_watch_session_scores_big_picture_only() -> None:
    watch = plan(side=PlanSide.WATCH, today=TodayView.RANGE)
    bars = day_bars(0, [(100, 100.2, 99.5, 100), *flat(20, 100.4)])
    score = score_session(session(watch, (), bars), bars, NOW)
    assert score.plan_side is PlanSide.WATCH
    assert score.execution.traded is False
    assert score.execution.actual_r is None
    assert score.execution.plan_r is None
    assert score.luck is None
    assert score.big_picture.d0.correct is True  # |0.2 ATR| < 0.5


def test_luck_is_reproducible_and_bounded() -> None:
    trade_plan = plan(
        entries=((99.5, 100.0),),
        stop=99.0,
        targets=((101.0, 100.0),),
        horizon_days=1,
    )
    down = [
        (100 - i * 0.02, 100 - i * 0.02 + 0.05, 100 - i * 0.02 - 0.05, 100 - i * 0.02)
        for i in range(60)
    ]
    up = [
        (
            98.8 + i * 0.05,
            98.8 + i * 0.05 + 0.05,
            98.8 + i * 0.05 - 0.05,
            98.8 + i * 0.05,
        )
        for i in range(60)
    ]
    bars = day_bars(0, [*down, *up])
    first = score_session(session(trade_plan, (), bars, session_id="seed"), bars, NOW)
    again = score_session(session(trade_plan, (), bars, session_id="seed"), bars, NOW)
    assert first.luck is not None
    assert first.luck.samples == 1000
    assert first.luck == again.luck
    assert first.luck.plan_percentile is not None
    assert 0 <= first.luck.plan_percentile <= 100


def test_entry_level_reaction_reuses_atr_bands() -> None:
    atr = 2.0
    held = day_bars(
        0,
        [(100, 100.2, 99.5, 99.6), (99.6, 99.7, 96.3, 96.6), (96.6, 97.4, 96.5, 97.3)],
    )
    assert score_level(96.0, held, atr).outcome == "held"
    broken = day_bars(
        0,
        [(100, 100.2, 99.5, 99.6), (99.6, 99.7, 96.3, 96.6), (96.6, 96.7, 95.0, 95.2)],
    )
    assert score_level(96.0, broken, atr).outcome == "broken"
    assert score_level(90.0, held, atr).outcome == "untouched"


def test_overnight_hold_counts_sessions() -> None:
    trade_plan = plan(entries=((100.0, 100.0),), stop=95.0)
    bars: list[ReplayBar] = [
        *day_bars(0, [(100, 100.1, 99.9, 100), *flat(5, 100.5)]),
        *day_bars(1, flat(5, 101)),
        *day_bars(2, flat(5, 102)),
    ]
    score = score_session(session(trade_plan, (), bars), bars, NOW)
    assert score.execution.hold_sessions == 3
    assert score.execution.overnight is True
    assert score.sessions_covered == 3
