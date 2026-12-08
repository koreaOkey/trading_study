"""Scoring for practice v2: big picture, plan vs execution, scaling, luck.

Prices come from the 1-minute bars TradingView replay revealed (D0..D2 regular
sessions, uploaded by the extension). Criteria: docs/practice-replay.md §5.
"""

import random
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from fractal_journal.practice_engine import (
    SimulationInput,
    SimulationResult,
    hold_end_seconds,
    simulate,
)
from fractal_journal.practice_models import (
    BigPictureScore,
    DirectionCall,
    ExecutionScore,
    Fill,
    LevelOutcome,
    LuckScore,
    PlanLevel,
    PlanSide,
    PracticeProblem,
    PracticeSession,
    ReplayBar,
    SessionScore,
    SessionWindow,
    SplitScore,
    TodayView,
    TradePlan,
    resolution_seconds,
)

LEVEL_TOUCH_ATR = 0.25
LEVEL_REACTION_ATR = 0.5
RANGE_DAY_ATR = 0.5
LUCK_SAMPLES = 1_000
MIN_LUCK_BARS = 3
FLOAT_EPSILON = 1e-12
MILLISECOND_EPOCH_FLOOR = 10_000_000_000
OHLC_FIELDS = 5

BarRow = tuple[int, float, float, float, float, float | None]
NO_EXITS: frozenset[int] = frozenset()


def _row_bar(row: Sequence[float | None]) -> ReplayBar | None:
    if len(row) < OHLC_FIELDS:
        return None
    values = [value for value in row[:OHLC_FIELDS] if value is not None]
    if len(values) < OHLC_FIELDS:
        return None
    time_raw, open_, high, low, close = values
    if min(open_, high, low, close) <= 0 or high < low:
        return None
    time_s = int(time_raw)
    if time_s > MILLISECOND_EPOCH_FLOOR:
        time_s //= 1000
    volume = row[OHLC_FIELDS] if len(row) > OHLC_FIELDS else None
    return ReplayBar(
        time_s=time_s,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=None if volume is None or volume < 0 else volume,
    )


def window_index(windows: Sequence[SessionWindow], time_s: int) -> int | None:
    for index, window in enumerate(windows):
        if window.open_utc.timestamp() <= time_s <= window.close_utc.timestamp():
            return index
    return None


def merge_bars(
    existing: Sequence[Sequence[float | None]],
    rows: Sequence[Sequence[float | None]],
    windows: Sequence[SessionWindow],
) -> tuple[ReplayBar, ...]:
    """Sort, de-duplicate (later rows win) and keep regular-session bars only.

    Extended-hours bars (US pre/post market) fall outside every window.
    """
    by_time: dict[int, ReplayBar] = {}
    for row in (*existing, *rows):
        bar = _row_bar(row)
        if bar is not None and window_index(windows, bar.time_s) is not None:
            by_time[bar.time_s] = bar
    return tuple(by_time[key] for key in sorted(by_time))


def to_rows(bars: Sequence[ReplayBar]) -> tuple[BarRow, ...]:
    return tuple((b.time_s, b.open, b.high, b.low, b.close, b.volume) for b in bars)


def _direction_call(today: TodayView, move_atr: float | None) -> DirectionCall:
    predicted: Literal["up", "down", "range"] = today.value
    if move_atr is None:
        return DirectionCall(predicted=predicted, actual_move_atr=None, correct=None)
    if today is TodayView.RANGE:
        correct = abs(move_atr) < RANGE_DAY_ATR
    elif today is TodayView.UP:
        correct = move_atr > 0
    else:
        correct = move_atr < 0
    return DirectionCall(
        predicted=predicted,
        actual_move_atr=round(move_atr, 4),
        correct=correct,
    )


def _touches(role: str, bar: ReplayBar, price: float, band: float) -> bool:
    return bar.low <= price + band if role == "support" else bar.high >= price - band


def _breaks(role: str, bar: ReplayBar, price: float, band: float) -> bool:
    return bar.close < price - band if role == "support" else bar.close > price + band


