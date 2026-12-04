from datetime import UTC, date, datetime

import pytest

from fractal_journal.practice_bank import session_bounds
from fractal_journal.practice_models import (
    BigPicture,
    DayType,
    Expectation,
    KeyLevel,
    PracticeAction,
    PracticeProblem,
    PracticeSession,
    ReplayBar,
    SessionPhase,
    TrendView,
)
from fractal_journal.practice_scoring import (
    TradePlan,
    bars_from_rows,
    derive_bias,
    run_trade,
    score_level,
    score_session,
)

DAY = date(2024, 8, 5)
OPEN_UTC, CLOSE_UTC = session_bounds("kr", DAY)
OPEN_S = int(OPEN_UTC.timestamp())
NOW = datetime(2026, 12, 4, tzinfo=UTC)


def _problem() -> PracticeProblem:
    return PracticeProblem(
        problem_id="kr-005930-2024-08-05",
        market="kr",
        tv_symbol="KRX:005930",
        yahoo_symbol="005930.KS",
        day=DAY,
        session_open_utc=OPEN_UTC,
        session_close_utc=CLOSE_UTC,
        atr20_pct=2.0,
        range_atr=3.0,
        excursion_atr=2.0,
        day_type=DayType.REBOUND,
        daily_open=100.0,
        next_close_vs_open_pct=3.0,
    )


def _bars(ohlc: list[tuple[float, float, float, float]]) -> tuple[ReplayBar, ...]:
    return tuple(
        ReplayBar(time_s=OPEN_S + 60 * i, open=o, high=h, low=lo, close=c)
        for i, (o, h, lo, c) in enumerate(ohlc)
    )


def _flat(n: int, price: float = 100.0) -> list[tuple[float, float, float, float]]:
    return [(price, price + 0.1, price - 0.1, price)] * n


def _enter(  # noqa: PLR0913
    seq: int,
    bar_index: int,
    side: str,
    stop: float,
    target: float | None = None,
    price: float = 100.0,
    tags: tuple[str, ...] = (),
) -> PracticeAction:
    return PracticeAction(
        seq=seq,
        kind="enter",
        side=side,  # pyright: ignore[reportArgumentType]
        stop=stop,
        target=target,
        tags=tags,
        replay_time_s=OPEN_S + 60 * bar_index,
        bar_time_s=OPEN_S + 60 * bar_index,
        client_price=price,
        recorded_at_utc=NOW,
    )


def _exit(seq: int, bar_index: int, reason: str = "manual") -> PracticeAction:
    return PracticeAction(
        seq=seq,
        kind="exit",
        exit_reason=reason,  # pyright: ignore[reportArgumentType]
        replay_time_s=OPEN_S + 60 * bar_index,
        bar_time_s=OPEN_S + 60 * bar_index,
        client_price=0.0,
        recorded_at_utc=NOW,
    )


def _session(
    actions: list[PracticeAction], big: BigPicture | None = None
) -> PracticeSession:
    return PracticeSession(
        session_id="s1",
        created_at_utc=NOW,
        phase=SessionPhase.TRADING,
        problem=_problem(),
        big_picture=big,
        actions=tuple(actions),
    )


def _big(
    trend: TrendView, expectation: Expectation, levels: tuple[float, ...] = (96.0,)
) -> BigPicture:
    return BigPicture(
        trend=trend,
        expectation=expectation,
        key_levels=tuple(KeyLevel(price=p) for p in levels),
        scenario="",
        replay_time_s=OPEN_S - 60,
        locked_at_utc=NOW,
    )


def test_bars_from_rows_converts_ms_clips_and_dedupes() -> None:
    open_s, close_s = OPEN_S, int(CLOSE_UTC.timestamp())
    rows = [
        [(OPEN_S + 60) * 1000, 1, 2, 0.5, 1.5, 10],
        [OPEN_S, 1, 2, 0.5, 1.0, None],
        [OPEN_S, 1, 2, 0.5, 1.2, 5],  # duplicate time — last wins
        [OPEN_S - 60, 1, 2, 0.5, 1.0, 1],  # previous day
        [OPEN_S + 120, None, 2, 0.5, 1.0, 1],  # incomplete
    ]
    bars = bars_from_rows(rows, open_s, close_s)
    assert [bar.time_s for bar in bars] == [OPEN_S, OPEN_S + 60]
    assert bars[0].close == 1.2


