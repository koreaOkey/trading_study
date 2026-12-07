"""Swing practice: daily-bar handling, rule exits, issuing, API flow."""

import random
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from fractal_journal.config import Settings
from fractal_journal.main import create_app
from fractal_journal.practice_bank import window_for
from fractal_journal.practice_engine import SimulationInput, simulate
from fractal_journal.practice_models import (
    DayType,
    PracticeProblem,
    PracticeSessionView,
    PracticeSetup,
    PracticeStats,
    PracticeStyle,
    ReplayBar,
    SwingDetail,
)
from fractal_journal.practice_swing import (
    PlayedSwing,
    SwingBank,
    SwingBankEntry,
    default_stops,
    normalize_daily_rows,
    orders_from,
    pick_swing,
    rule_exit_times,
    trading_day_of,
)
from fractal_journal.provider import FixtureOhlcvProvider
from practice_fixtures import intent, plan

TOKEN = "practice-token"  # noqa: S105
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
SEOUL = ZoneInfo("Asia/Seoul")
NEW_YORK = ZoneInfo("America/New_York")
ATR_RATIO = 0.02


def _weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


CALENDAR = _weekdays(date(2023, 1, 2), 200)
D0_INDEX = 40
D0 = CALENDAR[D0_INDEX]


def _detail(setup: PracticeSetup, bucket: str = "win") -> SwingDetail:
    return SwingDetail(
        setup=setup,
        conditions=("조건 A", "조건 B"),
        atr_ratio=ATR_RATIO,
        stops=default_stops(setup, 0.9, ATR_RATIO),
        seed_ratios=tuple([1.1] * 19),
        reference_r=1.0,
        reference_bucket=bucket,  # pyright: ignore[reportArgumentType]
    )


def _entry(
    setup: PracticeSetup,
    market: str = "kr",
    tv: str = "KRX:005930",
    day: date = D0,
    bucket: str = "win",
) -> SwingBankEntry:
    code = tv.split(":")[1]
    return SwingBankEntry(
        problem_id=f"sw-{setup.value}-{market}-{code}-{day.isoformat()}",
        market=market,  # pyright: ignore[reportArgumentType]
        kind="stock",
        tv_symbol=tv,
        yahoo_symbol=code,
        name="",
        day=day,
        day_type=DayType.RANGE,
        daily_open=100,
        range_atr=1,
        excursion_atr=1,
        detail=_detail(setup, bucket),
    )


def _write_swing_bank(path: Path, entries: list[SwingBankEntry]) -> None:
    bank = SwingBank(
        generated_at_utc="x",
        params={},
        calendars={"kr": tuple(CALENDAR), "us": tuple(CALENDAR)},
        problems=tuple(entries),
    )
    path.write_text(bank.model_dump_json(), encoding="utf-8")


def _client(tmp_path: Path, entries: list[SwingBankEntry]) -> TestClient:
    swing_path = tmp_path / "swing.json"
    _write_swing_bank(swing_path, entries)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            screenshot_dir=tmp_path / "data" / "screenshots",
            api_token=TOKEN,
            practice_bank_path=tmp_path / "missing.json",
            practice_swing_bank_path=swing_path,
            practice_swing_start=date(2005, 1, 1),
        ),
        provider=FixtureOhlcvProvider(),
    )
    return TestClient(app)


