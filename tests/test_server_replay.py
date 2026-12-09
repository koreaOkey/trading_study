"""Server replay (mobile): cursor, chart without future bars, step until, intents."""

import json
import math
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fractal_journal.config import Settings
from fractal_journal.main import create_app
from fractal_journal.minute_store import MinuteStore, write_month
from fractal_journal.mobile_bank import MobileBank, daily_from_minutes
from fractal_journal.practice_bank import FileProblemBank
from fractal_journal.practice_models import PlanLevel
from fractal_journal.practice_service import PracticeError, PracticeService
from fractal_journal.practice_store import FilePracticeStore
from fractal_journal.provider import FixtureOhlcvProvider
from fractal_journal.server_replay import (
    DrawingsDoc,
    ServerIntentCreate,
    ServerPlanCreate,
    ServerReplay,
    ServerSessionCreate,
    StepRequest,
)
from fractal_journal.theme_leaders import DailyData

START = date(2024, 3, 1)
D0 = START + timedelta(days=30)
TOKEN = "server-token"  # noqa: S105
HEADERS = {"Authorization": f"Bearer {TOKEN}"}


def _price(minute: int) -> float:
    """Days before D0: noisy around 100. D0: down to 95 at 02:00 then up."""
    d0_minute = 30 * 1440
    if minute < d0_minute:
        return 100 + 2 * math.sin(minute / 300)
    m = minute - d0_minute
    if m <= 120:
        return 100 - 5 * m / 120
    return min(95 + (m - 120) / 100, 120)


def _store(root: Path) -> MinuteStore:
    rows = []
    for minute in range(33 * 1440):
        base = int(datetime.combine(START, datetime.min.time(), UTC).timestamp())
        p = _price(minute)
        rows.append((base + minute * 60, p, p + 0.05, p - 0.05, p, 10.0))
    by_month: dict[str, list] = {}
    for row in rows:
        by_month.setdefault(
            datetime.fromtimestamp(row[0], UTC).strftime("%Y-%m"), []
        ).append(row)
    for key, part in by_month.items():
        write_month(root, "crypto", "BTCUSDT", key, part)
    store = MinuteStore(root)
    store.write_coverage("crypto", "BTCUSDT")
    daily = daily_from_minutes(rows, "crypto")
    write_month(
        root,
        "daily",
        "BTCUSDT",
        "all",
        [
            (
                int(datetime.combine(b.day, datetime.min.time(), UTC).timestamp()),
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume or 0,
            )
            for b in daily
        ],
    )
    (root / "calendar.json").write_text("{}")
    (root / "themes.json").write_text(json.dumps({"themes": []}))
    return store


class _OnlyD0(random.Random):
    """rng whose crypto picks land on BTCUSDT / D0."""

    def choice(self, seq):  # type: ignore[override]
        items = list(seq)
        if items and isinstance(items[0], date):
            return D0
        if "crypto" in items:
            return "crypto"
        return items[0]

    def shuffle(self, x) -> None:  # type: ignore[override]
        x.sort()


@pytest.fixture
def replay(tmp_path: Path) -> ServerReplay:
    store = _store(tmp_path / "ms")
    practice_store = FilePracticeStore(tmp_path / "data")
    bank = FileProblemBank(tmp_path / "missing.json")
    service = PracticeService(bank, practice_store)
    return ServerReplay(
        service,
        practice_store,
        MobileBank(store, DailyData(tmp_path / "ms")),
        bank,
        rng=_OnlyD0(),
    )


def _open_s() -> int:
    return int(datetime.combine(D0, datetime.min.time(), UTC).timestamp())


def _lock(replay: ServerReplay, **plan: object) -> str:
    session = replay.create(
        ServerSessionCreate(market="crypto", style="scalp", mode="random")
    )
    assert session.problem.day == D0
    assert session.cursor_s == _open_s()
    body = {
        "trend": "up",
        "today": "up",
        "side": "long",
        "entries": (PlanLevel(price=96.0, weight=100),),
        "stop": 90.0,
        "targets": (),
        "decision_resolution": "5",
        "horizon_days": 3,
    } | plan
    replay.lock_plan(session.session_id, ServerPlanCreate(**body))  # type: ignore[arg-type]
    return session.session_id


