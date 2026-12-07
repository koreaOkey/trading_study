import json
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from fractal_journal.config import Settings
from fractal_journal.main import create_app
from fractal_journal.practice_bank import (
    DailyBar,
    Instrument,
    ProblemBank,
    find_candidates,
    to_problem,
)
from fractal_journal.practice_models import PracticeSessionView, PracticeStats
from fractal_journal.provider import FixtureOhlcvProvider

TOKEN = "practice-token"  # noqa: S105
HEADERS = {"Authorization": f"Bearer {TOKEN}"}


def _write_bank(path: Path) -> None:
    bars: list[DailyBar] = []
    day = date(2024, 7, 1)
    while len(bars) < 40:
        if day.weekday() < 5:
            bars.append(DailyBar(day, 100, 101, 99, 100, 1000))
        day += timedelta(days=1)
    bars[30] = DailyBar(bars[30].day, 100, 108, 99, 107, 1000)
    problems = []
    for market, tv in (("kr", "KRX:005930"), ("us", "NASDAQ:AAPL")):
        instrument = Instrument(market, "stock", tv, tv.split(":")[1], "")  # pyright: ignore[reportArgumentType]
        problems.extend(
            to_problem(candidate)
            for candidate in find_candidates(
                instrument, bars, earliest=date(2024, 1, 1)
            )
        )
    bank = ProblemBank(generated_at_utc="x", params={}, problems=tuple(problems))
    path.write_text(bank.model_dump_json(), encoding="utf-8")


def _client(tmp_path: Path) -> TestClient:
    bank_path = tmp_path / "bank.json"
    _write_bank(bank_path)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            screenshot_dir=tmp_path / "data" / "screenshots",
            api_token=TOKEN,
            practice_bank_path=bank_path,
        ),
        provider=FixtureOhlcvProvider(),
    )
    return TestClient(app)


def _bar(time_s: int, close: float) -> list[float]:
    return [time_s, close, close + 0.1, close - 0.1, close, 100]


def _snapshot(time_s: int, close: float | None = None) -> dict[str, object]:
    snapshot: dict[str, object] = {"replay_time_s": time_s, "resolution": "1"}
    if close is not None:
        snapshot["bar"] = {
            "time_s": time_s,
            "open": close,
            "high": close + 0.1,
            "low": close - 0.1,
            "close": close,
        }
    return snapshot


def _plan(open_s: int, **overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "trend": "up",
        "today": "up",
        "side": "long",
        "entries": [{"price": 100, "weight": 50}, {"price": 99, "weight": 50}],
        "stop": 98,
        "targets": [{"price": 103, "weight": 100}],
        "horizon_days": 3,
        "tags": ["지지 반등"],
        "scenario": "눌림 분할 매수",
        "replay": _snapshot(open_s - 1),
    }
    body.update(overrides)
    return body