def _utc_midnight(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


def _daily(day: date, close: float, low: float | None = None) -> list[float]:
    """TradingView-style daily row stamped 00:00 UTC of the trading date."""
    return [
        _utc_midnight(day),
        close,
        close + 0.5,
        low if low is not None else close - 0.5,
        close,
        1000,
    ]


def _swing_problem(setup: PracticeSetup = PracticeSetup.RSI2) -> PracticeProblem:
    return PracticeProblem(
        problem_id="sw-x",
        market="kr",
        tv_symbol="KRX:005930",
        yahoo_symbol="005930.KS",
        day=D0,
        style=PracticeStyle.SWING,
        windows=tuple(window_for("kr", d) for d in CALENDAR[D0_INDEX : D0_INDEX + 91]),
        atr20_pct=2.0,
        range_atr=1,
        excursion_atr=1,
        day_type=DayType.RANGE,
        daily_open=100,
        swing=_detail(setup),
    )


# ── daily bar handling ───────────────────────────────────────────────────
def test_trading_day_of_handles_feed_timestamp_conventions() -> None:
    day = date(2023, 3, 2)
    kr = [
        _utc_midnight(day),
        int(datetime(2023, 3, 2, tzinfo=SEOUL).timestamp()),
        int(datetime(2023, 3, 2, 9, tzinfo=SEOUL).timestamp()),
    ]
    us = [
        _utc_midnight(day),
        int(datetime(2023, 3, 2, tzinfo=NEW_YORK).timestamp()),
        int(datetime(2023, 3, 2, 9, 30, tzinfo=NEW_YORK).timestamp()),
    ]
    assert {trading_day_of("kr", t) for t in kr} == {day}
    assert {trading_day_of("us", t) for t in us} == {day}


def test_normalize_daily_rows_splits_history_and_restamps() -> None:
    problem = _swing_problem()
    rows = [_daily(d, 100) for d in CALENDAR[D0_INDEX - 3 : D0_INDEX + 3]]
    history, inside = normalize_daily_rows(problem, rows)
    assert len(history) == 3
    assert len(inside) == 3
    assert [row[0] for row in inside] == [
        int(w.open_utc.timestamp()) for w in problem.windows[:3]
    ]


def test_rule_exits_ma20_armed_and_sma5_above() -> None:
    problem = _swing_problem()
    history = [(0, 1, 1, 1, 100.0, None)] * 25
    opens = [int(w.open_utc.timestamp()) for w in problem.windows]
    closes = [101.0, 102.0, 95.0, 99.0, 103.0]  # D0..D4
    bars = [
        ReplayBar(time_s=opens[i], open=c, high=c + 1, low=c - 1, close=c)
        for i, c in enumerate(closes)
    ]
    ma20 = rule_exit_times(problem, "ma20", history, bars, 86_400)
    # armed on D0; D2 and D3 close below the MA (the engine exits on the first)
    assert ma20 == frozenset({opens[2], opens[3]})
    sma5 = rule_exit_times(problem, "sma5_above", history, bars, 86_400)
    assert opens[1] in sma5
    assert opens[0] not in sma5  # D0 never exits (setup day)


def test_orders_start_after_d0_but_manual_buy_fills_d0_close() -> None:
    problem = _swing_problem()
    opens = [int(w.open_utc.timestamp()) for w in problem.windows]
    bars = [
        ReplayBar(time_s=opens[0], open=100, high=101, low=97, close=100),
        ReplayBar(time_s=opens[1], open=100, high=100, low=98.5, close=99),
    ]
    trade_plan = plan(entries=((99.0, 100.0),), stop=95.0, horizon_days=5)
    limit = simulate(
        SimulationInput(
            trade_plan,
            (),
            bars,
            opens[5],
            bar_seconds=86_400,
            orders_from_s=orders_from(problem),
        ),
    )
    assert [f.time_s for f in limit.live.fills] == [opens[1]]
    manual = simulate(
        SimulationInput(
            trade_plan.model_copy(update={"entries": ()}),
            (intent(0, bars[0], "buy", fraction=1.0),),
            bars,
            opens[5],
            bar_seconds=86_400,
            orders_from_s=orders_from(problem),
        ),
    )
    assert manual.live.fills[0].price == 100
    assert manual.live.fills[0].time_s == opens[0]


# ── issuing ──────────────────────────────────────────────────────────────
def test_pick_swing_balances_setups_and_blocks_recent_symbol() -> None:
    entries = (
        [
            _entry(PracticeSetup.RSI2, tv=f"KRX:{i:06d}", day=CALENDAR[10 + i % 50])
            for i in range(70)
        ]
        + [_entry(PracticeSetup.BREAKOUT, tv=f"KRX:B{i:05d}") for i in range(5)]
        + [_entry(PracticeSetup.PULLBACK, tv=f"KRX:P{i:05d}") for i in range(25)]
    )
    index = {"kr": {d: i for i, d in enumerate(CALENDAR)}}
    rng = random.Random(1)
    counts = Counter(
        pick.detail.setup.value
        for pick in (
            pick_swing(entries, "any", "any", frozenset(), (), index, rng)
            for _ in range(900)
        )
        if pick is not None
    )
    assert all(250 < counts[name] < 350 for name in ("rsi2", "breakout", "pullback"))
    played = [PlayedSwing("KRX:B00000", "kr", CALENDAR[D0_INDEX - 30])]
    only = [_entry(PracticeSetup.BREAKOUT, tv="KRX:B00000")]
    assert pick_swing(only, "any", "breakout", frozenset(), played, index, rng) is None
    far = [PlayedSwing("KRX:B00000", "kr", CALENDAR[D0_INDEX - 60])]
    assert pick_swing(only, "any", "breakout", frozenset(), far, index, rng) is not None


# ── API ──────────────────────────────────────────────────────────────────
def _windows(view: PracticeSessionView) -> list[int]:
    return [int(w.open_utc.timestamp()) for w in view.problem.windows]


def test_old_clients_never_see_swing(tmp_path: Path) -> None:
    client = _client(tmp_path, [_entry(PracticeSetup.RSI2)])
    with client:
        old = client.get("/api/practice/styles", headers=HEADERS).json()
        new = client.get("/api/practice/styles/v3", headers=HEADERS).json()
        assert [p["enabled"] for p in old] == [True, False]
        assert [p["enabled"] for p in new] == [True, True]
        assert new[1]["decision_resolutions"] == ["D", "240", "60"]
        rejected = client.post(
            "/api/practice/sessions", headers=HEADERS, json={"style": "swing"}
        )
        assert rejected.status_code == 422
        assert rejected.json()["detail"] == "client_update_required"
        bank = client.get("/api/practice/bank?style=swing", headers=HEADERS).json()
        assert bank["total"] == 1
        assert bank["by_setup"] == {"rsi2": 1}


def test_swing_rsi2_flow_scores_against_reference(tmp_path: Path) -> None:  # noqa: PLR0915
    client = _client(tmp_path, [_entry(PracticeSetup.RSI2)])
    with client:
        created = client.post(
            "/api/practice/sessions",
            headers=HEADERS,
            json={
                "market": "kr",
                "style": "swing",
                "setup": "rsi2",
                "client_version": 3,
            },
        )
        assert created.status_code == 201, created.text
        view = PracticeSessionView.model_validate(created.json())
        sid = view.session_id
        opens = _windows(view)
        assert len(opens) == 91
        assert view.problem.replay_start_ms == opens[1] * 1000
        assert view.problem.setup is not None
        assert view.problem.setup.setup is PracticeSetup.RSI2
        assert view.problem.setup.stops[0].key == "none"
        assert view.problem.setup.decision_resolutions == ("D", "240", "60")
        locked = client.post(
            f"/api/practice/sessions/{sid}/plan",
            headers=HEADERS,
            json={
                "trend": "up",
                "today": "up",
                "side": "long",
                "entries": [{"price": 100, "weight": 100}],
                "no_stop": True,
                "horizon_days": 5,
                "decision_resolution": "D",
                "context_resolution": "D",
                "replay": {"replay_time_s": opens[1] - 1, "resolution": "D"},
            },
        )
        assert locked.status_code == 200, locked.text
        trade_plan = PracticeSessionView.model_validate(locked.json()).plan
        assert trade_plan is not None
        assert trade_plan.risk_unit == 4.0
        assert trade_plan.scoring_resolution == "D"
        assert not PracticeSessionView.model_validate(locked.json()).integrity
        history = [_daily(d, 110) for d in CALENDAR[D0_INDEX - 25 : D0_INDEX]]
        closes = [100, 101, 104, 106, 107, 108]  # D0..D5
        days = CALENDAR[D0_INDEX : D0_INDEX + 6]
        response = client.post(
            f"/api/practice/sessions/{sid}/bars",
            headers=HEADERS,
            json={
                "resolution": "D",
                "bars": history
                + [_daily(d, c) for d, c in zip(days[:3], closes[:3], strict=True)],
            },
        )
        assert response.status_code == 200, response.text

        def act(day_index: int, kind: str) -> None:
            close = closes[day_index]
            result = client.post(
                f"/api/practice/sessions/{sid}/intents",
                headers=HEADERS,
                json={
                    "kind": kind,
                    "fraction": 1.0,
                    "replay": {
                        "replay_time_s": _utc_midnight(days[day_index]),
                        "resolution": "D",
                        "bar": {
                            "time_s": _utc_midnight(days[day_index]),
                            "open": close,
                            "high": close + 0.5,
                            "low": close - 0.5,
                            "close": close,
                        },
                    },
                },
            )
            assert result.status_code == 200, result.text

        act(0, "buy")  # D0 close (no stop: allowed for a no-stop plan)
        act(2, "sell")
        live = PracticeSessionView.model_validate(
            client.get(f"/api/practice/sessions/{sid}", headers=HEADERS).json(),
        )
        assert live.live is not None
        assert [f.price for f in live.live.fills] == [100, 104]
        assert live.finish_until_s is not None
        finished = client.post(
            f"/api/practice/sessions/{sid}/finish",
            headers=HEADERS,
            json={
                "resolution": "D",
                "bars": [_daily(d, c) for d, c in zip(days, closes, strict=True)],
            },
        )
        assert finished.status_code == 200, finished.text
        score = PracticeSessionView.model_validate(finished.json()).score
        assert score is not None
        assert score.scored_resolution == "D"
        assert score.execution.actual_r == 1.0
        reference = score.reference
        assert reference is not None
        assert reference.resolved
        assert reference.exit_reason == "rule_exit"
        assert reference.exit_price == 106
        assert reference.r == 1.5
        assert reference.user_r_in_rule_units == 1.0
        assert reference.diff_r == -0.5
        assert "ma_seed_from_cache" not in score.warnings
        stats = PracticeStats.model_validate(
            client.get("/api/practice/stats", headers=HEADERS).json(),
        )
        swing = stats.by_style["swing"]
        assert swing.by_setup["rsi2"].reference.sessions == 1
        assert swing.by_setup["rsi2"].mean_luck_percentile is None  # < 30 sessions


def test_swing_trend_exit_asks_for_more_bars(tmp_path: Path) -> None:
    entry = _entry(PracticeSetup.BREAKOUT, market="us", tv="NASDAQ:AAPL")
    client = _client(tmp_path, [entry])
    with client:
        view = PracticeSessionView.model_validate(
            client.post(
                "/api/practice/sessions",
                headers=HEADERS,
                json={"style": "swing", "client_version": 3},
            ).json(),
        )
        sid = view.session_id
        opens = _windows(view)
        days = CALENDAR[D0_INDEX : D0_INDEX + 6]
        bad = client.post(
            f"/api/practice/sessions/{sid}/plan",
            headers=HEADERS,
            json={
                "trend": "up",
                "today": "up",
                "side": "long",
                "entries": [{"price": 100, "weight": 100}],
                "stop": 90,
                "exit_rule": "ma50",
                "replay": {"replay_time_s": opens[1] - 1},
            },
        )
        assert bad.status_code == 422
        locked = client.post(
            f"/api/practice/sessions/{sid}/plan",
            headers=HEADERS,
            json={
                "trend": "up",
                "today": "up",
                "side": "long",
                "entries": [{"price": 100, "weight": 100}],
                "stop": 90,
                "exit_rule": "ma20",
                "replay": {"replay_time_s": opens[1] - 1},
            },
        )
        assert locked.status_code == 200, locked.text
        trade_plan = PracticeSessionView.model_validate(locked.json()).plan
        assert trade_plan is not None
        assert trade_plan.horizon_days == 90
        history = [
            _daily(d, 90 + i * 0.2)
            for i, d in enumerate(CALENDAR[D0_INDEX - 25 : D0_INDEX])
        ]
        bars = history + [
            _daily(d, c) for d, c in zip(days[:4], (100, 101, 102, 103), strict=True)
        ]
        first = client.post(
            f"/api/practice/sessions/{sid}/finish",
            headers=HEADERS,
            json={"resolution": "D", "bars": bars},
        )
        assert first.status_code == 409, first.text
        code, until = first.json()["detail"].split(":")
        assert code == "need_more_bars"
        assert int(until) > opens[3]
        # the limit at 100 filled on D1 (orders start after D0); a close below
        # the 20-day MA on D4 ends the trade at that close
        more = [_daily(days[4], 80, low=79), _daily(days[5], 81)]
        final = client.post(
            f"/api/practice/sessions/{sid}/finish",
            headers=HEADERS,
            json={"resolution": "D", "bars": more, "final": True},
        )
        assert final.status_code == 200, final.text
        score = PracticeSessionView.model_validate(final.json()).score
        assert score is not None
        sources = [f.source for f in score.live.fills]
        assert sources == ["plan_entry", "stop"]  # low 79 < stop 90 before the close
        assert score.reference is not None
        assert score.reference.exit_reason == "stop"


def test_scalp_plan_rejects_swing_only_fields(tmp_path: Path) -> None:
    from test_practice_api import _client as scalp_client  # noqa: PLC0415
    from test_practice_api import _plan

    client = scalp_client(tmp_path)
    with client:
        view = client.post(
            "/api/practice/sessions", headers=HEADERS, json={"market": "kr"}
        ).json()
        open_s = int(
            datetime.fromisoformat(
                view["problem"]["windows"][0]["open_utc"]
            ).timestamp()
        )
        for extra, code in (
            ({"no_stop": True, "stop": None}, "no_stop_not_offered"),
            ({"exit_rule": "ma20"}, "exit_rule_not_offered"),
        ):
            response = client.post(
                f"/api/practice/sessions/{view['session_id']}/plan",
                headers=HEADERS,
                json=_plan(open_s, **extra),
            )
            assert response.status_code == 422, response.text
            assert response.json()["detail"] == code
