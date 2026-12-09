import { describe, expect, test } from "bun:test";

import { clampStop, describeDrag, dropOutcome, lineLabel, linesFromLive, quickDrop, type Line } from "../src/orders";
import { draftLines, draftPayload, draftProblem, flipSide, weights, type Draft } from "../src/plan";
import { DayIndex, PriceSpace, chartTime, krTick, roundTo, tzOffset } from "../src/ticks";
import type { LiveState } from "../src/types";

describe("ticks", () => {
  test("KRX 2023 tick table", () => {
    expect([1_999, 2_000, 4_995, 5_000, 19_990, 20_000, 49_950, 50_000, 199_900, 200_000, 499_500, 500_000].map(krTick)).toEqual([
      1, 5, 5, 10, 10, 50, 50, 100, 100, 500, 500, 1_000,
    ]);
    const kr = new PriceSpace("kr", false, null);
    expect(kr.round(73_449)).toBe(73_400);
    expect(kr.round(4_993)).toBe(4_995);
    expect(new PriceSpace("us", false, null).round(12.345_6)).toBe(12.35);
    expect(roundTo(0.123_456, 0.0001)).toBe(0.1235);
  });

  test("price mask: reference = 100, orders go back as real prices", () => {
    const space = new PriceSpace("crypto", true, 61_234.5);
    expect(space.disp(61_234.5)).toBeCloseTo(100);
    expect(space.real(space.disp(60_000))).toBeCloseTo(60_000);
    expect(space.tick(97.3)).toBe(0.01);
    expect(new PriceSpace("crypto", false, 61_234.5).k).toBe(1);
  });

  test("exchange wall-clock time incl. US daylight saving", () => {
    const jan = Date.UTC(2026, 0, 6, 14, 30) / 1000; // 09:30 EST
    const jul = Date.UTC(2026, 6, 6, 13, 30) / 1000; // 09:30 EDT
    expect(tzOffset("America/New_York", jan)).toBe(-5 * 3600);
    expect(tzOffset("America/New_York", jul)).toBe(-4 * 3600);
    expect(tzOffset("Asia/Seoul", jan)).toBe(9 * 3600);
    expect(new Date(chartTime("5", jul, "America/New_York") * 1000).toISOString().slice(11, 16)).toBe("09:30");
    expect(chartTime("D", jul, "America/New_York")).toBe(jul);
  });

  test("masked day labels count trading days around D0", () => {
    const days = new DayIndex(["2024-03-04", "2024-03-05", "2024-03-07", "2024-03-08"], "2024-03-07");
    expect(days.label("2024-03-04")).toBe("D-2");
    expect(days.label("2024-03-07")).toBe("D0");
    expect(days.label("2024-03-08")).toBe("D+1");
    expect(new DayIndex(["2024-03-04"], "2024-03-07").label("2024-03-04")).toBe("D-1");
  });
});

describe("dragging order lines", () => {
  const buy: Line = { id: "E1", kind: "buy", price: 100, fraction: 0.5, exit: false, removable: true };
  const target: Line = { id: "T1", kind: "sell", price: 110, fraction: 0.5, exit: true, removable: true };

  test("crossing the current price fills now; exits need a position", () => {
    expect(dropOutcome(buy, 99, 100.5, 0)).toBe("move");
    expect(dropOutcome(buy, 101, 100.5, 0)).toBe("fill");
    expect(dropOutcome(target, 100, 100.5, 0)).toBe("nohold");
    expect(dropOutcome(target, 100, 100.5, 0.5)).toBe("fill");
    expect(dropOutcome({ ...buy, plan: true }, 120, 100, 0)).toBe("move");
  });

  test("the stop is clamped below the price (long) and reports 1R", () => {
    expect(clampStop(101, 100, true, 1)).toBe(99);
    expect(clampStop(99, 100, false, 1)).toBe(101);
    const space = new PriceSpace("kr", false, null);
    const stop: Line = { id: "stop", kind: "stop", price: 9_500, fraction: 1, exit: true, removable: false };
    const text = describeDrag(stop, 10_234, { space, current: 10_000, holding: 1, long: true, origin: 9_500, riskBase: 10_000 });
    expect(text.price).toBe(9_990);
    expect(text.text).toContain("(좁힘)");
    const fill = describeDrag(buy, 10_100, { space, current: 10_000, holding: 0, long: true, origin: 9_900, riskBase: null });
    expect(fill.outcome).toBe("fill");
    expect(fill.text).toBe("놓으면 지금 매수 10,000 · 50%");
  });

  test("lines from the live state", () => {
    const live = {
      pending: [
        { order_id: "E2", kind: "entry", price: 50, units: 0.5, weight: 50 },
        { order_id: "T1", kind: "target", price: 70, units: -0.5, weight: 50 },
      ],
      stop: 40,
    } as unknown as LiveState;
    const lines = linesFromLive(live, new PriceSpace("crypto", true, 50));
    expect(lines.map((l) => [l.id, l.kind, l.price, l.exit])).toEqual([
      ["E2", "buy", 100, false],
      ["T1", "sell", 140, true],
      ["stop", "stop", 80, true],
    ]);
  });
});