def test_chart_never_contains_bars_at_or_after_cursor(replay: ServerReplay) -> None:
    sid = _lock(replay)
    for res in ("1", "5", "15", "60", "240", "D", "W"):
        chart = replay.chart(replay.get(sid), res)
        assert chart.bars
        assert all(bar[0] < _open_s() for bar in chart.bars), res
        assert chart.history_count == len(chart.bars)
    replay.step(sid, StepRequest(n=3))  # three 5-minute bars → 00:15
    session = replay.get(sid)
    assert session.cursor_s == _open_s() + 15 * 60
    hourly = replay.chart(session, "60")
    last = hourly.bars[-1]
    assert last[0] == _open_s()
    assert hourly.partial_last
    # the forming hour only knows its first 15 minutes
    assert last[3] == pytest.approx(_price(30 * 1440 + 14) - 0.05)
    one = replay.chart(session, "1")
    assert one.bars[-1][0] == _open_s() + 14 * 60
    # session bars stored for the engine are the revealed ones only
    assert max(row[0] for row in session.bars) == _open_s() + 14 * 60


def test_step_until_fill_stops_on_the_fill_bar(replay: ServerReplay) -> None:
    sid = _lock(replay)
    result = replay.step(sid, StepRequest(until=("fill",), res="5"))
    assert result.stopped_by == "fill"
    assert [f.source for f in result.new_fills] == ["plan_entry"]
    fill = result.new_fills[0]
    assert fill.price == 96.0
    cursor = result.session.cursor_s
    assert cursor is not None
    assert fill.time_s < cursor <= fill.time_s + 5 * 60  # the 5-minute bar holding it
    assert result.chart is not None
    assert all(bar[0] < cursor for bar in result.chart.bars)
    # next until-fill: nothing pending except the stop, price rises → runs to the end
    again = replay.step(sid, StepRequest(until=("fill", "session_end"), res="5"))
    assert again.stopped_by == "session_end"
    assert again.session.cursor_s == _open_s() + 86_400


def test_drag_intents_and_finish_score(replay: ServerReplay) -> None:
    sid = _lock(replay, entries=(PlanLevel(price=90.5, weight=100),), stop=89.0)
    info = replay.view(replay.get(sid)).server
    assert info.orders_open  # limits may move before the first bar (§10 item 4)
    assert not info.first_bar
    with pytest.raises(PracticeError):  # no bar revealed yet: no market buy
        replay.add_intent(sid, ServerIntentCreate(kind="buy", fraction=0.25))
    replay.step(sid, StepRequest(n=1))
    assert replay.view(replay.get(sid)).server.first_bar
    # drag the planned buy line above the price → fills now (cancel + buy)
    session = replay.add_intent(
        sid, ServerIntentCreate(kind="move_order", order_id="E1", price=150.0)
    )
    live = replay.practice.view(session).live
    assert live is not None
    assert live.position_units == pytest.approx(1.0)
    assert not live.pending
    # new sell limit above the price (exit line), then move it
    session = replay.add_intent(
        sid,
        ServerIntentCreate(kind="place_limit", side="sell", fraction=0.5, price=101.0),
    )
    live = replay.practice.view(session).live
    assert live is not None
    order = live.pending[0]
    assert order.kind == "target"
    session = replay.add_intent(
        sid, ServerIntentCreate(kind="move_order", order_id=order.order_id, price=100.5)
    )
    result = replay.step(sid, StepRequest(until=("fill",)))
    assert result.stopped_by == "fill"
    assert result.new_fills[0].price == 100.5
    assert result.new_fills[0].source == "target"
    finished = replay.finish(sid)
    score = finished.score
    assert score is not None
    assert score.scored_resolution == "1"
    # drag-to-fill is stored as cancel + manual buy; the later drag as a move
    assert score.execution.order_moves == 1
    assert score.execution.cancels == 1
    assert score.execution.off_plan_fills == 1
    assert score.execution.new_limits == 1
    assert not score.execution.adherent
    assert finished.cursor_s is not None
    assert finished.cursor_s >= _open_s() + 3 * 86_400 - 60
    review = replay.chart(finished, "5")
    assert review.bars[-1][0] >= _open_s() + 3 * 86_400 - 300


