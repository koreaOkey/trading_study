import { describe, expect, test } from "bun:test"

import { extensionMessageSchema } from "../src/messageProtocol"
import {
  alignmentOf,
  describePosition,
  describeScore,
  evaluateTimeChange,
  holdEndSec,
  nextOpenAfter,
  parseNeedMore,
  parsePlan,
  parsePrice,
  readFromSec,
  resolutionLabel,
  resolutionSeconds,
  sameResolution,
  scoringResolutionOf,
  sessionViewSchema,
  stopPrice,
  symbolMatches,
} from "../src/practiceModel"

const OPEN = 1_722_816_000 // 2024-08-05 00:00 UTC = 09:00 KST
const DAY = 86_400
const OPENS = [OPEN, OPEN + DAY, OPEN + 2 * DAY]

const live = {
  bar_count: 0,
  last_bar_time_s: null,
  last_close: null,
  position_units: 0.75,
  average_price: 99.5,
  stop: 98,
  pending: [],
  fills: [
    { time_s: OPEN + 60, price: 100, units: 0.5, source: "plan_entry", order_id: "E1", gap: false },
    { time_s: OPEN + DAY, price: 98.5, units: 0.25, source: "manual", order_id: null, gap: true },
  ],
  stop_moves: [],
  r_unit: 2,
  realized_r: 0,
  unrealized_r: 0.4,
  hold_end_s: OPEN + 2 * DAY + 23_400,
  hold_ended: false,
}

const view = (overrides: Record<string, unknown> = {}) =>
  sessionViewSchema.parse({
    schema_version: "practice_session.v2",
    session_id: "s1",
    evidence_origin: "practice_replay",
    phase: "trading",
    style: "scalp",
    preset: {
      style: "scalp",
      label: "단타",
      enabled: true,
      decision_resolutions: ["1", "5", "15"],
      context_resolutions: ["240", "60"],
      scoring_resolution: "1",
      horizons: [1, 3],
      default_horizon: 3,
      note: "",
    },
    problem: {
      problem_id: "kr-005930-2024-08-05",
      market: "kr",
      kind: "stock",
      style: "scalp",
      tv_symbol: "KRX:005930",
      name: "삼성전자",
      day: "2024-08-05",
      windows: OPENS.map((open, i) => ({
        day: `2024-08-0${5 + i}`,
        open_utc: new Date(open * 1000).toISOString(),
        close_utc: new Date((open + 23_400) * 1000).toISOString(),
      })),
      replay_start_ms: OPEN * 1000,
    },
    plan: {
      trend: "up",
      today: "up",
      alignment: "aligned",
      side: "long",
      entries: [{ price: 100, weight: 50 }, { price: 99, weight: 50 }],
      stop: 98,
      targets: [],
      style: "scalp",
      horizon_days: 1,
      decision_resolution: "5",
      context_resolution: "240",
      tags: [],
      scenario: "",
    },
    intents: [],
    live,
    integrity: [],
    skipped: false,
    score: null,
    day_type: null,
    ...overrides,
  })

describe("practice integrity checks", () => {
  const trading = { phase: "trading" as const, opens: OPENS, resolution: "1", suspended: false }

  test("allows the step over the overnight gap into the next session", () => {
    expect(evaluateTimeChange(OPEN - 17 * 3600 - 1, OPEN + 59, trading)).toBeNull()
    expect(evaluateTimeChange(OPEN + 23_399, OPEN + DAY + 59, trading)).toBeNull()
  })

  test("scales the jump allowance with the chart resolution", () => {
    expect(evaluateTimeChange(OPEN + 600, OPEN + 600 + 16 * 60, trading)).toBe("time_jump_forward")
    expect(evaluateTimeChange(OPEN + 600, OPEN + 600 + 5 * 3600, { ...trading, resolution: "60" })).toBeNull()
  })

  test("flags rewinds while trading and advancing before the lock", () => {
    expect(evaluateTimeChange(OPEN + 600, OPEN + 300, trading)).toBe("time_went_backwards")
    expect(evaluateTimeChange(OPEN - 1, OPEN + 3600, { ...trading, phase: "issued" })).toBe("advanced_before_lock")
    expect(evaluateTimeChange(OPEN - 1, OPEN - 1, { ...trading, phase: "issued" })).toBeNull()
    expect(evaluateTimeChange(OPEN, OPEN + 6 * 3600, { ...trading, suspended: true })).toBeNull()
  })

  test("matches exchange-prefixed symbols by code", () => {
    expect(symbolMatches("KRX:005930", "KRX:005930")).toBe(true)
    expect(symbolMatches("NASDAQ:AAPL", "KRX:005930")).toBe(false)
  })
})