describe("plan draft", () => {
  const base: Draft = {
    trend: "up",
    today: "up",
    side: "long",
    entries: [100, 98],
    stop: 95,
    noStop: false,
    targets: [110],
    decision: "5",
    exit: "h:3",
  };

  test("weights sum to 100", () => {
    expect(weights(3)).toEqual([34, 33, 33]);
    expect(weights(2)).toEqual([50, 50]);
  });

  test("checks match the server validator", () => {
    expect(draftProblem(base)).toBeNull();
    expect(draftProblem({ ...base, stop: 99 })).toContain("손절");
    expect(draftProblem({ ...base, targets: [99] })).toContain("목표");
    expect(draftProblem({ ...base, trend: null })).toContain("큰 흐름");
  });

  test("flip mirrors around the first entry; payload is in real prices", () => {
    const space = new PriceSpace("crypto", true, 200); // k = 0.5
    const short = flipSide(base, space);
    expect(short.stop).toBe(105);
    expect(short.targets).toEqual([90]);
    const payload = draftPayload({ ...base, exit: "r:ma20" }, space, 90);
    expect(payload.entries).toEqual([
      { price: 200, weight: 50 },
      { price: 196, weight: 50 },
    ]);
    expect(payload.stop).toBe(190);
    expect(payload.horizon_days).toBe(90);
    expect(payload.exit_rule).toBe("ma20");
  });
});

describe("plan vs trading line wording (12/8 phone feedback)", () => {
  const space = new PriceSpace("us", false, null);
  const ctx = { space, current: 100, holding: 0, long: true, origin: 99, riskBase: null };
  const planBuy: Line = { id: "pe0", kind: "buy", price: 99, fraction: 0.6, exit: false, removable: false, plan: true, n: 1 };
  const liveBuy: Line = { id: "E1", kind: "buy", price: 99, fraction: 0.5, exit: false, removable: true };

  test("plan lines are labelled 계획 진입 N · % · price", () => {
    expect(lineLabel(planBuy, space, 0)).toBe("계획 진입 1 · 60% · 99.00");
    expect(lineLabel({ ...planBuy, id: "ps", kind: "stop" }, space, 0)).toBe("계획 손절 · 99.00");
    expect(lineLabel(liveBuy, space, 0)).toBe("계획 · 매수 50% · 99.00");
    expect(lineLabel({ ...liveBuy, id: "L4" }, space, 0)).toBe("지정가 · 매수 50% · 99.00");
    expect(lineLabel({ ...liveBuy, id: "C5", trigger: true }, space, 0)).toBe("조건부 · 매수 50% · 99.00");
    expect(lineLabel({ ...liveBuy, id: "L6", kind: "sell", exit: true }, space, 1)).toBe("청산 · 매도 50% · 99.00");
    const draft = { side: "long", entries: [99, 98], targets: [104], stop: 97 } as unknown as Draft;
    expect(draftLines(draft).map((l) => l.n)).toEqual([1, 2, 1, undefined]);
  });

  test("plan entry bubble: below = next bar touch, at/above = fills at the open", () => {
    const below = describeDrag(planBuy, 98.5, ctx);
    expect(below.outcome).toBe("move");
    expect(below.text).toContain("잠근 뒤 다음 봉이 닿으면 체결");
    const above = describeDrag(planBuy, 100.5, ctx);
    expect(above.outcome).toBe("move");
    expect(above.text).toContain("잠그면 시가에 바로 체결");
  });

  test("a trading buy inside the finished bar waits for the next bar", () => {
    const bar = { high: 100.4, low: 99.2 };
    const inside = describeDrag(liveBuy, 99.5, { ...ctx, bar });
    expect(inside.outcome).toBe("move");
    expect(inside.text).toContain("이 봉은 이미 끝난 봉");
    expect(inside.text).toContain("지금 사려면 현재가 위로");
    const outside = describeDrag(liveBuy, 98.0, { ...ctx, bar });
    expect(outside.text).not.toContain("끝난 봉");
    expect(describeDrag(liveBuy, 100.2, { ...ctx, bar }).outcome).toBe("fill");
  });
});

