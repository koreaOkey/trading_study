"""Swing practice: bank, stratified issuing, daily-bar handling, reference rule.

Design (12/7 user decision on the #7 backtest, docs/practice-replay.md §11):

* A swing problem is a setup day D0 (breakout / pullback / RSI(2)) plus the
  next 90 trading days D1..D90. D0 is fully on screen when the plan is
  locked; plan orders act from D1, a manual buy on the D0 bar fills at the
  D0 close. ``horizon_days`` = N means "hold through the close of D(N)".
* The bank is chosen and stratified on Yahoo daily bars (cache), but every
  price the user trades and every score is computed on the bars the replay
  revealed (uploaded by the extension). Prices from the cache only travel as
  ratios to the D0 close (stop prefill, ATR, MA seed), so a dividend/split
  adjustment difference between Yahoo and TradingView cancels out.
* Daily bars from TradingView carry a date-ish timestamp whose hour differs
  by exchange; they are re-stamped to their session's open (``window`` open)
  so the scalp engine's window logic works unchanged.
"""

import json
import random
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import ClassVar, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fractal_journal.practice_bank import (
    BankUnavailableError,
    session_bounds,
    window_for,
)
from fractal_journal.practice_models import (
    SETUP_META,
    STYLE_PRESETS,
    SWING_BANK_SCHEMA_VERSION,
    Alignment,
    BankSummary,
    DayType,
    ExitRule,
    Intent,
    Market,
    MarketChoice,
    PlanSide,
    PracticeProblem,
    PracticeSetup,
    PracticeStyle,
    ReplayBar,
    SetupChoice,
    SetupInfo,
    StopChoice,
    SwingDetail,
    TodayView,
    TradePlan,
    TrendView,
    resolution_seconds,
)

DEFAULT_SWING_START = date(2005, 1, 1)
SWING_HORIZON_CAP = 90
SWING_WINDOWS = SWING_HORIZON_CAP + 1  # D0..D90
SAME_SYMBOL_GAP_DAYS = 60  # trading days between two problems on one symbol
LUCK_START_SESSIONS = 10
REFERENCE_MARGIN_SESSIONS = 15
DAILY_NOON_SHIFT_S = 12 * 3600
HISTORY_KEEP = 80
INTRADAY_LAST_BAR_SLACK_S = 3600
BUCKETS: tuple[Literal["loss", "flat", "win"], ...] = ("loss", "flat", "win")
SETUP_RESOLUTIONS_DAILY_ONLY = ("D",)
_TZ = {
    "kr": ZoneInfo("Asia/Seoul"),
    "us": ZoneInfo("America/New_York"),
    "crypto": ZoneInfo("UTC"),
}

BarRow = tuple[int, float, float, float, float, float | None]


