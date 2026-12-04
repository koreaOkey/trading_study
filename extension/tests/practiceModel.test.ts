import { describe, expect, test } from "bun:test"

import { extensionMessageSchema } from "../src/messageProtocol"
import {
  describeScore,
  evaluateTimeChange,
  findExitHit,
  parsePrice,
  sessionViewSchema,
  symbolMatches,
  unrealizedR,
  validateEntry,
} from "../src/practiceModel"
import type { OpenPosition } from "../src/practiceModel"
import type { ReplayBar } from "../src/replayControl"

const OPEN = 1_722_816_000 // 2024-08-05 00:00 UTC = 09:00 KST

describe("practice integrity checks", () => {
  test("allows the first step from the previous close into the open", () => {
    const previousClose = OPEN - 17 * 3600 - 60
    expect(
      evaluateTimeChange(previousClose, OPEN, { phase: "trading", openSec: OPEN, suspended: false }),
    ).toBeNull()
  })

  test("flags a forward jump larger than 15 one-minute bars", () => {
    expect(
      evaluateTimeChange(OPEN + 600, OPEN + 600 + 16 * 60, {
        phase: "trading",
        openSec: OPEN,
        suspended: false,
      }),
    ).toBe("time_jump_forward")
    expect(
      evaluateTimeChange(OPEN + 600, OPEN + 600 + 5 * 60, {
        phase: "trading",
        openSec: OPEN,
        suspended: false,
      }),
    ).toBeNull()
  })

  test("flags rewinds while trading and advancing before the lock", () => {
    expect(
      evaluateTimeChange(OPEN + 600, OPEN + 300, { phase: "trading", openSec: OPEN, suspended: false }),
    ).toBe("time_went_backwards")
    expect(
      evaluateTimeChange(OPEN - 60, OPEN + 120, { phase: "issued", openSec: OPEN, suspended: false }),
    ).toBe("advanced_before_lock")
    expect(
      evaluateTimeChange(OPEN - 60, OPEN - 60, { phase: "issued", openSec: OPEN, suspended: false }),
    ).toBeNull()
  })

  test("is suspended during the finishing fast-forward", () => {
    expect(
      evaluateTimeChange(OPEN, OPEN + 6 * 3600, { phase: "trading", openSec: OPEN, suspended: true }),
    ).toBeNull()
  })

  test("matches exchange-prefixed symbols by code", () => {
    expect(symbolMatches("KRX:005930", "KRX:005930")).toBe(true)
    expect(symbolMatches("005930", "KRX:005930")).toBe(true)
    expect(symbolMatches("NASDAQ:AAPL", "KRX:005930")).toBe(false)
  })
})

describe("live stop and target", () => {
  const position: OpenPosition = {
    side: "long",
    entry_bar_time_s: OPEN,
    client_price: 100,
    stop: 99,
    target: 102,
  }
  const bar = (offset: number, high: number, low: number): ReplayBar => [
    OPEN + offset * 60,
    100,
    high,
    low,
    100,
    null,
  ]

  test("takes the stop first when one bar touches both", () => {
    const hit = findExitHit(position, [bar(1, 100.5, 99.5), bar(2, 103, 98)])
    expect(hit?.reason).toBe("stop")
    expect(hit?.bar[0]).toBe(OPEN + 120)
  })

  test("ignores the entry bar itself and finds the target", () => {
    expect(findExitHit(position, [bar(0, 105, 95), bar(1, 102.1, 99.5)])?.reason).toBe("target")
    expect(findExitHit(position, [bar(1, 101, 99.5)])).toBeNull()
  })

  test("short positions mirror the rule", () => {
    const short: OpenPosition = { ...position, side: "short", stop: 101, target: 98 }
    expect(findExitHit(short, [bar(1, 101.2, 99)])?.reason).toBe("stop")
    expect(findExitHit(short, [bar(1, 100.5, 97.9)])?.reason).toBe("target")
    expect(unrealizedR(short, 99)).toBeCloseTo(1)
  })
})

describe("entry validation", () => {
  test("requires a stop on the protective side", () => {
    expect(validateEntry("long", 100, null, null).ok).toBe(false)
    expect(validateEntry("long", 100, 101, null).ok).toBe(false)
    expect(validateEntry("long", 100, 99, 98).ok).toBe(false)
    expect(validateEntry("short", 100, 101, 95).ok).toBe(true)
    expect(parsePrice("12,500")).toBe(12_500)
    expect(parsePrice("")).toBeNull()
  })
})

describe("practice relay message", () => {
  const settings = { apiBaseUrl: "http://127.0.0.1:8766", apiToken: "t" }
  test("only allows /api/practice paths", () => {
    const ok = extensionMessageSchema.safeParse({
      kind: "practice-request",
      settings,
      method: "POST",
      path: "/api/practice/sessions/abc/actions",
      body: {},
    })
    expect(ok.success).toBe(true)
    for (const path of ["/api/captures", "/api/practice/../captures", "/api/practice/x?y=1"]) {
      expect(
        extensionMessageSchema.safeParse({ kind: "practice-request", settings, method: "GET", path })
          .success,
      ).toBe(false)
    }
  })
})

describe("score rendering", () => {
  test("parses a finished backend view and renders Korean lines", () => {
    const view = sessionViewSchema.parse({
      session_id: "s1",
      evidence_origin: "practice_replay",
      phase: "finished",
      problem: {
        problem_id: "kr-005930-2024-08-05",
        market: "kr",
        kind: "stock",
        tv_symbol: "KRX:005930",
        name: "삼성전자",
        day: "2024-08-05",
        session_open_utc: "2024-08-05T00:00:00Z",
        session_close_utc: "2024-08-05T06:30:00Z",
        replay_start_ms: OPEN * 1000,
      },
      big_picture: { trend: "up", expectation: "reversal", key_levels: [{ price: 70000 }], scenario: "" },
      actions: [],
      open_position: null,
      integrity: [],
      skipped: false,
      day_type: "trend_down",
      score: {
        bar_count: 381,
        day_open: 71000,
        day_close: 64000,
        total_r: 1.5,
        day_type: "trend_down",
        big_picture: {
          bias: "down",
          atr_price: 1500,
          day: { predicted: "down", actual_move_atr: -4.6, correct: true },
          next_day: { predicted: "down", actual_move_atr: 1.2, correct: false },
          levels: [{ price: 70000, role: "support", outcome: "broken" }],
          level_hit_rate: 0,
        },
        trades: [
          {
            index: 0,
            side: "short",
            tags: ["추세 추종"],
            entry_time_s: OPEN + 600,
            entry_price: 70500,
            stop: 71000,
            target: null,
            exit_time_s: OPEN + 3600,
            exit_price: 69750,
            exit_reason: "manual",
            r_multiple: 1.5,
            holding_bars: 50,
            mfe_r: 2,
            mae_r: -0.4,
            entry_location: 0.1,
            exit_efficiency: 0.75,
            post_exit_continued_r: 3,
            post_exit_reversed_r: 0.5,
            post_exit_label: "continued",
            aligned_with_bias: true,
            luck_percentile: 82,
            warnings: [],
          },
        ],
        invalid_trades: [],
      },
    })
    const lines = describeScore(view)
    expect(lines[0]).toContain("하락 추세형")
    expect(lines.join("\n")).toContain("당일 ✓")
    expect(lines.join("\n")).toContain("다음날 ✗")
    expect(lines.join("\n")).toContain("숏 09:10 70500")
    expect(lines.join("\n")).toContain("+1.50R")
    expect(lines.join("\n")).toContain("백분위 82")
  })
})
