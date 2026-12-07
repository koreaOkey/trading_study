"""Shared builders for practice v2 tests (KR: D0 2024-08-05, D1 08-06, D2 08-07)."""

from datetime import UTC, date, datetime

from fractal_journal.practice_bank import window_for
from fractal_journal.practice_models import (
    Alignment,
    DailySummary,
    DayType,
    HoldLimit,
    Intent,
    PlanLevel,
    PlanSide,
    PracticeProblem,
    PracticeSession,
    ReplayBar,
    SessionPhase,
    TodayView,
    TradePlan,
    TrendView,
)

DAYS = (date(2024, 8, 5), date(2024, 8, 6), date(2024, 8, 7))
WINDOWS = tuple(window_for("kr", day) for day in DAYS)
OPENS = tuple(int(w.open_utc.timestamp()) for w in WINDOWS)
NOW = datetime(2026, 12, 7, tzinfo=UTC)

OHLC = tuple[float, float, float, float]


def problem(next_moves: tuple[float, float] = (102.0, 103.0)) -> PracticeProblem:
    return PracticeProblem(
        problem_id="kr-005930-2024-08-05",
        market="kr",
        tv_symbol="KRX:005930",
        yahoo_symbol="005930.KS",
        day=DAYS[0],
        windows=WINDOWS,
        atr20_pct=2.0,
        range_atr=3.0,
        excursion_atr=2.0,
        day_type=DayType.REBOUND,
        daily_open=100.0,
        followups=tuple(
            DailySummary(day=d, open=c, high=c + 1, low=c - 1, close=c)
            for d, c in zip(DAYS[1:], next_moves, strict=True)
        ),
    )


def flat(n: int, price: float = 100.0) -> list[OHLC]:
    return [(price, price + 0.1, price - 0.1, price)] * n


def day_bars(day: int, ohlc: list[OHLC]) -> list[ReplayBar]:
    return [
        ReplayBar(time_s=OPENS[day] + 60 * i, open=o, high=h, low=lo, close=c)
        for i, (o, h, lo, c) in enumerate(ohlc)
    ]


def last_bar_of_day(day: int) -> ReplayBar:
    """The KR closing bar is stamped at 15:30 (= window close)."""
    close = int(WINDOWS[day].close_utc.timestamp())
    return ReplayBar(time_s=close, open=100, high=100.1, low=99.9, close=100)


def plan(  # noqa: PLR0913
    side: PlanSide = PlanSide.LONG,
    entries: tuple[tuple[float, float], ...] = ((100.0, 100.0),),
    stop: float | None = 99.0,
    targets: tuple[tuple[float, float], ...] = (),
    hold: HoldLimit = HoldLimit.THREE_DAYS,
    today: TodayView = TodayView.UP,
) -> TradePlan:
    watch = side is PlanSide.WATCH
    return TradePlan(
        trend=TrendView.UP,
        today=today,
        alignment=Alignment.ALIGNED,
        side=side,
        entries=()
        if watch
        else tuple(PlanLevel(price=p, weight=w) for p, w in entries),
        stop=None if watch else stop,
        targets=()
        if watch
        else tuple(PlanLevel(price=p, weight=w) for p, w in targets),
        hold=hold,
        tags=("지지 반등",),
        scenario="",
        replay_time_s=OPENS[0] - 1,
        locked_at_utc=NOW,
    )


def intent(  # noqa: PLR0913
    seq: int,
    bar: ReplayBar,
    kind: str,
    fraction: float | None = None,
    stop: float | None = None,
    order_id: str | None = None,
) -> Intent:
    return Intent(
        seq=seq,
        kind=kind,  # pyright: ignore[reportArgumentType]
        fraction=fraction,
        stop=stop,
        order_id=order_id,
        replay_time_s=bar.time_s,
        bar_time_s=bar.time_s,
        client_price=bar.close,
        recorded_at_utc=NOW,
    )


def session(
    trade_plan: TradePlan | None,
    intents: tuple[Intent, ...] = (),
    bars: list[ReplayBar] | None = None,
    session_id: str = "s1",
) -> PracticeSession:
    return PracticeSession(
        session_id=session_id,
        created_at_utc=NOW,
        phase=SessionPhase.TRADING,
        problem=problem(),
        plan=trade_plan,
        intents=intents,
        bars=tuple(
            (b.time_s, b.open, b.high, b.low, b.close, b.volume) for b in bars or []
        ),
    )
