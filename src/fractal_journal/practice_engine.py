"""Deterministic fill engine for practice v2 (scaled entries/exits, D0..D2).

Units: 1.0 = the planned full size (entry weights sum to 100 %). Positions are
signed (+ long, - short). The engine walks the revealed 1-minute bars once;
for every bar it applies, in order:

1. pending entry limits placed before this bar — touched → fill at the limit,
   or at the bar open when the open is already through it (gap: better price);
2. the position-wide stop — touched → whole position at the stop, or at the
   bar open when the open is already through it (gap: worse price, e.g. an
   overnight gap). A stop-out cancels every pending order;
3. targets (only against units held before this bar, so a limit fill and a
   target in the same bar never count as a free round trip) — touched → the
   target's units at the target, or at the open when gapped through;
4. the user's intents recorded on this bar (manual buy/sell at this bar's
   close, cancels, stop moves — order changes act from the next bar);
5. rule exits (swing: close below the 20/10-day MA, RSI(2) reference
   rule: close above the 5-day MA) close the position at this bar's close;
6. at the hold-limit bar (scalp: last bar of session D(horizon_days-1),
   swing: last bar of D(horizon_days)) the rest of the position is closed at
   that bar's close.

A bar that touches the stop and a target is resolved stop-first.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from fractal_journal.practice_models import (
    MAX_POSITION_UNITS,
    Fill,
    FillSource,
    Intent,
    LiveState,
    PendingOrder,
    PlanSide,
    ReplayBar,
    SessionWindow,
    StopMove,
    TradePlan,
)

EPSILON = 1e-9


def hold_end_seconds(windows: Sequence[SessionWindow], horizon_days: int) -> int:
    """Close of the last session the plan may hold: D(horizon_days - 1)."""
    window = windows[max(1, min(horizon_days, len(windows))) - 1]
    return int(window.close_utc.timestamp())


def plan_r_unit(plan: TradePlan) -> float | None:
    """Price distance of 1R: full plan filled at its limits, then stopped.

    Plans without a stop (swing RSI(2)) carry an explicit ``risk_unit``.
    """
    if plan.side is PlanSide.WATCH:
        return None
    if plan.risk_unit is not None:
        return plan.risk_unit
    if plan.stop is None or not plan.entries:
        return None
    average = sum(level.price * level.weight for level in plan.entries) / sum(
        level.weight for level in plan.entries
    )
    distance = abs(average - plan.stop)
    return distance if distance > 0 else None


@dataclass(slots=True)
class _Order:
    order_id: str
    kind: str  # "entry" | "target"
    price: float
    units: float  # signed
    weight: float
    active_from: int
    trigger: bool = False  # 조건부 (stop-entry): buy when the price rises to it


@dataclass(slots=True)
class _Book:
    position: float = 0.0
    average: float = 0.0
    realized: float = 0.0  # price x units
    stop: float | None = None
    fills: list[Fill] = field(default_factory=list[Fill])
    orders: list[_Order] = field(default_factory=list[_Order])
    stop_moves: list[StopMove] = field(default_factory=list[StopMove])
    watch_r_unit: float | None = None

    def trade(  # noqa: PLR0913 — fill record needs all fields
        self,
        time_s: int,
        price: float,
        units: float,
        source: FillSource,
        order_id: str | None = None,
        *,
        gap: bool = False,
    ) -> None:
        if abs(units) < EPSILON:
            return
        same_direction = self.position == 0 or (self.position > 0) == (units > 0)
        if same_direction:
            new_position = self.position + units
            self.average = (
                self.average * abs(self.position) + price * abs(units)
            ) / abs(new_position)
            self.position = new_position
        else:
            closing = min(abs(units), abs(self.position))
            sign = 1.0 if self.position > 0 else -1.0
            self.realized += (price - self.average) * closing * sign
            self.position += sign * -closing
            if abs(self.position) < EPSILON:
                self.position = 0.0
                self.average = 0.0
            units = -sign * closing
        if self.watch_r_unit is None and self.stop is not None and same_direction:
            distance = abs(price - self.stop)
            self.watch_r_unit = distance if distance > 0 else None
        self.fills.append(
            Fill(
                time_s=time_s,
                price=price,
                units=round(units, 6),
                source=source,
                order_id=order_id,
                gap=gap,
            ),
        )


def _limit_fill(
    bar: ReplayBar,
    price: float,
    buy: bool,
) -> tuple[float, bool] | None:
    """Limit order (entry/target): fill at the limit, or the open if gapped."""
    if buy:
        if bar.open <= price:
            return bar.open, bar.open < price
        if bar.low <= price:
            return price, False
        return None
    if bar.open >= price:
        return bar.open, bar.open > price
    if bar.high >= price:
        return price, False
    return None


def _order_fill(bar: ReplayBar, order: _Order) -> tuple[float, bool] | None:
    """Limit: buy at or below. 조건부: buy at or above (a stop order), so it
    fills at the trigger, or at the open when the bar gapped through it."""
    if order.trigger:
        return _stop_fill(bar, order.price, long=order.units < 0)
    return _limit_fill(bar, order.price, order.units > 0)


def _stop_fill(bar: ReplayBar, stop: float, long: bool) -> tuple[float, bool] | None:
    if long:
        if bar.open <= stop:
            return bar.open, bar.open < stop
        if bar.low <= stop:
            return stop, False
        return None
    if bar.open >= stop:
        return bar.open, bar.open > stop
    if bar.high >= stop:
        return stop, False
    return None


def _plan_orders(plan: TradePlan) -> list[_Order]:
    if plan.side is PlanSide.WATCH:
        return []
    sign = 1.0 if plan.side is PlanSide.LONG else -1.0
    orders = [
        _Order(
            f"E{i + 1}",
            "entry",
            level.price,
            sign * level.weight / 100,
            level.weight,
            0,
        )
        for i, level in enumerate(plan.entries)
    ]
    orders.extend(
        _Order(
            f"T{i + 1}",
            "target",
            level.price,
            -sign * level.weight / 100,
            level.weight,
            0,
        )
        for i, level in enumerate(plan.targets)
    )
    return orders


def _index_at_or_before(bars: Sequence[ReplayBar], time_s: int) -> int | None:
    found: int | None = None
    for index, bar in enumerate(bars):
        if bar.time_s > time_s:
            break
        found = index
    return found


@dataclass(frozen=True, slots=True)
class SimulationInput:
    plan: TradePlan
    intents: Sequence[Intent]
    bars: Sequence[ReplayBar]
    hold_end_s: int
    start_index: int = 0
    # Luck sampling: stop once flat with no pending entry (nothing can change).
    stop_when_flat: bool = False
    # Seconds per simulated bar (1-minute scoring bars or live decision bars).
    bar_seconds: int = 60
    # Intents carry the decision bar's start time; when simulating on finer
    # bars, an intent acts at the close of the decision bar's last fine bar
    # (offset = decision seconds - bar seconds; 0 when the sizes match).
    intent_offset_s: int = 0
    # Plan orders act only on bars after this time (swing: D0 is the setup
    # day already on screen when the plan is locked; manual intents on the D0
    # bar still fill at its close).
    orders_from_s: int | None = None
    # Bar times where a rule exit fires (close-based, computed by the caller).
    exit_times: frozenset[int] = frozenset()


@dataclass(slots=True)
class SimulationResult:
    book: _Book
    live: LiveState
    position_by_bar: list[float]


def _process_orders(book: _Book, bar: ReplayBar, index: int) -> None:
    held_before = book.position
    # 1. entry limits
    for order in list(book.orders):
        if order.kind != "entry" or order.active_from > index:
            continue
        hit = _order_fill(bar, order)
        if hit is not None:
            units = order.units
            manual_limit = order.order_id.startswith(("L", "C"))
            if manual_limit:  # user limit lines respect the position cap
                same = book.position == 0 or (book.position > 0) == (units > 0)
                room = MAX_POSITION_UNITS - abs(book.position) if same else abs(units)
                units = max(min(units, room), -room)
            book.trade(
                bar.time_s,
                hit[0],
                units,
                "trigger" if order.trigger else "limit" if manual_limit else "plan_entry",
                order.order_id,
                gap=hit[1],
            )
            book.orders.remove(order)
    # 2. stop on the whole position
    if book.position != 0 and book.stop is not None:
        hit = _stop_fill(bar, book.stop, book.position > 0)
        if hit is not None:
            book.trade(bar.time_s, hit[0], -book.position, "stop", gap=hit[1])
            book.orders.clear()
            return
    # 3. targets against units held before this bar
    available = abs(held_before) if book.position * held_before > 0 else 0.0
    for order in list(book.orders):
        if order.kind != "target" or order.active_from > index or available <= EPSILON:
            continue
        if book.position == 0 or (order.units > 0) == (book.position > 0):
            continue
        hit = _order_fill(bar, order)
        if hit is None:
            continue
        units = min(abs(order.units), abs(book.position), available)
        book.trade(
            bar.time_s,
            hit[0],
            units if order.units > 0 else -units,
            "trigger" if order.trigger else "target",
            order.order_id,
            gap=hit[1],
        )
        available -= units
        book.orders.remove(order)


def _apply_intent(
    book: _Book,
    intent: Intent,
    bar: ReplayBar,
    plan_side: PlanSide,
    index: int = 0,
) -> None:
    if intent.kind in ("buy", "sell") and intent.fraction is not None:
        units = intent.fraction if intent.kind == "buy" else -intent.fraction
        if book.position != 0 and (book.position > 0) != (units > 0):
            units = (
                max(units, -book.position) if units < 0 else min(units, -book.position)
            )
        else:
            room = MAX_POSITION_UNITS - abs(book.position)
            units = max(min(units, room), -room)
        book.trade(bar.time_s, bar.close, units, "manual")
    elif intent.kind == "cancel" and intent.order_id is not None:
        book.orders = [o for o in book.orders if o.order_id != intent.order_id]
    elif intent.kind == "move_order" and intent.order_id and intent.price is not None:
        for order in book.orders:
            if order.order_id == intent.order_id:
                order.price = intent.price
                order.active_from = index + 1
    elif (
        intent.kind in {"place_limit", "place_trigger"}
        and intent.price is not None
        and intent.fraction is not None
        and intent.side is not None
    ):
        units = intent.fraction if intent.side == "buy" else -intent.fraction
        # Same direction as the position (or the plan when flat) adds; the
        # other direction is an exit limit that only reduces what is held.
        held = book.position
        plan_sign = (
            1.0
            if plan_side is PlanSide.LONG
            else -1.0
            if plan_side is PlanSide.SHORT
            else (1.0 if units > 0 else -1.0)
        )
        sign = (1.0 if held > 0 else -1.0) if held != 0 else plan_sign
        kind = "entry" if (units > 0) == (sign > 0) else "target"
        trigger = intent.kind == "place_trigger"
        book.orders.append(
            _Order(
                f"{'C' if trigger else 'L'}{intent.seq}",
                kind,
                intent.price,
                units,
                round(intent.fraction * 100, 4),
                index + 1,
                trigger=trigger,
            ),
        )
    elif intent.kind == "move_stop" and intent.stop is not None:
        old = book.stop
        direction = (
            (1.0 if book.position > 0 else -1.0)
            if book.position != 0
            else (
                1.0
                if plan_side is PlanSide.LONG
                else -1.0
                if plan_side is PlanSide.SHORT
                else 0.0
            )
        )
        if old is None or direction == 0:
            change = "set"
        else:
            change = "widened" if (old - intent.stop) * direction > 0 else "tightened"
        book.stop = intent.stop
        book.stop_moves.append(
            StopMove(time_s=bar.time_s, old=old, new=intent.stop, change=change),
        )


def _intents_by_bar(
    data: SimulationInput, bars: Sequence[ReplayBar]
) -> tuple[dict[int, list[Intent]], list[Intent]]:
    by_index: dict[int, list[Intent]] = {}
    preopen: list[Intent] = []
    for intent in sorted(data.intents, key=lambda item: item.seq):
        if intent.preopen:
            preopen.append(intent)
            continue
        index = _index_at_or_before(bars, intent.bar_time_s + data.intent_offset_s)
        if index is not None:
            by_index.setdefault(index, []).append(intent)
    return by_index, preopen


def _preopen_bar(intent: Intent) -> ReplayBar:
    p = intent.client_price
    return ReplayBar(
        time_s=intent.bar_time_s, open=p, high=p, low=p, close=p, volume=0.0
    )


def simulate(data: SimulationInput) -> SimulationResult:  # noqa: C901
    plan = data.plan
    bars = [bar for bar in data.bars if bar.time_s <= data.hold_end_s]
    book = _Book(stop=plan.stop, orders=_plan_orders(plan))
    active_from = data.start_index
    if data.orders_from_s is not None:
        active_from = max(
            active_from,
            next(
                (i for i, bar in enumerate(bars) if bar.time_s > data.orders_from_s),
                len(bars),
            ),
        )
    for order in book.orders:
        order.active_from = active_from
    intents_by_index, preopen = _intents_by_bar(data, bars)
    position_by_bar: list[float] = []
    if preopen and data.start_index >= len(bars):
        # Nothing revealed yet: show the orders as they will stand at the first bar.
        for intent in preopen:
            bar = _preopen_bar(intent)
            _apply_intent(book, intent, bar, plan.side, active_from - 1)
    for index in range(data.start_index, len(bars)):
        bar = bars[index]
        # Pre-open order changes act from the first bar (orders only, no fills).
        for intent in preopen if index == data.start_index else ():
            _apply_intent(book, intent, bar, plan.side, max(index, active_from) - 1)
        _process_orders(book, bar, index)
        for intent in intents_by_index.get(index, []):
            _apply_intent(book, intent, bar, plan.side, index)
        if bar.time_s in data.exit_times and book.position != 0:
            book.trade(bar.time_s, bar.close, -book.position, "rule_exit")
            book.orders.clear()
        position_by_bar.append(book.position)
        if (
            data.stop_when_flat
            and book.position == 0
            and not any(o.kind == "entry" for o in book.orders)
        ):
            break
    # KR's last 1-minute bar is stamped at the close (15:30), US's one bar
    # before it (15:59); either counts as the hold-limit bar.
    hold_ended = bool(bars) and bars[-1].time_s >= data.hold_end_s - data.bar_seconds
    if hold_ended and book.position != 0:
        book.trade(bars[-1].time_s, bars[-1].close, -book.position, "hold_end")
        book.orders.clear()
        if position_by_bar:
            position_by_bar[-1] = 0.0
    return SimulationResult(
        book=book,
        live=_live(book, plan, bars, data, hold_ended=hold_ended),
        position_by_bar=position_by_bar,
    )


def _live(
    book: _Book,
    plan: TradePlan,
    bars: Sequence[ReplayBar],
    data: SimulationInput,
    *,
    hold_ended: bool,
) -> LiveState:
    r_unit = plan_r_unit(plan) if plan.side is not PlanSide.WATCH else book.watch_r_unit
    last = bars[-1] if bars else None
    unrealized = (
        (last.close - book.average) * book.position
        if last is not None and book.position
        else 0.0
    )
    traded = bool(book.fills)
    return LiveState(
        bar_count=len(bars),
        last_bar_time_s=last.time_s if last else None,
        last_close=last.close if last else None,
        position_units=round(book.position, 6),
        average_price=round(book.average, 6) if book.position else None,
        stop=book.stop,
        pending=tuple(
            PendingOrder(
                order_id=o.order_id,
                kind="entry" if o.kind == "entry" else "target",
                price=o.price,
                units=round(o.units, 6),
                weight=o.weight,
                trigger=o.trigger,
            )
            for o in book.orders
        ),
        fills=tuple(book.fills),
        stop_moves=tuple(book.stop_moves),
        r_unit=r_unit,
        realized_r=round(book.realized / r_unit, 4) if r_unit and traded else None,
        unrealized_r=round(unrealized / r_unit, 4)
        if r_unit and book.position
        else None,
        hold_end_s=data.hold_end_s,
        hold_ended=hold_ended,
    )