describe("조건부 lines (OKX §10 ②)", () => {
  const trig: Line = { id: "C3", kind: "buy", price: 101, fraction: 0.5, exit: false, removable: true, trigger: true };
  test("a buy trigger above the price waits; dropped at or below it buys now", () => {
    expect(dropOutcome(trig, 101, 100, 0)).toBe("move");
    expect(dropOutcome(trig, 99, 100, 0)).toBe("fill");
    expect(dropOutcome({ ...trig, kind: "sell", price: 99 }, 99, 100, 1)).toBe("move");
    expect(dropOutcome({ ...trig, kind: "sell", price: 99 }, 101, 100, 1)).toBe("fill");
  });
  test("the position line only moves (TP/SL is decided on drop)", () => {
    expect(dropOutcome({ ...trig, id: "pos", kind: "pos", trigger: false }, 120, 100, 1)).toBe("move");
  });
});

import { headline } from "../src/verdict";

describe("채점 한 줄 결론 (§10 item 12)", () => {
  const big = (correct: boolean | null) => ({ trend: "up", today: "up", d0: { correct, actual_move_atr: 0.5 }, followups: [], conclusion_days: 1, conclusion_held: null });
  const ex = (o: Partial<Record<string, unknown>>) => ({ actual_r: 0, plan_r: 0, diff_r: 0, off_plan_fills: 0, stop_widened: 0, stop_tightened: 0, cancels: 0, adherent: true, traded: true, order_moves: 0, new_limits: 0, ...o });
  test("better than plan by touching the trade, direction call wrong", () => {
    expect(headline({ execution: ex({ actual_r: -0.11, plan_r: -0.41, diff_r: 0.3, adherent: false }), big_picture: big(false) } as never)).toBe(
      "계획보다 0.3R 잘함 · 손댄 매매가 손실을 줄임 · 오늘 방향 예상은 틀림",
    );
  });
  test("kept the plan", () => {
    expect(headline({ execution: ex({ actual_r: 0.7, plan_r: 0.7, diff_r: 0 }), big_picture: big(true) } as never)).toBe("계획대로 매매함 · 오늘 방향 예상은 맞음");
  });
  test("worse, gave profit back", () => {
    expect(headline({ execution: ex({ actual_r: 0.2, plan_r: 1.0, diff_r: -0.8, adherent: false }), big_picture: big(null) } as never)).toBe("계획보다 0.8R 못함 · 손댄 매매가 이익을 줄임");
  });
});

import { fresh } from "../src/newgame";

describe("진행 중 판 7일 숨김 (§10 item 13)", () => {
  test("older than 7 days are hidden, not dropped from the source", () => {
    const now = Date.parse("2026-12-08T00:00:00Z");
    const row = (d: string) => ({ session_id: d, phase: "trading" as const, style: "scalp" as const, market: "kr" as const, created_at_utc: d, cursor_s: null });
    const rows = [row("2026-12-07T00:00:00Z"), row("2026-12-01T01:00:00Z"), row("2026-11-30T00:00:00Z")];
    const { shown, hidden } = fresh(rows, now);
    expect(shown.map((r) => r.session_id)).toEqual(["2026-12-07T00:00:00Z", "2026-12-01T01:00:00Z"]);
    expect(hidden).toBe(1);
    expect(rows.length).toBe(3);
  });
});

