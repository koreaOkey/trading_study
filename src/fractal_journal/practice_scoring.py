"""Deterministic scoring for replay trading practice sessions.

All prices come from the day's 1-minute bars that TradingView replay revealed
(uploaded at finish). Fills are re-derived here from those bars; the price the
extension showed at click time is kept only for a mismatch warning. Criteria
are documented in docs/practice-replay.md.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from fractal_journal.practice_models import (
    BigPicture,
    BigPictureScore,
    DirectionCall,
    Expectation,
    InvalidTrade,
    LevelOutcome,
    PracticeAction,
    PracticeProblem,
    PracticeSession,
    ReplayBar,
    SessionScore,
    TradeScore,
    TradeSide,
    TrendView,
)

Bias = Literal["up", "down", "range", "none"]
ExitReason = Literal["manual", "stop", "target", "session_end"]
PostExitLabel = Literal["continued", "reversed", "flat"]

LEVEL_TOUCH_ATR = 0.25
LEVEL_REACTION_ATR = 0.5
RANGE_DAY_ATR = 0.5
ENTRY_CONTEXT_BARS = 30
POST_EXIT_BARS = 30
POST_EXIT_FLAT_R = 0.25
LUCK_SAMPLES = 1_000
MIN_LUCK_BARS = 3
PRICE_MISMATCH_TOLERANCE = 1e-6
FLOAT_EPSILON = 1e-12
MILLISECOND_EPOCH_FLOOR = 10_000_000_000
OHLC_FIELDS = 5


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


def bars_from_rows(
    rows: Sequence[Sequence[float | None]],
    open_s: int,
    close_s: int,
) -> tuple[ReplayBar, ...]:
    """Sort, de-duplicate and clip uploaded rows to the regular session."""
    by_time: dict[int, ReplayBar] = {}
    for row in rows:
        bar = _row_bar(row)
        if bar is not None and open_s <= bar.time_s <= close_s:
            by_time[bar.time_s] = bar
    return tuple(by_time[key] for key in sorted(by_time))


def derive_bias(trend: TrendView, expectation: Expectation) -> Bias:
    if expectation is Expectation.RANGE:
        return "range"
    if trend is TrendView.RANGE:
        return "range" if expectation is Expectation.CONTINUATION else "none"
    same: Bias = "up" if trend is TrendView.UP else "down"
    opposite: Bias = "down" if trend is TrendView.UP else "up"
    return same if expectation is Expectation.CONTINUATION else opposite


def _direction_call(bias: Bias, move_atr: float | None) -> DirectionCall:
    if move_atr is None or bias == "none":
        return DirectionCall(predicted=bias, actual_move_atr=move_atr, correct=None)
    if bias == "range":
        correct = abs(move_atr) < RANGE_DAY_ATR
    elif bias == "up":
        correct = move_atr > 0
    else:
        correct = move_atr < 0
    return DirectionCall(
        predicted=bias,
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
    """Support/resistance role comes from the level's side of the day open.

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
    big_picture: BigPicture,
    bars: Sequence[ReplayBar],
    problem: PracticeProblem,
) -> BigPictureScore:
    bias = derive_bias(big_picture.trend, big_picture.expectation)
    day_open = bars[0].open
    atr = problem.atr20_pct / 100.0 * day_open
    day_move = (bars[-1].close - day_open) / atr
    next_move = (
        problem.next_close_vs_open_pct / problem.atr20_pct
        if problem.next_close_vs_open_pct is not None
        else None
    )
    levels = tuple(
        score_level(level.price, bars, atr) for level in big_picture.key_levels
    )
    resolved = [level for level in levels if level.outcome != "untouched"]
    hit_rate = (
        sum(1 for level in resolved if level.outcome == "held") / len(resolved)
        if resolved
        else None
    )
    return BigPictureScore(
        bias=bias,
        atr_price=round(atr, 6),
        day=_direction_call(bias, day_move),
        next_day=_direction_call(bias, next_move),
        levels=levels,
        level_hit_rate=None if hit_rate is None else round(hit_rate, 4),
    )


@dataclass(frozen=True, slots=True)
class TradePlan:
    entry_index: int
    side: TradeSide
    stop: float
    target: float | None


@dataclass(frozen=True, slots=True)
class TradeRun:
    exit_index: int
    exit_price: float
    reason: ExitReason


def run_trade(
    bars: Sequence[ReplayBar],
    plan: TradePlan,
    last_index: int,
    end_reason: ExitReason,
) -> TradeRun:
    """Walk bars after entry; stop/target fill at their own price.

    When one bar touches both, the stop is taken first. Without a hit the
    trade exits at the close of ``last_index`` with ``end_reason``.
    """
    for index in range(plan.entry_index + 1, last_index + 1):
        bar = bars[index]
        long = plan.side == "long"
        if (bar.low <= plan.stop) if long else (bar.high >= plan.stop):
            return TradeRun(index, plan.stop, "stop")
        if plan.target is not None and (
            (bar.high >= plan.target) if long else (bar.low <= plan.target)
        ):
            return TradeRun(index, plan.target, "target")
    return TradeRun(last_index, bars[last_index].close, end_reason)


