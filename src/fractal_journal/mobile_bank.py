"""Issuing for the server replay (mobile, docs/mobile-replay.md §4).

Default "random" mode for stocks: market → random trading day with 1-minute
bars → random theme → that day's theme leader (rank 1; rank 2·3 when the
leader has no 1-minute bars; another theme when none has). The leader is
recomputed as of the day before D0 (theme_leaders), never today's leader.
Crypto: BTC·ETH·SOL at random, random UTC day.

Options kept from the TradingView flow: scalp "big_move" (range ≥ 2.5 × ATR20,
crypto 2.0) and swing "setup" (the swing bank). Swing random is issued in the
service (it needs the swing helpers).
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from fractal_journal.minute_store import (
    FeedMarket,
    MinuteStore,
    Row,
    session_open_close,
)
from fractal_journal.practice_bank import (
    ATR_WINDOW,
    DEFAULT_MIN_RANGE_ATR,
    DailyBar,
    atr_before,
    classify_day,
    is_irregular_session,
)
from fractal_journal.practice_models import (
    DailySummary,
    LeaderInfo,
    PracticeProblem,
    PracticeStyle,
    SessionWindow,
)
from fractal_journal.theme_leaders import (
    LEADER_BASIS,
    DailyData,
    LeaderRow,
    Member,
    Theme,
    leaders_on,
)

# minutes of the session before D0 needed for a scalp problem (empty chart otherwise)
MIN_PREV_MINUTES = 30

CRYPTO_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
CRYPTO_NAMES = {"BTCUSDT": "비트코인", "ETHUSDT": "이더리움", "SOLUSDT": "솔라나"}
CRYPTO_MIN_RANGE_ATR = 2.0
SCALP_DAYS = 3  # D0..D2 (longest scalp horizon)
LEADER_RANKS = 3
LEADER_MIN_SCORE = 0.5  # theme_tactical.py: is_leader = top 3 with score ≥ 0.5
DAY_TRIES = 30
PRICE_SOURCE = {"kr": "toss_1m", "us": "toss_1m", "crypto": "binance_spot_1m"}


def window(market: FeedMarket, day: date) -> SessionWindow:
    open_s, close_s = session_open_close(market, day)
    if market == "crypto":
        close_s -= 1  # 23:59:59 — the next day's 00:00 bar belongs to the next day
    return SessionWindow(
        day=day,
        open_utc=datetime.fromtimestamp(open_s, UTC),
        close_utc=datetime.fromtimestamp(close_s, UTC),
    )


def daily_from_minutes(rows: Sequence[Row], market: FeedMarket) -> list[DailyBar]:
    """Session (crypto: UTC day) bars from 1-minute bars."""
    from fractal_journal.minute_store import trading_day  # noqa: PLC0415

    out: list[DailyBar] = []
    current: list[Row] = []
    current_day: date | None = None
    for row in rows:
        day = trading_day(market, row[0])
        if day != current_day and current:
            out.append(_daily(current_day, current))  # type: ignore[arg-type]
            current = []
        current_day = day
        current.append(row)
    if current and current_day is not None:
        out.append(_daily(current_day, current))
    return out


def _daily(day: date, rows: Sequence[Row]) -> DailyBar:
    return DailyBar(
        day=day,
        open=rows[0][1],
        high=max(r[2] for r in rows),
        low=min(r[3] for r in rows),
        close=rows[-1][4],
        volume=sum(r[5] for r in rows),
    )


@dataclass(frozen=True, slots=True)
class Pick:
    market: FeedMarket
    code: str  # Toss code / Binance pair
    yahoo: str | None
    tv_symbol: str
    name: str
    day: date
    days: tuple[date, ...]  # D0..D(n-1)
    leader: LeaderInfo | None
    mode: str


class MobileBank:
    def __init__(self, minutes: MinuteStore, daily: DailyData) -> None:
        self.minutes: MinuteStore = minutes
        self.daily: DailyData = daily
        self._covered: dict[tuple[str, str], set[date]] = {}
        self._crypto_daily: dict[str, list[DailyBar]] = {}

    # coverage ------------------------------------------------------------
    def covered(self, market: FeedMarket, code: str) -> set[date]:
        key = (market, code)
        cached = self._covered.get(key)
        if cached is not None:
            return cached
        if market != "crypto":
            self.minutes.ensure_toss(market, code)
        days = self.minutes.covered_days(market, code)
        self._covered[key] = days
        return days

    def forget_coverage(self) -> None:
        self._covered.clear()

    def calendar(self, market: FeedMarket) -> list[date]:
        if market == "crypto":
            days = set()
            for sym in CRYPTO_SYMBOLS:
                days |= self.covered("crypto", sym)
            return sorted(days)
        return self.daily.calendar(market)

    def following(
        self, market: FeedMarket, day: date, count: int
    ) -> tuple[date, ...] | None:
        """D0..D(count-1) on the market calendar (crypto: consecutive days)."""
        if market == "crypto":
            return tuple(day + timedelta(days=i) for i in range(count))
        calendar = self.calendar(market)
        try:
            start = calendar.index(day)
        except ValueError:
            return None
        days = tuple(calendar[start : start + count])
        if len(days) < count or any(is_irregular_session(market, d) for d in days):
            return None
        return days

    def _eligible_days(self, market: FeedMarket) -> list[date]:
        """Calendar days inside the union of the 1-minute coverage."""
        if market == "crypto":
            return self.calendar("crypto")
        first: date | None = None
        last: date | None = None
        for theme in self.daily.themes():
            for member in theme.members(market):
                meta = self.minutes.meta(market, member.code)
                if meta is None or not meta.get("first_s"):
                    continue
                lo = datetime.fromtimestamp(int(meta["first_s"]), UTC).date()  # type: ignore[arg-type]
                hi = datetime.fromtimestamp(int(meta["last_s"]), UTC).date()  # type: ignore[arg-type]
                first = lo if first is None or lo < first else first
                last = hi if last is None or hi > last else last
        if first is None or last is None:
            return []
        return [d for d in self.calendar(market) if first <= d <= last]

    # random leader -----------------------------------------------------
    def pick_random(
        self,
        market: FeedMarket,
        rng: random.Random,
        played: frozenset[str],
        days_needed: int = SCALP_DAYS,
    ) -> Pick | None:
        if market == "crypto":
            return self._pick_crypto(rng, played, days_needed)
        days = self._eligible_days(market)
        themes = [t for t in self.daily.themes() if t.members(market)]
        if not days or not themes:
            return None
        for _ in range(DAY_TRIES):
            day = rng.choice(days)
            span = self.following(market, day, days_needed)
            if span is None:
                continue
            order = list(themes)
            rng.shuffle(order)
            for theme in order:
                pick = self._leader_pick(theme, market, span, played, rng)
                if pick is not None:
                    return pick
        return None

    def _leader_pick(
        self,
        theme: Theme,
        market: FeedMarket,
        span: tuple[date, ...],
        played: frozenset[str],
        rng: random.Random,
    ) -> Pick | None:
        """A random one of that day's leaders (theme_tactical ``is_leader``:
        the top 3 by leader score with score ≥ 0.5); its rank is recorded.
        """
        table = leaders_on(self.daily, theme, market, span[0])  # type: ignore[arg-type]
        ranked = [
            r
            for r in table
            if r.rank is not None
            and r.rank <= LEADER_RANKS
            and r.score is not None
            and r.score >= LEADER_MIN_SCORE
        ]
        top = tuple(r.member.name for r in ranked)
        candidates = list(ranked)
        rng.shuffle(candidates)
        for row in candidates:
            member = row.member
            if problem_id(market, member.code, span[0]) in played:
                continue
            covered = self.covered(market, member.code)
            if all(d in covered for d in span):
                return Pick(
                    market=market,
                    code=member.code,
                    yahoo=member.sym,
                    tv_symbol=member.tv or _tv(market, member),
                    name=member.name,
                    day=span[0],
                    days=span,
                    leader=_leader_info(theme, row, top),
                    mode="random",
                )
        return None

    def _pick_crypto(
        self, rng: random.Random, played: frozenset[str], days_needed: int
    ) -> Pick | None:
        symbols = list(CRYPTO_SYMBOLS)
        rng.shuffle(symbols)
        for symbol in symbols:
            covered = self.covered("crypto", symbol)
            # D0 needs ATR20 from the days before it (to_problem): skip the first ones.
            pool = sorted(covered)[ATR_WINDOW + 2 :]
            for _ in range(DAY_TRIES):
                if not pool:
                    break
                day = rng.choice(pool)
                span = tuple(day + timedelta(days=i) for i in range(days_needed))
                if problem_id("crypto", symbol, day) in played:
                    continue
                if all(d in covered for d in span):
                    return _crypto_pick(symbol, span, "random")
        return None

    # big move ------------------------------------------------------------
    def pick_big_move(
        self,
        market: FeedMarket,
        rng: random.Random,
        played: frozenset[str],
        bank_problems: Sequence[PracticeProblem] = (),
    ) -> Pick | None:
        """TradingView bank days that have 1-minute bars; crypto computed here."""
        if market == "crypto":
            return self._crypto_big_move(rng, played)
        pool = [
            p
            for p in bank_problems
            if p.market == market
            and p.style is PracticeStyle.SCALP
            and p.problem_id not in played
        ]
        rng.shuffle(pool)
        for problem in pool[:400]:
            code = problem.tv_symbol.split(":")[-1]
            span = self.following(market, problem.day, SCALP_DAYS)
            if span is None:
                continue
            covered = self.covered(market, code)
            if all(d in covered for d in span):
                return Pick(
                    market=market,
                    code=code,
                    yahoo=problem.yahoo_symbol,
                    tv_symbol=problem.tv_symbol,
                    name=problem.name,
                    day=problem.day,
                    days=span,
                    leader=None,
                    mode="big_move",
                )
        return None

    def _crypto_big_move(
        self, rng: random.Random, played: frozenset[str]
    ) -> Pick | None:
        symbols = list(CRYPTO_SYMBOLS)
        rng.shuffle(symbols)
        for symbol in symbols:
            bars = self.crypto_daily(symbol)
            covered = self.covered("crypto", symbol)
            days: list[date] = []
            for index, bar in enumerate(bars):
                atr = atr_before(bars, index)
                if atr is None or (bar.high - bar.low) < CRYPTO_MIN_RANGE_ATR * atr:
                    continue
                span = tuple(bar.day + timedelta(days=i) for i in range(SCALP_DAYS))
                if all(d in covered for d in span) and (
                    problem_id("crypto", symbol, bar.day) not in played
                ):
                    days.append(bar.day)
            if days:
                day = rng.choice(days)
                return _crypto_pick(
                    symbol,
                    tuple(day + timedelta(days=i) for i in range(SCALP_DAYS)),
                    "big_move",
                )
        return None

    def crypto_daily(self, symbol: str) -> list[DailyBar]:
        cached = self._crypto_daily.get(symbol)
        if cached is not None:
            return cached
        stored = self.minutes.read_file("daily", symbol, "all")
        meta = self.minutes.meta("crypto", symbol)
        if (
            stored
            and meta is not None
            and stored[-1][0] // 86_400 >= int(meta.get("last_s") or 0) // 86_400
        ):  # type: ignore[arg-type]
            bars = [
                DailyBar(
                    datetime.fromtimestamp(r[0], UTC).date(),
                    r[1],
                    r[2],
                    r[3],
                    r[4],
                    r[5],
                )
                for r in stored
            ]
            self._crypto_daily[symbol] = bars
            return bars
        if meta is None:
            return []
        rows = self.minutes.read(
            "crypto",
            symbol,
            int(meta.get("first_s") or 0),
            int(meta.get("last_s") or 0) + 60,  # type: ignore[arg-type]
        )
        bars = daily_from_minutes(rows, "crypto")
        self._crypto_daily[symbol] = bars
        return bars

    # problem ---------------------------------------------------------------
    def daily_before(self, pick: Pick, count: int = 40) -> list[DailyBar]:
        """Daily bars up to and including D0 (Yahoo; crypto from 1-minute)."""
        if pick.market == "crypto":
            start = int(
                datetime.combine(
                    pick.day - timedelta(days=count + 5), datetime.min.time(), UTC
                ).timestamp()
            )
            end = int(
                datetime.combine(
                    pick.day + timedelta(days=1), datetime.min.time(), UTC
                ).timestamp()
            )
            return daily_from_minutes(
                self.minutes.read("crypto", pick.code, start, end), "crypto"
            )
        assert pick.yahoo is not None  # noqa: S101
        series = self.daily.by_day(pick.yahoo)
        days = [d for d in sorted(series) if d <= pick.day][-count:]
        return [
            DailyBar(
                d, series[d][1], series[d][2], series[d][3], series[d][4], series[d][5]
            )
            for d in days
        ]

    def to_problem(self, pick: Pick) -> PracticeProblem | None:
        """Scalp problem: windows D0..D2, hidden daily context from the feed."""
        windows = tuple(window(pick.market, d) for d in pick.days)
        first = int(windows[0].open_utc.timestamp())
        last = int(windows[-1].close_utc.timestamp()) + 60
        minute_rows = self.minutes.read(pick.market, pick.code, first, last)
        sessions = daily_from_minutes(minute_rows, pick.market)
        by_day = {bar.day: bar for bar in sessions}
        if any(d not in by_day for d in pick.days):
            return None
        history = self.daily_before(pick)
        if len(history) < 22 or history[-1].day != pick.day:  # noqa: PLR2004
            return None
        # The chart at the open shows the minutes before D0: a cache that starts on
        # D0 (e.g. toss 034020 from 2022-08-12 17:41) would open an empty chart.
        prev = window(pick.market, history[-2].day)
        before = self.minutes.read(
            pick.market,
            pick.code,
            int(prev.open_utc.timestamp()),
            int(prev.close_utc.timestamp()) + 60,
        )
        if len(before) < MIN_PREV_MINUTES:
            return None
        atr = atr_before(history, len(history) - 1)
        if atr is None:
            return None
        d0_daily = history[-1]
        d0 = by_day[pick.day]
        # ATR as a ratio of the D0 open (cache prices only travel as ratios).
        atr_pct = atr / d0_daily.open * 100.0
        return PracticeProblem(
            problem_id=problem_id(pick.market, pick.code, pick.day),
            market=pick.market,
            kind="stock",
            tv_symbol=pick.tv_symbol,
            yahoo_symbol=pick.yahoo or pick.code,
            name=pick.name[:80],
            day=pick.day,
            style=PracticeStyle.SCALP,
            windows=windows,
            atr20_pct=round(atr_pct, 6),
            range_atr=round((d0.high - d0.low) / (atr_pct / 100 * d0.open), 4),
            excursion_atr=round(
                max(d0.high - d0.open, d0.open - d0.low) / (atr_pct / 100 * d0.open), 4
            ),
            day_type=classify_day(d0),
            daily_open=d0.open,
            followups=tuple(
                DailySummary(
                    day=b.day, open=b.open, high=b.high, low=b.low, close=b.close
                )
                for b in (by_day[d] for d in pick.days[1:])
            ),
            issue_mode=pick.mode,  # type: ignore[arg-type]
            leader=pick.leader,
            price_source=PRICE_SOURCE[pick.market],
            feed_symbol=pick.code,
        )


def problem_id(market: str, code: str, day: date) -> str:
    """Same id scheme as the TradingView bank, so a day is never issued twice."""
    return f"{market}-{code}-{day.isoformat()}"


def _tv(market: str, member: Member) -> str:
    return f"KRX:{member.code}" if market == "kr" else f"US:{member.code}"


def _leader_info(theme: Theme, row: LeaderRow, top: tuple[str, ...]) -> LeaderInfo:
    return LeaderInfo(
        theme_key=theme.key,
        theme_label=theme.label,
        rank=row.rank or 1,
        score=row.score,
        beta60=row.beta60,
        val60=row.val60,
        top=top,
        basis=LEADER_BASIS,
    )


def _crypto_pick(symbol: str, span: tuple[date, ...], mode: str) -> Pick:
    return Pick(
        market="crypto",
        code=symbol,
        yahoo=None,
        tv_symbol=f"BINANCE:{symbol}",
        name=CRYPTO_NAMES.get(symbol, symbol),
        day=span[0],
        days=span,
        leader=LeaderInfo(
            theme_key="crypto",
            theme_label="코인",
            rank=1,
            basis="코인은 BTC·ETH·SOL 중 무작위",
        ),
        mode=mode,
    )


__all__ = [
    "CRYPTO_SYMBOLS",
    "DEFAULT_MIN_RANGE_ATR",
    "MobileBank",
    "Pick",
    "daily_from_minutes",
    "problem_id",
    "window",
]
