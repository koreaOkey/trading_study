"""Finish score for swing sessions (docs/practice-replay.md §11.5).

Same building blocks as the scalp score (plan vs execution, scaling, entry
level reaction, luck), with three swing changes:

* big picture: the "expected" call is checked on the move from the D0 close
  to the close at the end of the holding period (ATR14 units);
* reference: the setup's mechanical rule (buy the D0 close, setup stop, setup
  exit) is simulated on the very same replay bars; the user's P&L in that
  rule's 1R minus the rule's R is the skill measure;
* luck: random starts among the first 10 sessions after D0, shown as luck
  only (stats average it from 30 sessions per setup).
"""

import random
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from fractal_journal.practice_engine import SimulationInput, SimulationResult, simulate
from fractal_journal.practice_models import (
    SETUP_META,
    BigPictureScore,
    DirectionCall,
    Fill,
    LuckScore,
    PlanSide,
    PracticeProblem,
    PracticeSession,
    PracticeSetup,
    ReferenceScore,
    ReplayBar,
    SessionScore,
    TodayView,
    resolution_seconds,
)
from fractal_journal.practice_scoring import (
    RANGE_DAY_ATR,
    execution_score,
    percentile_of,
    score_level,
    score_split,
    simulate_luck,
    total_r,
)
from fractal_journal.practice_swing import (
    LUCK_START_SESSIONS,
    orders_from,
    plan_exit_times,
    reference_intent,
    reference_plan,
    rule_exit_times,
    swing_hold_end,
    window_of,
)

BarRows = Sequence[Sequence[float | None]]


def _book_pnl(result: SimulationResult) -> float:
    """Price P&L for 1.0 planned unit (realized + open position at last close)."""
    book = result.book
    last = result.live.last_close
    open_pnl = (last - book.average) * book.position if last is not None else 0.0
    return book.realized + open_pnl


def run_reference(  # noqa: PLR0913
    problem: PracticeProblem,
    history: BarRows,
    bars: Sequence[ReplayBar],
    resolution: str,
    user: SimulationResult | None,
    locked_at: datetime,
) -> ReferenceScore | None:
    """The setup rule on the same bars. ``resolved`` is False while it is open."""
    detail = problem.swing
    if detail is None:
        return None
    meta = SETUP_META[detail.setup]
    d0 = [bar for bar in bars if window_of(problem, bar.time_s) == 0]
    if not d0:
        return ReferenceScore(
            setup=detail.setup,
            rule=meta.reference_rule,
            entry_price=None,
            exit_price=None,
            exit_time_s=None,
            exit_reason=None,
            r=None,
            r_unit=None,
            user_r_in_rule_units=None,
            diff_r=None,
            resolved=False,
        )
    entry_bar = d0[-1]
    bar_seconds = resolution_seconds(resolution)
    plan = reference_plan(problem, entry_bar.close, resolution, locked_at)
    exit_times: frozenset[int] = (
        rule_exit_times(problem, "sma5_above", history, bars, bar_seconds)
        if detail.setup is PracticeSetup.RSI2
        else frozenset[int]()
    )
    result = simulate(
        SimulationInput(
            plan,
            (reference_intent(entry_bar, locked_at),),
            bars,
            swing_hold_end(problem, plan.horizon_days),
            bar_seconds=bar_seconds,
            orders_from_s=orders_from(problem),
            exit_times=exit_times,
        ),
    )
    fills: tuple[Fill, ...] = result.live.fills
    closed = result.book.position == 0 and len(fills) >= 2  # noqa: PLR2004
    exit_fill = next(reversed(fills), None) if closed else None
    r_unit = plan.risk_unit
    rule_r = total_r(result)
    user_units = (
        round(_book_pnl(user) / r_unit, 4) if user is not None and r_unit else None
    )
    return ReferenceScore(
        setup=detail.setup,
        rule=meta.reference_rule,
        entry_price=entry_bar.close,
        exit_price=exit_fill.price if exit_fill else None,
        exit_time_s=exit_fill.time_s if exit_fill else None,
        exit_reason=exit_fill.source if exit_fill else "open",
        r=rule_r,
        r_unit=round(r_unit, 6) if r_unit else None,
        user_r_in_rule_units=user_units,
        diff_r=(
            round(user_units - rule_r, 4)
            if user_units is not None and rule_r is not None
            else None
        ),
        resolved=closed,
    )