def _signed(side: TradeSide, value: float) -> float:
    return value if side == "long" else -value


def _index_at_or_before(bars: Sequence[ReplayBar], time_s: int) -> int | None:
    found: int | None = None
    for index, bar in enumerate(bars):
        if bar.time_s > time_s:
            break
        found = index
    return found


@dataclass(frozen=True, slots=True)
class LuckSpec:
    side: TradeSide
    risk: float
    target_distance: float | None
    holding_bars: int
    samples: int = LUCK_SAMPLES


def simulate_luck(
    bars: Sequence[ReplayBar],
    spec: LuckSpec,
    rng: random.Random,
) -> list[float]:
    """R outcomes of random-time entries on the same day.

    Same side, same stop distance, same target distance (if any) and the same
    maximum holding time as the user's trade.
    """
    if len(bars) < MIN_LUCK_BARS or spec.risk <= 0:
        return []
    hold = max(1, spec.holding_bars)
    direction = 1.0 if spec.side == "long" else -1.0
    results: list[float] = []
    for _ in range(spec.samples):
        entry_index = rng.randrange(0, len(bars) - 1)
        entry = bars[entry_index].close
        plan = TradePlan(
            entry_index=entry_index,
            side=spec.side,
            stop=entry - direction * spec.risk,
            target=(
                None
                if spec.target_distance is None
                else entry + direction * spec.target_distance
            ),
        )
        last = min(entry_index + hold, len(bars) - 1)
        run = run_trade(bars, plan, last, "manual")
        results.append(_signed(spec.side, run.exit_price - entry) / spec.risk)
    return results


def _percentile(value: float, samples: Sequence[float]) -> float | None:
    if not samples:
        return None
    below = sum(1 for sample in samples if sample < value - FLOAT_EPSILON)
    equal = sum(1 for sample in samples if abs(sample - value) <= FLOAT_EPSILON)
    return round((below + 0.5 * equal) / len(samples) * 100.0, 2)


def _excursions(
    bars: Sequence[ReplayBar],
    plan: TradePlan,
    run: TradeRun,
    risk: float,
) -> tuple[float, float]:
    held = bars[plan.entry_index + 1 : run.exit_index + 1]
    if not held:
        return 0.0, 0.0
    entry = bars[plan.entry_index].close
    if plan.side == "long":
        favorable = max(bar.high for bar in held) - entry
        adverse = min(bar.low for bar in held) - entry
    else:
        favorable = entry - min(bar.low for bar in held)
        adverse = entry - max(bar.high for bar in held)
    mfe = max(favorable / risk, 0.0)
    mae = min(adverse / risk, 0.0)
    if run.reason == "stop":
        mae = max(mae, -1.0)
    if run.reason == "target":
        mfe = min(mfe, _signed(plan.side, run.exit_price - entry) / risk)
    return mfe, mae


def _entry_location(bars: Sequence[ReplayBar], plan: TradePlan) -> float | None:
    start = max(0, plan.entry_index - ENTRY_CONTEXT_BARS)
    window = bars[start : plan.entry_index + ENTRY_CONTEXT_BARS + 1]
    high = max(bar.high for bar in window)
    low = min(bar.low for bar in window)
    if high <= low:
        return None
    entry = bars[plan.entry_index].close
    location = (
        (entry - low) / (high - low)
        if plan.side == "long"
        else (high - entry) / (high - low)
    )
    return round(min(max(location, 0.0), 1.0), 4)


def _post_exit(
    bars: Sequence[ReplayBar],
    run: TradeRun,
    side: TradeSide,
    risk: float,
) -> tuple[float | None, float | None, PostExitLabel | None]:
    after = bars[run.exit_index + 1 : run.exit_index + 1 + POST_EXIT_BARS]
    if not after:
        return None, None, None
    up = max(max(bar.high for bar in after) - run.exit_price, 0.0) / risk
    down = max(run.exit_price - min(bar.low for bar in after), 0.0) / risk
    continued, reversed_ = (up, down) if side == "long" else (down, up)
    label: PostExitLabel
    if max(continued, reversed_) < POST_EXIT_FLAT_R:
        label = "flat"
    else:
        label = "continued" if continued > reversed_ else "reversed"
    return round(continued, 4), round(reversed_, 4), label


@dataclass(frozen=True, slots=True)
class PairedTrade:
    enter: PracticeAction
    exit: PracticeAction | None


def pair_actions(
    actions: Sequence[PracticeAction],
) -> tuple[list[PairedTrade], list[InvalidTrade]]:
    paired: list[PairedTrade] = []
    invalid: list[InvalidTrade] = []
    open_enter: PracticeAction | None = None
    for action in sorted(actions, key=lambda item: item.seq):
        if action.kind == "enter":
            if open_enter is not None:
                invalid.append(
                    InvalidTrade(action_seq=action.seq, reason="position_already_open"),
                )
                continue
            open_enter = action
        elif open_enter is not None:
            paired.append(PairedTrade(open_enter, action))
            open_enter = None
    if open_enter is not None:
        paired.append(PairedTrade(open_enter, None))
    return paired, invalid


