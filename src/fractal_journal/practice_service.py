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
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from enum import StrEnum

from fractal_journal.practice_bank import (
    BankUnavailableError,
    FileProblemBank,
    pick_problem,
    to_public,
)
from fractal_journal.practice_engine import (
    SimulationInput,
    hold_end_seconds,
    simulate,
)
from fractal_journal.practice_models import (
    ALLOW_PARTIAL_EXIT,
    ALLOW_WATCH_PLAN,
    LUCK_MIN_SESSIONS,
    SETUP_META,
    STYLE_PRESETS,
    SWING_CLIENT_VERSION,
    SWING_PRESET_FOR_OLD_CLIENTS,
    Alignment,
    BankSummary,
    BarsUpload,
    ExitRule,
    GroupStats,
    IntegrityEvent,
    IntegrityEventCreate,
    Intent,
    IntentCreate,
    LiveState,
    MarketChoice,
    PlanCreate,
    PlanSide,
    PracticeProblem,
    PracticeSession,
    PracticeSessionView,
    PracticeStats,
    PracticeStyle,
    ReplayBar,
    SessionPhase,
    SessionScore,
    SetupChoice,
    SetupStats,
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
from fractal_journal.practice_swing import (
    FileSwingBank,
    PlayedSwing,
    decision_resolutions_for,
    last_window_close,
    normalize_bar_time,
    normalize_daily_rows,
    orders_from,
    pick_swing,
    plan_exit_times,
    scoring_resolution_for,
    setup_info,
    swing_hold_end,
    until_for_more,
    window_of,
)
from fractal_journal.practice_swing_scoring import score_swing

# The replay cursor sits one second before the open after selectDate (12/5
# record: 13:29:59Z for a 13:30Z open); past open + 60 s means D0 was revealed.
LOCK_GRACE_SECONDS = 60
# 되돌리기 is for the fill just made (the phone offers it for 3 s); later it is refused
# even if no bar went by, so a stray tap cannot quietly undo an old fill.
UNDO_WINDOW_SECONDS = 60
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
    UNDO_TOO_LATE = "undo_too_late"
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
    EXIT_RULE_INVALID = "exit_rule_not_offered"
    NO_STOP_INVALID = "no_stop_not_offered"
    CLIENT_OUTDATED = "client_update_required"
    NEED_MORE_BARS = "need_more_bars"
    PRICE_REQUIRED = "price_required"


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
        PracticeErrorCode.EXIT_RULE_INVALID,
        PracticeErrorCode.NO_STOP_INVALID,
        PracticeErrorCode.CLIENT_OUTDATED,
        PracticeErrorCode.PRICE_REQUIRED,
    },
)


class PracticeError(Exception):
    def __init__(self, code: PracticeErrorCode, detail: str | None = None) -> None:
        text = code.value if detail is None else f"{code.value}:{detail}"
        super().__init__(text)
        self.code: str = text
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


def is_swing(session: PracticeSession) -> bool:
    return session.style is PracticeStyle.SWING and session.problem.swing is not None


def plan_hold_end(session: PracticeSession, plan: TradePlan) -> int:
    """Scalp: close of D(horizon-1). Swing: close of D(horizon) (D0 = setup)."""
    if is_swing(session):
        return swing_hold_end(session.problem, plan.horizon_days)
    return hold_end_seconds(session.problem.windows, plan.horizon_days)


def scoring_resolution(session: PracticeSession, plan: TradePlan) -> str:
    return plan.scoring_resolution or STYLE_PRESETS[session.style].scoring_resolution


def _live_input(session: PracticeSession, plan: TradePlan) -> SimulationInput:
    """Pick the bars for the live view.

    Scoring bars (scalp 1-minute, swing daily/60-minute), or decision bars
    when those run further ahead (the user trades on coarser bars and the
    scoring bars are only read at finish).
    """
    hold_end = plan_hold_end(session, plan)
    fine = session_bars(session)
    coarse = merge_bars(session.live_bars, (), session.problem.windows)
    decision_s = resolution_seconds(plan.decision_resolution)
    fine_s = resolution_seconds(scoring_resolution(session, plan))
    swing = is_swing(session)
    use_coarse = bool(coarse) and (
        not fine or coarse[-1].time_s + decision_s > fine[-1].time_s + fine_s
    )
    bars = coarse if use_coarse else fine
    bar_s = decision_s if use_coarse else fine_s
    return SimulationInput(
        plan,
        session.intents,
        bars,
        hold_end,
        bar_seconds=bar_s,
        intent_offset_s=0 if use_coarse else max(0, decision_s - fine_s),
        orders_from_s=orders_from(session.problem) if swing else None,
        exit_times=(
            plan_exit_times(session.problem, plan, session.history_bars, bars, bar_s)
            if swing
            else frozenset()
        ),
    )


