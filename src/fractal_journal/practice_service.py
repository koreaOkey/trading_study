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
    STYLE_PRESETS,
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
    PracticeStyle,
    ReplayBar,
    SessionPhase,
    SessionScore,
    StylePreset,
    StyleStats,
    TradePlan,
    alignment_of,
    resolution_seconds,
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
    STYLE_UNAVAILABLE = "style_not_available"
    HORIZON_INVALID = "horizon_not_offered"
    RESOLUTION_INVALID = "resolution_not_offered"
    RESOLUTION_MISMATCH = "resolution_mismatch"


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
        PracticeErrorCode.STYLE_UNAVAILABLE,
        PracticeErrorCode.HORIZON_INVALID,
        PracticeErrorCode.RESOLUTION_INVALID,
        PracticeErrorCode.RESOLUTION_MISMATCH,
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


def _norm(resolution: str) -> str:
    value = resolution.strip().upper()
    return "D" if value == "1D" else value


def session_bars(session: PracticeSession) -> tuple[ReplayBar, ...]:
    return merge_bars(session.bars, (), session.problem.windows)


def _live_input(session: PracticeSession, plan: TradePlan) -> SimulationInput:
    """Pick the bars for the live view.

    1-minute bars, or decision bars when those run further ahead (the user is
    trading on 5/15-minute bars and 1-minute bars are only read at finish).
    """
    hold_end = hold_end_seconds(session.problem.windows, plan.horizon_days)
    fine = session_bars(session)
    coarse = merge_bars(session.live_bars, (), session.problem.windows)
    decision_s = resolution_seconds(plan.decision_resolution)
    if coarse and (not fine or coarse[-1].time_s + decision_s > fine[-1].time_s + 60):
        return SimulationInput(
            plan,
            session.intents,
            coarse,
            hold_end,
            bar_seconds=decision_s,
        )
    return SimulationInput(
        plan,
        session.intents,
        fine,
        hold_end,
        intent_offset_s=max(0, decision_s - 60),
    )


def live_state(session: PracticeSession) -> LiveState | None:
    if session.plan is None:
        return None
    return simulate(_live_input(session, session.plan)).live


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
        if big.conclusion_held is not None:
            self.held.append(big.conclusion_held)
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
        self.buckets["hold"]["overnight" if execution.overnight else "same"].append(r)
        if plan is not None:
            self.buckets["horizon"][str(plan.horizon_days)].append(r)
        self.buckets["hold_sessions"][str(execution.hold_sessions)].append(r)
        if plan is not None:
            self.buckets["decision"][plan.decision_resolution].append(r)
            self.buckets["context"][plan.context_resolution].append(r)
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


def _style_stats(style: PracticeStyle, finished: list[PracticeSession]) -> StyleStats:
    collector = _Collector()
    watch = 0
    for session in finished:
        if session.skipped or session.score is None:
            continue
        if session.plan is not None and session.plan.side is PlanSide.WATCH:
            watch += 1
        collector.add(session, session.score)
    b = collector.buckets
    return StyleStats(
        style=style,
        sessions_finished=len(finished),
        sessions_skipped=sum(1 for session in finished if session.skipped),
        sessions_watch=watch,
        overall=_group(collector.actual),
        plan_overall=_group(collector.plan),
        aligned=_group(b["alignment"]["aligned"]),
        counter=_group(b["alignment"]["counter"]),
        no_alignment=_group(b["alignment"]["na"]),
        same_session=_group(b["hold"]["same"]),
        overnight=_group(b["hold"]["overnight"]),
        by_horizon=_groups(b["horizon"]),
        by_decision_resolution=_groups(b["decision"]),
        by_context_resolution=_groups(b["context"]),
        by_hold_sessions=_groups(b["hold_sessions"]),
        adherent=_group(b["adherence"]["adherent"]),
        deviated=_group(b["adherence"]["deviated"]),
        by_tag=_groups(b["tag"]),
        by_market=_groups(b["market"]),
        by_day_type=_groups(b["day_type"]),
        d0_accuracy=_rate(collector.d0),
        conclusion_held_rate=_rate(collector.held),
        entry_level_hit_rate=_rate(collector.levels),
        mean_luck_percentile=(
            round(sum(collector.luck) / len(collector.luck), 2)
            if collector.luck
            else None
        ),
    )