def _reacts(role: str, bar: ReplayBar, price: float, reaction: float) -> bool:
    return (
        bar.high >= price + reaction
        if role == "support"
        else bar.low <= price - reaction
    )


def score_level(price: float, bars: Sequence[ReplayBar], atr: float) -> LevelOutcome:
    """Support/resistance role comes from the level's side of the D0 open.

    Touch: a bar comes within 0.25 ATR. Held: after the touch bar, price moves
    0.5 ATR away in the reaction direction before any 1-minute close beyond
    the level by more than 0.25 ATR (broken).
    """
    role: Literal["support", "resistance"] = (
        "support" if price < bars[0].open else "resistance"
    )
    band = LEVEL_TOUCH_ATR * atr
    reaction = LEVEL_REACTION_ATR * atr
    touch_index = next(
        (i for i, bar in enumerate(bars) if _touches(role, bar, price, band)),
        None,
    )
    if touch_index is None:
        return LevelOutcome(price=price, role=role, outcome="untouched")
    touch_time = bars[touch_index].time_s
    for index in range(touch_index, len(bars)):
        bar = bars[index]
        if _breaks(role, bar, price, band):
            return LevelOutcome(
                price=price,
                role=role,
                outcome="broken",
                first_touch_time_s=touch_time,
            )
        if index > touch_index and _reacts(role, bar, price, reaction):
            return LevelOutcome(
                price=price,
                role=role,
                outcome="held",
                first_touch_time_s=touch_time,
            )
    return LevelOutcome(
        price=price,
        role=role,
        outcome="touched_unresolved",
        first_touch_time_s=touch_time,
    )


def score_big_picture(
    plan: TradePlan,
    d0_bars: Sequence[ReplayBar],
    problem: PracticeProblem,
) -> BigPictureScore:
    """D0 from TradingView bars; D1.. from the problem's Yahoo follow-ups.

    Every move is measured from the D0 open in ATR20 units, so the
    conclusion asks whether the predicted side still held at each close.
    """
    d0_open = d0_bars[0].open
    atr = problem.atr20_pct / 100.0 * d0_open
    d0 = _direction_call(plan.today, (d0_bars[-1].close - d0_open) / atr)
    followups = tuple(
        _direction_call(
            plan.today,
            (follow.close / problem.daily_open - 1.0) * 100.0 / problem.atr20_pct,
        )
        for follow in problem.followups
    )
    calls = [d0.correct, *(call.correct for call in followups)]
    held = None if None in calls else all(call is True for call in calls)
    return BigPictureScore(
        trend=plan.trend,
        today=plan.today,
        alignment=plan.alignment,
        atr_price=round(atr, 6),
        d0=d0,
        followups=followups,
        conclusion_days=len(calls),
        conclusion_held=held,
    )


def total_r(result: SimulationResult) -> float | None:
    live = result.live
    if live.r_unit is None or not live.fills:
        return None if live.r_unit is None else 0.0
    return round((live.realized_r or 0.0) + (live.unrealized_r or 0.0), 4)


def _entry_fills(fills: Sequence[Fill]) -> list[Fill]:
    entries: list[Fill] = []
    position = 0.0
    for fill in fills:
        if position == 0 or (position > 0) == (fill.units > 0):
            entries.append(fill)
        position += fill.units
        if abs(position) < FLOAT_EPSILON:
            position = 0.0
    return entries


