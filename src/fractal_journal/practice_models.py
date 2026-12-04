"""Data models for the multi-timeframe replay trading practice mode.

Practice sessions are stored apart from captures.jsonl (see practice_store) and
carry ``evidence_origin = "practice_replay"`` so they can never be mistaken for
live-forward journal decisions by trading-ta-knowledge's bridge_journal.
"""

from datetime import date, datetime
from enum import StrEnum
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

PRACTICE_EVIDENCE_ORIGIN = "practice_replay"
PRACTICE_SCHEMA_VERSION = "practice_session.v1"
PRACTICE_SCORE_VERSION = "practice_score.v1"

Market = Literal["kr", "us"]
MarketChoice = Literal["any", "kr", "us"]
TradeSide = Literal["long", "short"]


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


class Expectation(StrEnum):
    CONTINUATION = "continuation"
    REVERSAL = "reversal"
    RANGE = "range"


class SessionPhase(StrEnum):
    ISSUED = "issued"
    TRADING = "trading"
    FINISHED = "finished"


class PracticeProblem(BaseModel):
    """One bank entry: a symbol x day whose intraday move was large vs ATR20."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    problem_id: str = Field(min_length=1, max_length=80)
    market: Market
    kind: Literal["stock", "etf"] = "stock"
    tv_symbol: str = Field(min_length=1, max_length=48)
    yahoo_symbol: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=80)
    day: date
    session_open_utc: datetime
    session_close_utc: datetime
    # Hidden (server-only) daily context; prices are Yahoo's and are only used
    # as ratios so a different adjustment basis than TradingView does not matter.
    atr20_pct: float = Field(gt=0)
    range_atr: float = Field(ge=0)
    excursion_atr: float = Field(ge=0)
    day_type: DayType
    daily_open: float = Field(gt=0)
    next_close_vs_open_pct: float | None = None


class PublicProblem(BaseModel):
    """What the extension may see before the session is finished."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    problem_id: str
    market: Market
    kind: Literal["stock", "etf"]
    tv_symbol: str
    name: str
    day: date
    session_open_utc: datetime
    session_close_utc: datetime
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


class KeyLevel(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    price: float = Field(gt=0)
    label: str = Field(default="", max_length=40)


class BigPictureCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    trend: TrendView
    expectation: Expectation
    key_levels: tuple[KeyLevel, ...] = Field(min_length=1, max_length=3)
    scenario: str = Field(default="", max_length=300)
    replay: ReplaySnapshot


class BigPicture(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    trend: TrendView
    expectation: Expectation
    key_levels: tuple[KeyLevel, ...]
    scenario: str
    replay_time_s: int
    locked_at_utc: datetime


class ActionCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    kind: Literal["enter", "exit"]
    side: TradeSide | None = None
    stop: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    tags: tuple[str, ...] = Field(default=(), max_length=12)
    note: str = Field(default="", max_length=300)
    exit_reason: Literal["manual", "stop", "target", "session_end"] | None = None
    replay: ReplaySnapshot


class PracticeAction(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    seq: int = Field(ge=0)
    kind: Literal["enter", "exit"]
    side: TradeSide | None = None
    stop: float | None = None
    target: float | None = None
    tags: tuple[str, ...] = ()
    note: str = ""
    exit_reason: Literal["manual", "stop", "target", "session_end"] | None = None
    replay_time_s: int
    bar_time_s: int
    client_price: float
    recorded_at_utc: datetime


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


class FinishCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    # [time_s, open, high, low, close, volume|None] — the day's 1-minute bars
    # as revealed by TradingView replay.
    bars: tuple[tuple[float, float, float, float, float, float | None], ...] = Field(
        min_length=1,
        max_length=2_000,
    )


class LevelOutcome(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    price: float
    role: Literal["support", "resistance"]
    outcome: Literal["untouched", "held", "broken", "touched_unresolved"]
    first_touch_time_s: int | None = None


class DirectionCall(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    predicted: Literal["up", "down", "range", "none"]
    actual_move_atr: float | None
    correct: bool | None


class BigPictureScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    bias: Literal["up", "down", "range", "none"]
    atr_price: float
    day: DirectionCall
    next_day: DirectionCall
    levels: tuple[LevelOutcome, ...]
    level_hit_rate: float | None


class TradeScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    index: int
    side: TradeSide
    tags: tuple[str, ...]
    entry_time_s: int
    entry_price: float
    stop: float
    target: float | None
    risk: float
    exit_time_s: int
    exit_price: float
    exit_reason: Literal["manual", "stop", "target", "session_end"]
    r_multiple: float
    holding_bars: int
    mfe_r: float
    mae_r: float
    entry_location: float | None
    exit_efficiency: float | None
    post_exit_continued_r: float | None
    post_exit_reversed_r: float | None
    post_exit_label: Literal["continued", "reversed", "flat"] | None
    aligned_with_bias: bool | None
    luck_percentile: float | None
    luck_samples: int
    warnings: tuple[str, ...] = ()


class InvalidTrade(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    action_seq: int
    reason: str


class SessionScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    score_version: str = PRACTICE_SCORE_VERSION
    bar_count: int
    day_open: float
    day_close: float
    big_picture: BigPictureScore | None
    trades: tuple[TradeScore, ...]
    invalid_trades: tuple[InvalidTrade, ...] = ()
    total_r: float
    day_type: DayType
    scored_at_utc: datetime


class PracticeSession(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    schema_version: str = PRACTICE_SCHEMA_VERSION
    evidence_origin: str = PRACTICE_EVIDENCE_ORIGIN
    session_id: str = Field(min_length=1, max_length=64)
    created_at_utc: datetime
    phase: SessionPhase
    problem: PracticeProblem
    big_picture: BigPicture | None = None
    actions: tuple[PracticeAction, ...] = ()
    integrity: tuple[IntegrityEvent, ...] = ()
    score: SessionScore | None = None
    finished_at_utc: datetime | None = None

    @property
    def skipped(self) -> bool:
        return len(self.integrity) > 0


class OpenPosition(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    side: TradeSide
    entry_bar_time_s: int
    client_price: float
    stop: float
    target: float | None


class PracticeSessionView(BaseModel):
    """API view: hides the problem's outcome-bearing fields until finished."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    session_id: str
    evidence_origin: str
    phase: SessionPhase
    problem: PublicProblem
    big_picture: BigPicture | None
    actions: tuple[PracticeAction, ...]
    open_position: OpenPosition | None
    integrity: tuple[IntegrityEvent, ...]
    skipped: bool
    score: SessionScore | None
    day_type: DayType | None


class GroupStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    trades: int
    win_rate: float | None
    mean_r: float | None
    total_r: float


class PracticeStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    sessions_finished: int
    sessions_skipped: int
    overall: GroupStats
    aligned: GroupStats
    counter: GroupStats
    no_bias: GroupStats
    by_tag: dict[str, GroupStats]
    by_market: dict[str, GroupStats]
    by_day_type: dict[str, GroupStats]
    big_picture_day_accuracy: float | None
    big_picture_next_day_accuracy: float | None
    level_hit_rate: float | None
    mean_luck_percentile: float | None


class BankSummary(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    available: bool
    generated_at_utc: str | None
    total: int
    by_market: dict[str, int]
    by_kind: dict[str, int]
    first_day: date | None
    last_day: date | None
    played: int
