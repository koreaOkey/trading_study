"""Data models for replay trading practice v2 (plan → scaled fills, D0..D2).

Practice sessions are stored apart from captures.jsonl (see practice_store) and
carry ``evidence_origin = "practice_replay"`` so they can never be mistaken for
live-forward journal decisions by trading-ta-knowledge's bridge_journal.
v1 session files (``practice_session.v1``) stay on disk untouched and are only
counted/listed as legacy records.
"""

from datetime import date, datetime
from enum import StrEnum
from typing import ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

PRACTICE_EVIDENCE_ORIGIN = "practice_replay"
PRACTICE_SCHEMA_VERSION = "practice_session.v2"
LEGACY_SCHEMA_V1 = "practice_session.v1"
PRACTICE_SCORE_VERSION = "practice_score.v2"
BANK_SCHEMA_VERSION = "practice_bank.v2"

# Defaults chosen on the user's behalf (12/7); kept as constants so they can be
# flipped before deployment without touching the engine.
LIMIT_ENTRIES_AUTO_FILL = True
ALLOW_PARTIAL_EXIT = True
ALLOW_WATCH_PLAN = True
WEIGHT_TOLERANCE = 0.5
MAX_POSITION_UNITS = 2.0

Market = Literal["kr", "us"]
MarketChoice = Literal["any", "kr", "us"]


class DayType(StrEnum):
    """Statistics-only label from the daily candle (hidden until finish)."""

    TREND_UP = "trend_up"
    TREND_DOWN = "trend_down"
    REBOUND = "rebound"
    FADE = "fade"
    RANGE = "range"


class TrendView(StrEnum):
    UP = "up"
    DOWN = "down"
    RANGE = "range"


class TodayView(StrEnum):
    """Prediction for D0 close vs D0 open (not 'reversal of the trend')."""

    UP = "up"
    DOWN = "down"
    RANGE = "range"


class PlanSide(StrEnum):
    LONG = "long"
    SHORT = "short"
    WATCH = "watch"


class PracticeStyle(StrEnum):
    SCALP = "scalp"
    SWING = "swing"


def resolution_seconds(resolution: str) -> int:
    """TradingView resolution → seconds (minutes as digits, D/W suffixes)."""
    value = resolution.strip().upper()
    if value.isdigit():
        return int(value) * 60
    amount = int(value[:-1]) if value[:-1].isdigit() else 1
    unit = value[-1:] if value else "D"
    return amount * (7 * 86_400 if unit == "W" else 86_400)


class StylePreset(BaseModel):
    """Per-style settings (12/7 user decision); only enabled styles are issued."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    style: PracticeStyle
    label: str
    enabled: bool
    # bars the user trades on (first = default); fills are still scored on
    # ``scoring_resolution`` bars whenever the replay revealed them.
    decision_resolutions: tuple[str, ...]
    # bars for the big-picture step (first = default)
    context_resolutions: tuple[str, ...]
    scoring_resolution: str
    horizons: tuple[int, ...]  # evaluation lengths offered, in trading days
    default_horizon: int
    note: str = ""


STYLE_PRESETS: dict[PracticeStyle, StylePreset] = {
    PracticeStyle.SCALP: StylePreset(
        style=PracticeStyle.SCALP,
        label="단타",
        enabled=True,
        decision_resolutions=("1", "5", "15"),
        context_resolutions=("240", "60"),
        scoring_resolution="1",
        horizons=(1, 3),
        default_horizon=3,
    ),
    PracticeStyle.SWING: StylePreset(
        style=PracticeStyle.SWING,
        label="스윙",
        enabled=False,
        decision_resolutions=("60", "240", "D"),
        # Placeholders until the user decides (swing practice survey pending):
        context_resolutions=("D", "W"),
        scoring_resolution="60",
        horizons=(5, 10, 20),
        default_horizon=10,
        note="준비 중 — 평가 기간 미정, 60분 리플레이는 2020-03까지 확인",
    ),
}


class Alignment(StrEnum):
    ALIGNED = "aligned"
    COUNTER = "counter"
    NA = "na"


class SessionPhase(StrEnum):
    ISSUED = "issued"
    TRADING = "trading"
    FINISHED = "finished"


class SessionWindow(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    day: date
    open_utc: datetime
    close_utc: datetime


class DailySummary(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    day: date
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)


class PracticeProblem(BaseModel):
    """One bank entry: D0 = big intraday move vs ATR20, plus D1·D2 windows."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    problem_id: str = Field(min_length=1, max_length=80)
    market: Market
    kind: Literal["stock", "etf"] = "stock"
    tv_symbol: str = Field(min_length=1, max_length=48)
    yahoo_symbol: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=80)
    day: date
    style: PracticeStyle = PracticeStyle.SCALP
    # Regular-session windows D0..D(n-1); n = the style's longest horizon.
    windows: tuple[SessionWindow, ...] = Field(min_length=1, max_length=260)
    # Hidden (server-only) daily context; Yahoo prices used only as ratios.
    atr20_pct: float = Field(gt=0)
    range_atr: float = Field(ge=0)
    excursion_atr: float = Field(ge=0)
    day_type: DayType
    daily_open: float = Field(gt=0)
    followups: tuple[DailySummary, ...] = Field(default=(), max_length=259)