def test_full_v2_session_flow(tmp_path: Path) -> None:  # noqa: PLR0915
    client = _client(tmp_path)
    with client:
        created = client.post(
            "/api/practice/sessions", json={"market": "kr"}, headers=HEADERS
        )
        assert created.status_code == 201
        view = PracticeSessionView.model_validate_json(created.text)
        assert view.schema_version == "practice_session.v2"
        assert view.evidence_origin == "practice_replay"
        assert len(view.problem.windows) == 3
        assert "followups" not in created.json()["problem"]
        sid = view.session_id
        d0 = view.problem.replay_start_ms // 1000
        d1 = int(view.problem.windows[1].open_utc.timestamp())

        bad = client.post(
            f"/api/practice/sessions/{sid}/plan",
            json=_plan(d0, stop=101),
            headers=HEADERS,
        )
        assert bad.status_code == 422

        locked = client.post(
            f"/api/practice/sessions/{sid}/plan", json=_plan(d0), headers=HEADERS
        )
        assert locked.status_code == 200
        body = locked.json()
        assert body["plan"]["alignment"] == "aligned"
        assert body["plan"]["style"] == "scalp"
        assert body["plan"]["horizon_days"] == 3
        assert body["plan"]["decision_resolution"] == "1"
        assert body["plan"]["context_resolution"] == "240"
        assert [o["order_id"] for o in body["live"]["pending"]] == ["E1", "E2", "T1"]

        # bars: E1 at 100 on D0, then price drifts up
        rows = [_bar(d0 + 60 * i, 100.0 if i < 2 else 100.5) for i in range(30)]
        live = client.post(
            f"/api/practice/sessions/{sid}/bars", json={"bars": rows}, headers=HEADERS
        )
        assert live.json()["live"]["position_units"] == 0.5

        cancelled = client.post(
            f"/api/practice/sessions/{sid}/intents",
            json={
                "kind": "cancel",
                "order_id": "E2",
                "replay": _snapshot(d0 + 60 * 29, 100.5),
            },
            headers=HEADERS,
        )
        assert [o["order_id"] for o in cancelled.json()["live"]["pending"]] == ["T1"]

        wrong_stop = client.post(
            f"/api/practice/sessions/{sid}/intents",
            json={
                "kind": "move_stop",
                "stop": 101,
                "replay": _snapshot(d0 + 60 * 29, 100.5),
            },
            headers=HEADERS,
        )
        assert wrong_stop.status_code == 422

        bought = client.post(
            f"/api/practice/sessions/{sid}/intents",
            json={
                "kind": "buy",
                "fraction": 0.25,
                "tags": ["추세 추종"],
                "replay": _snapshot(d1, 101.0),
            },
            headers=HEADERS,
        )
        assert bought.status_code == 200
        assert bought.json()["live"]["position_units"] == 0.75

        finish_rows = [*rows, *(_bar(d1 + 60 * i, 101.0 + 0.1 * i) for i in range(40))]
        finished = client.post(
            f"/api/practice/sessions/{sid}/finish",
            json={"bars": finish_rows},
            headers=HEADERS,
        )
        assert finished.status_code == 200
        result = PracticeSessionView.model_validate_json(finished.text)
        assert result.phase == "finished"
        assert result.score is not None
        assert result.score.execution.off_plan_fills == 1
        assert result.score.execution.cancels == 1
        assert result.score.execution.overnight is True
        assert result.day_type is not None

        all_stats = PracticeStats.model_validate_json(
            client.get("/api/practice/stats", headers=HEADERS).text
        )
        assert all_stats.sessions_finished == 1
        stats = all_stats.by_style["scalp"]
        assert stats.overall.sessions == 1
        assert stats.deviated.sessions == 1
        assert stats.overnight.sessions == 1
        assert stats.by_horizon["3"].sessions == 1
        assert {"지지 반등", "추세 추종"} <= set(stats.by_tag)

        again = client.post(
            "/api/practice/sessions", json={"market": "kr"}, headers=HEADERS
        )
        assert again.status_code == 409  # KR pool used up

    captures = tmp_path / "data" / "captures.jsonl"
    assert not captures.exists() or captures.read_text(encoding="utf-8") == ""


def test_watch_plan_and_skipped_session(tmp_path: Path) -> None:
    client = _client(tmp_path)
    with client:
        view = client.post(
            "/api/practice/sessions", json={"market": "us"}, headers=HEADERS
        ).json()
        sid = view["session_id"]
        d0 = view["problem"]["replay_start_ms"] // 1000
        watch = {
            "trend": "range",
            "today": "range",
            "side": "watch",
            "replay": _snapshot(d0 + 3600),  # D0 already revealed
        }
        locked = client.post(
            f"/api/practice/sessions/{sid}/plan", json=watch, headers=HEADERS
        ).json()
        assert locked["skipped"] is True
        assert locked["plan"]["alignment"] == "na"
        no_stop = client.post(
            f"/api/practice/sessions/{sid}/intents",
            json={"kind": "buy", "fraction": 1, "replay": _snapshot(d0 + 60, 100)},
            headers=HEADERS,
        )
        assert no_stop.json()["detail"] == "stop_required"
        rows = [_bar(d0 + 60 * i, 100) for i in range(20)]
        done = client.post(
            f"/api/practice/sessions/{sid}/finish", json={"bars": rows}, headers=HEADERS
        )
        assert done.json()["score"]["plan_side"] == "watch"
        stats = client.get("/api/practice/stats", headers=HEADERS).json()
        assert stats["sessions_skipped"] == 1
        assert stats["by_style"]["scalp"]["overall"]["sessions"] == 0


