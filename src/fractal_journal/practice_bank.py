"""Problem bank for replay trading practice: pick big-move days by size only.

Selection never looks at the outcome direction. A day qualifies when its
intraday range is at least ``min_range_atr`` x ATR20 (ATR of the 20 sessions
*before* the day). The day type (trend/rebound/fade/range) is attached only as
a statistics label. Days crowded with many qualifying symbols are capped per
market so one macro shock does not dominate the bank.

The pure functions here take plain daily bars; scripts/build_practice_bank.py
downloads the bars and writes the bank JSON that the backend reads.
"""

import json
import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import ClassVar, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, ValidationError

from fractal_journal.practice_models import (
    BANK_SCHEMA_VERSION,
    BankSummary,
    DailySummary,
    DayType,
    Market,
    MarketChoice,
    PracticeProblem,
    PracticeStyle,
    PublicProblem,
    SessionWindow,
)

SEOUL = ZoneInfo("Asia/Seoul")
NEW_YORK = ZoneInfo("America/New_York")

# TradingView 1-minute replay was verified back to 2022-09-26 (MacBook, 12/4).
EARLIEST_PRACTICE_DAY = date(2022, 9, 26)
ATR_WINDOW = 20
DEFAULT_MIN_RANGE_ATR = 2.5
DEFAULT_PER_DAY_CAP = 3
# ETFs move less than single stocks; a separate cap keeps them in the bank.
DEFAULT_ETF_PER_DAY_CAP = 1
# Scalp problems span D0 (the big-move day) through D2 so the longest scalp
# horizon (3 trading days, STYLE_PRESETS) fits.
FOLLOW_DAYS = 2

# KR sessions that do not open at 09:00 (first trading day of the year and the
# CSAT day open at 10:00). Excluded rather than special-cased.
KR_IRREGULAR_DAYS = frozenset(
    {
        date(2022, 11, 17),
        date(2023, 1, 2),
        date(2023, 11, 16),
        date(2024, 1, 2),
        date(2024, 11, 14),
        date(2025, 1, 2),
        date(2025, 11, 13),
        date(2026, 1, 2),
        date(2026, 11, 19),
    },
)
# NYSE 13:00 early closes — excluded so the session close is always 16:00 ET.
US_EARLY_CLOSE_DAYS = frozenset(
    {
        date(2022, 11, 25),
        date(2023, 7, 3),
        date(2023, 11, 24),
        date(2024, 7, 3),
        date(2024, 11, 29),
        date(2024, 12, 24),
        date(2025, 7, 3),
        date(2025, 11, 28),
        date(2025, 12, 24),
        date(2026, 11, 27),
        date(2026, 12, 24),
    },
)


@dataclass(frozen=True, slots=True)
class DailyBar:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None


@dataclass(frozen=True, slots=True)
class Instrument:
    market: Market
    kind: str
    tv_symbol: str
    yahoo_symbol: str
    name: str


@dataclass(frozen=True, slots=True)
class Candidate:
    instrument: Instrument
    bar: DailyBar
    atr20: float
    range_atr: float
    excursion_atr: float
    day_type: DayType
    followups: tuple[DailyBar, ...]


def session_bounds(market: Market, day: date) -> tuple[datetime, datetime]:
    """Regular-session open/close in UTC (DST handled by zoneinfo)."""
    if market == "crypto":  # server replay: the UTC day
        opening = datetime.combine(day, time(0, 0), tzinfo=UTC)
        return opening, opening + timedelta(seconds=86_399)
    if market == "kr":
        opening = datetime.combine(day, time(9, 0), tzinfo=SEOUL)
        closing = datetime.combine(day, time(15, 30), tzinfo=SEOUL)
    else:
        opening = datetime.combine(day, time(9, 30), tzinfo=NEW_YORK)
        closing = datetime.combine(day, time(16, 0), tzinfo=NEW_YORK)
    return opening.astimezone(UTC), closing.astimezone(UTC)


def is_irregular_session(market: Market, day: date) -> bool:
    return day in (KR_IRREGULAR_DAYS if market == "kr" else US_EARLY_CLOSE_DAYS)


def _valid(bar: DailyBar) -> bool:
    return (
        bar.open > 0
        and bar.high >= max(bar.open, bar.close)
        and bar.low <= min(bar.open, bar.close)
        and bar.low > 0
        and bar.high > bar.low
        and (bar.volume is None or bar.volume > 0)
    )