def compute_stats(
    sessions: Iterable[PracticeSession],
    legacy_count: int = 0,
) -> PracticeStats:
    """Cumulative statistics, always split by style (scalp/swing/position)."""
    finished = [s for s in sessions if s.phase is SessionPhase.FINISHED]
    by_style: dict[PracticeStyle, list[PracticeSession]] = defaultdict(list)
    for session in finished:
        by_style[session.style].append(session)
    return PracticeStats(
        sessions_finished=len(finished),
        sessions_skipped=sum(1 for session in finished if session.skipped),
        legacy_v1_sessions=legacy_count,
        by_style={
            style.value: _style_stats(style, by_style[style])
            for style in PracticeStyle
            if by_style[style]
        },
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
            style=session.style,
            preset=STYLE_PRESETS[session.style],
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

    @staticmethod
    def presets() -> tuple[StylePreset, ...]:
        return tuple(STYLE_PRESETS.values())

    def bank_summary(self, style: PracticeStyle = PracticeStyle.SCALP) -> BankSummary:
        return self._bank.summary(len(self._store.played_problem_ids()), style)

    def stats(self) -> PracticeStats:
        return compute_stats(self._store.list_all(), len(self._store.list_legacy()))

    def get(self, session_id: str) -> PracticeSession:
        try:
            return self._store.get(session_id)
        except LegacySessionError as exc:
            raise PracticeError(PracticeErrorCode.LEGACY) from exc

    def create_session(
        self,
        market: MarketChoice,
        style: PracticeStyle = PracticeStyle.SCALP,
    ) -> PracticeSession:
        if not STYLE_PRESETS[style].enabled:
            raise PracticeError(PracticeErrorCode.STYLE_UNAVAILABLE)
        bank = self._bank.load()
        played = self._store.played_problem_ids()
        problem = pick_problem(bank.problems, market, played, self._rng, style)
        if problem is None:
            raise PracticeError(PracticeErrorCode.NO_PROBLEM)
        session = PracticeSession(
            session_id=secrets.token_hex(12),
            created_at_utc=self._clock(),
            phase=SessionPhase.ISSUED,
            style=style,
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
        preset = STYLE_PRESETS[session.style]
        horizon = payload.horizon_days or preset.default_horizon
        if horizon not in preset.horizons or horizon > len(session.problem.windows):
            raise PracticeError(PracticeErrorCode.HORIZON_INVALID)
        decision = _norm(payload.decision_resolution or preset.decision_resolutions[0])
        context = _norm(payload.context_resolution or preset.context_resolutions[0])
        if decision not in preset.decision_resolutions or (
            context not in preset.context_resolutions
        ):
            raise PracticeError(PracticeErrorCode.RESOLUTION_INVALID)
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
            style=session.style,
            horizon_days=horizon,
            decision_resolution=decision,
            context_resolution=context,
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
        session, plan = self._require_trading(session_id)
        windows = session.problem.windows
        resolution = _norm(payload.resolution)
        scoring = STYLE_PRESETS[session.style].scoring_resolution
        if resolution == scoring:
            merged = merge_bars(session.bars, payload.bars, windows)
            update = {"bars": to_rows(merged)}
        elif resolution == plan.decision_resolution:
            merged = merge_bars(session.live_bars, payload.bars, windows)
            update = {"live_bars": to_rows(merged)}
        else:
            raise PracticeError(PracticeErrorCode.RESOLUTION_MISMATCH)
        return self._store.save(session.model_copy(update=update))

    def add_intent(self, session_id: str, payload: IntentCreate) -> PracticeSession:
        session, plan = self._require_trading(session_id)
        bar = payload.replay.bar
        if bar is None:
            raise PracticeError(PracticeErrorCode.BAR_REQUIRED)
        if payload.replay.resolution and (
            _norm(payload.replay.resolution) != plan.decision_resolution
        ):
            raise PracticeError(PracticeErrorCode.RESOLUTION_MISMATCH)
        windows = session.problem.windows
        if window_index(windows, bar.time_s) is None:
            raise PracticeError(PracticeErrorCode.BAR_OUTSIDE)
        if bar.time_s > hold_end_seconds(windows, plan.horizon_days):
            raise PracticeError(PracticeErrorCode.AFTER_HOLD)
        row = (bar.time_s, bar.open, bar.high, bar.low, bar.close, bar.volume)
        scoring = STYLE_PRESETS[session.style].scoring_resolution
        field = "bars" if plan.decision_resolution == scoring else "live_bars"
        existing = session.bars if field == "bars" else session.live_bars
        with_bar = session.model_copy(
            update={field: to_rows(merge_bars(existing, (row,), windows))},
        )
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
        if session.phase is SessionPhase.ISSUED or session.plan is None:
            raise PracticeError(PracticeErrorCode.NOT_LOCKED)
        if session.phase is SessionPhase.FINISHED:
            raise PracticeError(PracticeErrorCode.FINISHED)
        plan = session.plan
        windows = session.problem.windows
        scoring = STYLE_PRESETS[session.style].scoring_resolution
        uploaded = _norm(payload.resolution)
        fine_rows = payload.bars if uploaded == scoring else ()
        coarse_rows = payload.bars if uploaded == plan.decision_resolution else ()
        bars = merge_bars(session.bars, fine_rows, windows)
        coarse = merge_bars(session.live_bars, coarse_rows, windows)

        def d0_count(series: tuple[ReplayBar, ...], bar_s: int) -> int:
            return sum(1 for b in series if window_index(windows, b.time_s) == 0) * (
                bar_s // 60
            )

        # Prefer 1-minute bars; fall back to decision bars (stop-first rule).
        if d0_count(bars, 60) >= MIN_FINISH_D0_BARS:
            scored, resolution = bars, scoring
        elif d0_count(coarse, resolution_seconds(plan.decision_resolution)) >= (
            MIN_FINISH_D0_BARS
        ):
            scored, resolution = coarse, plan.decision_resolution
        else:
            raise PracticeError(PracticeErrorCode.INSUFFICIENT_BARS)
        events = list(session.integrity)
        offset = max(0, resolution_seconds(plan.decision_resolution) - 60)
        times = [bar.time_s for bar in scored]
        step = resolution_seconds(resolution)
        missing = [
            i.seq
            for i in session.intents
            if not any(
                t <= i.bar_time_s + (offset if resolution == scoring else 0) < t + step
                for t in times
            )
        ]
        if missing:
            events.append(
                self._server_event(
                    "action_bar_missing",
                    f"intent seq {missing[:5]} not covered by scored bars",
                    None,
                ),
            )
        now = self._clock()
        stored = session.model_copy(
            update={"bars": to_rows(bars), "live_bars": to_rows(coarse)},
        )
        score = score_session(stored, scored, now, resolution)
        return self._store.save(
            stored.model_copy(
                update={
                    "phase": SessionPhase.FINISHED,
                    "score": score,
                    "integrity": tuple(events),
                    "finished_at_utc": now,
                },
            ),
        )
