import { describe, expect, test } from "bun:test";

import { channelLines, distToSegment, fibLevels, FIB_LEVELS, TimeMap, type Drawing } from "../src/drawings";

describe("drawings math", () => {
  test("fib levels: 0 at the second point, 1 at the first, TradingView set", () => {
    const d: Drawing = { id: "a", kind: "fib", pts: [{ t: 0, p: 100 }, { t: 60, p: 200 }] };
    const lv = fibLevels(d);
    expect(lv.map((l) => l.level)).toEqual(FIB_LEVELS);
    expect(FIB_LEVELS).toEqual([0, 0.236, 0.382, 0.5, 0.618, 0.786, 1, 1.618, 2.618]);
    const at = (x: number) => lv.find((l) => l.level === x)?.price;
    expect(at(0)).toBe(200);
    expect(at(1)).toBe(100);
    expect(at(0.5)).toBe(150);
    expect(at(0.618)).toBeCloseTo(138.2, 9);
    expect(at(1.618)).toBeCloseTo(38.2, 9);
  });

  test("time map keeps anchors on the same moment when the bar size changes", () => {
    // 1-minute bars 09:00..09:09, then a gap to the next session
    const ones = [...Array.from({ length: 10 }, (_, i) => 1000 + i * 60), 90_000, 90_060];
    const m1 = new TimeMap(ones, 60);
    expect(m1.toLogical(1000 + 4 * 60)).toBe(4);
    expect(m1.toLogical(1000 + 4 * 60 + 30)).toBe(4.5);
    expect(m1.toReal(4.5)).toBe(1270);
    // inside the overnight gap the position holds at the bar end
    expect(m1.toLogical(50_000)).toBe(10);
    // future (whitespace) extrapolates by the bar length
    expect(m1.toLogical(90_060 + 120)).toBe(13);
    expect(m1.toReal(13)).toBe(90_180);
    // the same moment on 5-minute bars lands inside the right bar
    const fives = [1000, 1300, 90_000];
    const m5 = new TimeMap(fives, 300);
    expect(m5.toLogical(1000 + 4 * 60 + 30)).toBeCloseTo(0.9, 9);
    expect(m5.toReal(m5.toLogical(1270))).toBe(1270);
  });

  test("channel: the parallel goes through the width point, extend reaches the edge", () => {
    const g = channelLines({ x: 0, y: 100 }, { x: 100, y: 50 }, { x: 50, y: 105 }, null);
    expect(g.base).toEqual([{ x: 0, y: 100 }, { x: 100, y: 50 }]);
    expect(g.other[0].y - g.base[0].y).toBe(30); // 105 - 75 at x = 50
    expect(g.mid[1].y).toBe(65);
    const ext = channelLines({ x: 0, y: 100 }, { x: 100, y: 50 }, { x: 50, y: 105 }, 300);
    expect(ext.base[1]).toEqual({ x: 300, y: -50 });
    expect(distToSegment({ x: 50, y: 80 }, g.base[0], g.base[1])).toBeCloseTo(5 / Math.hypot(1, 0.5) * 1, 6);
  });
});
