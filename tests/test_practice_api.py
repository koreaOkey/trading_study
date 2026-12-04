from datetime import date, timedelta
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


def _client(tmp_path: Path) -> tuple[TestClient, dict[str, str]]:
    bank_path = tmp_path / "bank.json"
    _write_bank(bank_path)
    token = "practice-token"  # noqa: S105
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            screenshot_dir=tmp_path / "data" / "screenshots",
            api_token=token,
            practice_bank_path=bank_path,
        ),
        provider=FixtureOhlcvProvider(),
    )
    return TestClient(app), {"Authorization": f"Bearer {token}"}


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


def test_full_practice_session_flow(tmp_path: Path) -> None:
    client, headers = _client(tmp_path)
    with client:
        bank = client.get("/api/practice/bank", headers=headers).json()
        assert bank["total"] == 2

        created = client.post(
            "/api/practice/sessions", json={"market": "kr"}, headers=headers
        )
        assert created.status_code == 201
        view = PracticeSessionView.model_validate_json(created.text)
        assert view.evidence_origin == "practice_replay"
        assert view.problem.tv_symbol == "KRX:005930"
        assert view.day_type is None
        assert "day_type" not in created.json()["problem"]
        sid = view.session_id
        open_s = view.problem.replay_start_ms // 1000

        # trading before lock is refused
        early = client.post(
            f"/api/practice/sessions/{sid}/actions",
            json={
                "kind": "enter",
                "side": "long",
                "stop": 99,
                "replay": _snapshot(open_s + 60, 100),
            },
            headers=headers,
        )
        assert early.status_code == 409

        locked = client.post(
            f"/api/practice/sessions/{sid}/big-picture",
            json={
                "trend": "up",
                "expectation": "continuation",
                "key_levels": [{"price": 98}],
                "scenario": "눌림 후 상승",
                "replay": _snapshot(open_s - 60),
            },
            headers=headers,
        )
        assert locked.status_code == 200
        assert locked.json()["phase"] == "trading"
        assert locked.json()["skipped"] is False

        wrong_stop = client.post(
            f"/api/practice/sessions/{sid}/actions",
            json={
                "kind": "enter",
                "side": "long",
                "stop": 101,
                "replay": _snapshot(open_s + 120, 100),
            },
            headers=headers,
        )
        assert wrong_stop.status_code == 422
        assert wrong_stop.json()["detail"] == "stop_on_wrong_side"

        entered = client.post(
            f"/api/practice/sessions/{sid}/actions",
            json={
                "kind": "enter",
                "side": "long",
                "stop": 99,
                "target": 103,
                "tags": ["지지 반등", " "],
                "replay": _snapshot(open_s + 120, 100),
            },
            headers=headers,
        )
        assert entered.status_code == 200
        assert entered.json()["open_position"]["side"] == "long"
        assert entered.json()["actions"][0]["tags"] == ["지지 반등"]

        again = client.post(
            f"/api/practice/sessions/{sid}/actions",
            json={
                "kind": "enter",
                "side": "short",
                "stop": 102,
                "replay": _snapshot(open_s + 180, 100),
            },
            headers=headers,
        )
        assert again.status_code == 409

        exited = client.post(
            f"/api/practice/sessions/{sid}/actions",
            json={"kind": "exit", "replay": _snapshot(open_s + 600, 101)},
            headers=headers,
        )
        assert exited.json()["open_position"] is None

        rows = []
        for i in range(60):
            price = 100 + (0.1 * i if i <= 10 else 1.0)
            rows.append(
                [(open_s + 60 * i) * 1000, price, price + 0.1, price - 0.1, price, 100]
            )
        finished = client.post(
            f"/api/practice/sessions/{sid}/finish", json={"bars": rows}, headers=headers
        )
        assert finished.status_code == 200
        body = PracticeSessionView.model_validate_json(finished.text)
        assert body.phase == "finished"
        assert body.score is not None
        assert body.score.trades[0].r_multiple > 0
        assert body.day_type is not None

        stats = PracticeStats.model_validate_json(
            client.get("/api/practice/stats", headers=headers).text
        )
        assert stats.sessions_finished == 1
        assert stats.overall.trades == 1
        assert "지지 반등" in stats.by_tag
        assert stats.by_market["kr"].trades == 1

        # the played problem is not issued again; KR pool is empty now
        assert (
            client.post(
                "/api/practice/sessions", json={"market": "kr"}, headers=headers
            ).status_code
            == 409
        )

    captures = tmp_path / "data" / "captures.jsonl"
    assert not captures.exists() or "practice" not in captures.read_text(
        encoding="utf-8"
    )
    assert (tmp_path / "data" / "practice" / "sessions" / f"{sid}.json").exists()


def test_integrity_event_marks_session_skipped_and_excludes_from_stats(
    tmp_path: Path,
) -> None:
    client, headers = _client(tmp_path)
    with client:
        view = client.post(
            "/api/practice/sessions", json={"market": "us"}, headers=headers
        ).json()
        sid = view["session_id"]
        open_s = view["problem"]["replay_start_ms"] // 1000
        # lock after the open was already revealed → server flags it
        locked = client.post(
            f"/api/practice/sessions/{sid}/big-picture",
            json={
                "trend": "down",
                "expectation": "range",
                "key_levels": [{"price": 100}],
                "replay": _snapshot(open_s + 3600),
            },
            headers=headers,
        ).json()
        assert locked["skipped"] is True
        assert locked["integrity"][0]["code"] == "advanced_before_lock"
        flagged = client.post(
            f"/api/practice/sessions/{sid}/integrity",
            json={
                "code": "time_jump_forward",
                "detail": "45 bars",
                "replay_time_s": open_s + 4000,
            },
            headers=headers,
        ).json()
        assert len(flagged["integrity"]) == 2
        rows = [[open_s + 60 * i, 100, 100.1, 99.9, 100, 1] for i in range(30)]
        client.post(
            f"/api/practice/sessions/{sid}/finish", json={"bars": rows}, headers=headers
        )
        stats = client.get("/api/practice/stats", headers=headers).json()
        assert stats["sessions_finished"] == 1
        assert stats["sessions_skipped"] == 1
        assert stats["overall"]["trades"] == 0


def test_missing_bank_and_unknown_session(tmp_path: Path) -> None:
    token = "t"  # noqa: S105
    app = create_app(
        Settings(
            data_dir=tmp_path,
            screenshot_dir=tmp_path / "s",
            api_token=token,
            practice_bank_path=tmp_path / "none.json",
        ),
        provider=FixtureOhlcvProvider(),
    )
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        response = client.post("/api/practice/sessions", json={}, headers=headers)
        assert response.status_code == 503
        assert response.json()["detail"] == "problem_bank_missing"
        assert (
            client.get("/api/practice/sessions/nope", headers=headers).status_code
            == 404
        )
        assert (
            client.get("/api/practice/sessions/../x", headers=headers).status_code
            == 404
        )
        assert client.post("/api/practice/sessions", json={}).status_code == 401
