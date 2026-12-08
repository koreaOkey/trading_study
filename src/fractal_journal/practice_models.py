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
SWING_BANK_SCHEMA_VERSION = "practice_swing_bank.v1"
# Extensions older than this do not know the swing flow; /styles keeps swing
# disabled for them and session creation rejects swing without it.
SWING_CLIENT_VERSION = 3

# Defaults chosen on the user's behalf (12/7); kept as constants so they can be
# flipped before deployment without touching the engine.
LIMIT_ENTRIES_AUTO_FILL = True
ALLOW_PARTIAL_EXIT = True
ALLOW_WATCH_PLAN = True
WEIGHT_TOLERANCE = 0.5
MAX_POSITION_UNITS = 2.0

Market = Literal["kr", "us", "crypto"]
MarketChoice = Literal["any", "kr", "us"]
# Server-replay (mobile) issuing also offers crypto (BTC·ETH·SOL).
MobileMarketChoice = Literal["any", "kr", "us", "crypto"]
IssueMode = Literal["random", "big_move", "setup"]
Feed = Literal["tradingview", "server"]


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


class PracticeSetup(StrEnum):
    """Swing problem setups (12/7 backtest, docs/practice-replay.md §11)."""

    BREAKOUT = "breakout"
    PULLBACK = "pullback"
    RSI2 = "rsi2"
    # Server replay random mode: a random day, no setup condition.
    NONE = "none"


SetupChoice = Literal["any", "breakout", "pullback", "rsi2"]


class ExitRule(StrEnum):
    """How the plan ends: fixed N trading days, or a close below the MA."""

    FIXED = "fixed"
    MA20 = "ma20"
    MA10 = "ma10"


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
    # Swing only: "trend to the end" exits (close below MA) and their cap.
    trend_exits: tuple[ExitRule, ...] = ()
    trend_cap_days: int | None = None
    # Swing only: 60/240-minute replay depth (TradingView Premium, 2020-03).
    intraday_since: date | None = None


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
    # 12/7 user decision on the #7 backtest: daily scoring by default; 60-
    # minute scoring only for problems from 2020-04 with 60/240 decision bars.
    PracticeStyle.SWING: StylePreset(
        style=PracticeStyle.SWING,
        label="스윙",
        enabled=True,
        decision_resolutions=("D", "240", "60"),
        context_resolutions=("D", "W"),
        scoring_resolution="D",
        horizons=(5, 10, 20),
        default_horizon=10,
        note="평가 기간 5·10·20거래일 또는 추세 끝까지(최대 90거래일)",
        trend_exits=(ExitRule.MA20, ExitRule.MA10),
        trend_cap_days=90,
        intraday_since=date(2020, 4, 1),
    ),
}

# Shown to extensions that predate the swing flow (GET /api/practice/styles).
SWING_PRESET_FOR_OLD_CLIENTS = STYLE_PRESETS[PracticeStyle.SWING].model_copy(
    update={"enabled": False, "note": "확장 업데이트 후 사용 가능"},
)


class StopChoice(BaseModel):
    """Prefill for the plan's stop, as a ratio of the D0 close (cache prices).

    The extension multiplies by the replay D0 close, so dividend/split
    adjustment differences between Yahoo and TradingView cancel out.
    """

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    key: Literal["box", "pct8", "atr1", "atr2", "none"]
    label: str
    ratio: float | None  # stop / D0 close; None = no stop (1R = 2 ATR)