describe("resolutions and windows", () => {
  test("labels and seconds", () => {
    expect(resolutionSeconds("5")).toBe(300)
    expect(resolutionSeconds("240")).toBe(14_400)
    expect(resolutionSeconds("1D")).toBe(DAY)
    expect(resolutionLabel("240")).toBe("4시간")
    expect(resolutionLabel("15")).toBe("15분")
    expect(sameResolution("1D", "D")).toBe(true)
  })

  test("hold end follows horizon_days and next session lookup", () => {
    const sameDay = view()
    expect(holdEndSec(sameDay)).toBe(OPEN + 23_400)
    const threeDays = view({ plan: { ...sameDay.plan, horizon_days: 3 } })
    expect(holdEndSec(threeDays)).toBe(OPEN + 2 * DAY + 23_400)
    expect(nextOpenAfter(sameDay, OPEN + 23_400)).toBe(OPEN + DAY)
    expect(nextOpenAfter(sameDay, OPEN + 2 * DAY + 10)).toBeNull()
  })
})

describe("plan input", () => {
  const base = {
    side: "long" as const,
    entries: [
      { price: "100", weight: "50" },
      { price: "99", weight: "50" },
      { price: "", weight: "" },
    ],
    stop: "98",
    targets: [{ price: "103", weight: "100" }],
  }

  test("accepts a scaled long plan", () => {
    const parsed = parsePlan(base)
    expect(parsed.ok).toBe(true)
  })

  test("rejects weights, stop and target on the wrong side", () => {
    expect(parsePlan({ ...base, entries: [{ price: "100", weight: "60" }] }).ok).toBe(false)
    expect(parsePlan({ ...base, stop: "99.5" }).ok).toBe(false)
    expect(parsePlan({ ...base, targets: [{ price: "99.5", weight: "100" }] }).ok).toBe(false)
    expect(parsePlan({ ...base, side: "" }).ok).toBe(false)
  })

  test("watch plans carry no orders", () => {
    expect(parsePlan({ ...base, side: "watch" })).toEqual({ ok: true, entries: [], stop: null, targets: [] })
    expect(parsePrice("12,500")).toBe(12_500)
  })

  test("alignment is automatic", () => {
    expect(alignmentOf("up", "up")).toBe("aligned")
    expect(alignmentOf("up", "down")).toBe("counter")
    expect(alignmentOf("range", "up")).toBe("na")
  })
})

describe("practice relay message", () => {
  const settings = { apiBaseUrl: "http://127.0.0.1:8766", apiToken: "t" }
  test("only allows /api/practice paths", () => {
    for (const path of ["/api/practice/sessions/abc/intents", "/api/practice/bank?style=scalp"]) {
      expect(extensionMessageSchema.safeParse({ kind: "practice-request", settings, method: "GET", path }).success).toBe(true)
    }
    for (const path of ["/api/captures", "/api/practice/../captures", "/api/practice/x?y=1"]) {
      expect(extensionMessageSchema.safeParse({ kind: "practice-request", settings, method: "GET", path }).success).toBe(false)
    }
  })
})

describe("rendering", () => {
  test("position summary", () => {
    expect(describePosition(view().live!)).toBe("롱 75% · 평단 99.5 · 손절 98 · 실현 +0.00R · 평가 +0.40R")
  })

  test("score lines", () => {
    const finished = view({
      phase: "finished",
      day_type: "rebound",
      score: {
        scored_resolution: "1",
        bar_count: 381,
        sessions_covered: 1,
        big_picture: {
          trend: "up",
          today: "up",
          alignment: "aligned",
          atr_price: 1.5,
          d0: { predicted: "up", actual_move_atr: 1.2, correct: true },
          followups: [
            { predicted: "up", actual_move_atr: 0.8, correct: true },
            { predicted: "up", actual_move_atr: -0.3, correct: false },
          ],
          conclusion_days: 3,
          conclusion_held: false,
        },
        plan_side: "long",
        execution: {
          actual_r: 1.5,
          plan_r: 2,
          diff_r: -0.5,
          off_plan_fills: 1,
          stop_widened: 1,
          stop_tightened: 0,
          cancels: 0,
          hold_sessions: 1,
          overnight: false,
          adherent: false,
          traded: true,
        },
        split: {
          entry_fills: 2,
          average_entry: 99.5,
          first_entry: 100,
          last_entry: 99,
          location: 0.1,
          improvement_vs_first_r: 0.25,
          improvement_vs_last_r: -0.25,
        },
        entry_levels: [{ price: 99, role: "support", outcome: "held" }],
        luck: { samples: 1000, plan_percentile: 70, actual_percentile: 62, random_mean_r: -0.1 },
        live,
        day_type: "rebound",
        warnings: [],
      },
    })
    const text = describeScore(finished).join("\n")
    expect(text).toContain("반등형")
    expect(text).toContain("판단 5분 · 평가 1일")
    expect(text).toContain("D1 ✓ · D2 ✗ · 3일 결론 ✗")
    expect(text).toContain("계획대로 +2.00R · 실제 +1.50R · 차이 -0.50R · 계획 이탈")
    expect(text).toContain("분할 2번 · 평단 99.5")
    expect(text).toContain("99 반응함")
    expect(text).toContain("계획 70 · 실제 62")
    expect(text).toContain("매수 25% @ 98.5 (수동, 갭)")
  })
})