# ── bank file ────────────────────────────────────────────────────────────
class SwingBankEntry(BaseModel):
    """One swing problem (compact; windows come from the market calendar)."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    problem_id: str = Field(min_length=1, max_length=80)
    market: Market
    kind: Literal["stock", "etf"]
    tv_symbol: str = Field(min_length=1, max_length=48)
    yahoo_symbol: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=80)
    day: date
    day_type: DayType
    daily_open: float = Field(gt=0)
    range_atr: float = Field(ge=0)
    excursion_atr: float = Field(ge=0)
    detail: SwingDetail


class SwingBank(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    schema_version: Literal["practice_swing_bank.v1"] = SWING_BANK_SCHEMA_VERSION
    generated_at_utc: str
    params: dict[str, float | int | str]
    calendars: dict[str, tuple[date, ...]]
    problems: tuple[SwingBankEntry, ...]


class FileSwingBank:
    """Reads the swing bank file; reloads when it changes."""

    def __init__(self, path: Path, start: date = DEFAULT_SWING_START) -> None:
        self._path: Path = path
        self._start: date = start
        self._cache: SwingBank | None = None
        self._mtime: float | None = None
        self._index: dict[str, dict[date, int]] = {}

    @property
    def path(self) -> Path:
        return self._path

    @property
    def start(self) -> date:
        return self._start

    def load(self) -> SwingBank:
        try:
            mtime = self._path.stat().st_mtime
        except FileNotFoundError as exc:
            message = "problem_bank_missing"
            raise BankUnavailableError(message) from exc
        if self._cache is None or self._mtime != mtime:
            try:
                bank = SwingBank.model_validate_json(
                    self._path.read_text(encoding="utf-8"),
                )
            except (ValidationError, json.JSONDecodeError, OSError) as exc:
                message = "problem_bank_invalid"
                raise BankUnavailableError(message) from exc
            self._cache = bank
            self._mtime = mtime
            self._index = {
                market: {day: i for i, day in enumerate(days)}
                for market, days in bank.calendars.items()
            }
        return self._cache

    def entries(self) -> tuple[SwingBankEntry, ...]:
        return tuple(p for p in self.load().problems if p.day >= self._start)

    def calendar_index(self, market: str) -> dict[date, int]:
        self.load()
        return self._index.get(market, {})

    def expand(self, entry: SwingBankEntry) -> PracticeProblem | None:
        bank = self.load()
        days = bank.calendars.get(entry.market, ())
        index = self._index.get(entry.market, {}).get(entry.day)
        if index is None or index + SWING_WINDOWS > len(days):
            return None
        window_days = days[index : index + SWING_WINDOWS]
        return PracticeProblem(
            problem_id=entry.problem_id,
            market=entry.market,
            kind=entry.kind,
            tv_symbol=entry.tv_symbol,
            yahoo_symbol=entry.yahoo_symbol,
            name=entry.name,
            day=entry.day,
            style=PracticeStyle.SWING,
            windows=tuple(window_for(entry.market, day) for day in window_days),
            atr20_pct=round(entry.detail.atr_ratio * 100.0, 6),
            range_atr=entry.range_atr,
            excursion_atr=entry.excursion_atr,
            day_type=entry.day_type,
            daily_open=entry.daily_open,
            swing=entry.detail,
        )

    def summary(self, played: int) -> BankSummary:
        try:
            entries = self.entries()
        except BankUnavailableError:
            return BankSummary(
                available=False,
                generated_at_utc=None,
                style=PracticeStyle.SWING,
                total=0,
                by_market={},
                by_kind={},
                first_day=None,
                last_day=None,
                played=played,
            )
        by_market: dict[str, int] = defaultdict(int)
        by_kind: dict[str, int] = defaultdict(int)
        by_setup: dict[str, int] = defaultdict(int)
        for entry in entries:
            by_market[entry.market] += 1
            by_kind[entry.kind] += 1
            by_setup[entry.detail.setup.value] += 1
        days = [entry.day for entry in entries]
        return BankSummary(
            available=bool(entries),
            generated_at_utc=self.load().generated_at_utc,
            style=PracticeStyle.SWING,
            total=len(entries),
            by_market=dict(by_market),
            by_kind=dict(by_kind),
            first_day=min(days) if days else None,
            last_day=max(days) if days else None,
            played=played,
            by_setup=dict(by_setup),
        )


# ── issuing ──────────────────────────────────────────────────────────────
@dataclass(frozen=True, slots=True)
class PlayedSwing:
    tv_symbol: str
    market: str
    day: date


def pick_swing(  # noqa: PLR0913
    entries: Sequence[SwingBankEntry],
    market: MarketChoice,
    setup: SetupChoice,
    played_ids: frozenset[str],
    played: Iterable[PlayedSwing],
    calendar_index: dict[str, dict[date, int]],
    rng: random.Random,
) -> SwingBankEntry | None:
    """Stratified draw: setup 1:1:1 → market 50:50 → outcome third → year.

    Each level is drawn uniformly among the choices that still have problems,
    so the raw signal mix (RSI(2) ≈ 7× breakout) and the outcome mix of each
    setup do not leak into what the user sees. A symbol is not issued again
    within 60 trading days of a played problem on it.
    """
    blocked: dict[str, list[int]] = defaultdict(list)
    for item in played:
        position = calendar_index.get(item.market, {}).get(item.day)
        if position is not None:
            blocked[item.tv_symbol].append(position)

    def allowed(entry: SwingBankEntry) -> bool:
        if entry.problem_id in played_ids:
            return False
        if market != "any" and entry.market != market:
            return False
        if setup != "any" and entry.detail.setup.value != setup:
            return False
        near = blocked.get(entry.tv_symbol)
        if not near:
            return True
        position = calendar_index.get(entry.market, {}).get(entry.day)
        return position is None or all(
            abs(position - other) >= SAME_SYMBOL_GAP_DAYS for other in near
        )

    pool = [entry for entry in entries if allowed(entry)]
    levels: tuple[Callable[[SwingBankEntry], str], ...] = (
        lambda e: e.detail.setup.value,
        lambda e: e.market,
        lambda e: e.detail.reference_bucket,
        lambda e: str(e.day.year),
    )
    for key in levels:
        if not pool:
            return None
        groups: dict[str, list[SwingBankEntry]] = defaultdict(list)
        for entry in pool:
            groups[key(entry)].append(entry)
        pool = groups[rng.choice(sorted(groups))]
    return rng.choice(pool) if pool else None


def decision_resolutions_for(problem: PracticeProblem) -> tuple[str, ...]:
    """60/240-minute replay only reaches back to 2020-03 (Premium)."""
    preset = STYLE_PRESETS[PracticeStyle.SWING]
    since = preset.intraday_since
    if since is not None and problem.day < since:
        return SETUP_RESOLUTIONS_DAILY_ONLY
    return preset.decision_resolutions


def scoring_resolution_for(problem: PracticeProblem, decision: str) -> str:
    if decision in {"60", "240"} and "60" in decision_resolutions_for(problem):
        return "60"
    return "D"


def setup_info(problem: PracticeProblem) -> SetupInfo | None:
    detail = problem.swing
    if detail is None:
        return None
    meta = SETUP_META[detail.setup]
    return SetupInfo(
        setup=detail.setup,
        label=meta.label,
        conditions=detail.conditions,
        backtest=meta.backtest,
        no_edge=meta.no_edge,
        default_horizon=meta.default_horizon,
        recommend_trend_exit=meta.recommend_trend_exit,
        reference_rule=meta.reference_rule,
        stops=detail.stops,
        stop_note=meta.stop_note,
        atr_ratio=detail.atr_ratio,
        decision_resolutions=decision_resolutions_for(problem),
    )


# ── bar handling ─────────────────────────────────────────────────────────
def trading_day_of(market: str, time_s: int) -> date:
    """Trading date of a TradingView daily/weekly bar timestamp.

    Daily bars arrive stamped at 00:00 UTC, 00:00 exchange time or the
    session open depending on the feed; noon after any of these falls on the
    right exchange-local date.
    """
    moment = datetime.fromtimestamp(time_s + DAILY_NOON_SHIFT_S, tz=UTC)
    return moment.astimezone(_TZ[market]).date()


def normalize_daily_rows(
    problem: PracticeProblem,
    rows: Sequence[Sequence[float | None]],
) -> tuple[list[BarRow], list[BarRow]]:
    """Split daily rows into (history before D0, D0.. in windows).

    Every row is re-stamped to its session open. Rows after the last window
    are dropped.
    """
    by_day = {window.day: window for window in problem.windows}
    history: dict[int, BarRow] = {}
    inside: dict[int, BarRow] = {}
    for row in rows:
        if len(row) < 5 or any(value is None for value in row[:5]):  # noqa: PLR2004
            continue
        raw_time = int(row[0] or 0)
        if raw_time > 10_000_000_000:  # noqa: PLR2004 — milliseconds
            raw_time //= 1000
        day = trading_day_of(problem.market, raw_time)
        values = (
            float(row[1] or 0),
            float(row[2] or 0),
            float(row[3] or 0),
            float(row[4] or 0),
        )
        volume = row[5] if len(row) > 5 else None  # noqa: PLR2004
        if day in by_day:
            stamp = int(by_day[day].open_utc.timestamp())
            inside[stamp] = (stamp, *values, volume)
        elif day < problem.day:
            stamp = int(session_bounds(problem.market, day)[0].timestamp())
            history[stamp] = (stamp, *values, volume)
    return (
        [history[key] for key in sorted(history)][-HISTORY_KEEP:],
        [inside[key] for key in sorted(inside)],
    )


def normalize_bar_time(problem: PracticeProblem, time_s: int, resolution: str) -> int:
    """Intent bar times on daily charts → the session open of that day."""
    if resolution_seconds(resolution) < 86_400:  # noqa: PLR2004
        return time_s
    day = trading_day_of(problem.market, time_s)
    for window in problem.windows:
        if window.day == day:
            return int(window.open_utc.timestamp())
    return time_s


def window_of(problem: PracticeProblem, time_s: int) -> int | None:
    for index, window in enumerate(problem.windows):
        if window.open_utc.timestamp() <= time_s <= window.close_utc.timestamp():
            return index
    return None


@dataclass(frozen=True, slots=True)
class DayClose:
    window: int | None  # None = history before D0
    close: float
    bar_time_s: int  # last bar of that day (where a close-based exit fills)


def daily_closes(
    problem: PracticeProblem,
    bars: Sequence[ReplayBar],
    bar_seconds: int,
) -> list[DayClose]:
    """Completed sessions in ``bars`` → (window, close, last bar time)."""
    last: dict[int, ReplayBar] = {}
    for bar in bars:
        index = window_of(problem, bar.time_s)
        if index is not None and (index not in last or bar.time_s > last[index].time_s):
            last[index] = bar
    closes: list[DayClose] = []
    for index in sorted(last):
        bar = last[index]
        if bar_seconds < 86_400:  # noqa: PLR2004 — intraday: need the final bar
            close_s = problem.windows[index].close_utc.timestamp()
            if bar.time_s + max(bar_seconds, INTRADAY_LAST_BAR_SLACK_S) < close_s:
                continue
        closes.append(DayClose(index, bar.close, bar.time_s))
    return closes


def history_closes(
    problem: PracticeProblem,
    history: Sequence[Sequence[float | None]],
    d0_close: float | None,
    need: int,
) -> tuple[list[float], bool]:
    """Closes before D0 for the MAs; cache seed (ratios) when short."""
    closes = [float(row[4] or 0) for row in history if len(row) > 4 and row[4]]  # noqa: PLR2004
    if len(closes) >= need or problem.swing is None or d0_close is None:
        return closes, False
    seed = [ratio * d0_close for ratio in problem.swing.seed_ratios]
    return (seed if len(seed) > len(closes) else closes), len(seed) > len(closes)


def rule_exit_times(  # noqa: PLR0913
    problem: PracticeProblem,
    rule: Literal["ma20", "ma10", "sma5_above"],
    history: Sequence[Sequence[float | None]],
    bars: Sequence[ReplayBar],
    bar_seconds: int,
    warnings: list[str] | None = None,
) -> frozenset[int]:
    """Bar times (last bar of a session ≥ D1) where the close rule fires.

    ma20/ma10: close below the MA, counted only after a close at/above it
    (D0 included) — otherwise RSI(2)/pullback entries, already under their MA,
    would exit on D1. sma5_above: close above the 5-day MA (RSI(2) rule).
    """
    length = 5 if rule == "sma5_above" else int(rule[2:])
    days = daily_closes(problem, bars, bar_seconds)
    d0_close = next((day.close for day in days if day.window == 0), None)
    prior, seeded = history_closes(problem, history, d0_close, length - 1)
    if seeded and warnings is not None and "ma_seed_from_cache" not in warnings:
        warnings.append("ma_seed_from_cache")
    series = list(prior)
    armed = False
    times: set[int] = set()
    for day in days:
        series.append(day.close)
        if len(series) < length:
            continue
        average = sum(series[-length:]) / length
        if rule == "sma5_above":
            if day.window is not None and day.window >= 1 and day.close > average:
                times.add(day.bar_time_s)
            continue
        if day.window is not None and day.window >= 1 and armed and day.close < average:
            times.add(day.bar_time_s)
        if day.close >= average:
            armed = True
    return frozenset(times)


def plan_exit_times(
    problem: PracticeProblem,
    plan: TradePlan,
    history: Sequence[Sequence[float | None]],
    bars: Sequence[ReplayBar],
    bar_seconds: int,
    warnings: list[str] | None = None,
) -> frozenset[int]:
    if plan.exit_rule is ExitRule.FIXED:
        return frozenset()
    rule: Literal["ma20", "ma10"] = (
        "ma20" if plan.exit_rule is ExitRule.MA20 else "ma10"
    )
    return rule_exit_times(problem, rule, history, bars, bar_seconds, warnings)


def swing_hold_end(problem: PracticeProblem, horizon_days: int) -> int:
    """Close of D(horizon_days) — D0 is the setup day, not a holding day."""
    index = max(1, min(horizon_days, len(problem.windows) - 1))
    return int(problem.windows[index].close_utc.timestamp())


def orders_from(problem: PracticeProblem) -> int:
    return int(problem.windows[1].open_utc.timestamp()) - 1


# ── reference rule ───────────────────────────────────────────────────────
REFERENCE_HORIZON = {
    PracticeSetup.BREAKOUT: 20,
    PracticeSetup.PULLBACK: 10,
    PracticeSetup.RSI2: SWING_HORIZON_CAP,
    PracticeSetup.NONE: 10,
}


def reference_plan(
    problem: PracticeProblem,
    entry: float,
    resolution: str,
    locked_at: datetime,
) -> TradePlan:
    detail = problem.swing
    if detail is None:
        message = "not_a_swing_problem"
        raise ValueError(message)
    default = detail.stops[0]
    stop = None if default.ratio is None else default.ratio * entry
    if stop is not None and stop >= entry:
        stop = entry * (1 - 0.5 * detail.atr_ratio)
    risk = 2 * detail.atr_ratio * entry if stop is None else entry - stop
    return TradePlan(
        trend=TrendView.UP,
        today=TodayView.UP,
        alignment=Alignment.ALIGNED,
        side=PlanSide.LONG,
        entries=(),
        stop=stop,
        targets=(),
        style=PracticeStyle.SWING,
        horizon_days=REFERENCE_HORIZON[detail.setup],
        decision_resolution=resolution,
        context_resolution="D",
        scoring_resolution=resolution,
        risk_unit=risk,
        no_stop=stop is None,
        tags=(),
        scenario="reference",
        replay_time_s=0,
        locked_at_utc=locked_at,
    )


def default_stops(
    setup: PracticeSetup, box_ratio: float, atr_ratio: float
) -> tuple[StopChoice, ...]:
    """Stop prefill per setup (12/7 decision); first = default."""
    if setup is PracticeSetup.BREAKOUT:
        return (
            StopChoice(key="box", label="박스 하단", ratio=round(box_ratio, 6)),
            StopChoice(key="pct8", label="−8%", ratio=0.92),
        )
    if setup is PracticeSetup.PULLBACK:
        return (StopChoice(key="atr1", label="1ATR", ratio=round(1 - atr_ratio, 6)),)
    if setup is PracticeSetup.NONE:
        return (
            StopChoice(key="atr1", label="1ATR", ratio=round(1 - atr_ratio, 6)),
            StopChoice(key="atr2", label="2ATR", ratio=round(1 - 2 * atr_ratio, 6)),
        )
    return (
        StopChoice(key="none", label="손절 없음 (1R=2ATR)", ratio=None),
        StopChoice(key="atr2", label="2ATR", ratio=round(1 - 2 * atr_ratio, 6)),
    )


def reference_intent(bar: ReplayBar, locked_at: datetime) -> Intent:
    return Intent(
        seq=0,
        kind="buy",
        fraction=1.0,
        replay_time_s=bar.time_s,
        bar_time_s=bar.time_s,
        client_price=bar.close,
        recorded_at_utc=locked_at,
    )


def until_for_more(problem: PracticeProblem, last_time_s: int | None) -> int:
    """Next fast-forward target when a rule is still open."""
    last_window = 0 if last_time_s is None else (window_of(problem, last_time_s) or 0)
    index = min(len(problem.windows) - 1, last_window + REFERENCE_MARGIN_SESSIONS)
    return int(problem.windows[index].close_utc.timestamp())


def last_window_close(problem: PracticeProblem) -> int:
    return int(problem.windows[-1].close_utc.timestamp())