def test_step_requires_locked_plan(replay: ServerReplay) -> None:
    session = replay.create(ServerSessionCreate(market="crypto", style="scalp"))
    with pytest.raises(PracticeError):
        replay.step(session.session_id, StepRequest(n=1))


def test_api_routes_are_added_and_old_ones_unchanged(tmp_path: Path) -> None:
    _store(tmp_path / "ms")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            screenshot_dir=tmp_path / "data" / "screenshots",
            api_token=TOKEN,
            practice_bank_path=tmp_path / "missing.json",
            mobile_store_dir=tmp_path / "ms",
        ),
        provider=FixtureOhlcvProvider(),
    )
    client = TestClient(app)
    old = client.get("/api/practice/styles", headers=HEADERS)
    assert old.status_code == 200
    assert [s["enabled"] for s in old.json()] == [True, False]
    assert client.get("/api/practice/server/options").status_code == 401
    created = client.post(
        "/api/practice/server/sessions",
        json={"market": "crypto", "style": "scalp", "mode": "random"},
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    sid = body["session"]["session_id"]
    assert body["session"]["feed"] == "server"
    assert body["session"]["problem"]["market"] == "crypto"
    assert body["session"]["server_options"]["mask_price"] is True
    chart = client.get(
        f"/api/practice/server/sessions/{sid}/chart?res=5", headers=HEADERS
    )
    assert chart.status_code == 200
    cursor = chart.json()["cursor_s"]
    assert all(bar[0] < cursor for bar in chart.json()["bars"])
    step = client.post(
        f"/api/practice/server/sessions/{sid}/step", json={"n": 1}, headers=HEADERS
    )
    assert step.status_code == 409
    listing = client.get("/api/practice/server/sessions", headers=HEADERS)
    assert [s["session_id"] for s in listing.json()] == [sid]
    url = f"/api/practice/server/sessions/{sid}/drawings"
    assert client.get(url, headers=HEADERS).json() == {"drawings": []}
    fib = {"id": "d1", "kind": "fib", "pts": [{"t": 1, "p": 2.0}, {"t": 5, "p": 3.0}], "extend": False}
    saved = client.put(url, json={"drawings": [fib]}, headers=HEADERS)
    assert saved.status_code == 200, saved.text
    assert client.get(url, headers=HEADERS).json()["drawings"][0]["id"] == "d1"
    assert client.put(url, json={"drawings": [fib]}).status_code == 401


def test_profile_uses_minutes_up_to_the_cursor(replay: ServerReplay) -> None:
    sid = _lock(replay)
    session = replay.get(sid)
    start = _open_s() - 2 * 86_400
    before = replay.profile(session, start, _open_s() + 86_400)
    assert before.to_s == _open_s()  # clipped to the cursor
    assert before.bars == 2 * 1440
    assert before.source == "1m"
    assert len(before.rows) == 75
    assert before.poc is not None
    assert sum(before.rows) == pytest.approx(10.0 * 2 * 1440, rel=1e-6)
    replay.step(sid, StepRequest(n=6))  # 30 minutes of D0
    after = replay.profile(replay.get(sid), start, _open_s() + 86_400)
    assert after.bars == 2 * 1440 + 30
    d0 = replay.profile(replay.get(sid), _open_s(), _open_s() + 86_400)
    assert d0.bars == 30
    assert d0.lo == pytest.approx(_price(30 * 1440 + 29) - 0.05)  # D0 low so far


def test_drawings_round_trip_beside_the_session(replay: ServerReplay) -> None:
    sid = _lock(replay)
    assert replay.drawings(sid).drawings == ()
    doc = DrawingsDoc.model_validate(
        {
            "drawings": [
                {"id": "d1", "kind": "fib", "pts": [{"t": _open_s() - 3600, "p": 95.0}, {"t": _open_s() - 60, "p": 99.0}]},
                {"id": "d2", "kind": "channel", "pts": [{"t": 1, "p": 1.0}, {"t": 2, "p": 2.0}, {"t": 3, "p": 1.5}], "extend": True},
            ]
        }
    )
    replay.save_drawings(sid, doc)
    again = replay.drawings(sid)
    assert [d.id for d in again.drawings] == ["d1", "d2"]
    assert again.drawings[1].extend
    # scoring never sees them: the session file is unchanged by drawings
    assert replay.get(sid).session_id == sid
    with pytest.raises(ValidationError):
        DrawingsDoc.model_validate({"drawings": [{"id": "x", "kind": "fib", "pts": [{"t": 1, "p": 1.0}]}]})


def test_records_rows_stats_and_review_chart(replay: ServerReplay) -> None:
    from fractal_journal.server_records import RecordFilter, RecordService  # noqa: PLC0415

    records = RecordService(replay.store)
    sid = _lock(replay)
    replay.step(sid, StepRequest(n=3))
    live = replay.get(sid)
    [row] = records.rows(RecordFilter())
    assert row.session_id == sid
    assert row.phase == "trading"
    assert row.actual_r is None
    assert records.rows(RecordFilter(market="kr")) == []
    replay.add_intent(sid, ServerIntentCreate(kind="buy", fraction=1.0))
    replay.step(sid, StepRequest(n=2))
    replay.add_intent(sid, ServerIntentCreate(kind="sell", fraction=1.0))
    finished = replay.finish(sid)
    assert finished.score is not None
    [row] = records.rows(RecordFilter(feed="server"))
    assert row.phase == "finished"
    assert row.actual_r == finished.score.execution.actual_r
    assert row.adherent is False
    stats = records.stats(30, RecordFilter())
    assert stats.sessions == 1
    assert len(stats.curve) == 1
    assert stats.curve[0].cumulative_r == pytest.approx(row.actual_r or 0, abs=1e-3)
    assert stats.stats.by_style["scalp"].overall.sessions == 1
    win = records.rows(RecordFilter(result="win"))
    loss = records.rows(RecordFilter(result="loss"))
    assert len(win) + len(loss) == 1
    detail = records.detail(sid)
    assert "bars" not in detail.session
    assert detail.session["intents"]
    assert detail.has_views is False
    # review chart at an earlier cursor: no bar after it
    at = live.cursor_s or 0
    early = replay.chart(finished, "5", until=at)
    assert early.cursor_s == at
    assert all(bar[0] < at for bar in early.bars)
    assert replay.chart(finished, "5").cursor_s > at


def test_screen_views_append_with_thumbnail(replay: ServerReplay) -> None:
    import base64  # noqa: PLC0415

    from fractal_journal.server_records import RecordService, ViewCreate  # noqa: PLC0415

    records = RecordService(replay.store)
    sid = _lock(replay)
    jpeg = base64.b64encode(b"\xff\xd8\xff\xe0" + b"0" * 100).decode()
    first = records.add_view(
        sid,
        ViewCreate.model_validate(
            {
                "kind": "plan_lock",
                "res": "5",
                "cursor_s": _open_s(),
                "range": {"from": 1, "to": 2},
                "lines": [{"kind": "stop", "price": 90}],
                "thumb": f"data:image/jpeg;base64,{jpeg}",
            }
        ),
    )
    second = records.add_view(
        sid, ViewCreate.model_validate({"kind": "res", "res": "1", "thumb": "bm90IGpwZWc="})
    )
    assert (first.seq, second.seq) == (0, 1)
    assert first.thumb is True
    assert second.thumb is False  # not a JPEG: dropped, the record stays
    views = records.views(sid)
    assert [v.kind for v in views] == ["plan_lock", "res"]
    assert views[0].model_dump()["lines"] == [{"kind": "stop", "price": 90}]
    assert records.thumb_path(sid, 0).read_bytes().startswith(b"\xff\xd8\xff")
    assert records.detail(sid).has_views
    with pytest.raises(ValidationError):
        ViewCreate.model_validate({"kind": "nope", "res": "5"})


def test_record_routes(tmp_path: Path) -> None:
    _store(tmp_path / "ms")
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            screenshot_dir=tmp_path / "data" / "screenshots",
            api_token=TOKEN,
            practice_bank_path=tmp_path / "missing.json",
            mobile_store_dir=tmp_path / "ms",
        ),
        provider=FixtureOhlcvProvider(),
    )
    client = TestClient(app)
    assert client.get("/api/practice/server/records").status_code == 401
    created = client.post(
        "/api/practice/server/sessions",
        json={"market": "crypto", "style": "scalp", "mode": "random"},
        headers=HEADERS,
    )
    sid = created.json()["session"]["session_id"]
    rows = client.get("/api/practice/server/records?feed=server", headers=HEADERS)
    assert rows.status_code == 200, rows.text
    assert [r["session_id"] for r in rows.json()] == [sid]
    assert client.get("/api/practice/server/records?feed=tradingview", headers=HEADERS).json() == []
    stats = client.get("/api/practice/server/records/stats?market=crypto", headers=HEADERS)
    assert stats.status_code == 200, stats.text
    assert stats.json()["sessions"] == 0
    assert stats.json()["luck_min_sessions"] == 30
    detail = client.get(f"/api/practice/server/records/{sid}", headers=HEADERS)
    assert detail.status_code == 200, detail.text
    assert detail.json()["row"]["feed"] == "server"
    url = f"/api/practice/server/sessions/{sid}/views"
    added = client.post(url, json={"kind": "res", "res": "15", "cursor_s": 1}, headers=HEADERS)
    assert added.status_code == 200, added.text
    assert client.post(url, json={"kind": "res", "res": "15"}).status_code == 401
    assert [v["kind"] for v in client.get(url, headers=HEADERS).json()] == ["res"]
    assert client.get(f"{url}/0/thumb", headers=HEADERS).status_code == 404
    chart = client.get(
        f"/api/practice/server/sessions/{sid}/chart?res=5&until=1", headers=HEADERS
    )
    assert chart.status_code == 200
    assert chart.json()["cursor_s"] == 1