class SetupInfo(BaseModel):
    """Public setup description for a swing problem (no outcome inside)."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    setup: PracticeSetup
    label: str
    conditions: tuple[str, ...]
    backtest: str
    no_edge: bool
    default_horizon: int
    recommend_trend_exit: bool
    reference_rule: str
    stops: tuple[StopChoice, ...]  # first = default
    stop_note: str
    atr_ratio: float  # ATR14 / D0 close (cache)
    decision_resolutions: tuple[str, ...]  # offered for this problem's date


class SetupMeta(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    label: str
    backtest: str
    no_edge: bool
    default_horizon: int
    recommend_trend_exit: bool
    reference_rule: str
    stop_note: str = ""


# Backtest one-liners: report trading-study-20261207-143925.md (big400 2005~,
# next-open entry, vs random entries into the same symbols).
SETUP_META: dict[PracticeSetup, SetupMeta] = {
    PracticeSetup.BREAKOUT: SetupMeta(
        label="돌파",
        backtest=(
            "백테스트: 20일 보유 승률 55% · 무작위 진입 대비 우위 근거 없음"
            " (90일 −1.2%p)"
        ),
        no_edge=True,
        default_horizon=20,
        recommend_trend_exit=True,
        reference_rule="D0 종가 매수 · 박스 하단 손절 · 20거래일 보유",
    ),
    PracticeSetup.PULLBACK: SetupMeta(
        label="눌림목",
        backtest="백테스트: 10일 보유 승률 36% · 무작위와 차이 없음 (백분위 50)",
        no_edge=False,
        default_horizon=10,
        recommend_trend_exit=False,
        reference_rule="D0 종가 매수 · 1ATR 손절 · 10거래일 보유",
        stop_note="1ATR 손절은 5일 안에 46%가 손절됩니다 — 빠른 패배가 많습니다",
    ),
    PracticeSetup.RSI2: SetupMeta(
        label="RSI(2) 과매도 반등",
        backtest=(
            "백테스트: 5일선 위 종가 청산 승률 69% · 무작위 대비 소폭 우위"
            " (+0.3%p, 백분위 56~58)"
        ),
        no_edge=False,
        default_horizon=5,
        recommend_trend_exit=False,
        reference_rule="D0 종가 매수 · 손절 없음 · 종가가 5일선 위면 청산 (최대 90일)",
    ),
    PracticeSetup.NONE: SetupMeta(
        label="무작위 시점",
        backtest="셋업 없음 — 테마 대장주의 무작위 날짜",
        no_edge=False,
        default_horizon=10,
        recommend_trend_exit=False,
        reference_rule="D0 종가 매수 · 1ATR 손절 · 10거래일 보유",
    ),
}
LUCK_MIN_SESSIONS = 30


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


class LeaderInfo(BaseModel):
    """Theme leader the problem was issued from (as of the day before D0)."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    theme_key: str
    theme_label: str
    rank: int = Field(ge=1)
    score: float | None = None
    beta60: float | None = None
    val60: float | None = None
    top: tuple[str, ...] = ()  # names of ranks 1..3 that day
    basis: str = ""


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
    swing: "SwingDetail | None" = None
    # Server replay (mobile, docs/mobile-replay.md): how it was issued and
    # where the bars come from. None for bank problems played on TradingView.
    issue_mode: IssueMode | None = None
    leader: LeaderInfo | None = None
    price_source: str | None = None  # toss_1m / binance_spot_1m
    feed_symbol: str | None = None  # Toss code / Binance pair


class SwingDetail(BaseModel):
    """Swing-only problem data. ``reference_*`` (cache outcome) stays hidden."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    setup: PracticeSetup
    conditions: tuple[str, ...] = Field(max_length=12)
    atr_ratio: float = Field(gt=0)  # ATR14 / D0 close
    stops: tuple[StopChoice, ...] = Field(min_length=1, max_length=3)
    # Closes of the 19 sessions before D0 / D0 close (cache). Fallback for the
    # MA exits when the replay history upload is short.
    seed_ratios: tuple[float, ...] = Field(default=(), max_length=40)
    reference_r: float  # setup rule on cache daily bars (stratification)
    reference_bucket: Literal["loss", "flat", "win"]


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
    setup: SetupInfo | None = None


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
    # Swing: "trend to the end" exit; horizon_days is then the cap.
    exit_rule: ExitRule = ExitRule.FIXED
    # Swing RSI(2): plan without a stop (1R = 2 ATR, set by the server).
    no_stop: bool = False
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
        if self.no_stop and self.stop is not None:
            message = "no_stop_plan_has_stop"
            raise ValueError(message)
        if not self.entries or (self.stop is None and not self.no_stop):
            message = "entries_and_stop_required"
            raise ValueError(message)
        if self.stop is None:
            return self._check_targets(1.0 if self.side is PlanSide.LONG else -1.0)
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
        return self._check_targets(sign)

    def _check_targets(self, sign: float) -> Self:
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
    exit_rule: ExitRule = ExitRule.FIXED
    # Bars the finish score is computed on ("1" scalp; "D" or "60" swing).
    scoring_resolution: str | None = None
    # Price distance of 1R when the plan has no stop (swing RSI(2): 2 ATR).
    risk_unit: float | None = Field(default=None, gt=0)
    no_stop: bool = False
    tags: tuple[str, ...]
    scenario: str
    replay_time_s: int
    locked_at_utc: datetime


IntentKind = Literal[
    "buy",
    "sell",
    "cancel",
    "move_stop",
    # Server replay (mobile) only: drag a pending order line / long-press a
    # new limit line. Both count as plan deviations (docs/mobile-replay.md).
    "move_order",
    "place_limit",
    # Server replay: 조건부(트리거) — buy above / sell below the price; fills
    # when a bar reaches it (at the trigger, or the open if it gapped through).
    "place_trigger",
]


class IntentCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    kind: IntentKind
    # Units of the planned full size: 1.0 = 100 %.
    fraction: float | None = Field(default=None, gt=0, le=MAX_POSITION_UNITS)
    order_id: str | None = Field(default=None, max_length=16)
    stop: float | None = Field(default=None, gt=0)
    # move_order / place_limit: the limit price; place_limit: buy or sell.
    price: float | None = Field(default=None, gt=0)
    side: Literal["buy", "sell"] | None = None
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
    price: float | None = None
    side: Literal["buy", "sell"] | None = None
    tags: tuple[str, ...] = ()
    note: str = ""
    replay_time_s: int
    bar_time_s: int
    client_price: float
    recorded_at_utc: datetime
    # Server replay only: placed after the plan lock, before the first bar was
    # revealed. Acts from the first bar (no bar of its own).
    preopen: bool = False


class BarsUpload(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    # "1" (scoring bars) or the plan's decision resolution (live-only bars);
    # swing also takes "D" (history before D0 + daily bars) and "60".
    resolution: str = Field(default="1", max_length=8)
    # Swing finish: last attempt — score even if a rule still needs bars.
    final: bool = False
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
FillSource = Literal[
    "plan_entry",
    "limit",  # server replay: user's own limit line (place_limit)
    "trigger",  # server replay: 조건부 주문 (place_trigger)
    "target",
    "stop",
    "manual",
    "hold_end",
    "rule_exit",
]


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
    trigger: bool = False  # 조건부: fills when the price reaches it from below (buy)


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
    # Server replay: dragged plan orders / new limit lines (deviations).
    order_moves: int = 0
    new_limits: int = 0


class LuckScore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    samples: int
    plan_percentile: float | None
    actual_percentile: float | None
    random_mean_r: float | None


class ReferenceScore(BaseModel):
    """Swing skill measure: the setup's mechanical rule on the same bars."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    setup: PracticeSetup
    rule: str
    entry_price: float | None
    exit_price: float | None
    exit_time_s: int | None
    exit_reason: str | None  # stop / rule_exit / hold_end / open
    r: float | None  # in the rule's own 1R
    r_unit: float | None
    user_r_in_rule_units: float | None  # user's P&L / rule 1R (size 1.0 = 1.0)
    diff_r: float | None  # user - rule, in rule 1R
    resolved: bool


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
    reference: ReferenceScore | None = None
    warnings: tuple[str, ...] = ()
    scored_at_utc: datetime


