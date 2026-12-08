"""Point-in-time theme leaders (docs/mobile-replay.md §4).

Same rule as trading-ta-knowledge ``tools/theme_tactical.py`` (대장주), but
computed *as of the day before D0* instead of today, so a past problem never
uses a leader picked with knowledge of what happened later:

- members = the theme's market members with ≥ 60 non-missing daily log
  returns among the last 120 (fewer than 3 members → no leaders);
- beta60 = cov(r_i, r_loo) / var(r_loo) over the last 60 returns, where
  r_loo is the equal-weight mean of the *other* members (≥ 40 pairs);
  numpy semantics of theme_tactical: cov with ddof=1, var with ddof=0;
- val60 = mean(close × volume) over the last 60 days (≥ 40 values);
- leader_score = mean of the percentile ranks (pandas ``rank(pct=True)``,
  average ties) of beta60 (rounded to 2) and val60 (rounded to 0.1 억원 /
  0.1 백만$) — rounded to 2, sorted high → low, ties in member order.

Theme membership itself (config/themes.yaml, frozen 2026-09-24 by today's
market cap) still carries look-ahead for past days; every problem records
``leader_basis`` saying so. Pure stdlib.
"""

import json
import math
import threading
from bisect import bisect_left
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

from fractal_journal.minute_store import MinuteStore, Row

Market = Literal["kr", "us"]
WINDOW_RET = 120
MIN_RET = 60
BETA_WINDOW = 60
MIN_PAIRS = 40
MIN_MEMBERS = 3
LEADER_BASIS = (
    "theme_tactical 대장주 규칙(60일 베타·거래대금 순위)을 D0 전날까지의 일봉으로 다시 계산."
    " 테마 구성은 themes.yaml(2026-09-24 시총 기준)이라 과거 구간엔 look-ahead가 있음"
)


@dataclass(frozen=True, slots=True)
class Member:
    sym: str  # Yahoo symbol (005930.KS, BRK-B)
    code: str  # Toss / display code (005930, BRK.B)
    name: str
    tv: str = ""  # TradingView symbol (KRX:005930, NASDAQ:NVDA)


@dataclass(frozen=True, slots=True)
class Theme:
    key: str
    label: str
    kr: tuple[Member, ...]
    us: tuple[Member, ...]

    def members(self, market: Market) -> tuple[Member, ...]:
        return self.kr if market == "kr" else self.us


@dataclass(frozen=True, slots=True)
class LeaderRow:
    member: Member
    beta60: float | None
    val60: float | None
    beta_pct: float | None
    val_pct: float | None
    score: float | None
    rank: int | None  # 1 = leader, None when no score


class DailyData:
    """Yahoo daily bars + market calendars + theme snapshot (build_mobile_data)."""

    def __init__(self, root: Path) -> None:
        self.root: Path = root
        self._store: MinuteStore = MinuteStore(root, cache_months=2_000)
        self._lock: threading.Lock = threading.Lock()
        self._calendars: dict[str, list[date]] | None = None
        self._themes: tuple[Theme, ...] | None = None
        self._frozen_at: str = ""
        self._series: dict[str, dict[date, Row]] = {}

    @property
    def available(self) -> bool:
        return (self.root / "calendar.json").exists() and (
            self.root / "themes.json"
        ).exists()

    def calendar(self, market: str) -> list[date]:
        if self._calendars is None:
            raw = json.loads((self.root / "calendar.json").read_text(encoding="utf-8"))
            self._calendars = {
                key: [date.fromisoformat(d) for d in days] for key, days in raw.items()
            }
        return self._calendars.get(market, [])

    def themes(self) -> tuple[Theme, ...]:
        if self._themes is None:
            raw = json.loads((self.root / "themes.json").read_text(encoding="utf-8"))
            self._frozen_at = str(raw.get("frozen_at", ""))
            self._themes = tuple(
                Theme(
                    key=t["key"],
                    label=t["label"],
                    kr=tuple(
                        Member(m["sym"], m["code"], m["name"], m.get("tv", ""))
                        for m in t["kr"]
                    ),
                    us=tuple(
                        Member(m["sym"], m["code"], m["name"], m.get("tv", ""))
                        for m in t["us"]
                    ),
                )
                for t in raw["themes"]
            )
        return self._themes

    @property
    def frozen_at(self) -> str:
        self.themes()
        return self._frozen_at

    def theme(self, key: str) -> Theme | None:
        return next((t for t in self.themes() if t.key == key), None)

    def _all(self, sym: str) -> list[Row]:
        return self._store.read_file("daily", sym, "all")

    def by_day(self, sym: str) -> dict[date, Row]:
        with self._lock:
            cached = self._series.get(sym)
        if cached is not None:
            return cached
        series = {
            datetime.fromtimestamp(row[0], UTC).date(): row for row in self._all(sym)
        }
        with self._lock:
            self._series[sym] = series
        return series