class PublicProblem(BaseModel):
    """What the extension may see before the session is finished."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    problem_id: str
    market: Market
    kind: Literal["stock", "etf"]
    style: PracticeStyle
    tv_symbol: str
    name: str
    day: date
    windows: tuple[SessionWindow, ...]
    replay_start_ms: int


class ReplayBar(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    time_s: int = Field(ge=0)
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float | None = Field(default=None, ge=0)


class ReplaySnapshot(BaseModel):
    """Replay cursor as read by the extension when the user acted."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    replay_time_s: int = Field(ge=0)
    resolution: str = Field(default="", max_length=16)
    bar: ReplayBar | None = None


class PlanLevel(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    price: float = Field(gt=0)
    weight: float = Field(gt=0, le=100)


def alignment_of(trend: TrendView, today: TodayView) -> Alignment:
    if trend is TrendView.RANGE or today is TodayView.RANGE:
        return Alignment.NA
    same = (trend is TrendView.UP) == (today is TodayView.UP)
    return Alignment.ALIGNED if same else Alignment.COUNTER


class PlanCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    trend: TrendView
    today: TodayView
    side: PlanSide
    entries: tuple[PlanLevel, ...] = Field(default=(), max_length=3)
    stop: float | None = Field(default=None, gt=0)
    targets: tuple[PlanLevel, ...] = Field(default=(), max_length=2)
    horizon_days: int | None = Field(default=None, ge=1, le=260)
    decision_resolution: str | None = Field(default=None, max_length=8)
    context_resolution: str | None = Field(default=None, max_length=8)
    tags: tuple[str, ...] = Field(default=(), max_length=12)
    scenario: str = Field(default="", max_length=300)
    replay: ReplaySnapshot

    @model_validator(mode="after")
    def _check_plan(self) -> Self:
        if self.side is PlanSide.WATCH:
            if self.entries or self.targets or self.stop is not None:
                message = "watch_plan_has_orders"
                raise ValueError(message)
            return self
        if not self.entries or self.stop is None:
            message = "entries_and_stop_required"
            raise ValueError(message)
        if abs(sum(level.weight for level in self.entries) - 100) > WEIGHT_TOLERANCE:
            message = "entry_weights_must_sum_100"
            raise ValueError(message)
        if sum(level.weight for level in self.targets) > 100 + WEIGHT_TOLERANCE:
            message = "target_weights_over_100"
            raise ValueError(message)
        sign = 1.0 if self.side is PlanSide.LONG else -1.0
        if any((level.price - self.stop) * sign <= 0 for level in self.entries):
            message = "stop_on_wrong_side"
            raise ValueError(message)
        worst_entry = (
            max(level.price for level in self.entries)
            if sign > 0
            else min(level.price for level in self.entries)
        )
        if any((level.price - worst_entry) * sign <= 0 for level in self.targets):
            message = "target_on_wrong_side"
            raise ValueError(message)
        return self


class TradePlan(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    trend: TrendView
    today: TodayView
    alignment: Alignment
    side: PlanSide
    entries: tuple[PlanLevel, ...]
    stop: float | None
    targets: tuple[PlanLevel, ...]
    style: PracticeStyle = PracticeStyle.SCALP
    horizon_days: int = Field(ge=1)
    decision_resolution: str = "1"
    context_resolution: str = "240"
    tags: tuple[str, ...]
    scenario: str
    replay_time_s: int
    locked_at_utc: datetime


IntentKind = Literal["buy", "sell", "cancel", "move_stop"]


class IntentCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    kind: IntentKind
    # Units of the planned full size: 1.0 = 100 %.
    fraction: float | None = Field(default=None, gt=0, le=MAX_POSITION_UNITS)
    order_id: str | None = Field(default=None, max_length=16)
    stop: float | None = Field(default=None, gt=0)
    tags: tuple[str, ...] = Field(default=(), max_length=12)
    note: str = Field(default="", max_length=300)
    replay: ReplaySnapshot


class Intent(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    seq: int = Field(ge=0)
    kind: IntentKind
    fraction: float | None = None
    order_id: str | None = None
    stop: float | None = None
    tags: tuple[str, ...] = ()
    note: str = ""
    replay_time_s: int
    bar_time_s: int
    client_price: float
    recorded_at_utc: datetime


class BarsUpload(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    # "1" (scoring bars) or the plan's decision resolution (live-only bars)
    resolution: str = Field(default="1", max_length=8)
    # [time_s, open, high, low, close, volume|None] 1-minute bars revealed by
    # TradingView replay (D0..D2 regular sessions; others are dropped).
    bars: tuple[tuple[float, float, float, float, float, float | None], ...] = Field(
        min_length=0,
        max_length=5_000,
    )


class IntegrityEventCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    code: Literal[
        "time_jump_forward",
        "time_went_backwards",
        "advanced_before_lock",
        "symbol_changed",
        "replay_stopped",
    ]
    detail: str = Field(default="", max_length=200)
    replay_time_s: int | None = Field(default=None, ge=0)


class IntegrityEvent(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    code: str
    detail: str = ""
    source: Literal["client", "server"]
    replay_time_s: int | None = None
    recorded_at_utc: datetime


# ── simulation view ────────────────────────────────────────────────────
FillSource = Literal["plan_entry", "target", "stop", "manual", "hold_end"]


class Fill(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    time_s: int
    price: float
    units: float  # signed: + buy, - sell
    source: FillSource
    order_id: str | None = None
    gap: bool = False


class PendingOrder(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    order_id: str
    kind: Literal["entry", "target"]
    price: float
    units: float  # signed
    weight: float


class StopMove(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    time_s: int
    old: float | None
    new: float
    change: Literal["widened", "tightened", "set"]


class LiveState(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    bar_count: int
    last_bar_time_s: int | None
    last_close: float | None
    position_units: float
    average_price: float | None
    stop: float | None
    pending: tuple[PendingOrder, ...]
    fills: tuple[Fill, ...]
    stop_moves: tuple[StopMove, ...]
    r_unit: float | None
    realized_r: float | None
    unrealized_r: float | None
    hold_end_s: int
    hold_ended: bool


# ── scores ─────────────────────────────────────────────────────────────
class LevelOutcome(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    price: float
    role: Literal["support", "resistance"]
    outcome: Literal["untouched", "held", "broken", "touched_unresolved"]
    first_touch_time_s: int | None = None


class DirectionCall(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    predicted: Literal["up", "down", "range"]
    actual_move_atr: float | None
    correct: bool | None


class BigPictureScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    trend: TrendView
    today: TodayView
    alignment: Alignment
    atr_price: float
    d0: DirectionCall
    # D1.. calls from the problem's daily follow-ups (scalp: D1, D2)
    followups: tuple[DirectionCall, ...]
    # Did D0..D(n) all keep the predicted direction? (scalp: 3-day conclusion)
    conclusion_days: int
    conclusion_held: bool | None


class SplitScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    entry_fills: int
    average_entry: float
    first_entry: float
    last_entry: float
    location: float | None  # 0 = bought the holding-span low (long)
    improvement_vs_first_r: float | None
    improvement_vs_last_r: float | None


class ExecutionScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    actual_r: float | None
    plan_r: float | None
    diff_r: float | None
    off_plan_fills: int
    stop_widened: int
    stop_tightened: int
    cancels: int
    hold_sessions: int
    overnight: bool
    adherent: bool
    traded: bool


class LuckScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    samples: int
    plan_percentile: float | None
    actual_percentile: float | None
    random_mean_r: float | None


class SessionScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    score_version: str = PRACTICE_SCORE_VERSION
    scored_resolution: str = "1"
    bar_count: int
    sessions_covered: int
    big_picture: BigPictureScore
    plan_side: PlanSide
    execution: ExecutionScore
    split: SplitScore | None
    entry_levels: tuple[LevelOutcome, ...]
    luck: LuckScore | None
    live: LiveState
    plan_live: LiveState | None
    day_type: DayType
    warnings: tuple[str, ...] = ()
    scored_at_utc: datetime


class PracticeSession(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    schema_version: str = PRACTICE_SCHEMA_VERSION
    evidence_origin: str = PRACTICE_EVIDENCE_ORIGIN
    session_id: str = Field(min_length=1, max_length=64)
    created_at_utc: datetime
    phase: SessionPhase
    style: PracticeStyle = PracticeStyle.SCALP
    problem: PracticeProblem
    plan: TradePlan | None = None
    intents: tuple[Intent, ...] = ()
    # Scoring-resolution bars (scalp: 1 minute), authoritative at finish.
    bars: tuple[tuple[int, float, float, float, float, float | None], ...] = ()
    # Decision-resolution bars (5/15 minute) for the live view only.
    live_bars: tuple[tuple[int, float, float, float, float, float | None], ...] = ()
    integrity: tuple[IntegrityEvent, ...] = ()
    score: SessionScore | None = None
    finished_at_utc: datetime | None = None

    @property
    def skipped(self) -> bool:
        return len(self.integrity) > 0


class LegacySession(BaseModel):
    """Minimal read of a v1 file: enough to count it and avoid re-issuing."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="ignore")

    schema_version: Literal["practice_session.v1"]
    session_id: str
    created_at_utc: datetime
    phase: str
    problem_id: str


class PracticeSessionView(BaseModel):
    """API view: hides the problem's outcome-bearing fields until finished."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    schema_version: str
    session_id: str
    evidence_origin: str
    phase: SessionPhase
    style: PracticeStyle
    preset: StylePreset
    problem: PublicProblem
    plan: TradePlan | None
    intents: tuple[Intent, ...]
    live: LiveState | None
    integrity: tuple[IntegrityEvent, ...]
    skipped: bool
    score: SessionScore | None
    day_type: DayType | None


class GroupStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    sessions: int
    win_rate: float | None
    mean_r: float | None
    total_r: float


class StyleStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    style: PracticeStyle
    sessions_finished: int
    sessions_skipped: int
    sessions_watch: int
    overall: GroupStats
    plan_overall: GroupStats
    aligned: GroupStats
    counter: GroupStats
    no_alignment: GroupStats
    same_session: GroupStats
    overnight: GroupStats
    by_horizon: dict[str, GroupStats]
    by_decision_resolution: dict[str, GroupStats]
    by_context_resolution: dict[str, GroupStats]
    by_hold_sessions: dict[str, GroupStats]
    adherent: GroupStats
    deviated: GroupStats
    by_tag: dict[str, GroupStats]
    by_market: dict[str, GroupStats]
    by_day_type: dict[str, GroupStats]
    d0_accuracy: float | None
    conclusion_held_rate: float | None
    entry_level_hit_rate: float | None
    mean_luck_percentile: float | None


class PracticeStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    sessions_finished: int
    sessions_skipped: int
    legacy_v1_sessions: int
    by_style: dict[str, StyleStats]


class BankSummary(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    available: bool
    generated_at_utc: str | None
    style: PracticeStyle
    total: int
    by_market: dict[str, int]
    by_kind: dict[str, int]
    first_day: date | None
    last_day: date | None
    played: int
