"""Practice records for the mobile app (기록 tab) and screen views (매매 다시 보기).

Added paths only, under /api/practice/server/ (the phone reaches nothing else):

* records: one row per practice session of any feed (phone = "server",
  MacBook TradingView = "tradingview"), a detail view and filtered statistics
  that reuse ``compute_stats`` plus a cumulative-R curve;
* screen views: what the phone showed at each action (cursor, resolution,
  visible range, price range, indicators, pane split, drawings, order lines) and
  a small JPEG thumbnail, appended to ``practice/server_views/<id>.jsonl`` and
  ``practice/server_views/<id>/<seq>.jpg``. Neither is read by scoring.
"""

from __future__ import annotations

import base64
import binascii
import json
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

from fractal_journal.practice_models import (
    PracticeSession,
    PracticeStats,
    SessionPhase,
)
from fractal_journal.practice_service import compute_stats

if TYPE_CHECKING:
    from pathlib import Path

    from fractal_journal.practice_store import FilePracticeStore

MAX_VIEWS = 2000
MAX_THUMB_BYTES = 200_000


class RecordRow(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    session_id: str
    feed: str  # server (phone) / tradingview (MacBook)
    phase: str
    style: str
    market: str
    name: str
    tv_symbol: str
    day: date
    created_at_utc: datetime
    finished_at_utc: datetime | None
    theme_label: str | None
    leader_rank: int | None
    side: str | None
    decision_resolution: str | None
    actual_r: float | None
    plan_r: float | None
    diff_r: float | None
    adherent: bool | None
    traded: bool | None
    luck_percentile: float | None
    mask_symbol: bool
    mask_date: bool


class CurvePoint(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    session_id: str
    finished_at_utc: datetime | None
    r: float
    cumulative_r: float


class RecordStats(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    sessions: int  # finished sessions that matched the filter
    stats: PracticeStats
    curve: tuple[CurvePoint, ...]
    mean_plan_gap_r: float | None  # mean (actual - plan) over traded sessions
    luck_min_sessions: int


class RecordDetail(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True)

    row: RecordRow
    session: dict[str, Any]  # the session file minus the bar arrays
    has_views: bool


ViewKind = Literal[
    "undo",
    "place_trigger",
    "plan_lock",
    "res",
    "place_limit",
    "move_order",
    "cancel",
    "buy",
    "sell",
    "move_stop",
    "draw_add",
    "draw_edit",
    "draw_delete",
    "draw_clear",
    "auto_start",
    "auto_stop",
    "fill",
    "finish",
]


class ViewCreate(BaseModel):
    """One screen state; extra keys (lines, drawings, …) are kept as given."""

    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="allow")

    kind: ViewKind
    label: str = Field(default="", max_length=120)
    cursor_s: int | None = None
    res: str = Field(max_length=4)
    at_client_ms: int | None = None
    thumb: str | None = Field(default=None, max_length=MAX_THUMB_BYTES * 2)


class ViewRecord(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(frozen=True, extra="allow")

    seq: int
    kind: str
    label: str = ""
    cursor_s: int | None = None
    res: str
    at_utc: datetime
    thumb: bool = False


def _row(session: PracticeSession) -> RecordRow:
    problem = session.problem
    score = session.score
    ex = score.execution if score is not None else None
    luck = score.luck if score is not None else None
    options = session.server_options
    return RecordRow(
        session_id=session.session_id,
        feed=session.feed,
        phase=session.phase.value,
        style=session.style.value,
        market=problem.market,
        name=problem.name or problem.tv_symbol,
        tv_symbol=problem.tv_symbol,
        day=problem.day,
        created_at_utc=session.created_at_utc,
        finished_at_utc=session.finished_at_utc,
        theme_label=problem.leader.theme_label if problem.leader else None,
        leader_rank=problem.leader.rank if problem.leader else None,
        side=session.plan.side.value if session.plan is not None else None,
        decision_resolution=(
            session.plan.decision_resolution if session.plan is not None else None
        ),
        actual_r=ex.actual_r if ex else None,
        plan_r=ex.plan_r if ex else None,
        diff_r=ex.diff_r if ex else None,
        adherent=ex.adherent if ex else None,
        traded=ex.traded if ex else None,
        luck_percentile=luck.actual_percentile if luck else None,
        mask_symbol=bool(options and options.mask_symbol),
        mask_date=bool(options and options.mask_date),
    )


@dataclass(frozen=True)
class RecordFilter:
    market: str | None = None
    style: str | None = None
    feed: str | None = None  # server (phone) / tradingview (MacBook)
    since: date | None = None  # played on or after (created date, UTC)
    until: date | None = None
    result: Literal["win", "loss", "none"] | None = None

    def matches(self, session: PracticeSession) -> bool:
        played = session.created_at_utc.date()
        checks = (
            not self.market or session.problem.market == self.market,
            not self.style or session.style.value == self.style,
            not self.feed or session.feed == self.feed,
            not self.since or played >= self.since,
            not self.until or played <= self.until,
        )
        return all(checks) and self._result_ok(session)

    def _result_ok(self, session: PracticeSession) -> bool:
        if not self.result:
            return True
        ex = session.score.execution if session.score else None
        r = ex.actual_r if ex and ex.traded else None
        if self.result == "none":
            return r is None
        if r is None:
            return False
        return r > 0 if self.result == "win" else r <= 0


class RecordService:
    def __init__(self, store: FilePracticeStore) -> None:
        self.store = store
        self._lock = threading.Lock()

    # ── records ─────────────────────────────────────────────────────────────
    def _filtered(self, flt: RecordFilter) -> list[PracticeSession]:
        rows = [s for s in self.store.list_all() if flt.matches(s)]
        rows.sort(key=lambda s: s.created_at_utc, reverse=True)
        return rows

    def rows(self, flt: RecordFilter) -> list[RecordRow]:
        return [_row(s) for s in self._filtered(flt)]

    def detail(self, session_id: str) -> RecordDetail:
        session = self.store.get(session_id)
        dump = session.model_dump(
            mode="json", exclude={"bars", "live_bars", "history_bars"}
        )
        has_views = self._views_path(session_id).exists()
        return RecordDetail(row=_row(session), session=dump, has_views=has_views)

    def stats(self, luck_min: int, flt: RecordFilter) -> RecordStats:
        sessions = self._filtered(flt)
        finished = [s for s in sessions if s.phase is SessionPhase.FINISHED]
        ordered = sorted(finished, key=lambda s: s.finished_at_utc or s.created_at_utc)
        curve: list[CurvePoint] = []
        total = 0.0
        gaps: list[float] = []
        for s in ordered:
            ex = s.score.execution if s.score else None
            if not ex or not ex.traded or ex.actual_r is None:
                continue
            total += ex.actual_r
            curve.append(
                CurvePoint(
                    session_id=s.session_id,
                    finished_at_utc=s.finished_at_utc,
                    r=round(ex.actual_r, 4),
                    cumulative_r=round(total, 4),
                )
            )
            if ex.plan_r is not None:
                gaps.append(ex.actual_r - ex.plan_r)
        return RecordStats(
            sessions=len(finished),
            stats=compute_stats(finished),
            curve=tuple(curve),
            mean_plan_gap_r=round(sum(gaps) / len(gaps), 4) if gaps else None,
            luck_min_sessions=luck_min,
        )

    # ── screen views ────────────────────────────────────────────────────────
    def _views_dir(self) -> Path:
        return self.store.directory.parent / "server_views"

    def _views_path(self, session_id: str) -> Path:
        return self._views_dir() / f"{session_id}.jsonl"

    def thumb_path(self, session_id: str, seq: int) -> Path:
        return self._views_dir() / session_id / f"{seq}.jpg"

    def views(self, session_id: str) -> list[ViewRecord]:
        self.store.get(session_id)
        path = self._views_path(session_id)
        if not path.exists():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()
        return [ViewRecord.model_validate_json(x) for x in lines if x.strip()]

    def add_view(self, session_id: str, view: ViewCreate) -> ViewRecord:
        self.store.get(session_id)  # the session must exist
        with self._lock:
            existing = self.views(session_id)
            if len(existing) >= MAX_VIEWS:
                msg = "too_many_views"
                raise ValueError(msg)
            seq = len(existing)
            body = view.model_dump(mode="json", exclude={"thumb"})
            has_thumb = False
            if view.thumb:
                raw = view.thumb.split(",", 1)[-1]
                try:
                    data = base64.b64decode(raw, validate=True)
                except (binascii.Error, ValueError):
                    data = b""
                if data[:3] == b"\xff\xd8\xff" and len(data) <= MAX_THUMB_BYTES:
                    path = self.thumb_path(session_id, seq)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    has_thumb = True
            record = ViewRecord(
                **{**body, "seq": seq, "at_utc": datetime.now(UTC), "thumb": has_thumb}
            )
            path = self._views_path(session_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record.model_dump(mode="json"), ensure_ascii=False))
                fh.write("\n")
            return record
