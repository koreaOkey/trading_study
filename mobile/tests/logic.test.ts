import { describe, expect, test } from "bun:test";

import { clampStop, describeDrag, dropOutcome, linesFromLive, type Line } from "../src/orders";
import { draftPayload, draftProblem, flipSide, weights, type Draft } from "../src/plan";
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