def atr_before(
    bars: Sequence[DailyBar], index: int, window: int = ATR_WINDOW
) -> float | None:
    """Mean true range of the ``window`` sessions strictly before ``index``."""
    if index < window + 1:
        return None
    ranges: list[float] = []
    for position in range(index - window, index):
        bar = bars[position]
        previous_close = bars[position - 1].close
        ranges.append(
            max(
                bar.high - bar.low,
                abs(bar.high - previous_close),
                abs(bar.low - previous_close),
            ),
        )
    value = sum(ranges) / len(ranges)
    return value if value > 0 else None


# Day-type thresholds (fractions of the day's high-low span).
TREND_BODY = 0.5
TREND_CLOSE_EDGE = 0.7
SWING_OPEN_SHARE = 0.5
SWING_CLOSE_EDGE = 0.6


def classify_day(bar: DailyBar) -> DayType:
    """Label from the daily candle only (statistics tag, not a selection input)."""
    span = bar.high - bar.low
    if span <= 0:
        return DayType.RANGE
    close_position = (bar.close - bar.low) / span
    body = (bar.close - bar.open) / span
    if body >= TREND_BODY and close_position >= TREND_CLOSE_EDGE:
        return DayType.TREND_UP
    if body <= -TREND_BODY and close_position <= 1 - TREND_CLOSE_EDGE:
        return DayType.TREND_DOWN
    if (bar.open - bar.low) / span >= SWING_OPEN_SHARE and (
        close_position >= SWING_CLOSE_EDGE
    ):
        return DayType.REBOUND
    if (bar.high - bar.open) / span >= SWING_OPEN_SHARE and (
        close_position <= 1 - SWING_CLOSE_EDGE
    ):
        return DayType.FADE
    return DayType.RANGE


def find_candidates(
    instrument: Instrument,
    bars: Sequence[DailyBar],
    *,
    min_range_atr: float = DEFAULT_MIN_RANGE_ATR,
    earliest: date = EARLIEST_PRACTICE_DAY,
    latest: date | None = None,
) -> list[Candidate]:
    ordered = [bar for bar in sorted(bars, key=lambda item: item.day) if _valid(bar)]
    found: list[Candidate] = []
    for index, bar in enumerate(ordered):
        if bar.day < earliest or (latest is not None and bar.day > latest):
            continue
        if is_irregular_session(instrument.market, bar.day):
            continue
        atr = atr_before(ordered, index)
        if atr is None:
            continue
        range_atr = (bar.high - bar.low) / atr
        if range_atr < min_range_atr:
            continue
        followups = tuple(ordered[index + 1 : index + 1 + FOLLOW_DAYS])
        # D1·D2 must exist (no still-open days) and be regular sessions.
        if len(followups) < FOLLOW_DAYS or any(
            is_irregular_session(instrument.market, follow.day) for follow in followups
        ):
            continue
        excursion = max(bar.high - bar.open, bar.open - bar.low) / atr
        found.append(
            Candidate(
                instrument=instrument,
                bar=bar,
                atr20=atr,
                range_atr=range_atr,
                excursion_atr=excursion,
                day_type=classify_day(bar),
                followups=followups,
            ),
        )
    return found


def cap_per_day(
    candidates: Iterable[Candidate],
    per_day_cap: int,
    etf_per_day_cap: int = DEFAULT_ETF_PER_DAY_CAP,
) -> list[Candidate]:
    """Keep at most N symbols per market x kind x day (largest range first)."""
    grouped: dict[tuple[str, str, date], list[Candidate]] = defaultdict(list)
    for candidate in candidates:
        key = (
            candidate.instrument.market,
            candidate.instrument.kind,
            candidate.bar.day,
        )
        grouped[key].append(candidate)
    kept: list[Candidate] = []
    for key in sorted(grouped):
        cap = etf_per_day_cap if key[1] == "etf" else per_day_cap
        ranked = sorted(
            grouped[key],
            key=lambda item: (-item.range_atr, item.instrument.tv_symbol),
        )
        kept.extend(ranked[:cap])
    return kept


def window_for(market: Market, day: date) -> SessionWindow:
    opening, closing = session_bounds(market, day)
    return SessionWindow(day=day, open_utc=opening, close_utc=closing)


