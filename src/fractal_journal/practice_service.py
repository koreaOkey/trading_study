"""State machine for practice sessions: issue → lock big picture → trade → finish.

Integrity: any time anomaly (client-detected jump/rewind or a server check)
is appended to ``session.integrity``; such sessions are marked skipped and are
excluded from cumulative statistics, but are still stored and scored.
"""

import random
import secrets
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from enum import StrEnum

from fractal_journal.practice_bank import FileProblemBank, pick_problem, to_public
from fractal_journal.practice_models import (
    ActionCreate,
    BankSummary,
    BigPicture,
    BigPictureCreate,
    FinishCreate,
    GroupStats,
    IntegrityEvent,
    IntegrityEventCreate,
    MarketChoice,
    OpenPosition,
    PracticeAction,
    PracticeSession,
    PracticeSessionView,
    PracticeStats,
    ReplayBar,
    SessionPhase,
    TradeScore,
)
from fractal_journal.practice_scoring import bars_from_rows, score_session
from fractal_journal.practice_store import FilePracticeStore

# The replay cursor sits on the previous session's last bar at lock time;
# anything past the open by more than this means the day was already revealed.
LOCK_GRACE_SECONDS = 60
MIN_FINISH_BARS = 10


class PracticeErrorCode(StrEnum):
    NO_PROBLEM = "no_problem_available"
    ALREADY_LOCKED = "big_picture_already_locked"
    NOT_LOCKED = "big_picture_not_locked"
    NOT_TRADING = "not_trading"
    FINISHED = "session_finished"
    BAR_REQUIRED = "replay_bar_required"
    BAR_OUTSIDE = "bar_outside_session"
    POSITION_OPEN = "position_already_open"
    NO_POSITION = "no_open_position"
    SIDE_STOP_REQUIRED = "side_and_stop_required"
    STOP_WRONG_SIDE = "stop_on_wrong_side"
    TARGET_WRONG_SIDE = "target_on_wrong_side"
    INSUFFICIENT_BARS = "insufficient_bars"


_STATUS: dict[PracticeErrorCode, int] = {
    PracticeErrorCode.BAR_REQUIRED: 422,
    PracticeErrorCode.BAR_OUTSIDE: 422,
    PracticeErrorCode.SIDE_STOP_REQUIRED: 422,
    PracticeErrorCode.STOP_WRONG_SIDE: 422,
    PracticeErrorCode.TARGET_WRONG_SIDE: 422,
    PracticeErrorCode.INSUFFICIENT_BARS: 422,
}


class PracticeError(Exception):
    def __init__(self, code: PracticeErrorCode) -> None:
        super().__init__(code.value)
        self.code: str = code.value
        self.status: int = _STATUS.get(code, 409)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def open_position(actions: Iterable[PracticeAction]) -> OpenPosition | None:
    current: OpenPosition | None = None
    for action in sorted(actions, key=lambda item: item.seq):
        if (
            action.kind == "enter"
            and action.side is not None
            and action.stop is not None
        ):
            current = OpenPosition(
                side=action.side,
                entry_bar_time_s=action.bar_time_s,
                client_price=action.client_price,
                stop=action.stop,
                target=action.target,
            )
        elif action.kind == "exit":
            current = None
    return current


def _group(trades: list[TradeScore]) -> GroupStats:
    if not trades:
        return GroupStats(trades=0, win_rate=None, mean_r=None, total_r=0.0)
    total = sum(trade.r_multiple for trade in trades)
    wins = sum(1 for trade in trades if trade.r_multiple > 0)
    return GroupStats(
        trades=len(trades),
        win_rate=round(wins / len(trades), 4),
        mean_r=round(total / len(trades), 4),
        total_r=round(total, 4),
    )


