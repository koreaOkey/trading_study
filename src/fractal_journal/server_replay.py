"""Server replay for the mobile practice app (docs/mobile-replay.md §2).

The server holds the bars. A session with ``feed = "server"`` has a cursor
(``cursor_s``): a bar is public when it ended at or before the cursor (a bar
that starts at ``s`` and lasts ``L`` seconds ends at ``s + L``; the last bar of
a session ends at the session close). Future bars never leave the server:

- ``chart(res)``: history before D0 (for indicators) + revealed bars, the bar
  containing the cursor built from revealed 1-minute bars only (unfinished);
- ``step(n | until)``: moves the cursor by whole decision bars, runs the same
  fill engine on the newly revealed bars and stops on the first condition;
- ``finish``: reveals the evaluation period, scores with the existing scorer
  and then opens everything up to the last window for review.

Orders/intents/plan go through :class:`PracticeService` unchanged, with the
bars supplied by the server instead of the extension. No integrity checks are
needed (the server owns the clock); orders are accepted on any chart bar.
"""

import functools
import json
import math
import random
import secrets
import threading
import time
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from fractal_journal.minute_store import FeedMarket, Row, trading_day
from fractal_journal.mobile_bank import (
    CRYPTO_SYMBOLS,
    MobileBank,
    Pick,
    daily_from_minutes,
    window,
)
from fractal_journal.practice_bank import FileProblemBank, atr_before
from fractal_journal.practice_engine import simulate
from fractal_journal.practice_models import (
    STYLE_PRESETS,
    BarsUpload,
    ExitRule,
    Fill,
    IntentCreate,
    IssueMode,
    LiveState,
    PlanCreate,
    PlanLevel,
    PlanSide,
    PracticeProblem,
    PracticeSession,
    PracticeSessionView,
    PracticeSetup,
    PracticeStyle,
    ReplayBar,
    ReplaySnapshot,
    ServerOptions,
    SessionPhase,
    SetupChoice,
    SwingDetail,
    TodayView,
    TrendView,
    resolution_seconds,
)
from fractal_journal.practice_scoring import merge_bars, to_rows
from fractal_journal.practice_service import (
    PracticeError,
    PracticeErrorCode,
    PracticeService,
    live_input,
    plan_hold_end,
    scoring_resolution,
)
from fractal_journal.practice_store import FilePracticeStore
from fractal_journal.practice_swing import (
    SWING_WINDOWS,
    decision_resolutions_for,
    default_stops,
)

ChartResolution = Literal["1", "5", "15", "60", "240", "D", "W"]
CHART_RESOLUTIONS: tuple[str, ...] = ("1", "5", "15", "60", "240", "D", "W")
UntilCondition = Literal[
    "fill", "near_line", "session_end", "next_open", "+1h", "+4h", "day_end"
]
NEAR_LINE_ATR = 0.3
STOCK_HISTORY_BARS = 600  # 3 × 200 (EMA/SMA 200 ≥ 600 bars)
CRYPTO_HISTORY_BARS = 1_200  # 3 × SMA 400
DAY_S = 86_400
MAX_STEP_POSITIONS = 100_000
YAHOO_SOURCE = "yahoo_1d"
SWING_HISTORY_DAYS = 80


class ServerOptionsCreate(BaseModel):
    """Display options asked for; ``mask_price`` None = on for crypto only."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    mask_symbol: bool = False
    mask_date: bool = False
    mask_price: bool | None = None


class ServerSessionCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    market: Literal["any", "kr", "us", "crypto"] = "any"
    style: PracticeStyle = PracticeStyle.SCALP
    mode: IssueMode = "random"
    setup: SetupChoice = "any"
    options: ServerOptionsCreate | None = None


class ServerPlanCreate(BaseModel):
    """PlanCreate without the replay snapshot (the server knows the cursor)."""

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
    exit_rule: ExitRule = ExitRule.FIXED
    no_stop: bool = False
    tags: tuple[str, ...] = Field(default=(), max_length=12)
    scenario: str = Field(default="", max_length=300)


class ServerIntentCreate(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    kind: Literal[
        "buy",
        "sell",
        "cancel",
        "move_stop",
        "move_order",
        "place_limit",
        "place_trigger",
    ]
    fraction: float | None = Field(default=None, gt=0, le=2.0)
    order_id: str | None = Field(default=None, max_length=16)
    stop: float | None = Field(default=None, gt=0)
    price: float | None = Field(default=None, gt=0)
    side: Literal["buy", "sell"] | None = None
    tags: tuple[str, ...] = Field(default=(), max_length=12)
    note: str = Field(default="", max_length=300)


class PlayRequest(BaseModel):
    """배속 streamed by the server (§10 item 14): it moves the cursor itself."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    mult: float = Field(default=1.0, ge=0.25, le=64.0)
    until: tuple[UntilCondition, ...] = ()
    res: str | None = Field(default=None, max_length=4)


# 1x = one decision bar every 0.24 s (what the phone's step loop did); events
# at most every 50 ms, several bars per event at high multipliers.
PLAY_BASE_S = 0.24
PLAY_FRAME_S = 0.05
PLAY_MAX_S = 30 * 60  # one stream at most (the phone reconnects)


def _serialized(fn: Callable[..., object]) -> Callable[..., object]:
    """One mutation at a time per session (stream steps vs. intents)."""

    @functools.wraps(fn)
    def wrapper(
        self: "ServerReplay", session_id: str, *args: object, **kw: object
    ) -> object:
        with self.session_lock(session_id):
            return fn(self, session_id, *args, **kw)

    return wrapper