def test_preopen_order_moves_act_from_the_first_bar(replay: ServerReplay) -> None:
    sid = _lock(replay)
    before = replay.get(sid).cursor_s
    session = replay.add_intent(
        sid, ServerIntentCreate(kind="move_order", order_id="E1", price=97.0)
    )
    assert session.cursor_s == before  # nothing revealed, nothing filled
    assert session.intents[-1].preopen
    live = replay.practice.view(session).live
    assert live is not None
    assert live.pending[0].price == 97.0
    assert not live.fills
    session = replay.add_intent(
        sid,
        ServerIntentCreate(kind="place_limit", side="buy", fraction=0.5, price=95.0),
    )
    live = replay.practice.view(session).live
    assert live is not None
    assert sorted(o.price for o in live.pending) == [95.0, 97.0]
    result = replay.step(sid, StepRequest(until=("fill",), res="1"))
    fill = result.new_fills[0]
    assert fill.source == "plan_entry"
    assert fill.price <= 97.0
    assert fill.price > 96.0  # the moved line, not the planned 96
    assert fill.time_s >= _open_s()


def test_undo_while_the_cursor_has_not_moved(replay: ServerReplay) -> None:
    sid = _lock(replay)
    replay.step(sid, StepRequest(n=1))
    seq = len(replay.get(sid).intents)
    session = replay.add_intent(sid, ServerIntentCreate(kind="buy", fraction=0.25))
    live = replay.practice.view(session).live
    assert live is not None
    assert live.position_units == pytest.approx(0.25)
    session = replay.undo(sid, seq)
    live = replay.practice.view(session).live
    assert live is not None
    assert live.position_units == 0
    assert len(session.intents) == seq
    assert [u["kind"] for u in replay.undone(sid)] == ["buy"]
    replay.add_intent(sid, ServerIntentCreate(kind="buy", fraction=0.25))
    replay.step(sid, StepRequest(n=1))
    with pytest.raises(PracticeError):  # a bar went by: too late
        replay.undo(sid, seq)