def test_stop_fills_first_when_bar_touches_stop_and_target() -> None:
    bars = _bars([(100, 100.1, 99.9, 100), (100, 103, 98, 101)])
    run = run_trade(bars, TradePlan(0, "long", 99.0, 102.0), 1, "manual")
    assert (run.reason, run.exit_price) == ("stop", 99.0)


def test_long_stop_trade_scores_minus_one_r() -> None:
    bars = _bars([*_flat(5), (100, 100.2, 98.5, 98.8), *_flat(40, 99.0)])
    score = score_session(_session([_enter(0, 4, "long", 99.0)]), bars, NOW)
    trade = score.trades[0]
    assert trade.exit_reason == "stop"
    assert trade.r_multiple == pytest.approx(-1.0)
    assert trade.mae_r == pytest.approx(-1.0)
    assert trade.holding_bars == 1


def test_target_trade_and_excursions() -> None:
    ohlc = [
        *_flat(3),
        (100, 101, 99.8, 100.8),
        (100.8, 102.5, 100.5, 102.2),
        *_flat(40, 102.0),
    ]
    bars = _bars(ohlc)
    score = score_session(
        _session([_enter(0, 2, "long", 99.0, target=102.0)]), bars, NOW
    )
    trade = score.trades[0]
    assert trade.exit_reason == "target"
    assert trade.r_multiple == pytest.approx(2.0)
    assert trade.mfe_r == pytest.approx(2.0)
    assert trade.exit_efficiency == pytest.approx(1.0)


def test_manual_exit_efficiency_and_post_exit_continuation() -> None:
    ohlc = [
        *_flat(3),
        (100, 103, 99.9, 102.9),  # bar 3: runs to 103
        (102.9, 102.95, 101.5, 102.0),  # bar 4: user exits at 102
        (102, 106, 101.9, 105.5),  # after exit: keeps going (+4 = 4R)
        *_flat(30, 105.0),
    ]
    actions = [_enter(0, 2, "long", 99.0), _exit(1, 4)]
    trade = score_session(_session(actions), _bars(ohlc), NOW).trades[0]
    assert trade.exit_reason == "manual"
    assert trade.r_multiple == pytest.approx(2.0)
    assert trade.mfe_r == pytest.approx(3.0)
    assert trade.exit_efficiency == pytest.approx(2 / 3, abs=1e-3)
    assert trade.post_exit_label == "continued"
    assert trade.post_exit_continued_r == pytest.approx(4.0)


def test_short_trade_mirrors_long() -> None:
    ohlc = [*_flat(3), (100, 100.2, 97.5, 97.8), *_flat(40, 97.8)]
    actions = [_enter(0, 2, "short", 101.0), _exit(1, 3)]
    trade = score_session(_session(actions), _bars(ohlc), NOW).trades[0]
    assert trade.r_multiple == pytest.approx(2.2)
    assert trade.mfe_r == pytest.approx(2.5)
    assert trade.mae_r == pytest.approx(-0.2)


def test_open_position_closes_at_session_end() -> None:
    ohlc = [*_flat(3), *_flat(20, 100.5)]
    trade = score_session(
        _session([_enter(0, 1, "long", 99.0)]), _bars(ohlc), NOW
    ).trades[0]
    assert trade.exit_reason == "session_end"
    assert trade.exit_price == pytest.approx(100.5)
    assert trade.post_exit_label is None


def test_client_price_mismatch_is_warned_but_bar_close_is_used() -> None:
    ohlc = [*_flat(3), *_flat(20, 100.5)]
    trade = score_session(
        _session([_enter(0, 1, "long", 99.0, price=100.3)]), _bars(ohlc), NOW
    ).trades[0]
    assert trade.entry_price == 100.0
    assert "entry_price_mismatch" in trade.warnings