class UndoRequest(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    from_seq: int = Field(ge=0)


class StepRequest(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    n: int | None = Field(default=None, ge=1, le=10_000)
    until: tuple[UntilCondition, ...] = ()
    # Chart resolution the client shows: the response carries its bars from
    # the bar that contained the previous cursor onwards.
    res: str | None = Field(default=None, max_length=4)


class ChartBars(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    res: str
    cursor_s: int
    bars: tuple[tuple[int, float, float, float, float, float], ...]
    history_count: int  # bars before D0 (indicator warm-up)
    partial_last: bool  # the last bar is still forming (cursor inside it)
    d0_open_s: int
    tz: str


class ServerInfo(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    decision_resolutions: tuple[str, ...]
    chart_resolutions: tuple[str, ...]
    hold_end_s: int | None
    last_cursor_s: int | None  # where trading ends (evaluation end)
    at_end: bool
    atr_price: float | None  # daily ATR in price (near-line band = 0.3×)
    # Price shown as 100 when the price mask is on: the D0 open for swing
    # (D0 is visible at the start), the close before D0 for scalp (the D0
    # open itself would leak the opening gap before it is revealed).
    ref_price: float | None = None
    # Orders act at a revealed decision bar's close: false right after locking,
    # until the first bar is out (the app then asks for 한 봉 ▶ first).
    orders_open: bool = True
    # Server replay: a bar was revealed since the lock (market buy/sell and fills
    # start here; limit/stop changes are allowed before it, §10 item 4).
    first_bar: bool = True


class VolumeProfile(BaseModel):
    """Volume by price over [from_s, to_s) from 1-minute bars up to the cursor."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    from_s: int
    to_s: int
    lo: float | None
    step: float | None
    rows: tuple[float, ...]
    poc: int | None
    bars: int  # bars used
    source: str  # "1m" / "1d" (Yahoo daily feed: no minutes)


class DrawingAnchor(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    t: int  # real unix seconds
    p: float = Field(gt=0)  # real price (not the masked display price)


class Drawing(BaseModel):
    """A chart drawing kept with the 판 (phone, iPad and review show the same)."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    kind: Literal["fib", "channel"]
    pts: tuple[DrawingAnchor, ...] = Field(min_length=2, max_length=3)
    extend: bool = False


class DrawingsDoc(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    drawings: tuple[Drawing, ...] = Field(default=(), max_length=60)


PROFILE_MAX_SPAN_S = 400 * DAY_S


def volume_profile(rows: Sequence[Row], count: int) -> tuple[float, float, list[float], int] | None:
    """Spread each bar's volume evenly over the price rows its range covers."""
    if not rows:
        return None
    lo = min(r[3] for r in rows)
    hi = max(r[2] for r in rows)
    if not hi > lo:
        return None
    step = (hi - lo) / count
    out = [0.0] * count
    for r in rows:
        if r[5] <= 0:
            continue
        first = min(count - 1, int((r[3] - lo) / step))
        last = min(count - 1, int((r[2] - lo) / step))
        share = r[5] / (last - first + 1)
        for i in range(first, last + 1):
            out[i] += share
    poc = max(range(count), key=out.__getitem__)
    return lo, step, out, poc


class ServerView(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    session: PracticeSessionView
    server: ServerInfo


class StepResult(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    session: PracticeSessionView
    server: ServerInfo
    stopped_by: str  # n / fill / near_line / session_end / ... / end
    moved_bars: int
    new_fills: tuple[Fill, ...]
    chart: ChartBars | None


def _tz_name(market: str) -> str:
    return {"kr": "Asia/Seoul", "us": "America/New_York"}.get(market, "UTC")


def _res_seconds(res: str) -> int:
    return resolution_seconds("D" if res == "1D" else res)


def _norm(res: str) -> str:
    value = res.strip().upper()
    return "D" if value == "1D" else value


def aggregate(
    rows: Sequence[Row],
    res: str,
    market: FeedMarket,
    *,
    daily_input: bool = False,
) -> list[list[float]]:
    """Bucket 1-minute (or daily) rows to ``res``.

    Intraday buckets are anchored at the session open (crypto: UTC midnight),
    like TradingView. Daily/weekly bars are stamped 00:00 UTC of the trading
    day (week: its Monday).
    """
    if not rows:
        return []
    out: list[list[float]] = []
    current: list[float] | None = None
    seconds = _res_seconds(res)
    for row in rows:
        start = _bucket(row[0], res, seconds, market, daily_input=daily_input)
        if current is not None and current[0] == start:
            current[2] = max(current[2], row[2])
            current[3] = min(current[3], row[3])
            current[4] = row[4]
            current[5] += row[5]
        else:
            current = [start, row[1], row[2], row[3], row[4], row[5]]
            out.append(current)
    return out


def _bucket(
    time_s: int, res: str, seconds: int, market: FeedMarket, *, daily_input: bool
) -> int:
    if res in {"D", "W"}:
        day = (
            datetime.fromtimestamp(time_s, UTC).date()
            if daily_input
            else trading_day(market, time_s)
        )
        if res == "W":
            day -= timedelta(days=day.weekday())
        return int(datetime.combine(day, datetime.min.time(), UTC).timestamp())
    day = trading_day(market, time_s)
    open_s = int(window(market, day).open_utc.timestamp())
    return open_s + (time_s - open_s) // seconds * seconds


class ServerReplay:
    """Server-replay sessions on top of PracticeService (same store/engine)."""

    def __init__(  # noqa: PLR0913
        self,
        practice: PracticeService,
        store: FilePracticeStore,
        bank: MobileBank,
        scalp_bank: FileProblemBank | None = None,
        *,
        rng: random.Random | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.practice: PracticeService = practice
        self.store: FilePracticeStore = store
        self.bank: MobileBank = bank
        self.scalp_bank: FileProblemBank | None = scalp_bank
        self._rng: random.Random = rng or random.Random()  # noqa: S311
        self._clock: Callable[[], datetime] = clock
        self._lock: threading.Lock = threading.Lock()
        self._session_locks: dict[str, threading.RLock] = {}
        self._feed_cache: OrderedDict[str, list[Row]] = OrderedDict()
        self._history_cache: OrderedDict[tuple[str, str], list[list[float]]] = (
            OrderedDict()
        )

    # ── feed bars ───────────────────────────────────────────────────────
    def session_lock(self, session_id: str) -> threading.RLock:
        with self._lock:
            lock = self._session_locks.get(session_id)
            if lock is None:
                lock = self._session_locks[session_id] = threading.RLock()
            return lock

    def _market(self, problem: PracticeProblem) -> FeedMarket:
        return problem.market  # type: ignore[return-value]

    def _daily_feed(self, problem: PracticeProblem) -> bool:
        return problem.price_source == YAHOO_SOURCE

    def feed_rows(self, session: PracticeSession) -> list[Row]:
        """All bars D0..last window (server only): 1-minute or Yahoo daily."""
        key = session.session_id
        with self._lock:
            cached = self._feed_cache.get(key)
            if cached is not None:
                self._feed_cache.move_to_end(key)
                return cached
        problem = session.problem
        windows = problem.windows
        if self._daily_feed(problem):
            series = self.bank.daily.by_day(problem.yahoo_symbol)
            rows = []
            for w in windows:
                row = series.get(w.day)
                if row is not None:
                    stamp = int(w.open_utc.timestamp())
                    rows.append((stamp, row[1], row[2], row[3], row[4], row[5]))
        else:
            first = int(windows[0].open_utc.timestamp())
            last = int(windows[-1].close_utc.timestamp()) + 60
            raw = self.bank.minutes.read(
                self._market(problem), problem.feed_symbol or "", first, last
            )
            opens = [int(w.open_utc.timestamp()) for w in windows]
            closes = [int(w.close_utc.timestamp()) for w in windows]
            rows = []
            for row in raw:
                i = bisect_right(opens, row[0]) - 1
                if i >= 0 and row[0] <= closes[i]:
                    rows.append(row)
        with self._lock:
            self._feed_cache[key] = rows
            while len(self._feed_cache) > 16:  # noqa: PLR2004
                self._feed_cache.popitem(last=False)
        return rows

    def _bar_len(self, problem: PracticeProblem) -> int:
        return DAY_S if self._daily_feed(problem) else 60

    def window_ends(self, session: PracticeSession) -> list[int]:
        """Cursor value at which each window's last bar is public."""
        problem = session.problem
        if self._daily_feed(problem):
            return [int(w.close_utc.timestamp()) for w in problem.windows]
        times = [r[0] for r in self.feed_rows(session)]
        ends: list[int] = []
        for w in problem.windows:
            open_s = int(w.open_utc.timestamp())
            close_s = int(w.close_utc.timestamp())
            i = bisect_right(times, close_s) - 1
            last = times[i] if i >= 0 and times[i] >= open_s else close_s - 60
            ends.append(last + 60)
        return ends

    def window_firsts(self, session: PracticeSession, res: str) -> list[int]:
        """Cursor value after the first decision bar of each window."""
        positions = self.positions(session, res)
        ends = self.window_ends(session)
        firsts: list[int] = []
        lower = 0
        for end in ends:
            i = bisect_right(positions, lower)
            firsts.append(
                positions[i] if i < len(positions) and positions[i] <= end else end
            )
            lower = end
        return firsts

    def revealed(self, session: PracticeSession, cursor: int) -> list[Row]:
        rows = self.feed_rows(session)
        bar_len = self._bar_len(session.problem)
        ends = self._session_end_map(session)
        out: list[Row] = []
        for row in rows:
            end = min(row[0] + bar_len, ends.get(row[0], row[0] + bar_len))
            if end <= cursor:
                out.append(row)
            else:
                break
        return out

    def _session_end_map(self, session: PracticeSession) -> dict[int, int]:
        """Daily feed: a day's bar ends at its session close."""
        if not self._daily_feed(session.problem):
            return {}
        return {
            int(w.open_utc.timestamp()): int(w.close_utc.timestamp())
            for w in session.problem.windows
        }

    # ── positions (where the cursor may stop) ──────────────────────────────
    def positions(self, session: PracticeSession, res: str) -> list[int]:
        """Cursor values after each decision bar (sorted)."""
        problem = session.problem
        market = self._market(problem)
        rows = self.feed_rows(session)
        if self._daily_feed(problem):
            return [int(w.close_utc.timestamp()) for w in problem.windows]
        seconds = _res_seconds(res)
        out: list[int] = []
        last_bucket: int | None = None
        for row in rows:
            bucket = _bucket(row[0], res, seconds, market, daily_input=False)
            if res in {"D", "W"}:
                bucket = int(
                    window(market, trading_day(market, row[0])).open_utc.timestamp()
                )
            end = row[0] + 60
            if bucket == last_bucket:
                out[-1] = end
            else:
                out.append(end)
                last_bucket = bucket
        return out

    # ── session lifecycle ───────────────────────────────────────────────
    def create(self, payload: ServerSessionCreate) -> PracticeSession:
        if not STYLE_PRESETS[payload.style].enabled:
            raise PracticeError(PracticeErrorCode.STYLE_UNAVAILABLE)
        market = payload.market
        if market == "any":
            market = self._rng.choice(("kr", "us", "crypto"))
        played = self.store.played_problem_ids()
        if payload.style is PracticeStyle.SWING:
            problem = self._swing_problem(market, payload, played)
        else:
            problem = self._scalp_problem(market, payload.mode, played)
        if problem is None:
            raise PracticeError(PracticeErrorCode.NO_PROBLEM)
        asked = payload.options or ServerOptionsCreate()
        options = ServerOptions(
            mask_symbol=asked.mask_symbol,
            mask_date=asked.mask_date,
            mask_price=market == "crypto"
            if asked.mask_price is None
            else asked.mask_price,
        )
        start = problem.windows[1 if payload.style is PracticeStyle.SWING else 0]
        session = PracticeSession(
            session_id=secrets.token_hex(12),
            created_at_utc=self._clock(),
            phase=SessionPhase.ISSUED,
            style=payload.style,
            problem=problem,
            feed="server",
            cursor_s=int(start.open_utc.timestamp()),
            server_options=options,
        )
        if payload.style is PracticeStyle.SWING:
            session = session.model_copy(
                update={"history_bars": self._swing_history(problem)},
            )
        return self.store.save(session)

    def _scalp_problem(
        self, market: str, mode: IssueMode, played: frozenset[str]
    ) -> PracticeProblem | None:
        for _ in range(5):
            if mode == "big_move":
                problems = self.scalp_bank.load().problems if self.scalp_bank else ()
                pick = self.bank.pick_big_move(market, self._rng, played, problems)  # type: ignore[arg-type]
            else:
                pick = self.bank.pick_random(market, self._rng, played)  # type: ignore[arg-type]
            if pick is None:
                return None
            problem = self.bank.to_problem(pick)
            if problem is not None:
                return problem
            played = played | {f"{pick.market}-{pick.code}-{pick.day.isoformat()}"}
        return None

    # swing ------------------------------------------------------------------
    def _swing_problem(
        self, market: str, payload: ServerSessionCreate, played: frozenset[str]
    ) -> PracticeProblem | None:
        if payload.mode == "setup":
            if market == "crypto":
                return None
            # pick_swing (stratified) from the swing bank, then attach a feed
            for _ in range(5):
                problem = self.practice._pick_swing(market, payload.setup, played)  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
                if problem is None:
                    return None
                code = problem.tv_symbol.split(":")[-1]
                return self._with_swing_feed(problem, code, "setup", None)
            return None
        for _ in range(5):
            pick = self.bank.pick_random(market, self._rng, played, days_needed=1)  # type: ignore[arg-type]
            if pick is None:
                return None
            problem = self._random_swing(pick)
            if problem is not None:
                return problem
            played = played | {f"sw-{pick.market}-{pick.code}-{pick.day.isoformat()}"}
        return None

    def _swing_days(self, market: FeedMarket, day: date) -> tuple[date, ...] | None:
        if market == "crypto":
            return tuple(day + timedelta(days=i) for i in range(SWING_WINDOWS))
        calendar = self.bank.calendar(market)
        i = bisect_left(calendar, day)
        if i >= len(calendar) or calendar[i] != day:
            return None
        days = tuple(calendar[i : i + SWING_WINDOWS])
        return days if len(days) == SWING_WINDOWS else None

    def _random_swing(self, pick: Pick) -> PracticeProblem | None:
        days = self._swing_days(pick.market, pick.day)
        if days is None:
            return None
        history = self.bank.daily_before(pick, count=60)
        if len(history) < 25 or history[-1].day != pick.day:  # noqa: PLR2004
            return None
        atr14 = _atr(history, 14)
        d0 = history[-1]
        if atr14 is None or d0.close <= 0:
            return None
        atr_ratio = atr14 / d0.close
        leader = pick.leader
        conditions = (
            (
                f"{leader.theme_label} 대장주 {leader.rank}위"
                f" (D0 전날까지 60일 베타·거래대금 기준)"
            )
            if leader and pick.market != "crypto"
            else "코인 무작위 날짜",
        )
        detail = SwingDetail(
            setup=PracticeSetup.NONE,
            conditions=conditions,
            atr_ratio=round(atr_ratio, 6),
            stops=default_stops(PracticeSetup.NONE, 0.0, atr_ratio),
            seed_ratios=tuple(round(b.close / d0.close, 6) for b in history[-20:-1]),
            reference_r=0.0,
            reference_bucket="flat",
        )
        atr20 = atr_before(history, len(history) - 1)
        problem = PracticeProblem(
            problem_id=f"sw-{pick.market}-{pick.code}-{pick.day.isoformat()}",
            market=pick.market,
            kind="stock",
            tv_symbol=pick.tv_symbol,
            yahoo_symbol=pick.yahoo or pick.code,
            name=pick.name[:80],
            day=pick.day,
            style=PracticeStyle.SWING,
            windows=tuple(window(pick.market, d) for d in days),
            atr20_pct=round(atr_ratio * 100.0, 6),
            range_atr=round((d0.high - d0.low) / atr20, 4) if atr20 else 0.0,
            excursion_atr=0.0,
            day_type=_classify(d0),
            daily_open=d0.open,
            swing=detail,
            leader=leader,
        )
        return self._with_swing_feed(problem, pick.code, "random", leader)

    def _with_swing_feed(
        self,
        problem: PracticeProblem,
        code: str,
        mode: IssueMode,
        leader: object,
    ) -> PracticeProblem:
        market = self._market(problem)
        if market == "crypto":
            source = "binance_spot_1m"
        else:
            covered = self.bank.covered(market, code)
            source = (
                "toss_1m"
                if all(w.day in covered for w in problem.windows)
                else YAHOO_SOURCE
            )
        update: dict[str, object] = {
            "issue_mode": mode,
            "price_source": source,
            "feed_symbol": code,
        }
        if leader is not None:
            update["leader"] = leader
        return problem.model_copy(update=update)

    def _swing_history(
        self, problem: PracticeProblem
    ) -> tuple[tuple[int, float, float, float, float, float | None], ...]:
        """Daily bars before D0 (MA exits), stamped at their session open."""
        market = self._market(problem)
        if market == "crypto":
            bars = [
                b
                for b in self.bank.crypto_daily(problem.feed_symbol or "")
                if b.day < problem.day
            ][-SWING_HISTORY_DAYS:]
            return tuple(
                (
                    int(window(market, b.day).open_utc.timestamp()),
                    b.open,
                    b.high,
                    b.low,
                    b.close,
                    b.volume,
                )
                for b in bars
            )
        series = self.bank.daily.by_day(problem.yahoo_symbol)
        days = [d for d in sorted(series) if d < problem.day][-SWING_HISTORY_DAYS:]
        return tuple(
            (
                int(window(market, d).open_utc.timestamp()),
                series[d][1],
                series[d][2],
                series[d][3],
                series[d][4],
                series[d][5],
            )
            for d in days
        )

    # ── views ─────────────────────────────────────────────────────────────
    def get(self, session_id: str) -> PracticeSession:
        session = self.practice.get(session_id)
        if session.feed != "server":
            raise PracticeError(PracticeErrorCode.NOT_TRADING, "not_server_feed")
        return session

    # ── drawings (stored beside the session file, never read by scoring) ─────
    def _drawings_path(self, session_id: str) -> Path:
        return self.store.directory.parent / "server_drawings" / f"{session_id}.json"

    def drawings(self, session_id: str) -> DrawingsDoc:
        self.get(session_id)
        path = self._drawings_path(session_id)
        if not path.exists():
            return DrawingsDoc()
        return DrawingsDoc.model_validate_json(path.read_text(encoding="utf-8"))

    def save_drawings(self, session_id: str, doc: DrawingsDoc) -> DrawingsDoc:
        self.get(session_id)
        path = self._drawings_path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(doc.model_dump_json(), encoding="utf-8")
        tmp.replace(path)
        return doc

    def decision_resolutions(self, session: PracticeSession) -> tuple[str, ...]:
        problem = session.problem
        if self._daily_feed(problem):
            return ("D",)
        if session.style is PracticeStyle.SWING:
            return decision_resolutions_for(problem)
        return STYLE_PRESETS[session.style].decision_resolutions

    def chart_resolutions(self, session: PracticeSession) -> tuple[str, ...]:
        if self._daily_feed(session.problem):
            return ("D", "W")
        return CHART_RESOLUTIONS

    def info(self, session: PracticeSession) -> ServerInfo:
        plan = session.plan
        hold_end = plan_hold_end(session, plan) if plan is not None else None
        last = self._last_trading_cursor(session) if plan is not None else None
        return ServerInfo(
            decision_resolutions=self.decision_resolutions(session),
            chart_resolutions=self.chart_resolutions(session),
            hold_end_s=hold_end,
            last_cursor_s=last,
            at_end=last is not None
            and session.cursor_s is not None
            and session.cursor_s >= last,
            atr_price=self._atr_price(session),
            ref_price=self._ref_price(session),
            orders_open=session.phase is SessionPhase.TRADING,
            first_bar=session.phase is SessionPhase.TRADING
            and self._decision_bar(session) is not None,
        )

    def view(self, session: PracticeSession) -> ServerView:
        return ServerView(
            session=self.practice.view(session), server=self.info(session)
        )

    def _ref_price(self, session: PracticeSession) -> float | None:
        problem = session.problem
        d0_open = int(problem.windows[0].open_utc.timestamp())
        if problem.swing is not None:
            rows = self.feed_rows(session)
            first = next((r for r in rows if r[0] >= d0_open), None)
            return first[1] if first else None
        history = self._history(session, "D" if self._daily_feed(problem) else "1")
        if history:
            return float(history[-1][4])
        rows = self.feed_rows(session)
        return rows[0][1] if rows else None

    def _atr_price(self, session: PracticeSession) -> float | None:
        problem = session.problem
        rows = self.feed_rows(session)
        if not rows:
            return None
        if problem.swing is not None:
            d0 = [
                r for r in rows if r[0] < int(problem.windows[1].open_utc.timestamp())
            ]
            ref = d0[-1][4] if d0 else rows[0][1]
            return round(problem.swing.atr_ratio * ref, 6)
        return round(problem.atr20_pct / 100.0 * rows[0][1], 6)

    # ── plan / intents ────────────────────────────────────────────────────
    @_serialized  # type: ignore[arg-type]
    def lock_plan(self, session_id: str, payload: ServerPlanCreate) -> PracticeSession:
        session = self.get(session_id)
        decision = _norm(
            payload.decision_resolution or self.decision_resolutions(session)[0]
        )
        if decision not in self.decision_resolutions(session):
            raise PracticeError(PracticeErrorCode.RESOLUTION_INVALID)
        cursor = session.cursor_s or 0
        plan = PlanCreate(
            **payload.model_dump(exclude={"decision_resolution"}),
            decision_resolution=decision,
            replay=ReplaySnapshot(replay_time_s=cursor, resolution=decision),
        )
        locked = self.practice.lock_plan(session_id, plan)
        return self._sync_bars(locked, cursor)

    def _last_trading_cursor(self, session: PracticeSession) -> int:
        plan = session.plan
        assert plan is not None  # noqa: S101
        hold_end = plan_hold_end(session, plan)
        positions = self.positions(session, plan.decision_resolution)
        before = [
            p for p in positions if p - self._bar_len(session.problem) <= hold_end
        ]
        if self._daily_feed(session.problem):
            before = [p for p in positions if p <= hold_end]
        return before[-1] if before else (session.cursor_s or 0)

    def _decision_bar(self, session: PracticeSession) -> ReplayBar | None:
        """The last revealed decision bar (intents act at its close)."""
        plan = session.plan
        assert plan is not None  # noqa: S101
        cursor = session.cursor_s or 0
        revealed = self.revealed(session, cursor)
        if not revealed:
            return None
        market = self._market(session.problem)
        res = plan.decision_resolution
        if self._daily_feed(session.problem):
            last = revealed[-1]
            return ReplayBar(
                time_s=last[0],
                open=last[1],
                high=last[2],
                low=last[3],
                close=last[4],
                volume=last[5],
            )
        if res in {"D", "W"}:
            day = trading_day(market, revealed[-1][0])
            start = int(window(market, day).open_utc.timestamp())
        else:
            start = _bucket(
                revealed[-1][0], res, _res_seconds(res), market, daily_input=False
            )
        part = [r for r in revealed if r[0] >= start]
        return ReplayBar(
            time_s=start,
            open=part[0][1],
            high=max(r[2] for r in part),
            low=min(r[3] for r in part),
            close=part[-1][4],
            volume=sum(r[5] for r in part),
        )

    @_serialized  # type: ignore[arg-type]
    def add_intent(
        self, session_id: str, payload: ServerIntentCreate
    ) -> PracticeSession:
        session = self.get(session_id)
        if session.plan is None or session.phase is not SessionPhase.TRADING:
            raise PracticeError(
                PracticeErrorCode.FINISHED
                if session.phase is SessionPhase.FINISHED
                else PracticeErrorCode.NOT_TRADING,
            )
        bar = self._decision_bar(session)
        if bar is None:
            return self._add_preopen(session, payload)
        live = self.practice.view(session).live
        intents = self._translate(payload, bar, live)
        snapshot = ReplaySnapshot(
            replay_time_s=session.cursor_s or 0,
            resolution=session.plan.decision_resolution,
            bar=bar,
        )
        for kind, extra in intents:
            data = payload.model_dump(exclude={"kind"}) | extra
            session = self.practice.add_intent(
                session_id,
                IntentCreate(kind=kind, replay=snapshot, **data),  # type: ignore[arg-type]
            )
        return session

    def _add_preopen(
        self, session: PracticeSession, payload: ServerIntentCreate
    ) -> PracticeSession:
        """Before the first bar: orders may be placed/moved, nothing fills yet."""
        plan = session.plan
        assert plan is not None  # noqa: S101
        if payload.kind in {"buy", "sell"}:
            raise PracticeError(PracticeErrorCode.BAR_REQUIRED)
        ref = self._ref_price(session)
        if ref is None:
            raise PracticeError(PracticeErrorCode.BAR_REQUIRED)
        snapshot = ReplaySnapshot(
            replay_time_s=session.cursor_s or 0,
            resolution=plan.decision_resolution,
        )
        return self.practice.add_preopen_intent(
            session.session_id,
            IntentCreate(
                kind=payload.kind,
                replay=snapshot,
                **payload.model_dump(exclude={"kind"}),
            ),
            ref,
        )

    def _undone_path(self, session_id: str) -> Path:
        return self.store.directory.parent / "server_undone" / f"{session_id}.jsonl"

    @_serialized  # type: ignore[arg-type]
    def undo(self, session_id: str, from_seq: int) -> PracticeSession:
        """되돌리기: drop intents from seq on while the cursor has not moved.

        They leave the score (removed from the session) and are kept in
        practice/server_undone/<id>.jsonl as a record.
        """
        session = self.get(session_id)
        updated, dropped = self.practice.drop_intents(
            session_id, from_seq, session.cursor_s or 0
        )
        path = self._undone_path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for intent in dropped:
                fh.write(intent.model_dump_json() + "\n")
        return self._sync_bars(updated, updated.cursor_s or 0)

    def undone(self, session_id: str) -> list[dict[str, object]]:
        path = self._undone_path(session_id)
        if not path.exists():
            return []
        lines = path.read_text("utf-8").splitlines()
        return [json.loads(line) for line in lines if line]

    @staticmethod
    def _translate(
        payload: ServerIntentCreate, bar: ReplayBar, live: LiveState | None
    ) -> list[tuple[str, dict[str, object]]]:
        """Drag semantics: a buy line dragged above the price fills now."""
        kind = payload.kind
        if kind == "move_order":
            if payload.order_id is None or payload.price is None:
                raise PracticeError(PracticeErrorCode.ORDER_NOT_PENDING)
            order = next(
                (
                    o
                    for o in (live.pending if live else ())
                    if o.order_id == payload.order_id
                ),
                None,
            )
            if order is None:
                raise PracticeError(PracticeErrorCode.ORDER_NOT_PENDING)
            buy = order.units > 0
            # a limit crosses when dragged through the price; a 조건부 (buy
            # above / sell below) when dragged back to the other side
            through = buy != order.trigger
            crosses = payload.price >= bar.close if through else payload.price <= bar.close
            if crosses:
                return [
                    ("cancel", {"price": None}),
                    (
                        "buy" if buy else "sell",
                        {
                            "fraction": round(abs(order.units), 6),
                            "order_id": None,
                            "price": None,
                        },
                    ),
                ]
            return [("move_order", {})]
        if kind == "place_limit":
            if (
                payload.price is None
                or payload.fraction is None
                or payload.side is None
            ):
                raise PracticeError(PracticeErrorCode.FRACTION_REQUIRED)
            buy = payload.side == "buy"
            crosses = payload.price >= bar.close if buy else payload.price <= bar.close
            if crosses:
                return [("buy" if buy else "sell", {"price": None, "side": None})]
            return [("place_limit", {})]
        if kind == "place_trigger":
            if (
                payload.price is None
                or payload.fraction is None
                or payload.side is None
            ):
                raise PracticeError(PracticeErrorCode.FRACTION_REQUIRED)
            buy = payload.side == "buy"
            # already reached: a buy trigger at or below the price fills now
            crosses = payload.price <= bar.close if buy else payload.price >= bar.close
            if crosses:
                return [("buy" if buy else "sell", {"price": None, "side": None})]
            return [("place_trigger", {})]
        return [(kind, {})]

    # ── stepping ────────────────────────────────────────────────────────────
    @_serialized  # type: ignore[arg-type]
    def step(self, session_id: str, payload: StepRequest) -> StepResult:
        session = self.get(session_id)
        plan = session.plan
        if plan is None or session.phase is not SessionPhase.TRADING:
            raise PracticeError(
                PracticeErrorCode.FINISHED
                if session.phase is SessionPhase.FINISHED
                else PracticeErrorCode.NOT_TRADING,
            )
        cursor = session.cursor_s or 0
        last = self._last_trading_cursor(session)
        positions = [
            p for p in self.positions(session, plan.decision_resolution) if p <= last
        ]
        start = bisect_right(positions, cursor)
        remaining = positions[start:]
        before_live = self.practice.view(session).live
        old_fills = len(before_live.fills) if before_live else 0
        if not remaining:
            target, reason = cursor, "end"
        elif payload.n is not None and not payload.until:
            index = min(payload.n, len(remaining)) - 1
            target = remaining[index]
            reason = "n" if index + 1 == payload.n else "end"
        else:
            target, reason = self._until(session, remaining, payload, before_live)
        moved = bisect_right(positions, target) - start
        updated = self._sync_bars(session, target)
        live = self.practice.view(updated).live
        fills = live.fills[old_fills:] if live else ()
        chart = (
            self.chart(updated, _norm(payload.res), since=cursor)
            if payload.res
            else None
        )
        return StepResult(
            session=self.practice.view(updated),
            server=self.info(updated),
            stopped_by=reason,
            moved_bars=max(0, moved),
            new_fills=tuple(fills),
            chart=chart,
        )

    def play(self, session_id: str, payload: PlayRequest) -> Iterator[str]:
        """Server-sent events: one StepResult per frame until a stop condition.

        Never ahead of the cursor: each event carries only the bars the step
        just revealed. The client closes the stream to pause.
        """
        interval = PLAY_BASE_S / payload.mult
        start = time.monotonic()
        sent = 0
        while (elapsed := time.monotonic() - start) < PLAY_MAX_S:
            n = int(elapsed / interval) + 1 - sent
            if n <= 0:
                time.sleep(max(PLAY_FRAME_S, sent * interval - elapsed))
                continue
            try:
                result = self.step(
                    session_id,
                    StepRequest(n=n, until=payload.until, res=payload.res),
                )
            except PracticeError as error:
                body = json.dumps({"code": error.code.value})
                yield f"event: error\ndata: {body}\n\n"
                return
            sent += n
            yield f"data: {result.model_dump_json()}\n\n"
            if result.stopped_by != "n" or result.server.at_end:
                return
            time.sleep(PLAY_FRAME_S)

    def _until(
        self,
        session: PracticeSession,
        remaining: list[int],
        payload: StepRequest,
        live: LiveState | None,
    ) -> tuple[int, str]:
        conditions = set(payload.until)
        limit = len(remaining) if payload.n is None else min(len(remaining), payload.n)
        plan = session.plan
        assert plan is not None  # noqa: S101
        cursor = session.cursor_s or 0
        fill_at = (
            self._next_fill_reveal(session, cursor) if "fill" in conditions else None
        )
        ends = set(self.window_ends(session))
        next_open = None
        if "next_open" in conditions:
            next_open = min(
                (
                    f
                    for f in self.window_firsts(session, plan.decision_resolution)
                    if f > cursor
                ),
                default=None,
            )
        lines: list[float] = []
        if "near_line" in conditions and live is not None:
            lines = [o.price for o in live.pending]
            if live.stop is not None and live.position_units != 0:
                lines.append(live.stop)
        band = NEAR_LINE_ATR * (self._atr_price(session) or 0.0)
        rows = self.feed_rows(session)
        times = [r[0] for r in rows]
        bar_len = self._bar_len(session.problem)
        check_near = bool(lines) and band > 0
        prev_near = (
            self._near(rows, times, cursor - bar_len, cursor, lines, band)
            if check_near
            else False
        )
        previous = cursor
        for position in remaining[:limit]:
            if fill_at is not None and position >= fill_at:
                return position, "fill"
            if check_near:
                near = self._near(
                    rows,
                    times,
                    previous - bar_len + 1,
                    position - bar_len + 1,
                    lines,
                    band,
                )
                if near and not prev_near:
                    return position, "near_line"
                prev_near = near
            if conditions & {"session_end", "day_end"} and position in ends:
                return position, "session_end"
            if next_open is not None and position >= next_open:
                return position, "next_open"
            if "+1h" in conditions and position >= cursor + 3_600:
                return position, "+1h"
            if "+4h" in conditions and position >= cursor + 14_400:
                return position, "+4h"
            previous = position
        reason = "n" if payload.n is not None and limit == payload.n else "end"
        return remaining[limit - 1], reason

    @staticmethod
    def _near(
        rows: Sequence[Row],
        times: list[int],
        start: int,
        end: int,
        lines: list[float],
        band: float,
    ) -> bool:
        lo_i = bisect_left(times, start)
        hi_i = bisect_left(times, end)  # rows starting in [start, end)
        part = rows[lo_i:hi_i]
        if not part:
            return False
        low = min(r[3] for r in part)
        high = max(r[2] for r in part)
        return any(low - band <= line <= high + band for line in lines)

    def _next_fill_reveal(self, session: PracticeSession, cursor: int) -> int | None:
        """When the first fill after the cursor becomes public (engine on all bars)."""
        plan = session.plan
        assert plan is not None  # noqa: S101
        everything = self._sync_bars(session, 2**40, save=False)
        result = simulate(live_input(everything, plan))
        scoring = scoring_resolution(session, plan)
        bar_len = (
            self._bar_len(session.problem)
            if scoring == "1" or self._daily_feed(session.problem)
            else _res_seconds(scoring)
        )
        for fill in result.live.fills:
            reveal = fill.time_s + bar_len
            if self._daily_feed(session.problem) or scoring == "D":
                day = trading_day(self._market(session.problem), fill.time_s)
                w = next((w for w in session.problem.windows if w.day == day), None)
                if w is not None:
                    reveal = int(w.close_utc.timestamp())
            if reveal > cursor:
                return reveal
        return None

    def _sync_bars(
        self, session: PracticeSession, cursor: int, *, save: bool = True
    ) -> PracticeSession:
        """Put the revealed bars into the session at the scoring resolution."""
        plan = session.plan
        problem = session.problem
        revealed = self.revealed(session, cursor)
        scoring = scoring_resolution(session, plan) if plan is not None else "1"
        market = self._market(problem)
        if self._daily_feed(problem) or scoring == "1":
            rows = revealed
        else:
            rows = self._complete(revealed, scoring, market, cursor, problem)
        bars = merge_bars((), [tuple(r) for r in rows], problem.windows)
        update: dict[str, object] = {"bars": to_rows(bars)}
        if save:
            update["cursor_s"] = cursor
        updated = session.model_copy(update=update)
        return self.store.save(updated) if save else updated

    def _complete(
        self,
        rows: Sequence[Row],
        res: str,
        market: FeedMarket,
        cursor: int,
        problem: PracticeProblem,
    ) -> list[list[float]]:
        """Scoring bars from 1-minute rows: only buckets that are complete."""
        buckets = aggregate(rows, res, market)
        if res == "D":
            # daily scoring bars are stamped at the session open
            for b in buckets:
                day = datetime.fromtimestamp(int(b[0]), UTC).date()
                b[0] = int(window(market, day).open_utc.timestamp())
        if not buckets:
            return []
        last = buckets[-1]
        seconds = _res_seconds(res)
        ends = {
            int(w.open_utc.timestamp()): int(w.close_utc.timestamp())
            for w in problem.windows
        }
        day_close = None
        for open_s, close_s in ends.items():
            if open_s <= last[0] <= close_s:
                day_close = close_s
        complete = cursor >= last[0] + seconds or (
            day_close is not None and cursor > day_close
        )
        return buckets if complete else buckets[:-1]

    # ── chart ─────────────────────────────────────────────────────────────
    def chart(  # noqa: PLR0913
        self,
        session: PracticeSession,
        res: str,
        since: int | None = None,
        until: int | None = None,
    ) -> ChartBars:
        res = _norm(res)
        if res not in self.chart_resolutions(session):
            raise PracticeError(PracticeErrorCode.RESOLUTION_INVALID)
        problem = session.problem
        market = self._market(problem)
        cursor = session.cursor_s or 0
        if session.phase is SessionPhase.FINISHED:
            cursor = max(cursor, self._review_cursor(session))
        if until is not None:
            # Review (매매 다시 보기): the chart as it was at an earlier cursor.
            cursor = min(cursor, until)
        d0_open = int(problem.windows[0].open_utc.timestamp())
        history = self._history(session, res)
        revealed = self.revealed(session, cursor)
        daily_feed = self._daily_feed(problem)
        if daily_feed:
            live = aggregate(revealed, res, market, daily_input=False)
        else:
            live = aggregate(revealed, res, market)
        bars = [*history, *[b for b in live if not history or b[0] > history[-1][0]]]
        partial = False
        if live and revealed and not daily_feed:
            day = trading_day(market, revealed[-1][0])
            day_end = next(
                (
                    end
                    for w, end in zip(
                        problem.windows, self.window_ends(session), strict=True
                    )
                    if w.day == day
                ),
                cursor,
            )
            if res in {"D", "W"}:
                partial = cursor < day_end
            else:
                partial = cursor < min(live[-1][0] + _res_seconds(res), day_end)
        if since is not None:
            cut = self._bucket_of(max(since - 1, 0), res, market, daily_feed=daily_feed)
            bars = [b for b in bars if b[0] >= cut]
        return ChartBars(
            res=res,
            cursor_s=cursor,
            bars=tuple(
                (
                    int(b[0]),
                    float(b[1]),
                    float(b[2]),
                    float(b[3]),
                    float(b[4]),
                    float(b[5]),
                )
                for b in bars
            ),
            history_count=len(history) if since is None else 0,
            partial_last=partial,
            d0_open_s=d0_open,
            tz=_tz_name(market),
        )

    @staticmethod
    def _bucket_of(
        time_s: int, res: str, market: FeedMarket, *, daily_feed: bool
    ) -> int:
        if res in {"D", "W"}:
            del daily_feed  # bars are stamped inside their trading day
            day = trading_day(market, time_s)
            if res == "W":
                day -= timedelta(days=day.weekday())
            return int(datetime.combine(day, datetime.min.time(), UTC).timestamp())
        return _bucket(time_s, res, _res_seconds(res), market, daily_input=False)

    def _review_cursor(self, session: PracticeSession) -> int:
        ends = self.window_ends(session)
        return ends[-1] if ends else 0

    def _history(self, session: PracticeSession, res: str) -> list[list[float]]:
        """Bars before D0 for indicator warm-up (fixed per session/res)."""
        key = (session.session_id, res)
        with self._lock:
            cached = self._history_cache.get(key)
            if cached is not None:
                return cached
        problem = session.problem
        market = self._market(problem)
        need = CRYPTO_HISTORY_BARS if market == "crypto" else STOCK_HISTORY_BARS
        d0_open = int(problem.windows[0].open_utc.timestamp())
        if res in {"D", "W"}:
            days_needed = need * (7 if res == "W" else 1)
            if market == "crypto":
                daily = [
                    b
                    for b in self.bank.crypto_daily(problem.feed_symbol or "")
                    if b.day < problem.day
                ][-days_needed:]
                rows = [
                    (
                        int(
                            datetime.combine(
                                b.day, datetime.min.time(), UTC
                            ).timestamp()
                        ),
                        b.open,
                        b.high,
                        b.low,
                        b.close,
                        b.volume or 0.0,
                    )
                    for b in daily
                ]
            else:
                series = self.bank.daily.by_day(problem.yahoo_symbol)
                days = [d for d in sorted(series) if d < problem.day][-days_needed:]
                rows = [series[d] for d in days if series[d][5] > 0]
            out = aggregate(rows, res, market, daily_input=True)
        else:
            minutes = int(res)
            if market == "crypto":
                span_days = math.ceil(need * minutes / 1440) + 2
            else:
                per_day = 390 if market == "us" else 391
                span_days = math.ceil(need * minutes / per_day * 7 / 5) + 5
            start = d0_open - span_days * DAY_S
            raw = self.bank.minutes.read(
                market, problem.feed_symbol or "", start, d0_open
            )
            out = aggregate(raw, res, market)[-need:]
        with self._lock:
            self._history_cache[key] = out
            while len(self._history_cache) > 64:  # noqa: PLR2004
                self._history_cache.popitem(last=False)
        return out

    def profile(
        self, session: PracticeSession, from_s: int, to_s: int, count: int = 75
    ) -> VolumeProfile:
        """Volume profile of the visible range, never past the cursor."""
        problem = session.problem
        cursor = session.cursor_s or 0
        if session.phase is SessionPhase.FINISHED:
            cursor = max(cursor, self._review_cursor(session))
        to_s = min(to_s, cursor)
        from_s = max(from_s, to_s - PROFILE_MAX_SPAN_S)
        d0_open = int(problem.windows[0].open_utc.timestamp())
        daily_feed = self._daily_feed(problem)
        rows: list[Row] = []
        if from_s < d0_open and not daily_feed:
            rows.extend(
                self.bank.minutes.read(
                    self._market(problem),
                    problem.feed_symbol or "",
                    from_s,
                    min(to_s, d0_open),
                )
            )
        rows.extend(
            r for r in self.revealed(session, cursor) if from_s <= r[0] < to_s
        )
        result = volume_profile(rows, count) if from_s < to_s else None
        lo, step, values, poc = result or (None, None, [], None)
        return VolumeProfile(
            from_s=from_s,
            to_s=to_s,
            lo=lo,
            step=step,
            rows=tuple(round(v, 4) for v in values),
            poc=poc,
            bars=len(rows),
            source="1d" if daily_feed else "1m",
        )

    # ── finish ──────────────────────────────────────────────────────────────
    @_serialized  # type: ignore[arg-type]
    def finish(self, session_id: str) -> PracticeSession:
        session = self.get(session_id)
        plan = session.plan
        if plan is None:
            raise PracticeError(PracticeErrorCode.NOT_LOCKED)
        if session.phase is SessionPhase.FINISHED:
            raise PracticeError(PracticeErrorCode.FINISHED)
        # Reveal the whole problem to the scorer (swing rules may run to D90).
        end = (
            self._review_cursor(session)
            if session.style is PracticeStyle.SWING
            else self._last_trading_cursor(session)
        )
        synced = self._sync_bars(session, end)
        scoring = scoring_resolution(synced, plan)
        finished = self.practice.finish(
            session_id, BarsUpload(resolution=scoring, bars=(), final=True)
        )
        review = self._review_cursor(finished)
        return self.store.save(finished.model_copy(update={"cursor_s": review}))


def _atr(bars: Sequence[object], length: int) -> float | None:
    """Simple ATR(length) of the bars before the last one (cache ratio)."""
    if len(bars) < length + 2:
        return None
    ranges = []
    for i in range(len(bars) - length - 1, len(bars) - 1):
        bar = bars[i]
        prev = bars[i - 1]
        ranges.append(
            max(
                bar.high - bar.low,  # type: ignore[attr-defined]
                abs(bar.high - prev.close),  # type: ignore[attr-defined]
                abs(bar.low - prev.close),  # type: ignore[attr-defined]
            ),
        )
    return sum(ranges) / len(ranges)


def _classify(bar: object) -> object:
    from fractal_journal.practice_bank import classify_day  # noqa: PLC0415

    return classify_day(bar)  # type: ignore[arg-type]


__all__ = [
    "CRYPTO_SYMBOLS",
    "ChartBars",
    "ServerIntentCreate",
    "ServerPlanCreate",
    "ServerReplay",
    "ServerSessionCreate",
    "ServerView",
    "StepRequest",
    "StepResult",
    "aggregate",
    "daily_from_minutes",
]