def test_trigger_orders_fill_when_the_price_reaches_them(replay: ServerReplay) -> None:
    sid = _lock(replay, entries=(PlanLevel(price=80.0, weight=100),), stop=70.0)
    replay.step(sid, StepRequest(n=24))  # 02:00, the low (95)
    session = replay.add_intent(
        sid,
        ServerIntentCreate(kind="place_trigger", side="buy", fraction=0.5, price=96.0),
    )
    live = replay.practice.view(session).live
    assert live is not None
    trig = next(o for o in live.pending if o.trigger)
    assert trig.order_id.startswith("C")
    assert trig.kind == "entry"
    assert live.position_units == 0
    result = replay.step(sid, StepRequest(until=("fill",), res="1"))
    fill = result.new_fills[0]
    assert fill.source == "trigger"
    assert fill.price == pytest.approx(96.0)
    assert fill.units == pytest.approx(0.5)


def test_trigger_already_reached_fills_now(replay: ServerReplay) -> None:
    sid = _lock(replay, entries=(PlanLevel(price=80.0, weight=100),), stop=70.0)
    replay.step(sid, StepRequest(n=24))
    session = replay.add_intent(
        sid,
        ServerIntentCreate(kind="place_trigger", side="buy", fraction=0.25, price=99.0),
    )
    trig = next(o for o in replay.practice.view(session).live.pending if o.trigger)  # type: ignore[union-attr]
    # drag the buy trigger below the price: reached → buys now
    session = replay.add_intent(
        sid, ServerIntentCreate(kind="move_order", order_id=trig.order_id, price=94.0)
    )
    live = replay.practice.view(session).live
    assert live is not None
    assert live.position_units == pytest.approx(0.25)
    assert live.fills[-1].source == "manual"
    session = replay.add_intent(
        sid,
        ServerIntentCreate(kind="place_trigger", side="buy", fraction=0.25, price=90.0),
    )
    live = replay.practice.view(session).live
    assert live is not None
    assert live.position_units == pytest.approx(0.5)
    assert not any(o.trigger for o in live.pending)