def to_problem(candidate: Candidate) -> PracticeProblem:
    instrument = candidate.instrument
    market = instrument.market
    code = instrument.tv_symbol.split(":")[-1]
    days = (candidate.bar.day, *(follow.day for follow in candidate.followups))
    return PracticeProblem(
        problem_id=f"{market}-{code}-{candidate.bar.day.isoformat()}",
        market=market,
        style=PracticeStyle.SCALP,
        kind="etf" if instrument.kind == "etf" else "stock",
        tv_symbol=instrument.tv_symbol,
        yahoo_symbol=instrument.yahoo_symbol,
        name=instrument.name[:80],
        day=candidate.bar.day,
        windows=tuple(window_for(market, day) for day in days),
        atr20_pct=round(candidate.atr20 / candidate.bar.open * 100.0, 6),
        range_atr=round(candidate.range_atr, 4),
        excursion_atr=round(candidate.excursion_atr, 4),
        day_type=candidate.day_type,
        daily_open=candidate.bar.open,
        followups=tuple(
            DailySummary(
                day=follow.day,
                open=follow.open,
                high=follow.high,
                low=follow.low,
                close=follow.close,
            )
            for follow in candidate.followups
        ),
    )


def to_public(problem: PracticeProblem) -> PublicProblem:
    return PublicProblem(
        problem_id=problem.problem_id,
        market=problem.market,
        kind=problem.kind,
        style=problem.style,
        tv_symbol=problem.tv_symbol,
        name=problem.name,
        day=problem.day,
        windows=problem.windows,
        replay_start_ms=int(problem.windows[0].open_utc.timestamp() * 1000),
    )


class ProblemBank(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    schema_version: Literal["practice_bank.v2"] = BANK_SCHEMA_VERSION
    generated_at_utc: str
    params: dict[str, float | int | str]
    problems: tuple[PracticeProblem, ...]


class BankUnavailableError(Exception):
    pass


class FileProblemBank:
    """Reads the generated bank file; reloads when the file changes."""

    def __init__(self, path: Path) -> None:
        self._path: Path = path
        self._cache: ProblemBank | None = None
        self._mtime: float | None = None

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> ProblemBank:
        try:
            mtime = self._path.stat().st_mtime
        except FileNotFoundError as exc:
            message = "problem_bank_missing"
            raise BankUnavailableError(message) from exc
        if self._cache is None or self._mtime != mtime:
            try:
                self._cache = ProblemBank.model_validate_json(
                    self._path.read_text(encoding="utf-8"),
                )
            except (ValidationError, json.JSONDecodeError, OSError) as exc:
                message = "problem_bank_invalid"
                raise BankUnavailableError(message) from exc
            self._mtime = mtime
        return self._cache

    def summary(
        self,
        played: int,
        style: PracticeStyle = PracticeStyle.SCALP,
    ) -> BankSummary:
        try:
            bank = self.load()
        except BankUnavailableError:
            return BankSummary(
                available=False,
                generated_at_utc=None,
                style=style,
                total=0,
                by_market={},
                by_kind={},
                first_day=None,
                last_day=None,
                played=played,
            )
        by_market: dict[str, int] = defaultdict(int)
        by_kind: dict[str, int] = defaultdict(int)
        problems = [p for p in bank.problems if p.style is style]
        for problem in problems:
            by_market[problem.market] += 1
            by_kind[problem.kind] += 1
        days = [problem.day for problem in problems]
        return BankSummary(
            available=bool(problems),
            generated_at_utc=bank.generated_at_utc,
            style=style,
            total=len(problems),
            by_market=dict(by_market),
            by_kind=dict(by_kind),
            first_day=min(days) if days else None,
            last_day=max(days) if days else None,
            played=played,
        )


def pick_problem(
    problems: Sequence[PracticeProblem],
    market: MarketChoice,
    exclude_ids: frozenset[str],
    rng: random.Random,
    style: PracticeStyle = PracticeStyle.SCALP,
) -> PracticeProblem | None:
    """Random draw of an unplayed problem.

    With ``any`` the market is chosen first (50/50) so KR and US come up evenly
    regardless of how many problems each side has.
    """
    pools: dict[str, list[PracticeProblem]] = defaultdict(list)
    for problem in problems:
        if problem.problem_id not in exclude_ids and problem.style is style:
            pools[problem.market].append(problem)
    if market == "any":
        markets = sorted(name for name, pool in pools.items() if pool)
        if not markets:
            return None
        chosen_market = rng.choice(markets)
    else:
        chosen_market = market
    pool = pools.get(chosen_market, [])
    return rng.choice(pool) if pool else None