def _plan_for(
    pair: PairedTrade,
    bars: Sequence[ReplayBar],
) -> TradePlan | str:
    enter = pair.enter
    if enter.side is None or enter.stop is None:
        return "missing_side_or_stop"
    entry_index = _index_at_or_before(bars, enter.bar_time_s)
    if entry_index is None:
        return "entry_bar_missing"
    entry = bars[entry_index].close
    if _signed(enter.side, entry - enter.stop) <= 0:
        return "stop_on_wrong_side"
    if enter.target is not None and _signed(enter.side, enter.target - entry) <= 0:
        return "target_on_wrong_side"
    return TradePlan(entry_index, enter.side, enter.stop, enter.target)


def _score_one(
    pair: PairedTrade,
    plan: TradePlan,
    bars: Sequence[ReplayBar],
    context: tuple[Bias, str, int],
) -> TradeScore:
    bias, seed, index = context
    enter = pair.enter
    entry_bar = bars[plan.entry_index]
    entry = entry_bar.close
    warnings: list[str] = []
    if entry_bar.time_s != enter.bar_time_s:
        warnings.append("entry_bar_not_exact")
    if abs(entry - enter.client_price) > PRICE_MISMATCH_TOLERANCE * max(entry, 1.0):
        warnings.append("entry_price_mismatch")
    if pair.exit is None:
        run = run_trade(bars, plan, len(bars) - 1, "session_end")
    else:
        exit_index = _index_at_or_before(bars, pair.exit.bar_time_s)
        last = max(exit_index or plan.entry_index, plan.entry_index)
        run = run_trade(bars, plan, last, "manual")
        if pair.exit.exit_reason in ("stop", "target") and (
            pair.exit.exit_reason != run.reason
        ):
            warnings.append("auto_exit_mismatch")
    risk = _signed(plan.side, entry - plan.stop)
    r_multiple = _signed(plan.side, run.exit_price - entry) / risk
    mfe, mae = _excursions(bars, plan, run, risk)
    continued, reversed_, label = _post_exit(bars, run, plan.side, risk)
    holding = run.exit_index - plan.entry_index
    spec = LuckSpec(
        side=plan.side,
        risk=risk,
        target_distance=None if plan.target is None else abs(plan.target - entry),
        holding_bars=holding,
    )
    samples = simulate_luck(bars, spec, random.Random(f"{seed}:{enter.seq}"))  # noqa: S311
    aligned = (
        (bias == "up") == (plan.side == "long") if bias in ("up", "down") else None
    )
    return TradeScore(
        index=index,
        side=plan.side,
        tags=enter.tags,
        entry_time_s=entry_bar.time_s,
        entry_price=entry,
        stop=plan.stop,
        target=plan.target,
        risk=round(risk, 6),
        exit_time_s=bars[run.exit_index].time_s,
        exit_price=run.exit_price,
        exit_reason=run.reason,
        r_multiple=round(r_multiple, 4),
        holding_bars=holding,
        mfe_r=round(mfe, 4),
        mae_r=round(mae, 4),
        entry_location=_entry_location(bars, plan),
        exit_efficiency=round(r_multiple / mfe, 4) if mfe > 0 else None,
        post_exit_continued_r=continued,
        post_exit_reversed_r=reversed_,
        post_exit_label=label,
        aligned_with_bias=aligned,
        luck_percentile=_percentile(r_multiple, samples),
        luck_samples=len(samples),
        warnings=tuple(warnings),
    )


def score_trades(
    actions: Sequence[PracticeAction],
    bars: Sequence[ReplayBar],
    bias: Bias,
    seed: str,
) -> tuple[tuple[TradeScore, ...], tuple[InvalidTrade, ...]]:
    paired, invalid = pair_actions(actions)
    scores: list[TradeScore] = []
    for pair in paired:
        plan = _plan_for(pair, bars)
        if isinstance(plan, str):
            invalid.append(InvalidTrade(action_seq=pair.enter.seq, reason=plan))
            continue
        scores.append(_score_one(pair, plan, bars, (bias, seed, len(scores))))
    return tuple(scores), tuple(invalid)


def score_session(
    session: PracticeSession,
    bars: Sequence[ReplayBar],
    scored_at: datetime,
) -> SessionScore:
    if not bars:
        message = "no_bars"
        raise ValueError(message)
    big_score = (
        score_big_picture(session.big_picture, bars, session.problem)
        if session.big_picture is not None
        else None
    )
    bias: Bias = big_score.bias if big_score is not None else "none"
    trades, invalid = score_trades(session.actions, bars, bias, session.session_id)
    return SessionScore(
        bar_count=len(bars),
        day_open=bars[0].open,
        day_close=bars[-1].close,
        big_picture=big_score,
        trades=trades,
        invalid_trades=invalid,
        total_r=round(sum(trade.r_multiple for trade in trades), 4),
        day_type=session.problem.day_type,
        scored_at_utc=scored_at,
    )