describe("swing", () => {
  const swingView = (planOverrides: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) => {
    const base = view()
    return sessionViewSchema.parse({
      ...base,
      style: "swing",
      preset: { ...base.preset, style: "swing", scoring_resolution: "D", trend_exits: ["ma20", "ma10"], trend_cap_days: 90 },
      problem: {
        ...base.problem,
        style: "swing",
        setup: {
          setup: "rsi2",
          label: "RSI(2) 과매도 반등",
          conditions: ["RSI(2) 8.0"],
          backtest: "백테스트: 승률 69%",
          no_edge: false,
          default_horizon: 5,
          recommend_trend_exit: false,
          reference_rule: "D0 종가 매수",
          stops: [
            { key: "none", label: "손절 없음", ratio: null },
            { key: "atr2", label: "2ATR", ratio: 0.96 },
          ],
          stop_note: "",
          atr_ratio: 0.02,
          decision_resolutions: ["D"],
        },
      },
      plan: { ...base.plan, style: "swing", horizon_days: 2, decision_resolution: "D", scoring_resolution: "D", ...planOverrides },
      ...extra,
    })
  }

  test("hold end counts D0 as the setup day and daily reads start a day early", () => {
    const session = swingView()
    expect(holdEndSec(session)).toBe(OPENS[2]! + 23_400)
    expect(scoringResolutionOf(session)).toBe("D")
    expect(readFromSec(session, "D")).toBe(OPEN - DAY)
    expect(readFromSec(session, "60")).toBe(OPEN)
  })

  test("stop prefill, no-stop plans and need-more parsing", () => {
    const choice = swingView().problem.setup?.stops[1]
    expect(stopPrice(choice, 100)).toBe(96)
    expect(stopPrice(swingView().problem.setup?.stops[0], 100)).toBeNull()
    const parsed = parsePlan({ side: "long", entries: [{ price: "100", weight: "100" }], stop: "", targets: [], noStop: true })
    expect(parsed).toEqual({ ok: true, entries: [{ price: 100, weight: 100 }], stop: null, targets: [] })
    expect(parsePlan({ side: "long", entries: [{ price: "100", weight: "100" }], stop: "", targets: [] }).ok).toBe(false)
    expect(parseNeedMore("need_more_bars:1722902400")).toBe(1_722_902_400)
    expect(parseNeedMore("insufficient_bars")).toBeNull()
  })

  test("lock check uses D1 open for swing", () => {
    const context = { phase: "issued" as const, opens: OPENS, resolution: "D", suspended: false, lockWindow: 1 }
    expect(evaluateTimeChange(null, OPEN + 3_600, context)).toBeNull()
    expect(evaluateTimeChange(null, OPENS[1]! + 120, context)).toBe("advanced_before_lock")
  })

  test("score shows the reference rule and luck as luck", () => {
    const session = swingView(
      { exit_rule: "ma20", horizon_days: 90 },
      {
        phase: "finished",
        score: {
          scored_resolution: "D",
          bar_count: 6,
          sessions_covered: 6,
          big_picture: {
            trend: "up",
            today: "up",
            alignment: "aligned",
            atr_price: 2,
            d0: { predicted: "up", actual_move_atr: 2, correct: true },
            followups: [],
            conclusion_days: 90,
            conclusion_held: true,
          },
          plan_side: "long",
          execution: {
            actual_r: 1,
            plan_r: 0.5,
            diff_r: 0.5,
            off_plan_fills: 1,
            stop_widened: 0,
            stop_tightened: 0,
            cancels: 0,
            hold_sessions: 3,
            overnight: true,
            adherent: false,
            traded: true,
          },
          split: null,
          entry_levels: [],
          luck: { samples: 1000, plan_percentile: 40, actual_percentile: 70, random_mean_r: 0.1 },
          live: { ...live, fills: [{ ...live.fills[0]!, source: "rule_exit" }] },
          day_type: "range",
          reference: {
            setup: "rsi2",
            rule: "D0 종가 매수",
            entry_price: 100,
            exit_price: 106,
            exit_time_s: OPENS[2],
            exit_reason: "rule_exit",
            r: 1.5,
            r_unit: 4,
            user_r_in_rule_units: 1,
            diff_r: -0.5,
            resolved: true,
          },
          warnings: [],
        },
      },
    )
    const text = describeScore(session).join("\n")
    expect(text).toContain("추세 끝까지 (20일선 종가 이탈), 최대 90거래일")
    expect(text).toContain("기준 규칙 (D0 종가 매수) +1.50R")
    expect(text).toContain("차이 -0.50R")
    expect(text).toContain("운 (무작위 시작 1,000회 대비, 실력 아님)")
    expect(text).toContain("규칙 청산")
  })
})