describe("빠른 주문선 (quickDrop)", () => {
  const space = new PriceSpace("kr", false, null);
  const ctx = (over: Partial<Parameters<typeof quickDrop>[2]> = {}) => ({
    space,
    current: 48_650,
    held: 0,
    planSign: 1 as const,
    fraction: 0.25,
    firstBar: true,
    bar: { high: 49_000, low: 48_500 },
    ...over,
  });

  test("buy line dragged up through the price buys now; left below it is a limit", () => {
    const now = quickDrop("buy", 48_700, ctx());
    expect(now.outcome).toBe("fill");
    expect(now.now).toBe(true);
    expect(now.text).toContain("놓으면 지금 매수 48,650 · 25%");
    expect(now.body).toEqual({ kind: "place_limit", side: "buy", fraction: 0.25, price: 48_700 });
    const lim = quickDrop("buy", 48_000, ctx());
    expect(lim.outcome).toBe("move");
    expect(lim.now).toBe(false);
    expect(lim.text).toContain("지정가 매수 25% 48,000");
    expect(lim.body?.price).toBe(48_000);
    // inside the finished bar: waits for the next bar and says how to buy now
    expect(quickDrop("buy", 48_550, ctx()).text).toContain("다음 봉이 닿으면 체결");
  });

  test("sell line dragged down closes what is held (capped at the holding)", () => {
    const d = quickDrop("sell", 48_600, ctx({ held: 1, fraction: 0.25 }));
    expect(d.outcome).toBe("fill");
    expect(d.text).toContain("지금 매도");
    expect(d.text).toContain("(청산)");
    const all = quickDrop("sell", 48_600, ctx({ held: 0.5, fraction: 1 }));
    expect(all.size).toBe(0.5);
    expect(all.text).toContain("50%");
    // above the price with a long held: a take-profit limit
    const tp = quickDrop("sell", 49_300, ctx({ held: 1 }));
    expect(tp.outcome).toBe("move");
    expect(tp.text).toContain("(청산)");
  });

  test("flat long plan: a sell limit above would never fill; a sell now opens a short (주문표 rule)", () => {
    const dead = quickDrop("sell", 49_300, ctx());
    expect(dead.outcome).toBe("nohold");
    expect(dead.body).toBeNull();
    const short = quickDrop("sell", 48_600, ctx());
    expect(short.outcome).toBe("fill");
    expect(short.text).toContain("계획 반대 진입");
    // short plan mirrors it
    expect(quickDrop("buy", 48_000, ctx({ planSign: -1 })).outcome).toBe("nohold");
    expect(quickDrop("sell", 49_300, ctx({ planSign: -1 })).outcome).toBe("move");
  });

  test("200% cap, zero size, before the first bar", () => {
    expect(quickDrop("buy", 48_700, ctx({ held: 2 })).outcome).toBe("nohold");
    expect(quickDrop("buy", 48_700, ctx({ held: 1.9, fraction: 0.25 })).size).toBeCloseTo(0.1);
    expect(quickDrop("buy", 48_700, ctx({ fraction: 0 })).outcome).toBe("nohold");
    const pre = quickDrop("buy", 48_700, ctx({ firstBar: false }));
    expect(pre.outcome).toBe("move");
    expect(pre.now).toBe(false);
    expect(pre.text).toContain("첫 봉 시가가 넘으면");
  });

  test("label", () => {
    const line: Line = { id: "QB", kind: "buy", price: 1, fraction: 0.5, exit: false, removable: false, quick: true };
    expect(lineLabel(line, space, 0)).toBe("빠른 매수 50%");
    expect(lineLabel({ ...line, kind: "sell" }, space, 0)).toBe("빠른 매도 50%");
  });
});
