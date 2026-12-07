"""State machine for practice v2: issue → lock plan → trade D0..D2 → finish.

The server is the only fill engine: the extension streams revealed 1-minute
bars and user intents; every view re-simulates them (practice_engine), and the
finish score re-simulates from scratch on the complete bar set.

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
from fractal_journal.practice_engine import (
    SimulationInput,
    hold_end_seconds,
    simulate,
)
from fractal_journal.practice_models import (
    ALLOW_PARTIAL_EXIT,
    ALLOW_WATCH_PLAN,
    Alignment,
    BankSummary,
    BarsUpload,
    GroupStats,
    IntegrityEvent,
    IntegrityEventCreate,
    Intent,
    IntentCreate,
    LiveState,
    MarketChoice,
    PlanCreate,
    PlanSide,
    PracticeSession,
    PracticeSessionView,
    PracticeStats,
    ReplayBar,
    SessionPhase,
    SessionScore,
    TradePlan,
    alignment_of,
)
from fractal_journal.practice_scoring import (
    merge_bars,
    score_session,
    to_rows,
    window_index,
)
from fractal_journal.practice_store import FilePracticeStore, LegacySessionError

# The replay cursor sits one second before the open after selectDate (12/5
# record: 13:29:59Z for a 13:30Z open); past open + 60 s means D0 was revealed.
LOCK_GRACE_SECONDS = 60
MIN_FINISH_D0_BARS = 10


class PracticeErrorCode(StrEnum):
    NO_PROBLEM = "no_problem_available"
    ALREADY_LOCKED = "plan_already_locked"
    NOT_LOCKED = "plan_not_locked"
    NOT_TRADING = "not_trading"
    FINISHED = "session_finished"
    LEGACY = "legacy_session_v1"
    WATCH_DISABLED = "watch_plan_disabled"
    BAR_REQUIRED = "replay_bar_required"
    BAR_OUTSIDE = "bar_outside_session"
    AFTER_HOLD = "after_hold_end"
    FRACTION_REQUIRED = "fraction_required"
    STOP_REQUIRED = "stop_required"
    STOP_WRONG_SIDE = "stop_on_wrong_side"
    ORDER_NOT_PENDING = "order_not_pending"
    PARTIAL_EXIT_DISABLED = "partial_exit_disabled"
    INSUFFICIENT_BARS = "insufficient_bars"


_STATUS_422 = frozenset(
    {
        PracticeErrorCode.WATCH_DISABLED,
        PracticeErrorCode.BAR_REQUIRED,
        PracticeErrorCode.BAR_OUTSIDE,
        PracticeErrorCode.AFTER_HOLD,
        PracticeErrorCode.FRACTION_REQUIRED,
        PracticeErrorCode.STOP_REQUIRED,
        PracticeErrorCode.STOP_WRONG_SIDE,
        PracticeErrorCode.PARTIAL_EXIT_DISABLED,
        PracticeErrorCode.INSUFFICIENT_BARS,
    },
)


class PracticeError(Exception):
    def __init__(self, code: PracticeErrorCode) -> None:
        super().__init__(code.value)
        self.code: str = code.value
        self.status: int = (
            410
            if code is PracticeErrorCode.LEGACY
            else 422
            if code in _STATUS_422
            else 409
        )


def _utcnow() -> datetime:
    return datetime.now(UTC)


def session_bars(session: PracticeSession) -> tuple[ReplayBar, ...]:
    return merge_bars(session.bars, (), session.problem.windows)


def live_state(session: PracticeSession) -> LiveState | None:
    if session.plan is None:
        return None
    hold_end = hold_end_seconds(session.problem.windows, session.plan.hold)
    return simulate(
        SimulationInput(session.plan, session.intents, session_bars(session), hold_end),
    ).live


# ── statistics ─────────────────────────────────────────────────────────
def _group(values: list[float]) -> GroupStats:
    if not values:
        return GroupStats(sessions=0, win_rate=None, mean_r=None, total_r=0.0)
    total = sum(values)
    return GroupStats(
        sessions=len(values),
        win_rate=round(sum(1 for value in values if value > 0) / len(values), 4),
        mean_r=round(total / len(values), 4),
        total_r=round(total, 4),
    )


def _rate(values: list[bool]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _groups(buckets: dict[str, list[float]]) -> dict[str, GroupStats]:
    return {key: _group(value) for key, value in sorted(buckets.items())}


class _Collector:
    def __init__(self) -> None:
        self.actual: list[float] = []
        self.plan: list[float] = []
        self.buckets: dict[str, dict[str, list[float]]] = defaultdict(
            lambda: defaultdict(list),
        )
        self.d0: list[bool] = []
        self.held: list[bool] = []
        self.levels: list[bool] = []
        self.luck: list[float] = []

    def add(self, session: PracticeSession, score: SessionScore) -> None:
        big = score.big_picture
        if big.d0.correct is not None:
            self.d0.append(big.d0.correct)
        if big.three_day_held is not None:
            self.held.append(big.three_day_held)
        self.levels.extend(
            level.outcome == "held"
            for level in score.entry_levels
            if level.outcome != "untouched"
        )
        if score.execution.plan_r is not None:
            self.plan.append(score.execution.plan_r)
        r = score.execution.actual_r
        if r is None or not score.execution.traded:
            return
        self.actual.append(r)
        execution = score.execution
        plan = session.plan
        alignment = plan.alignment.value if plan is not None else Alignment.NA.value
        self.buckets["alignment"][alignment].append(r)
        self.buckets["hold"]["overnight" if execution.overnight else "same_day"].append(
            r
        )
        self.buckets["hold_sessions"][str(execution.hold_sessions)].append(r)
        self.buckets["adherence"][
            "adherent" if execution.adherent else "deviated"
        ].append(r)
        self.buckets["market"][session.problem.market].append(r)
        self.buckets["day_type"][score.day_type.value].append(r)
        tags = set(plan.tags if plan is not None else ())
        tags.update(tag for intent in session.intents for tag in intent.tags)
        for tag in sorted(tags) or ["(태그 없음)"]:
            self.buckets["tag"][tag].append(r)
        if score.luck is not None and score.luck.actual_percentile is not None:
            self.luck.append(score.luck.actual_percentile)


def compute_stats(
    sessions: Iterable[PracticeSession],
    legacy_count: int = 0,
) -> PracticeStats:
    finished = [s for s in sessions if s.phase is SessionPhase.FINISHED]
    collector = _Collector()
    watch = 0
    for session in finished:
        if session.skipped or session.score is None:
            continue
        if session.plan is not None and session.plan.side is PlanSide.WATCH:
            watch += 1
        collector.add(session, session.score)
    b = collector.buckets
    return PracticeStats(
        sessions_finished=len(finished),
        sessions_skipped=sum(1 for session in finished if session.skipped),
        sessions_watch=watch,
        legacy_v1_sessions=legacy_count,
        overall=_group(collector.actual),
        plan_overall=_group(collector.plan),
        aligned=_group(b["alignment"]["aligned"]),
        counter=_group(b["alignment"]["counter"]),
        no_alignment=_group(b["alignment"]["na"]),
        same_day=_group(b["hold"]["same_day"]),
        overnight=_group(b["hold"]["overnight"]),
        by_hold_sessions=_groups(b["hold_sessions"]),
        adherent=_group(b["adherence"]["adherent"]),
        deviated=_group(b["adherence"]["deviated"]),
        by_tag=_groups(b["tag"]),
        by_market=_groups(b["market"]),
        by_day_type=_groups(b["day_type"]),
        d0_accuracy=_rate(collector.d0),
        three_day_held_rate=_rate(collector.held),
        entry_level_hit_rate=_rate(collector.levels),
        mean_luck_percentile=(
            round(sum(collector.luck) / len(collector.luck), 2)
            if collector.luck
            else None
        ),
    )


# ── intent validation ──────────────────────────────────────────────────
def _validate_intent(payload: IntentCreate, live: LiveState, plan: TradePlan) -> None:
    bar = payload.replay.bar
    assert bar is not None  # noqa: S101 — checked by the caller
    if payload.kind in ("buy", "sell"):
        if payload.fraction is None:
            raise PracticeError(PracticeErrorCode.FRACTION_REQUIRED)
        position = live.position_units
        reducing = position != 0 and (position > 0) != (payload.kind == "buy")
        if not reducing and live.stop is None:
            raise PracticeError(PracticeErrorCode.STOP_REQUIRED)
        if reducing and not ALLOW_PARTIAL_EXIT and payload.fraction < abs(position):
            raise PracticeError(PracticeErrorCode.PARTIAL_EXIT_DISABLED)
    elif payload.kind == "cancel":
        if payload.order_id not in {order.order_id for order in live.pending}:
            raise PracticeError(PracticeErrorCode.ORDER_NOT_PENDING)
    elif payload.kind == "move_stop":
        if payload.stop is None:
            raise PracticeError(PracticeErrorCode.STOP_REQUIRED)
        position = live.position_units
        direction = (
            (1.0 if position > 0 else -1.0)
            if position != 0
            else (
                1.0
                if plan.side is PlanSide.LONG
                else -1.0
                if plan.side is PlanSide.SHORT
                else 0.0
            )
        )
        if direction and (bar.close - payload.stop) * direction <= 0:
            raise PracticeError(PracticeErrorCode.STOP_WRONG_SIDE)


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
            schema_version=session.schema_version,
            session_id=session.session_id,
            evidence_origin=session.evidence_origin,
            phase=session.phase,
            problem=to_public(session.problem),
            plan=session.plan,
            intents=session.intents,
            live=session.score.live
            if session.score is not None
            else live_state(session),
            integrity=session.integrity,
            skipped=session.skipped,
            score=session.score,
            day_type=session.problem.day_type if finished else None,
        )

    def bank_summary(self) -> BankSummary:
        return self._bank.summary(len(self._store.played_problem_ids()))

    def stats(self) -> PracticeStats:
        return compute_stats(self._store.list_all(), len(self._store.list_legacy()))

    def get(self, session_id: str) -> PracticeSession:
        try:
            return self._store.get(session_id)
        except LegacySessionError as exc:
            raise PracticeError(PracticeErrorCode.LEGACY) from exc

    def create_session(self, market: MarketChoice) -> PracticeSession:
        bank = self._bank.load()
        played = self._store.played_problem_ids()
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

    def lock_plan(self, session_id: str, payload: PlanCreate) -> PracticeSession:
        session = self.get(session_id)
        if session.phase is not SessionPhase.ISSUED:
            raise PracticeError(PracticeErrorCode.ALREADY_LOCKED)
        if payload.side is PlanSide.WATCH and not ALLOW_WATCH_PLAN:
            raise PracticeError(PracticeErrorCode.WATCH_DISABLED)
        open_s = int(session.problem.windows[0].open_utc.timestamp())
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
        plan = TradePlan(
            trend=payload.trend,
            today=payload.today,
            alignment=alignment_of(payload.trend, payload.today),
            side=payload.side,
            entries=payload.entries,
            stop=payload.stop,
            targets=payload.targets,
            hold=payload.hold,
            tags=tuple(tag.strip()[:40] for tag in payload.tags if tag.strip()),
            scenario=payload.scenario.strip(),
            replay_time_s=replay_time,
            locked_at_utc=self._clock(),
        )
        return self._store.save(
            session.model_copy(
                update={
                    "plan": plan,
                    "phase": SessionPhase.TRADING,
                    "integrity": tuple(events),
                },
            ),
        )

    def _require_trading(self, session_id: str) -> tuple[PracticeSession, TradePlan]:
        session = self.get(session_id)
        if session.phase is not SessionPhase.TRADING or session.plan is None:
            raise PracticeError(
                PracticeErrorCode.FINISHED
                if session.phase is SessionPhase.FINISHED
                else PracticeErrorCode.NOT_TRADING,
            )
        return session, session.plan

    def add_bars(self, session_id: str, payload: BarsUpload) -> PracticeSession:
        session, _ = self._require_trading(session_id)
        merged = merge_bars(session.bars, payload.bars, session.problem.windows)
        return self._store.save(session.model_copy(update={"bars": to_rows(merged)}))

    def add_intent(self, session_id: str, payload: IntentCreate) -> PracticeSession:
        session, plan = self._require_trading(session_id)
        bar = payload.replay.bar
        if bar is None:
            raise PracticeError(PracticeErrorCode.BAR_REQUIRED)
        windows = session.problem.windows
        if window_index(windows, bar.time_s) is None:
            raise PracticeError(PracticeErrorCode.BAR_OUTSIDE)
        if bar.time_s > hold_end_seconds(windows, plan.hold):
            raise PracticeError(PracticeErrorCode.AFTER_HOLD)
        row = (bar.time_s, bar.open, bar.high, bar.low, bar.close, bar.volume)
        merged = to_rows(merge_bars(session.bars, (row,), windows))
        with_bar = session.model_copy(update={"bars": merged})
        live = live_state(with_bar)
        assert live is not None  # noqa: S101 — plan is locked
        _validate_intent(payload, live, plan)
        events = list(session.integrity)
        last_bar = max((i.bar_time_s for i in session.intents), default=None)
        if last_bar is not None and bar.time_s < last_bar:
            events.append(
                self._server_event(
                    "time_went_backwards",
                    f"bar {bar.time_s} < previous intent bar {last_bar}",
                    payload.replay.replay_time_s,
                ),
            )
        intent = Intent(
            seq=len(session.intents),
            kind=payload.kind,
            fraction=payload.fraction,
            order_id=payload.order_id,
            stop=payload.stop,
            tags=tuple(tag.strip()[:40] for tag in payload.tags if tag.strip()),
            note=payload.note.strip(),
            replay_time_s=payload.replay.replay_time_s,
            bar_time_s=bar.time_s,
            client_price=bar.close,
            recorded_at_utc=self._clock(),
        )
        return self._store.save(
            with_bar.model_copy(
                update={
                    "intents": (*session.intents, intent),
                    "integrity": tuple(events),
                },
            ),
        )

    def add_integrity(
        self,
        session_id: str,
        payload: IntegrityEventCreate,
    ) -> PracticeSession:
        session = self.get(session_id)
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

    def finish(self, session_id: str, payload: BarsUpload) -> PracticeSession:
        session = self.get(session_id)
        if session.phase is SessionPhase.ISSUED:
            raise PracticeError(PracticeErrorCode.NOT_LOCKED)
        if session.phase is SessionPhase.FINISHED:
            raise PracticeError(PracticeErrorCode.FINISHED)
        windows = session.problem.windows
        bars = merge_bars(session.bars, payload.bars, windows)
        d0 = [b for b in bars if window_index(windows, b.time_s) == 0]
        if len(d0) < MIN_FINISH_D0_BARS:
            raise PracticeError(PracticeErrorCode.INSUFFICIENT_BARS)
        events = list(session.integrity)
        times = {bar.time_s for bar in bars}
        missing = [i.seq for i in session.intents if i.bar_time_s not in times]
        if missing:
            events.append(
                self._server_event(
                    "action_bar_missing",
                    f"intent seq {missing[:5]} not in uploaded bars",
                    None,
                ),
            )
        now = self._clock()
        with_bars = session.model_copy(update={"bars": to_rows(bars)})
        score = score_session(with_bars, bars, now)
        return self._store.save(
            with_bars.model_copy(
                update={
                    "phase": SessionPhase.FINISHED,
                    "score": score,
                    "integrity": tuple(events),
                    "finished_at_utc": now,
                },
            ),
        )