def test_play_streams_only_revealed_bars(replay: ServerReplay) -> None:
    import json as _json

    from fractal_journal import server_replay as sr

    sid = _lock(replay)
    start = replay.get(sid).cursor_s or 0
    events = []
    for chunk in replay.play(sid, sr.PlayRequest(mult=64.0)):
        assert chunk.startswith("data: ")
        events.append(_json.loads(chunk[6:]))
        if len(events) >= 3:  # noqa: PLR2004
            break
    assert len(events) == 3  # noqa: PLR2004
    cursors = [e["session"]["cursor_s"] for e in events]
    assert cursors == sorted(cursors)
    assert cursors[0] > start
    # every bar sent is at or before the cursor of its own event
    for e in events:
        bars = (e["chart"] or {}).get("bars", [])
        assert all(b["time"] < e["session"]["cursor_s"] for b in bars)
    # the server cursor is exactly where the last event left it
    assert replay.get(sid).cursor_s == cursors[-1]


def test_play_on_a_finished_session_sends_an_error_event(replay: ServerReplay) -> None:
    from fractal_journal import server_replay as sr

    sid = _lock(replay)
    replay.finish(sid)
    chunks = list(replay.play(sid, sr.PlayRequest()))
    assert len(chunks) == 1
    assert chunks[0].startswith("event: error\ndata: ")
    assert "session_finished" in chunks[0]


def test_undo_refused_a_minute_after_the_fill(tmp_path: Path) -> None:
    """Even with the cursor unmoved: a stray tap must not undo an old fill."""
    now = [datetime(2026, 12, 9, 2, 0, tzinfo=UTC)]
    store = _store(tmp_path / "ms")
    practice_store = FilePracticeStore(tmp_path / "data")
    bank = FileProblemBank(tmp_path / "missing.json")
    service = PracticeService(bank, practice_store, clock=lambda: now[0])
    replay = ServerReplay(
        service,
        practice_store,
        MobileBank(store, DailyData(tmp_path / "ms")),
        bank,
        rng=_OnlyD0(),
    )
    sid = _lock(replay)
    replay.step(sid, StepRequest(n=1))
    seq = len(replay.get(sid).intents)
    replay.add_intent(sid, ServerIntentCreate(kind="buy", fraction=0.25))
    now[0] += timedelta(seconds=61)
    with pytest.raises(PracticeError):
        replay.undo(sid, seq)
    now[0] -= timedelta(seconds=30)  # 31 s after: still allowed
    session = replay.undo(sid, seq)
    assert len(session.intents) == seq