def score_split(
    fills: Sequence[Fill],
    bars: Sequence[ReplayBar],
    r_unit: float | None,
) -> SplitScore | None:
    entries = _entry_fills(fills)
    if not entries:
        return None
    long = entries[0].units > 0
    sign = 1.0 if long else -1.0
    size = sum(abs(fill.units) for fill in entries)
    average = sum(fill.price * abs(fill.units) for fill in entries) / size
    span = [bar for bar in bars if entries[0].time_s <= bar.time_s <= fills[-1].time_s]
    location: float | None = None
    if span:
        high = max(bar.high for bar in span)
        low = min(bar.low for bar in span)
        if high > low:
            raw = (
                (average - low) / (high - low)
                if long
                else (high - average) / (high - low)
            )
            location = round(min(max(raw, 0.0), 1.0), 4)

    def improvement(reference: float) -> float | None:
        return round(sign * (reference - average) / r_unit, 4) if r_unit else None

    return SplitScore(
        entry_fills=len(entries),
        average_entry=round(average, 6),
        first_entry=entries[0].price,
        last_entry=entries[-1].price,
        location=location,
        improvement_vs_first_r=improvement(entries[0].price),
        improvement_vs_last_r=improvement(entries[-1].price),
    )


def _shift(levels: Sequence[PlanLevel], shift: float) -> tuple[PlanLevel, ...]:
    return tuple(
        PlanLevel(price=max(level.price + shift, 1e-9), weight=level.weight)
        for level in levels
    )


def simulate_luck(  # noqa: PLR0913
    plan: TradePlan,
    bars: Sequence[ReplayBar],
    d0_count: int,
    rng: random.Random,
    samples: int = LUCK_SAMPLES,
    *,
    start_offset: int = 0,
    bar_seconds: int = 60,
    exit_times: frozenset[int] = NO_EXITS,
) -> list[float]:
    """R of the same plan shape started at random bars.

    Scalp: a random D0 bar. Swing: a random bar among ``d0_count`` bars from
    ``start_offset`` (the first sessions after the setup day). Same level
    offsets from the start-bar open, weights, stop/target distances and hold
    deadline as the real plan; no manual intents.
    """
    if (
        plan.side is PlanSide.WATCH
        or (plan.stop is None and plan.risk_unit is None)
        or d0_count < MIN_LUCK_BARS
    ):
        return []
    reference = bars[start_offset].open
    results: list[float] = []
    for _ in range(samples):
        start = rng.randrange(0, d0_count)
        shift = bars[start + start_offset].open - reference
        # Same deadline as the real plan: ``bars`` is already clipped to the
        # plan's hold end (last bar of session D(horizon_days - 1)).
        end = len(bars) - 1
        shifted = plan.model_copy(
            update={
                "entries": _shift(plan.entries, shift),
                "targets": _shift(plan.targets, shift),
                "stop": None if plan.stop is None else plan.stop + shift,
            },
        )
        result = simulate(
            SimulationInput(
                plan=shifted,
                intents=(),
                bars=bars[: end + 1],
                hold_end_s=bars[end].time_s,
                start_index=start + start_offset,
                stop_when_flat=True,
                bar_seconds=bar_seconds,
                exit_times=exit_times,
            ),
        )
        results.append(total_r(result) or 0.0)
    return results


def percentile_of(value: float | None, samples: Sequence[float]) -> float | None:
    if value is None or not samples:
        return None
    below = sum(1 for sample in samples if sample < value - FLOAT_EPSILON)
    equal = sum(1 for sample in samples if abs(sample - value) <= FLOAT_EPSILON)
    return round((below + 0.5 * equal) / len(samples) * 100.0, 2)


def execution_score(
    session: PracticeSession,
    bars: Sequence[ReplayBar],
    actual: SimulationResult,
    plan_r: float | None,
) -> ExecutionScore:
    live = actual.live
    windows_held = {
        window_index(session.problem.windows, bars[i].time_s)
        for i, units in enumerate(actual.position_by_bar)
        if units != 0 and i < len(bars)
    }
    windows_held.discard(None)
    off_plan = sum(1 for fill in live.fills if fill.source == "manual")
    widened = sum(1 for move in live.stop_moves if move.change == "widened")
    tightened = sum(1 for move in live.stop_moves if move.change == "tightened")
    cancels = sum(1 for intent in session.intents if intent.kind == "cancel")
    moves = sum(1 for intent in session.intents if intent.kind == "move_order")
    limits = sum(
        1 for intent in session.intents if intent.kind in {"place_limit", "place_trigger"}
    )
    actual_r = total_r(actual)
    return ExecutionScore(
        actual_r=actual_r,
        plan_r=plan_r,
        diff_r=(
            round(actual_r - plan_r, 4)
            if actual_r is not None and plan_r is not None
            else None
        ),
        off_plan_fills=off_plan,
        stop_widened=widened,
        stop_tightened=tightened,
        cancels=cancels,
        hold_sessions=len(windows_held),
        overnight=len(windows_held) > 1,
        adherent=off_plan == 0
        and widened == 0
        and cancels == 0
        and moves == 0
        and limits == 0,
        traded=bool(live.fills),
        order_moves=moves,
        new_limits=limits,
    )