def test_entry_location_and_luck_percentile_reward_buying_the_low() -> None:
    falling = [
        (100 - i * 0.1, 100 - i * 0.1 + 0.05, 100 - i * 0.1 - 0.1, 100 - i * 0.1)
        for i in range(60)
    ]
    low_close = falling[-1][3]
    rising = [
        (
            low_close + i * 0.1,
            low_close + i * 0.1 + 0.1,
            low_close + i * 0.1 - 0.05,
            low_close + i * 0.1,
        )
        for i in range(1, 120)
    ]
    bars = _bars([*falling, *rising])
    entry_index = 59
    entry = bars[entry_index].close
    actions = [
        _enter(0, entry_index, "long", entry - 0.5, price=entry),
        _exit(1, entry_index + 60),
    ]
    first = score_session(_session(actions), bars, NOW).trades[0]
    second = score_session(_session(actions), bars, NOW).trades[0]
    assert first.entry_location == pytest.approx(0.0, abs=0.05)
    assert first.luck_samples == 1000
    assert first.luck_percentile is not None
    assert first.luck_percentile > 80
    assert first.luck_percentile == second.luck_percentile  # deterministic seed


def test_second_entry_while_open_is_invalid() -> None:
    ohlc = [*_flat(30)]
    actions = [_enter(0, 1, "long", 99.0), _enter(1, 3, "short", 101.0)]
    score = score_session(_session(actions), _bars(ohlc), NOW)
    assert len(score.trades) == 1
    assert score.invalid_trades[0].reason == "position_already_open"


def test_derive_bias() -> None:
    assert derive_bias(TrendView.UP, Expectation.CONTINUATION) == "up"
    assert derive_bias(TrendView.UP, Expectation.REVERSAL) == "down"
    assert derive_bias(TrendView.DOWN, Expectation.REVERSAL) == "up"
    assert derive_bias(TrendView.RANGE, Expectation.REVERSAL) == "none"
    assert derive_bias(TrendView.DOWN, Expectation.RANGE) == "range"


def test_level_outcomes_use_atr_bands() -> None:
    atr = 2.0  # band 0.5, reaction 1.0
    held = _bars(
        [(100, 100.2, 99.5, 99.6), (99.6, 99.7, 96.3, 96.6), (96.6, 97.4, 96.5, 97.3)]
    )
    assert score_level(96.0, held, atr).outcome == "held"
    broken = _bars(
        [(100, 100.2, 99.5, 99.6), (99.6, 99.7, 96.3, 96.6), (96.6, 96.7, 95.0, 95.2)]
    )
    assert score_level(96.0, broken, atr).outcome == "broken"
    assert score_level(90.0, held, atr).outcome == "untouched"
    resistance = _bars([(100, 103.8, 99.9, 103.5), (103.5, 103.6, 102.8, 102.9)])
    outcome = score_level(104.0, resistance, atr)
    assert outcome.role == "resistance"
    assert outcome.outcome == "held"


def test_big_picture_direction_day_and_next_day() -> None:
    ohlc = [*_flat(3), (100, 100.5, 95.5, 96.0), *_flat(20, 101.0)]
    big = _big(TrendView.DOWN, Expectation.REVERSAL, levels=(96.0, 120.0))
    score = score_session(_session([], big), _bars(ohlc), NOW)
    assert score.big_picture is not None
    assert score.big_picture.bias == "up"
    assert score.big_picture.atr_price == pytest.approx(2.0)
    assert score.big_picture.day.correct is True  # 100 → 101
    assert score.big_picture.next_day.actual_move_atr == pytest.approx(1.5)
    assert score.big_picture.next_day.correct is True
    outcomes = [level.outcome for level in score.big_picture.levels]
    assert outcomes == ["held", "untouched"]
    assert score.big_picture.level_hit_rate == 1.0
    assert score.day_type is DayType.REBOUND


def test_aligned_with_bias() -> None:
    ohlc = [*_flat(40)]
    big = _big(TrendView.UP, Expectation.CONTINUATION)
    actions = [
        _enter(0, 1, "long", 99.0),
        _exit(1, 3),
        _enter(2, 5, "short", 101.0),
        _exit(3, 6),
    ]
    trades = score_session(_session(actions, big), _bars(ohlc), NOW).trades
    assert [trade.aligned_with_bias for trade in trades] == [True, False]