def test_v1_session_files_are_read_compatibly(tmp_path: Path) -> None:
    sessions = tmp_path / "data" / "practice" / "sessions"
    sessions.mkdir(parents=True)
    probe = tmp_path / "probe.json"
    _write_bank(probe)
    kr_id = next(
        p["problem_id"]
        for p in json.loads(probe.read_text(encoding="utf-8"))["problems"]
        if p["market"] == "kr"
    )
    legacy = {
        "schema_version": "practice_session.v1",
        "evidence_origin": "practice_replay",
        "session_id": "55f634ec0000",
        "created_at_utc": "2026-12-04T07:24:35Z",
        "phase": "issued",
        "problem": {"problem_id": kr_id, "market": "kr"},
        "actions": [],
        "integrity": [{"code": "advanced_before_lock"}],
    }
    path = sessions / "55f634ec0000.json"
    path.write_text(json.dumps(legacy), encoding="utf-8")
    original = path.read_text(encoding="utf-8")
    client = _client(tmp_path)
    with client:
        assert (
            client.get(
                "/api/practice/sessions/55f634ec0000", headers=HEADERS
            ).status_code
            == 410
        )
        assert client.get("/api/practice/bank", headers=HEADERS).json()["played"] == 1
        stats = client.get("/api/practice/stats", headers=HEADERS).json()
        assert stats["legacy_v1_sessions"] == 1
        # the v1 problem is not issued again: only the US problem is left
        issued = client.post(
            "/api/practice/sessions", json={"market": "any"}, headers=HEADERS
        )
        assert issued.json()["problem"]["market"] == "us"
    assert path.read_text(encoding="utf-8") == original


def test_missing_bank_and_auth(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            data_dir=tmp_path,
            screenshot_dir=tmp_path / "s",
            api_token=TOKEN,
            practice_bank_path=tmp_path / "none.json",
        ),
        provider=FixtureOhlcvProvider(),
    )
    with TestClient(app) as client:
        response = client.post("/api/practice/sessions", json={}, headers=HEADERS)
        assert response.status_code == 503
        assert response.json()["detail"] == "problem_bank_missing"
        assert (
            client.get("/api/practice/sessions/nope", headers=HEADERS).status_code
            == 404
        )
        assert client.post("/api/practice/sessions", json={}).status_code == 401


def test_style_presets_only_scalp_enabled(tmp_path: Path) -> None:
    client = _client(tmp_path)
    with client:
        presets = client.get("/api/practice/styles", headers=HEADERS).json()
        assert [
            (
                p["style"],
                p["enabled"],
                p["decision_resolutions"],
                p["context_resolutions"],
            )
            for p in presets
        ] == [
            ("scalp", True, ["1", "5", "15"], ["240", "60"]),
            ("swing", False, ["D", "240", "60"], ["D", "W"]),
        ]
        assert presets[0]["horizons"] == [1, 3]
        refused = client.post(
            "/api/practice/sessions", json={"style": "swing"}, headers=HEADERS
        )
        assert refused.status_code == 422
        # pre-swing extensions never send client_version
        assert refused.json()["detail"] == "client_update_required"
        gone = client.post(
            "/api/practice/sessions", json={"style": "position"}, headers=HEADERS
        )
        assert gone.status_code == 422
        view = client.post("/api/practice/sessions", json={}, headers=HEADERS).json()
        assert view["style"] == "scalp"
        d0 = view["problem"]["replay_start_ms"] // 1000
        bad_res = client.post(
            f"/api/practice/sessions/{view['session_id']}/plan",
            json=_plan(d0, decision_resolution="60"),
            headers=HEADERS,
        )
        assert bad_res.json()["detail"] == "resolution_not_offered"
        same_day = client.post(
            f"/api/practice/sessions/{view['session_id']}/plan",
            json=_plan(d0, horizon_days=1, context_resolution="60"),
            headers=HEADERS,
        ).json()
        assert same_day["plan"]["context_resolution"] == "60"
        hold_end = same_day["live"]["hold_end_s"]
        assert hold_end == int(
            datetime.fromisoformat(
                view["problem"]["windows"][0]["close_utc"]
            ).timestamp()
        )