live_input = _live_input  # server replay (mobile) reuses the live view input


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
        self.setups: dict[str, dict[str, list[float]]] = defaultdict(
            lambda: defaultdict(list),
        )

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
            self.buckets["exit_rule"][plan.exit_rule.value].append(r)
        self._add_setup(session, score, r)
        self.buckets["adherence"][
            "adherent" if execution.adherent else "deviated"
        ].append(r)
        self.buckets["market"][session.problem.market].append(r)
        self.buckets["feed"][session.feed].append(r)
        self.buckets["price_source"][
            session.problem.price_source or "tradingview_replay"
        ].append(r)
        if session.problem.leader is not None:
            self.buckets["theme"][session.problem.leader.theme_label].append(r)
        self.buckets["day_type"][score.day_type.value].append(r)
        tags = set(plan.tags if plan is not None else ())
        tags.update(tag for intent in session.intents for tag in intent.tags)
        for tag in sorted(tags) or ["(태그 없음)"]:
            self.buckets["tag"][tag].append(r)
        if score.luck is not None and score.luck.actual_percentile is not None:
            self.luck.append(score.luck.actual_percentile)

    def _add_setup(
        self, session: PracticeSession, score: SessionScore, r: float
    ) -> None:
        detail = session.problem.swing
        if detail is None:
            return
        bucket = self.setups[detail.setup.value]
        bucket["actual"].append(r)
        reference = score.reference
        if reference is not None and reference.r is not None:
            bucket["reference"].append(reference.r)
            if reference.diff_r is not None:
                bucket["diff"].append(reference.diff_r)
        if score.luck is not None and score.luck.actual_percentile is not None:
            bucket["luck"].append(score.luck.actual_percentile)

    def setup_stats(self) -> dict[str, SetupStats]:
        result: dict[str, SetupStats] = {}
        for name, bucket in sorted(self.setups.items()):
            luck = bucket["luck"]
            diff = bucket["diff"]
            result[name] = SetupStats(
                setup=name,
                overall=_group(bucket["actual"]),
                reference=_group(bucket["reference"]),
                mean_diff_vs_reference_r=(
                    round(sum(diff) / len(diff), 4) if diff else None
                ),
                luck_sessions=len(luck),
                mean_luck_percentile=(
                    round(sum(luck) / len(luck), 2)
                    if len(luck) >= LUCK_MIN_SESSIONS
                    else None
                ),
            )
        return result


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
            and (
                style is PracticeStyle.SCALP or len(collector.luck) >= LUCK_MIN_SESSIONS
            )
            else None
        ),
        by_exit_rule=_groups(b["exit_rule"]) if style is PracticeStyle.SWING else {},
        by_setup=collector.setup_stats(),
        by_feed=_groups(b["feed"]),
        by_price_source=_groups(b["price_source"]),
        by_theme=_groups(b["theme"]),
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
        if not reducing and live.stop is None and not plan.no_stop:
            raise PracticeError(PracticeErrorCode.STOP_REQUIRED)
        if reducing and not ALLOW_PARTIAL_EXIT and payload.fraction < abs(position):
            raise PracticeError(PracticeErrorCode.PARTIAL_EXIT_DISABLED)
    elif payload.kind in ("cancel", "move_order"):
        if payload.order_id not in {order.order_id for order in live.pending}:
            raise PracticeError(PracticeErrorCode.ORDER_NOT_PENDING)
        if payload.kind == "move_order" and payload.price is None:
            raise PracticeError(PracticeErrorCode.PRICE_REQUIRED)
    elif payload.kind in {"place_limit", "place_trigger"}:
        if payload.fraction is None:
            raise PracticeError(PracticeErrorCode.FRACTION_REQUIRED)
        if payload.price is None or payload.side is None:
            raise PracticeError(PracticeErrorCode.PRICE_REQUIRED)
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
        swing_bank: FileSwingBank | None = None,
        rng: random.Random | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._bank: FileProblemBank = bank
        self._swing_bank: FileSwingBank | None = swing_bank
        self._store: FilePracticeStore = store
        self._rng: random.Random = rng or random.Random()  # noqa: S311
        self._clock: Callable[[], datetime] = clock

    @staticmethod
    def view(session: PracticeSession) -> PracticeSessionView:
        finished = session.phase is SessionPhase.FINISHED
        live = session.score.live if session.score is not None else live_state(session)
        problem = to_public(session.problem)
        if is_swing(session):
            # D0 (the setup day) must be fully on screen: replay starts at D1.
            problem = problem.model_copy(
                update={
                    "setup": setup_info(session.problem),
                    "replay_start_ms": int(
                        session.problem.windows[1].open_utc.timestamp() * 1000,
                    ),
                },
            )
        return PracticeSessionView(
            schema_version=session.schema_version,
            session_id=session.session_id,
            evidence_origin=session.evidence_origin,
            phase=session.phase,
            style=session.style,
            preset=STYLE_PRESETS[session.style],
            problem=problem,
            finish_until_s=_finish_until(session, live),
            plan=session.plan,
            intents=session.intents,
            live=live,
            integrity=session.integrity,
            skipped=session.skipped,
            score=session.score,
            day_type=session.problem.day_type if finished else None,
            feed=session.feed,
            cursor_s=session.cursor_s,
            server_options=session.server_options,
            issue_mode=session.problem.issue_mode,
            leader=session.problem.leader,
            price_source=session.problem.price_source,
        )

    @staticmethod
    def presets(client_version: int = 0) -> tuple[StylePreset, ...]:
        """Old extensions (no swing flow) keep seeing swing as disabled."""
        if client_version >= SWING_CLIENT_VERSION:
            return tuple(STYLE_PRESETS.values())
        return tuple(
            SWING_PRESET_FOR_OLD_CLIENTS
            if preset.style is PracticeStyle.SWING
            else preset
            for preset in STYLE_PRESETS.values()
        )

    def bank_summary(self, style: PracticeStyle = PracticeStyle.SCALP) -> BankSummary:
        played = self._store.played_problem_ids()
        if style is PracticeStyle.SWING:
            swing_played = sum(1 for p in played if p.startswith("sw-"))
            if self._swing_bank is None:
                return FileSwingBank(self._bank.path.with_name("_missing")).summary(
                    swing_played,
                )
            return self._swing_bank.summary(swing_played)
        return self._bank.summary(len(played), style)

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
        setup: SetupChoice = "any",
        client_version: int = 0,
    ) -> PracticeSession:
        if not STYLE_PRESETS[style].enabled:
            raise PracticeError(PracticeErrorCode.STYLE_UNAVAILABLE)
        played = self._store.played_problem_ids()
        if style is PracticeStyle.SWING:
            if client_version < SWING_CLIENT_VERSION:
                raise PracticeError(PracticeErrorCode.CLIENT_OUTDATED)
            problem = self._pick_swing(market, setup, played)
        else:
            bank = self._bank.load()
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

    def _pick_swing(
        self,
        market: MarketChoice,
        setup: SetupChoice,
        played: frozenset[str],
    ) -> PracticeProblem | None:
        bank = self._swing_bank
        if bank is None:
            message = "problem_bank_missing"
            raise BankUnavailableError(message)
        history = [
            PlayedSwing(s.problem.tv_symbol, s.problem.market, s.problem.day)
            for s in self._store.list_all()
            if s.style is PracticeStyle.SWING
        ]
        calendars = {m: bank.calendar_index(m) for m in ("kr", "us")}
        entries = bank.entries()
        for _ in range(5):  # an entry may not expand (calendar end): redraw
            entry = pick_swing(
                entries, market, setup, played, history, calendars, self._rng
            )
            if entry is None:
                return None
            problem = bank.expand(entry)
            if problem is not None:
                return problem
            played = played | {entry.problem_id}
        return None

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
        swing = is_swing(session)
        if (payload.no_stop or payload.exit_rule is not ExitRule.FIXED) and not swing:
            raise PracticeError(
                PracticeErrorCode.NO_STOP_INVALID
                if payload.no_stop
                else PracticeErrorCode.EXIT_RULE_INVALID,
            )
        horizon = self._horizon(session, payload)
        offered = (
            decision_resolutions_for(session.problem)
            if swing
            else preset.decision_resolutions
        )
        decision = _norm(payload.decision_resolution or offered[0])
        context = _norm(payload.context_resolution or preset.context_resolutions[0])
        if decision not in offered or context not in preset.context_resolutions:
            raise PracticeError(PracticeErrorCode.RESOLUTION_INVALID)
        # Swing: D0 (the setup day) is on screen; orders start with D1.
        lock_window = session.problem.windows[1 if swing else 0]
        open_s = int(lock_window.open_utc.timestamp())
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
            exit_rule=payload.exit_rule,
            scoring_resolution=(
                scoring_resolution_for(session.problem, decision)
                if swing
                else preset.scoring_resolution
            ),
            risk_unit=_no_stop_risk(session, payload),
            no_stop=payload.no_stop,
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

    @staticmethod
    def _horizon(session: PracticeSession, payload: PlanCreate) -> int:
        preset = STYLE_PRESETS[session.style]
        if payload.exit_rule is not ExitRule.FIXED:
            if (
                payload.exit_rule not in preset.trend_exits
                or preset.trend_cap_days is None
            ):
                raise PracticeError(PracticeErrorCode.EXIT_RULE_INVALID)
            return preset.trend_cap_days
        default = preset.default_horizon
        detail = session.problem.swing
        if detail is not None:
            default = SETUP_META[detail.setup].default_horizon
        horizon = payload.horizon_days or default
        if horizon not in preset.horizons or horizon > len(session.problem.windows):
            raise PracticeError(PracticeErrorCode.HORIZON_INVALID)
        return horizon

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
        scoring = scoring_resolution(session, plan)
        if is_swing(session) and resolution == "D":
            return self._store.save(_with_daily(session, plan, payload.bars))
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
        if is_swing(session):
            bar = bar.model_copy(
                update={
                    "time_s": normalize_bar_time(
                        session.problem, bar.time_s, plan.decision_resolution
                    ),
                },
            )
        if window_index(windows, bar.time_s) is None:
            raise PracticeError(PracticeErrorCode.BAR_OUTSIDE)
        if bar.time_s > plan_hold_end(session, plan):
            raise PracticeError(PracticeErrorCode.AFTER_HOLD)
        row = (bar.time_s, bar.open, bar.high, bar.low, bar.close, bar.volume)
        scoring = scoring_resolution(session, plan)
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
            price=payload.price,
            side=payload.side,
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

    def add_preopen_intent(
        self, session_id: str, payload: IntentCreate, ref_price: float
    ) -> PracticeSession:
        """Server replay: an order change after the plan lock, before any bar.

        Only order kinds (no market buy/sell); it acts from the first bar.
        """
        session, plan = self._require_trading(session_id)
        if payload.kind in ("buy", "sell"):
            raise PracticeError(PracticeErrorCode.BAR_REQUIRED)
        live = live_state(session)
        assert live is not None  # noqa: S101 — plan is locked
        bar = ReplayBar(
            time_s=payload.replay.replay_time_s,
            open=ref_price,
            high=ref_price,
            low=ref_price,
            close=ref_price,
            volume=0.0,
        )
        _validate_intent(
            payload.model_copy(
                update={"replay": payload.replay.model_copy(update={"bar": bar})}
            ),
            live,
            plan,
        )
        intent = Intent(
            seq=len(session.intents),
            kind=payload.kind,
            fraction=payload.fraction,
            order_id=payload.order_id,
            stop=payload.stop,
            price=payload.price,
            side=payload.side,
            tags=tuple(tag.strip()[:40] for tag in payload.tags if tag.strip()),
            note=payload.note.strip(),
            replay_time_s=payload.replay.replay_time_s,
            bar_time_s=payload.replay.replay_time_s,
            client_price=ref_price,
            recorded_at_utc=self._clock(),
            preopen=True,
        )
        return self._store.save(
            session.model_copy(update={"intents": (*session.intents, intent)}),
        )

    def drop_intents(
        self, session_id: str, from_seq: int, cursor_s: int
    ) -> tuple[PracticeSession, tuple[Intent, ...]]:
        """Server replay 되돌리기: remove the last intents if no bar went by since."""
        session, _plan = self._require_trading(session_id)
        dropped = tuple(i for i in session.intents if i.seq >= from_seq)
        if not dropped or any(i.replay_time_s != cursor_s for i in dropped):
            raise PracticeError(PracticeErrorCode.UNDO_TOO_LATE)
        age = (self._clock() - dropped[0].recorded_at_utc).total_seconds()
        if age > UNDO_WINDOW_SECONDS:
            raise PracticeError(PracticeErrorCode.UNDO_TOO_LATE)
        kept = tuple(i for i in session.intents if i.seq < from_seq)
        return self._store.save(session.model_copy(update={"intents": kept})), dropped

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
        if is_swing(session):
            return self._finish_swing(session, plan, payload)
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
        events = [
            *session.integrity,
            *self._missing_intents(session, plan, scored, resolution),
        ]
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

    def _missing_intents(
        self,
        session: PracticeSession,
        plan: TradePlan,
        scored: Sequence[ReplayBar],
        resolution: str,
    ) -> list[IntegrityEvent]:
        step = resolution_seconds(resolution)
        offset = max(0, resolution_seconds(plan.decision_resolution) - step)
        times = [bar.time_s for bar in scored]
        missing = [
            i.seq
            for i in session.intents
            if not any(t <= i.bar_time_s + offset < t + step for t in times)
        ]
        if not missing:
            return []
        return [
            self._server_event(
                "action_bar_missing",
                f"intent seq {missing[:5]} not covered by scored bars",
                None,
            ),
        ]

    def _finish_swing(
        self,
        session: PracticeSession,
        plan: TradePlan,
        payload: BarsUpload,
    ) -> PracticeSession:
        """Score on replay bars; ask for more bars while a rule is still open.

        Raises ``need_more_bars:<until_s>`` (after saving what was uploaded)
        when the user's trend exit or the setup's reference rule has not
        resolved yet and the replay can still go further. ``final`` uploads
        are scored as they are.
        """
        windows = session.problem.windows
        scoring = scoring_resolution(session, plan)
        uploaded = _norm(payload.resolution)
        stored = session
        if uploaded == "D":
            stored = _with_daily(session, plan, payload.bars)
            rows: Sequence[Sequence[float | None]] = ()
        else:
            rows = payload.bars
        fine = merge_bars(stored.bars, rows if uploaded == scoring else (), windows)
        coarse = merge_bars(
            stored.live_bars,
            rows
            if uploaded == plan.decision_resolution and uploaded != scoring
            else (),
            windows,
        )
        stored = stored.model_copy(
            update={"bars": to_rows(fine), "live_bars": to_rows(coarse)}
        )

        def tradable(series: Sequence[ReplayBar]) -> bool:
            return any((window_of(session.problem, b.time_s) or 0) >= 1 for b in series)

        if tradable(fine):
            scored, resolution = fine, scoring
        elif tradable(coarse):
            scored, resolution = coarse, plan.decision_resolution
        else:
            raise PracticeError(PracticeErrorCode.INSUFFICIENT_BARS)
        now = self._clock()
        score = score_swing(stored, scored, now, resolution)
        last = scored[-1].time_s
        open_rule = "hold_end_not_reached" in score.warnings or (
            "reference_rule_open" in score.warnings
        )
        if (
            open_rule
            and not payload.final
            and last < last_window_close(session.problem)
        ):
            self._store.save(stored)
            raise PracticeError(
                PracticeErrorCode.NEED_MORE_BARS,
                str(until_for_more(session.problem, last)),
            )
        events = [
            *session.integrity,
            *self._missing_intents(stored, plan, scored, resolution),
        ]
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