def _big_picture(
    session: PracticeSession,
    held: Sequence[ReplayBar],
    atr_price: float,
    d0_close: float,
) -> BigPictureScore:
    plan = session.plan
    assert plan is not None  # noqa: S101 — caller checks
    last = held[-1].close if held else d0_close
    move = (last - d0_close) / atr_price if atr_price > 0 else None
    predicted: Literal["up", "down", "range"] = plan.today.value
    correct: bool | None = None
    if move is not None:
        if plan.today is TodayView.RANGE:
            correct = abs(move) < RANGE_DAY_ATR * 2
        elif plan.today is TodayView.UP:
            correct = move > 0
        else:
            correct = move < 0
    call = DirectionCall(
        predicted=predicted,
        actual_move_atr=None if move is None else round(move, 4),
        correct=correct,
    )
    return BigPictureScore(
        trend=plan.trend,
        today=plan.today,
        alignment=plan.alignment,
        atr_price=round(atr_price, 6),
        d0=call,
        followups=(),
        conclusion_days=plan.horizon_days,
        conclusion_held=correct,
    )


def score_swing(
    session: PracticeSession,
    bars: Sequence[ReplayBar],
    scored_at: datetime,
    resolution: str,
) -> SessionScore:
    plan = session.plan
    problem = session.problem
    if plan is None or problem.swing is None:
        message = "plan_not_locked"
        raise ValueError(message)
    warnings: list[str] = []
    bar_seconds = resolution_seconds(resolution)
    hold_end = swing_hold_end(problem, plan.horizon_days)
    exit_times = plan_exit_times(
        problem, plan, session.history_bars, bars, bar_seconds, warnings
    )
    actual = simulate(
        SimulationInput(
            plan,
            session.intents,
            bars,
            hold_end,
            bar_seconds=bar_seconds,
            intent_offset_s=max(
                0, resolution_seconds(plan.decision_resolution) - bar_seconds
            ),
            orders_from_s=orders_from(problem),
            exit_times=exit_times,
        ),
    )
    if not actual.live.hold_ended and actual.book.position != 0:
        warnings.append("hold_end_not_reached")
    plan_result = (
        simulate(
            SimulationInput(
                plan,
                (),
                bars,
                hold_end,
                bar_seconds=bar_seconds,
                orders_from_s=orders_from(problem),
                exit_times=exit_times,
            ),
        )
        if plan.side is not PlanSide.WATCH
        else None
    )
    plan_r = total_r(plan_result) if plan_result is not None else None
    held = [bar for bar in bars if bar.time_s <= hold_end]
    d0 = [bar for bar in held if window_of(problem, bar.time_s) == 0]
    tradable = [bar for bar in held if (window_of(problem, bar.time_s) or 0) >= 1]
    d0_close = d0[-1].close if d0 else (tradable[0].open if tradable else 0.0)
    atr_price = problem.swing.atr_ratio * d0_close
    luck: LuckScore | None = None
    if tradable:
        start = len(held) - len(tradable)
        limit = min(LUCK_START_SESSIONS, plan.horizon_days)
        count = sum(
            1 for bar in tradable if (window_of(problem, bar.time_s) or 0) <= limit
        )
        samples = simulate_luck(
            plan,
            held,
            count,
            random.Random(session.session_id),  # noqa: S311 — reproducible
            start_offset=start,
            bar_seconds=bar_seconds,
            exit_times=exit_times,
        )
        if samples:
            luck = LuckScore(
                samples=len(samples),
                plan_percentile=percentile_of(plan_r, samples),
                actual_percentile=percentile_of(total_r(actual), samples),
                random_mean_r=round(sum(samples) / len(samples), 4),
            )
    if plan.scoring_resolution and resolution != plan.scoring_resolution:
        warnings.append(f"scored_on_{resolution}_bars_stop_first")
    reference = run_reference(
        problem, session.history_bars, bars, resolution, actual, scored_at
    )
    if reference is not None and not reference.resolved:
        warnings.append("reference_rule_open")
    return SessionScore(
        scored_resolution=resolution,
        bar_count=len(bars),
        sessions_covered=len({window_of(problem, b.time_s) for b in bars} - {None}),
        big_picture=_big_picture(session, held, atr_price, d0_close),
        plan_side=plan.side,
        execution=execution_score(session, held, actual, plan_r),
        split=score_split(actual.live.fills, held, actual.live.r_unit),
        entry_levels=tuple(
            score_level(level.price, tradable, atr_price)
            for level in plan.entries
            if tradable and atr_price > 0
        ),
        luck=luck,
        live=actual.live,
        plan_live=plan_result.live if plan_result is not None else None,
        day_type=problem.day_type,
        reference=reference,
        warnings=tuple(warnings),
        scored_at_utc=scored_at,
    )
