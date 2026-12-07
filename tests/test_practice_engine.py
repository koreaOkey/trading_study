import pytest

from fractal_journal.practice_engine import (
    SimulationInput,
    hold_end_seconds,
    plan_r_unit,
    simulate,
)
from fractal_journal.practice_models import HoldLimit, PlanSide, ReplayBar
from practice_fixtures import (
    OPENS,
    WINDOWS,
    day_bars,
    flat,
    intent,
    last_bar_of_day,
    plan,
)

THREE_DAY_END = hold_end_seconds(WINDOWS, HoldLimit.THREE_DAYS)


def run(trade_plan, bars, intents=(), hold_end=THREE_DAY_END):  # noqa: ANN001, ANN201
    return simulate(SimulationInput(trade_plan, intents, bars, hold_end))


def test_scaled_limit_entries_fill_one_by_one() -> None:
    trade_plan = plan(entries=((100.0, 50.0), (98.0, 50.0)), stop=96.0)
    bars = day_bars(
        0,
        [
            (101, 101.2, 100.8, 101),  # above both limits
            (101, 101, 99.8, 100.2),  # touches 100 → E1
            (100.2, 100.3, 97.5, 98.4),  # touches 98 → E2
            *flat(5, 99.0),
        ],
    )
    live = run(trade_plan, bars).live
    entries = [f for f in live.fills if f.source == "plan_entry"]
    assert [(f.order_id, f.price, f.units) for f in entries] == [
        ("E1", 100.0, 0.5),
        ("E2", 98.0, 0.5),
    ]
    assert live.position_units == pytest.approx(1.0)
    assert live.average_price == pytest.approx(99.0)
    assert live.r_unit == pytest.approx(3.0)  # avg plan entry 99 - stop 96
    assert live.unrealized_r == pytest.approx(0.0)


def test_limit_gap_fills_at_better_open() -> None:
    trade_plan = plan(entries=((100.0, 100.0),), stop=95.0)
    bars = day_bars(0, [(102, 102, 101.5, 101.8), (99.0, 99.5, 98.8, 99.2)])
    fill = run(trade_plan, bars).live.fills[0]
    assert (fill.price, fill.gap) == (99.0, True)


def test_overnight_gap_through_stop_fills_at_next_open() -> None:
    trade_plan = plan(entries=((100.0, 100.0),), stop=99.0)
    bars = [
        *day_bars(0, [(100, 100.2, 99.8, 100.1), *flat(5, 100.0)]),
        *day_bars(1, [(97.0, 97.5, 96.5, 97.2), *flat(3, 97.0)]),
    ]
    live = run(trade_plan, bars).live
    stop_fill = next(f for f in live.fills if f.source == "stop")
    assert (stop_fill.price, stop_fill.gap, stop_fill.time_s) == (97.0, True, OPENS[1])
    assert live.realized_r == pytest.approx(-3.0)
    assert live.position_units == 0
    assert live.pending == ()


def test_stop_first_when_bar_touches_stop_and_target() -> None:
    trade_plan = plan(entries=((100.0, 100.0),), stop=99.0, targets=((102.0, 100.0),))
    bars = day_bars(0, [(100, 100.1, 99.9, 100), (100, 103, 98.5, 101)])
    live = run(trade_plan, bars).live
    assert [f.source for f in live.fills] == ["plan_entry", "stop"]
    assert live.realized_r == pytest.approx(-1.0)


def test_target_never_fills_in_the_entry_bar() -> None:
    trade_plan = plan(entries=((100.0, 100.0),), stop=98.0, targets=((101.0, 50.0),))
    bars = day_bars(
        0, [(100.5, 101.5, 99.5, 101), (101, 101.2, 100.8, 101), *flat(3, 101)]
    )
    live = run(trade_plan, bars).live
    target = next(f for f in live.fills if f.source == "target")
    assert target.time_s == OPENS[0] + 60
    assert target.units == pytest.approx(-0.5)
    assert live.position_units == pytest.approx(0.5)


def test_manual_partial_sell_and_stop_move_recorded() -> None:
    trade_plan = plan(entries=((100.0, 100.0),), stop=99.0)
    bars = day_bars(0, [(100, 100.1, 99.9, 100), *flat(3, 101), *flat(10, 100.5)])
    intents = (
        intent(0, bars[2], "sell", fraction=0.5),  # sell half at 101
        intent(1, bars[3], "move_stop", stop=100.0),  # tightened
        intent(2, bars[4], "move_stop", stop=98.0),  # widened
    )
    live = run(trade_plan, bars, intents).live
    manual = next(f for f in live.fills if f.source == "manual")
    assert (manual.price, manual.units) == (101.0, -0.5)
    assert [m.change for m in live.stop_moves] == ["tightened", "widened"]
    assert live.stop == 98.0
    assert live.realized_r == pytest.approx(0.5)
    assert live.unrealized_r == pytest.approx(0.25)


def test_cancelled_entry_never_fills() -> None:
    trade_plan = plan(entries=((100.0, 50.0), (98.0, 50.0)), stop=96.0)
    bars = day_bars(
        0, [(100, 100.1, 99.9, 100), (100, 100.1, 99.9, 100), (99, 99, 97, 97.5)]
    )
    live = run(trade_plan, bars, (intent(0, bars[1], "cancel", order_id="E2"),)).live
    assert [f.order_id for f in live.fills] == ["E1"]
    assert live.pending == ()


def test_hold_limit_closes_rest_at_last_bar() -> None:
    same_day = plan(entries=((100.0, 100.0),), stop=95.0, hold=HoldLimit.SAME_DAY)
    bars = [*day_bars(0, [(100, 100.1, 99.9, 100), *flat(3, 101)]), last_bar_of_day(0)]
    bars[-1] = ReplayBar(time_s=bars[-1].time_s, open=102, high=102, low=102, close=102)
    end = hold_end_seconds(WINDOWS, HoldLimit.SAME_DAY)
    live = run(same_day, [*bars, *day_bars(1, flat(3, 90))], hold_end=end).live
    assert live.hold_ended
    assert live.fills[-1].source == "hold_end"
    assert live.fills[-1].price == 102
    assert live.realized_r == pytest.approx(0.4)


def test_watch_plan_has_no_orders_and_r_from_manual_stop() -> None:
    watch = plan(side=PlanSide.WATCH)
    assert plan_r_unit(watch) is None
    bars = day_bars(0, [*flat(3, 100), *flat(3, 102)])
    intents = (
        intent(0, bars[1], "move_stop", stop=98.0),
        intent(1, bars[2], "buy", fraction=1.0),
    )
    live = run(watch, bars, intents).live
    assert live.r_unit == pytest.approx(2.0)
    assert live.unrealized_r == pytest.approx(1.0)