def _pct_rank(values: dict[str, float]) -> dict[str, float]:
    """Pandas Series.rank(pct=True) with average ties."""
    ordered = sorted(values.items(), key=lambda kv: kv[1])
    n = len(ordered)
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and ordered[j + 1][1] == ordered[i][1]:
            j += 1
        average = (i + j) / 2 + 1
        for k in range(i, j + 1):
            out[ordered[k][0]] = average / n
        i = j + 1
    return out


def _round(value: float, digits: int) -> float:
    return round(value, digits)


def leaders_on(
    data: DailyData,
    theme: Theme,
    market: Market,
    day: date,
) -> list[LeaderRow]:
    """Leader table using only daily bars strictly before ``day``."""
    calendar = data.calendar(market)
    end = bisect_left(calendar, day)
    dates = calendar[max(0, end - (WINDOW_RET + 1)) : end]
    if len(dates) < MIN_RET + 1:
        return []
    members = theme.members(market)
    closes: dict[str, list[float | None]] = {}
    values: dict[str, list[float | None]] = {}
    for member in members:
        series = data.by_day(member.sym)
        cs: list[float | None] = []
        vs: list[float | None] = []
        for d in dates:
            row = series.get(d)
            if row is None or row[5] <= 0 or row[4] <= 0:
                cs.append(None)
                vs.append(None)
            else:
                cs.append(row[4])
                vs.append(row[4] * row[5])
        closes[member.sym] = cs
        values[member.sym] = vs
    rets: dict[str, list[float | None]] = {}
    for sym, cs in closes.items():
        rets[sym] = [
            math.log(cs[i] / cs[i - 1])  # type: ignore[operator]
            if cs[i] is not None and cs[i - 1] is not None
            else None
            for i in range(1, len(cs))
        ]
    cols = [
        m
        for m in members
        if sum(1 for r in rets[m.sym][-WINDOW_RET:] if r is not None) >= MIN_RET
    ]
    if len(cols) < MIN_MEMBERS:
        return []
    ret60 = {m.sym: rets[m.sym][-BETA_WINDOW:] for m in cols}
    length = len(next(iter(ret60.values())))
    totals = [0.0] * length
    counts = [0] * length
    for series in ret60.values():
        for i, r in enumerate(series):
            if r is not None:
                totals[i] += r
                counts[i] += 1
    beta: dict[str, float] = {}
    for m in cols:
        xs = ret60[m.sym]
        pairs: list[tuple[float, float]] = []
        for i, x in enumerate(xs):
            own = 1 if x is not None else 0
            others = counts[i] - own
            if others <= 0:
                continue
            y = (totals[i] - (x or 0.0)) / others
            if x is not None:
                pairs.append((x, y))
        if len(pairs) < MIN_PAIRS:
            continue
        n = len(pairs)
        mx = sum(p[0] for p in pairs) / n
        my = sum(p[1] for p in pairs) / n
        var_y = sum((p[1] - my) ** 2 for p in pairs) / n
        if var_y <= 0:
            continue
        cov = sum((p[0] - mx) * (p[1] - my) for p in pairs) / (n - 1)
        beta[m.sym] = _round(cov / var_y, 2)
    scale = 1e8 if market == "kr" else 1e6
    val: dict[str, float] = {}
    for m in cols:
        window = [v for v in values[m.sym][-BETA_WINDOW:] if v is not None]
        if len(window) >= MIN_PAIRS:
            val[m.sym] = _round(sum(window) / len(window) / scale, 1)
    bpct = _pct_rank(beta)
    vpct = _pct_rank(val)
    rows: list[LeaderRow] = []
    for m in cols:
        bp = _round(bpct[m.sym], 2) if m.sym in bpct else None
        vp = _round(vpct[m.sym], 2) if m.sym in vpct else None
        score = _round((bp + vp) / 2, 2) if bp is not None and vp is not None else None
        rows.append(
            LeaderRow(m, beta.get(m.sym), val.get(m.sym), bp, vp, score, None),
        )
    ranked = sorted(
        (r for r in rows if r.score is not None),
        key=lambda r: -(r.score or 0.0),
    )
    rank_of = {r.member.sym: i + 1 for i, r in enumerate(ranked)}
    return sorted(
        (
            LeaderRow(
                r.member,
                r.beta60,
                r.val60,
                r.beta_pct,
                r.val_pct,
                r.score,
                rank_of.get(r.member.sym),
            )
            for r in rows
        ),
        key=lambda r: (r.rank is None, r.rank or 0),
    )
