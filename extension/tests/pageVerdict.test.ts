import { describe, expect, test } from "bun:test"

import { clearVerdictShapes, drawVerdictPlan, SAFE_SHAPE_OPTIONS, verdictRegistrySize } from "../src/pageVerdict"
import type { VerdictChart } from "../src/pageVerdict"
import { buildVerdictPlan } from "../src/verdictPlan"
import { sampleDetail } from "./verdictFixture"

const DAY = 86_400
const utc = (date: string): number => Date.parse(`${date}T00:00:00Z`) / 1000

// Fake TradingView chart with a shape store. "Layout save" keeps only shapes
// created without disableSave — the property TradingView honours.
const makeChart = (times: number[], resolution = "D") => {
  const shapes = new Map<string, { options: Record<string, unknown>; points: unknown }>()
  let next = 0
  const calls: Array<Record<string, unknown>> = []
  const add = (points: unknown, options: object): string => {
    const opts = options as Record<string, unknown>
    calls.push(opts)
    next += 1
    const id = `s${next}`
    shapes.set(id, { options: opts, points })
    return id
  }
  const chart: VerdictChart & { symbolValue: string } = {
    symbolValue: "KRX:005930",
    symbol: () => chart.symbolValue,
    resolution: () => resolution,
    getSeries: () => ({
      data: () => ({
        bars: () => ({
          size: () => times.length,
          firstIndex: () => 0,
          valueAt: (i: number) => [times[i], 10, 12, 9, 11, 100],
        }),
      }),
    }),
    createShape: (point, options) => add([point], options),
    createMultipointShape: (points, options) => add(points, options),
    removeEntity: (id) => {
      shapes.delete(id)
    },
    getAllShapes: () => [...shapes.keys()].map((id) => ({ id })),
  }
  const userShape = (): string => add([{ time: 0, price: 1 }], { shape: "trend_line" })
  const savedLayout = (): string[] =>
    [...shapes.entries()].filter(([, shape]) => shape.options["disableSave"] !== true).map(([id]) => id)
  return { chart, shapes, calls, userShape, savedLayout }
}

const dailyTimes = (from: string, count: number): number[] =>
  Array.from({ length: count }, (_, i) => utc(from) + i * DAY)

const plan = () => buildVerdictPlan(sampleDetail(), { key: "kr_005930", market: "kr" })

describe("pageVerdict", () => {
  test("every created shape is unsaved, non-undoable, locked; clear removes only ours", async () => {
    const fake = makeChart(dailyTimes("2026-07-01", 160))
    const mine = fake.userShape()
    const drawn = await drawVerdictPlan(fake.chart, plan())
    expect(drawn.drawn).toBeGreaterThan(4)
    expect(drawn.failed).toBe(0)
    for (const call of fake.calls.slice(1)) {
      expect(call).toMatchObject(SAFE_SHAPE_OPTIONS)
    }
    expect(fake.savedLayout()).toEqual([mine])
    const cleared = await clearVerdictShapes(fake.chart)
    expect(cleared.remaining).toBe(0)
    expect([...fake.shapes.keys()]).toEqual([mine])
    expect(verdictRegistrySize()).toBe(0)
  })

  test("redraw after clear does not stack shapes", async () => {
    const fake = makeChart(dailyTimes("2026-07-01", 160))
    await drawVerdictPlan(fake.chart, plan())
    const first = fake.shapes.size
    await clearVerdictShapes(fake.chart)
    await drawVerdictPlan(fake.chart, plan())
    expect(fake.shapes.size).toBe(first)
    await clearVerdictShapes(fake.chart)
    expect(fake.shapes.size).toBe(0)
  })

  test("marks older than the loaded bars are skipped, not drawn at the wrong place", async () => {
    const fake = makeChart(dailyTimes("2026-11-01", 37))
    const drawn = await drawVerdictPlan(fake.chart, plan())
    expect(drawn.skipped).toBeGreaterThan(0) // 2026-08-06 point, July path
    await clearVerdictShapes(fake.chart)
  })

  test("intraday: a date lands on that day's first bar (exchange time zone)", async () => {
    // KRX 60-minute bars: 09:00..15:00 KST = 00:00..06:00 UTC
    const times: number[] = []
    for (const date of ["2026-12-04", "2026-12-07"]) {
      for (let h = 0; h < 7; h += 1) times.push(utc(date) + h * 3600)
    }
    const fake = makeChart(times, "60")
    const detail = sampleDetail()
    const one = buildVerdictPlan(detail, { key: "kr_005930", market: "kr" }, { sectors: ["trend"] })
    await drawVerdictPlan(fake.chart, one)
    const segment = [...fake.shapes.values()].find((shape) => shape.options["shape"] === "trend_line")
    // 2026-11-23 is before the loaded bars → segment skipped; tag lands on 12-07 09:00 KST
    expect(segment).toBeUndefined()
    const tag = [...fake.shapes.values()].find((shape) => String(shape.options["text"]).startsWith("판정"))
    expect((tag?.points as Array<{ time: number }>)[0]?.time).toBe(utc("2026-12-07"))
    await clearVerdictShapes(fake.chart)
  })

  test("a shape type TradingView rejects falls back, and failures are counted, not thrown", async () => {
    const fake = makeChart(dailyTimes("2026-07-01", 160))
    const original = fake.chart.createMultipointShape
    const chart: VerdictChart = {
      ...fake.chart,
      createMultipointShape: (points, options) => {
        if ((options as { shape?: string }).shape === "path") throw new Error("unknown shape path")
        return original?.(points, options)
      },
    }
    const drawn = await drawVerdictPlan(chart, plan())
    expect(drawn.failed).toBe(0)
    expect(drawn.firstError).toBe("unknown shape path")
    expect([...fake.shapes.values()].every((shape) => shape.options["disableSave"] === true)).toBe(true)
    await clearVerdictShapes(fake.chart)
    expect(fake.shapes.size).toBe(0)
  })
})