def _no_stop_risk(session: PracticeSession, payload: PlanCreate) -> float | None:
    """1R for a no-stop swing plan: 2 ATR14 at the planned average entry."""
    detail = session.problem.swing
    if not payload.no_stop or detail is None or not payload.entries:
        return None
    average = sum(level.price * level.weight for level in payload.entries) / sum(
        level.weight for level in payload.entries
    )
    return round(2 * detail.atr_ratio * average, 6)


def _with_daily(
    session: PracticeSession,
    plan: TradePlan,
    rows: Sequence[Sequence[float | None]],
) -> PracticeSession:
    """Daily upload: history before D0 (MAs) + D0.. bars when scoring on D."""
    history, inside = normalize_daily_rows(session.problem, rows)
    merged: dict[int, tuple[int, float, float, float, float, float | None]] = {
        int(row[0]): row for row in session.history_bars
    }
    merged.update({row[0]: row for row in history})
    update: dict[str, object] = {
        "history_bars": tuple(merged[key] for key in sorted(merged))[-80:],
    }
    if inside and scoring_resolution(session, plan) == "D":
        update["bars"] = to_rows(
            merge_bars(session.bars, inside, session.problem.windows)
        )
    return session.model_copy(update=update)


def _finish_until(session: PracticeSession, live: LiveState | None) -> int | None:
    """Swing: how far the extension should reveal before the first finish try."""
    plan = session.plan
    if (
        not is_swing(session)
        or plan is None
        or session.phase is not SessionPhase.TRADING
    ):
        return None
    detail = session.problem.swing
    assert detail is not None  # noqa: S101 — is_swing
    candidates: list[int] = []
    if plan.exit_rule is ExitRule.FIXED:
        candidates.append(plan_hold_end(session, plan))
    reference_days = SETUP_META[detail.setup].default_horizon
    if detail.setup.value != "rsi2":
        candidates.append(swing_hold_end(session.problem, reference_days))
    last = live.last_bar_time_s if live is not None else None
    candidates.append(until_for_more(session.problem, last))
    return max(candidates)