def score_session(
    session: PracticeSession,
    bars: Sequence[ReplayBar],
    scored_at: datetime,
    scored_resolution: str = "1",
) -> SessionScore:
    """Score on ``bars`` of ``scored_resolution`` (scalp: 1-minute bars).

    When the decision bars are coarser (5/15 minute), each intent acts at the
    close of the last 1-minute bar inside its decision bar, so manual fills
    keep the "close of the bar I clicked on" price while stops/targets are
    resolved minute by minute. Scoring on decision bars themselves (fallback)
    keeps the stop-first rule inside a bar.
    """
    plan = session.plan
    problem = session.problem
    if plan is None:
        message = "plan_not_locked"
        raise ValueError(message)
    d0_bars = [b for b in bars if window_index(problem.windows[:1], b.time_s) == 0]
    if not d0_bars:
        message = "no_d0_bars"
        raise ValueError(message)
    warnings: list[str] = []
    hold_end = hold_end_seconds(problem.windows, plan.horizon_days)
    bar_seconds = resolution_seconds(scored_resolution)
    offset = max(0, resolution_seconds(plan.decision_resolution) - bar_seconds)
    actual = simulate(
        SimulationInput(
            plan,
            session.intents,
            bars,
            hold_end,
            bar_seconds=bar_seconds,
            intent_offset_s=offset,
        ),
    )
    if not actual.live.hold_ended:
        warnings.append("hold_end_not_reached")
    plan_result = (
        simulate(SimulationInput(plan, (), bars, hold_end, bar_seconds=bar_seconds))
        if plan.side is not PlanSide.WATCH
        else None
    )
    plan_r = total_r(plan_result) if plan_result is not None else None
    atr = problem.atr20_pct / 100.0 * d0_bars[0].open
    held_bars = [b for b in bars if b.time_s <= hold_end]
    luck: LuckScore | None = None
    samples = simulate_luck(
        plan,
        held_bars,
        len(d0_bars),
        random.Random(session.session_id),  # noqa: S311 — reproducible sampling
    )
    actual_r = total_r(actual)
    if samples:
        luck = LuckScore(
            samples=len(samples),
            plan_percentile=percentile_of(plan_r, samples),
            actual_percentile=percentile_of(actual_r, samples),
            random_mean_r=round(sum(samples) / len(samples), 4),
        )
    if scored_resolution != "1":
        warnings.append(f"scored_on_{scored_resolution}_bars_stop_first")
    return SessionScore(
        scored_resolution=scored_resolution,
        bar_count=len(bars),
        sessions_covered=len(
            {window_index(problem.windows, b.time_s) for b in bars} - {None},
        ),
        big_picture=score_big_picture(plan, d0_bars, problem),
        plan_side=plan.side,
        execution=execution_score(session, held_bars, actual, plan_r),
        split=score_split(actual.live.fills, held_bars, actual.live.r_unit),
        entry_levels=tuple(
            score_level(level.price, held_bars, atr) for level in plan.entries
        ),
        luck=luck,
        live=actual.live,
        plan_live=plan_result.live if plan_result is not None else None,
        day_type=problem.day_type,
        warnings=tuple(warnings),
        scored_at_utc=scored_at,
    )