def test_five_minute_decision_bars_scored_on_one_minute(tmp_path: Path) -> None:
    client = _client(tmp_path)
    with client:
        view = client.post(
            "/api/practice/sessions", json={"market": "kr"}, headers=HEADERS
        ).json()
        sid = view["session_id"]
        d0 = view["problem"]["replay_start_ms"] // 1000
        plan = _plan(
            d0,
            side="watch",
            entries=[],
            stop=None,
            targets=[],
            decision_resolution="5",
        )
        client.post(f"/api/practice/sessions/{sid}/plan", json=plan, headers=HEADERS)
        five = {"replay_time_s": d0 + 600, "resolution": "5"}
        stop = client.post(
            f"/api/practice/sessions/{sid}/intents",
            json={
                "kind": "move_stop",
                "stop": 98,
                "replay": {
                    **five,
                    "bar": {
                        "time_s": d0,
                        "open": 100,
                        "high": 100.6,
                        "low": 99.9,
                        "close": 100.5,
                    },
                },
            },
            headers=HEADERS,
        )
        assert stop.status_code == 200
        on_one_minute = client.post(
            f"/api/practice/sessions/{sid}/intents",
            json={
                "kind": "buy",
                "fraction": 1,
                "replay": {
                    **five,
                    "resolution": "1",
                    "bar": {
                        "time_s": d0,
                        "open": 100,
                        "high": 100.6,
                        "low": 99.9,
                        "close": 100.5,
                    },
                },
            },
            headers=HEADERS,
        )
        assert on_one_minute.json()["detail"] == "resolution_mismatch"
        bought = client.post(
            f"/api/practice/sessions/{sid}/intents",
            json={
                "kind": "buy",
                "fraction": 1,
                "replay": {
                    **five,
                    "bar": {
                        "time_s": d0,
                        "open": 100,
                        "high": 100.6,
                        "low": 99.9,
                        "close": 100.5,
                    },
                },
            },
            headers=HEADERS,
        )
        assert bought.json()["live"]["position_units"] == 1
        # 1-minute bars: the 5-minute bar d0..d0+299 closes on the d0+240 bar
        rows = [_bar(d0 + 60 * i, 100.0 + 0.1 * i) for i in range(30)]
        done = client.post(
            f"/api/practice/sessions/{sid}/finish",
            json={"resolution": "1", "bars": rows},
            headers=HEADERS,
        ).json()
        score = done["score"]
        assert score["scored_resolution"] == "1"
        manual = next(f for f in score["live"]["fills"] if f["source"] == "manual")
        assert manual["time_s"] == d0 + 240
        assert manual["price"] == 100.4


def test_finish_falls_back_to_decision_bars(tmp_path: Path) -> None:
    client = _client(tmp_path)
    with client:
        view = client.post(
            "/api/practice/sessions", json={"market": "us"}, headers=HEADERS
        ).json()
        sid = view["session_id"]
        d0 = view["problem"]["replay_start_ms"] // 1000
        client.post(
            f"/api/practice/sessions/{sid}/plan",
            json=_plan(d0, decision_resolution="15"),
            headers=HEADERS,
        )
        rows = [_bar(d0 + 900 * i, 100.0) for i in range(10)]
        done = client.post(
            f"/api/practice/sessions/{sid}/finish",
            json={"resolution": "15", "bars": rows},
            headers=HEADERS,
        ).json()
        assert done["score"]["scored_resolution"] == "15"
        assert "scored_on_15_bars_stop_first" in done["score"]["warnings"]