class ServerOptions(BaseModel):
    """Server-replay (mobile) display options, recorded for statistics."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    mask_symbol: bool = False
    mask_date: bool = False
    mask_price: bool = False  # crypto default on: D0 open = 100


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
    # Swing: replay daily bars before D0 (MA history), times = session open.
    history_bars: tuple[
        tuple[int, float, float, float, float, float | None],
        ...,
    ] = ()
    integrity: tuple[IntegrityEvent, ...] = ()
    score: SessionScore | None = None
    finished_at_utc: datetime | None = None
    # "server" = mobile server replay: the server holds the bars and the
    # cursor (bars with start < cursor_s are public). docs/mobile-replay.md.
    feed: Feed = "tradingview"
    cursor_s: int | None = None
    server_options: ServerOptions | None = None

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
    # Swing: until when the extension should reveal bars before finishing.
    finish_until_s: int | None = None
    plan: TradePlan | None
    intents: tuple[Intent, ...]
    live: LiveState | None
    integrity: tuple[IntegrityEvent, ...]
    skipped: bool
    score: SessionScore | None
    day_type: DayType | None
    feed: Feed = "tradingview"
    cursor_s: int | None = None
    server_options: ServerOptions | None = None
    # Server replay: issue mode, theme leader, price source (public).
    issue_mode: IssueMode | None = None
    leader: LeaderInfo | None = None
    price_source: str | None = None


class GroupStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    sessions: int
    win_rate: float | None
    mean_r: float | None
    total_r: float


class SetupStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    setup: str
    overall: GroupStats
    reference: GroupStats  # the setup rule on the same problems
    mean_diff_vs_reference_r: float | None
    luck_sessions: int
    # Shown only from LUCK_MIN_SESSIONS sessions (single-trade luck is noise).
    mean_luck_percentile: float | None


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
    by_exit_rule: dict[str, GroupStats] = Field(default_factory=dict)
    by_setup: dict[str, SetupStats] = Field(default_factory=dict)
    # Server replay (mobile) vs TradingView, bar source, theme of the leader.
    by_feed: dict[str, GroupStats] = Field(default_factory=dict)
    by_price_source: dict[str, GroupStats] = Field(default_factory=dict)
    by_theme: dict[str, GroupStats] = Field(default_factory=dict)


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
    by_setup: dict[str, int] = Field(default_factory=dict)


PracticeProblem.model_rebuild()
