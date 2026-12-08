// TradingView value match: CMBT 4h, 300 bars read inside the user's TradingView chart
// (docs/mobile-ref/tv_study_values_CMBT_240.json, docs/mobile-replay.md §6.3).
import { describe, expect, test } from "bun:test";

import tv from "../../docs/mobile-ref/tv_study_values_CMBT_240.json";
import { ema, ichimoku, rsi, sma, volumeProfile, vwma, type Series } from "../src/calc";

type Row = (number | null)[];
const ser = tv.ser as number[][];
const close = ser.map((r) => r[5] as number);
const high = ser.map((r) => r[3] as number);
const low = ser.map((r) => r[4] as number);
const volume = ser.map((r) => r[6] as number);
const study = (name: string): Row[] =>
  (tv.studies.find((s) => s.name === name) ?? tv.studies.find((s) => s.name.startsWith(name)))!.rows as Row[];

/** Compare where both have values; returns how many bars were compared. */
function match(ours: Series, rows: Row[], column: number, tolerance: number, from = 0): number {
  let compared = 0;
  for (let i = from; i < ours.length; i++) {
    const want = rows[i]?.[column];
    const got = ours[i];
    if (want == null || got == null) continue;
    expect(Math.abs(got - want)).toBeLessThanOrEqual(tolerance * Math.max(1, Math.abs(want)));
    compared++;
  }
  return compared;
}

describe("TradingView values (CMBT 240)", () => {
  test("SMA 50·200 and VWMA 100 match exactly", () => {
    const rows = study("SMA 7/20");
    expect(match(sma(close, 50), rows, 5, 1e-9)).toBe(251);
    expect(match(sma(close, 200), rows, 7, 1e-9)).toBe(101);
    expect(match(vwma(close, volume, 100), rows, 8, 1e-9)).toBe(201);
  });

  test("volume MA 20", () => {
    expect(match(sma(volume, 20), study("Volume"), 4, 1e-9)).toBe(281);
  });

  test("Ichimoku lines (leading spans unshifted in the export)", () => {
    const rows = study("Ichimoku");
    const ich = ichimoku(high, low);
    expect(match(ich.conversion, rows, 2, 1e-9)).toBe(292);
    expect(match(ich.base, rows, 3, 1e-9)).toBe(275);
    expect(match(ich.spanA, rows, 5, 1e-9)).toBe(275);
    expect(match(ich.spanB, rows, 6, 1e-9)).toBe(249);
    expect(match(close, rows, 4, 0)).toBe(300); // lagging span = close
  });

  test("RSI 14 and its SMA 14 after warm-up", () => {
    const rows = study("Relative Strength Index");
    const r = rsi(close, 14);
    // TradingView ran RSI over a longer history; Wilder's RMA forgets the seed.
    // (|diff| 2e-6 at bar 200, 1e-9 at the last bar).
    expect(match(r, rows, 2, 1e-6, 200)).toBe(100);
    expect(match(sma(r, 14), rows, 4, 1e-6, 200)).toBe(100);
  });

  test("EMA 50 converges; EMA 200 within the history limit", () => {
    const rows = study("EMA 7/20");
    expect(match(ema(close, 50), rows, 5, 1e-4, 250)).toBe(50);
    // 300 bars are not enough for EMA 200 (TradingView used more history): ≤ 2 %.
    expect(match(ema(close, 200), rows, 7, 0.02, 280)).toBe(20);
  });

  test("volume profile: 75 rows, POC = the largest row", () => {
    const bars = ser.map((r) => ({ high: r[3] as number, low: r[4] as number, volume: r[6] as number }));
    const p = volumeProfile(bars, 75)!;
    expect(p.rows.length).toBe(75);
    expect(p.rows.reduce((a, b) => a + b, 0)).toBeCloseTo(volume.reduce((a, b) => a + b, 0), 0);
    expect(Math.max(...p.rows)).toBe(p.rows[p.poc]!);
  });
});