def _rate(values: list[bool]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _groups(buckets: dict[str, list[TradeScore]]) -> dict[str, GroupStats]:
    return {key: _group(value) for key, value in sorted(buckets.items())}


def compute_stats(sessions: Iterable[PracticeSession]) -> PracticeStats:
    finished = [s for s in sessions if s.phase is SessionPhase.FINISHED]
    trades: list[TradeScore] = []
    by_tag: dict[str, list[TradeScore]] = defaultdict(list)
    by_market: dict[str, list[TradeScore]] = defaultdict(list)
    by_day_type: dict[str, list[TradeScore]] = defaultdict(list)
    day_calls: list[bool] = []
    next_calls: list[bool] = []
    level_hits: list[bool] = []
    for session in finished:
        score = session.score
        if session.skipped or score is None:
            continue
        for trade in score.trades:
            trades.append(trade)
            for tag in trade.tags or ("(태그 없음)",):
                by_tag[tag].append(trade)
            by_market[session.problem.market].append(trade)
            by_day_type[score.day_type.value].append(trade)
        big = score.big_picture
        if big is None:
            continue
        if big.day.correct is not None:
            day_calls.append(big.day.correct)
        if big.next_day.correct is not None:
            next_calls.append(big.next_day.correct)
        level_hits.extend(
            level.outcome == "held"
            for level in big.levels
            if level.outcome != "untouched"
        )
    lucks = [t.luck_percentile for t in trades if t.luck_percentile is not None]
    return PracticeStats(
        sessions_finished=len(finished),
        sessions_skipped=sum(1 for session in finished if session.skipped),
        overall=_group(trades),
        aligned=_group([t for t in trades if t.aligned_with_bias is True]),
        counter=_group([t for t in trades if t.aligned_with_bias is False]),
        no_bias=_group([t for t in trades if t.aligned_with_bias is None]),
        by_tag=_groups(by_tag),
        by_market=_groups(by_market),
        by_day_type=_groups(by_day_type),
        big_picture_day_accuracy=_rate(day_calls),
        big_picture_next_day_accuracy=_rate(next_calls),
        level_hit_rate=_rate(level_hits),
        mean_luck_percentile=round(sum(lucks) / len(lucks), 2) if lucks else None,
    )


def _validate_entry(payload: ActionCreate, bar: ReplayBar) -> None:
    if payload.side is None or payload.stop is None:
        raise PracticeError(PracticeErrorCode.SIDE_STOP_REQUIRED)
    sign = 1.0 if payload.side == "long" else -1.0
    if (bar.close - payload.stop) * sign <= 0:
        raise PracticeError(PracticeErrorCode.STOP_WRONG_SIDE)
    if payload.target is not None and (payload.target - bar.close) * sign <= 0:
        raise PracticeError(PracticeErrorCode.TARGET_WRONG_SIDE)


def _session_bounds(session: PracticeSession) -> tuple[int, int]:
    return (
        int(session.problem.session_open_utc.timestamp()),
        int(session.problem.session_close_utc.timestamp()),
    )


class PracticeService:
    def __init__(
        self,
        bank: FileProblemBank,
        store: FilePracticeStore,
        *,
        rng: random.Random | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._bank: FileProblemBank = bank
        self._store: FilePracticeStore = store
        self._rng: random.Random = rng or random.Random()  # noqa: S311
        self._clock: Callable[[], datetime] = clock

    @staticmethod
    def view(session: PracticeSession) -> PracticeSessionView:
        finished = session.phase is SessionPhase.FINISHED
        return PracticeSessionView(
            session_id=session.session_id,
            evidence_origin=session.evidence_origin,
            phase=session.phase,
            problem=to_public(session.problem),
            big_picture=session.big_picture,
            actions=session.actions,
            open_position=open_position(session.actions),
            integrity=session.integrity,
            skipped=session.skipped,
            score=session.score,
            day_type=session.problem.day_type if finished else None,
        )

    def bank_summary(self) -> BankSummary:
        played = {session.problem.problem_id for session in self._store.list_all()}
        return self._bank.summary(len(played))

    def stats(self) -> PracticeStats:
        return compute_stats(self._store.list_all())

    def get(self, session_id: str) -> PracticeSession:
        return self._store.get(session_id)

    def create_session(self, market: MarketChoice) -> PracticeSession:
        bank = self._bank.load()
        played = frozenset(s.problem.problem_id for s in self._store.list_all())
        problem = pick_problem(bank.problems, market, played, self._rng)
        if problem is None:
            raise PracticeError(PracticeErrorCode.NO_PROBLEM)
        session = PracticeSession(
            session_id=secrets.token_hex(12),
            created_at_utc=self._clock(),
            phase=SessionPhase.ISSUED,
            problem=problem,
        )
        return self._store.save(session)

    def _server_event(
        self,
        code: str,
        detail: str,
        replay_time_s: int | None,
    ) -> IntegrityEvent:
        return IntegrityEvent(
            code=code,
            detail=detail,
            source="server",
            replay_time_s=replay_time_s,
            recorded_at_utc=self._clock(),
        )

    def lock_big_picture(
        self,
        session_id: str,
        payload: BigPictureCreate,
    ) -> PracticeSession:
        session = self._store.get(session_id)
        if session.phase is not SessionPhase.ISSUED:
            raise PracticeError(PracticeErrorCode.ALREADY_LOCKED)
        open_s, _ = _session_bounds(session)
        events = list(session.integrity)
        replay_time = payload.replay.replay_time_s
        if replay_time > open_s + LOCK_GRACE_SECONDS:
            events.append(
                self._server_event(
                    "advanced_before_lock",
                    f"replay {replay_time} > open {open_s}",
                    replay_time,
                ),
            )
        big_picture = BigPicture(
            trend=payload.trend,
            expectation=payload.expectation,
            key_levels=payload.key_levels,
            scenario=payload.scenario.strip(),
            replay_time_s=replay_time,
            locked_at_utc=self._clock(),
        )
        return self._store.save(
            session.model_copy(
                update={
                    "big_picture": big_picture,
                    "phase": SessionPhase.TRADING,
                    "integrity": tuple(events),
                },
            ),
        )

    def add_action(self, session_id: str, payload: ActionCreate) -> PracticeSession:
        session = self._store.get(session_id)
        if session.phase is not SessionPhase.TRADING:
            raise PracticeError(PracticeErrorCode.NOT_TRADING)
        bar = payload.replay.bar
        if bar is None:
            raise PracticeError(PracticeErrorCode.BAR_REQUIRED)
        open_s, close_s = _session_bounds(session)
        if not open_s <= bar.time_s <= close_s:
            raise PracticeError(PracticeErrorCode.BAR_OUTSIDE)
        position = open_position(session.actions)
        if payload.kind == "enter":
            if position is not None:
                raise PracticeError(PracticeErrorCode.POSITION_OPEN)
            _validate_entry(payload, bar)
        elif position is None:
            raise PracticeError(PracticeErrorCode.NO_POSITION)

        events = list(session.integrity)
        last_bar = max((a.bar_time_s for a in session.actions), default=None)
        if last_bar is not None and bar.time_s < last_bar:
            events.append(
                self._server_event(
                    "time_went_backwards",
                    f"bar {bar.time_s} < previous action bar {last_bar}",
                    payload.replay.replay_time_s,
                ),
            )
        entering = payload.kind == "enter"
        action = PracticeAction(
            seq=len(session.actions),
            kind=payload.kind,
            side=payload.side if entering else None,
            stop=payload.stop if entering else None,
            target=payload.target if entering else None,
            tags=tuple(tag.strip()[:40] for tag in payload.tags if tag.strip()),
            note=payload.note.strip(),
            exit_reason=None if entering else (payload.exit_reason or "manual"),
            replay_time_s=payload.replay.replay_time_s,
            bar_time_s=bar.time_s,
            client_price=bar.close,
            recorded_at_utc=self._clock(),
        )
        return self._store.save(
            session.model_copy(
                update={
                    "actions": (*session.actions, action),
                    "integrity": tuple(events),
                },
            ),
        )

    def add_integrity(
        self,
        session_id: str,
        payload: IntegrityEventCreate,
    ) -> PracticeSession:
        session = self._store.get(session_id)
        if session.phase is SessionPhase.FINISHED:
            raise PracticeError(PracticeErrorCode.FINISHED)
        event = IntegrityEvent(
            code=payload.code,
            detail=payload.detail,
            source="client",
            replay_time_s=payload.replay_time_s,
            recorded_at_utc=self._clock(),
        )
        return self._store.save(
            session.model_copy(update={"integrity": (*session.integrity, event)}),
        )

    def finish(self, session_id: str, payload: FinishCreate) -> PracticeSession:
        session = self._store.get(session_id)
        if session.phase is SessionPhase.ISSUED:
            raise PracticeError(PracticeErrorCode.NOT_LOCKED)
        if session.phase is SessionPhase.FINISHED:
            raise PracticeError(PracticeErrorCode.FINISHED)
        open_s, close_s = _session_bounds(session)
        bars = bars_from_rows(payload.bars, open_s, close_s)
        if len(bars) < MIN_FINISH_BARS:
            raise PracticeError(PracticeErrorCode.INSUFFICIENT_BARS)
        events = list(session.integrity)
        bar_times = {bar.time_s for bar in bars}
        missing = [a.seq for a in session.actions if a.bar_time_s not in bar_times]
        if missing:
            events.append(
                self._server_event(
                    "action_bar_missing",
                    f"action seq {missing[:5]} not in uploaded bars",
                    None,
                ),
            )
        now = self._clock()
        score = score_session(session, bars, now)
        return self._store.save(
            session.model_copy(
                update={
                    "phase": SessionPhase.FINISHED,
                    "score": score,
                    "integrity": tuple(events),
                    "finished_at_utc": now,
                },
            ),
        )
