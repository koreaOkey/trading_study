// MAIN-world drawing of a verdict plan on the TradingView chart.
//
// Layout hygiene (the hard rule): every shape is created with disableSave +
// disableUndo + lock + disableSelection + showInObjectsTree:false, so it never
// reaches the cloud layout or the undo stack. Only ids this module created are
// remembered (module registry, survives content-script restarts because this
// script lives in the page) and only those ids are ever removed. Shapes the
// user drew are never read for removal — getAllShapes() is consulted only to
// confirm none of OUR ids is left behind.
import type { VerdictMarket, VerdictPlan, VerdictShape } from "./verdictPlan"

type Point = { time: number; price: number }

export type VerdictChart = {
  readonly symbol: () => string
  readonly resolution: () => string
  readonly getSeries?: () => {
    readonly data: () => {
      readonly bars: () => {
        readonly size: () => number
        readonly firstIndex?: () => number
        readonly valueAt: (index: number) => unknown
      }
    }
  }
  readonly createShape?: (point: Point, options: object) => unknown
  readonly createMultipointShape?: (points: Point[], options: object) => unknown
  readonly removeEntity?: (id: string) => unknown
  readonly getAllShapes?: () => ReadonlyArray<{ readonly id: unknown }>
}

export type VerdictDrawResult = {
  readonly ids: string[]
  readonly drawn: number
  readonly skipped: number
  readonly failed: number
  readonly firstError: string | null
}

export type VerdictClearResult = {
  readonly removed: number
  // ids of ours still on the chart after removal (null = cannot check)
  readonly remaining: number | null
}

// Base options on EVERY shape. Exported for the contract test.
export const SAFE_SHAPE_OPTIONS = {
  lock: true,
  disableSelection: true,
  disableSave: true,
  disableUndo: true,
  showInObjectsTree: false,
} as const

const registry = new Set<string>()

export const verdictRegistrySize = (): number => registry.size

const TZ: Record<VerdictMarket, string> = { kr: "Asia/Seoul", us: "America/New_York" }

const isIntraday = (resolution: string): boolean => !/[DWM]$/iu.test(resolution.trim())

type BarIndex = {
  readonly times: number[]
  readonly dates: string[]
  readonly barSeconds: number
}

const readBars = (chart: VerdictChart, market: VerdictMarket): BarIndex => {
  const times: number[] = []
  if (typeof chart.getSeries === "function") {
    const bars = chart.getSeries().data().bars()
    const first = typeof bars.firstIndex === "function" ? bars.firstIndex() : 0
    for (let index = first; index < first + bars.size(); index += 1) {
      const value = bars.valueAt(index)
      const raw = Array.isArray(value)
        ? value
        : typeof value === "object" && value !== null && "value" in value && Array.isArray((value as { value: unknown }).value)
          ? (value as { value: unknown[] }).value
          : null
      const time = raw?.[0]
      if (typeof time === "number" && Number.isFinite(time)) times.push(time > 10_000_000_000 ? Math.floor(time / 1000) : time)
    }
  }
  // Daily+ bars: TradingView stamps them 00:00 UTC or session open, both fall
  // on the trading date in UTC. Intraday: the exchange's local date.
  const intraday = isIntraday(chart.resolution())
  const format = new Intl.DateTimeFormat("en-CA", {
    timeZone: intraday ? TZ[market] : "UTC",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  })
  const dates = times.map((time) => format.format(new Date(time * 1000)))
  const n = times.length
  const barSeconds = n >= 2 ? Math.max(60, (times[n - 1] ?? 0) - (times[n - 2] ?? 0)) : 86_400
  return { times, dates, barSeconds }
}

// First bar of that date; a date with no bar of its own (weekly/monthly, or a
// holiday) maps to the last bar that starts before it; earlier than the loaded
// history → null; later than the last bar → the last bar.
export const timeForDate = (index: BarIndex, date: string): number | null => {
  const { times, dates } = index
  if (times.length === 0) return null
  if (date < (dates[0] ?? "")) return null
  let before: number | null = null
  for (let i = 0; i < dates.length; i += 1) {
    const d = dates[i] ?? ""
    if (d === date) return times[i] ?? null
    if (d < date) before = times[i] ?? null
    else break
  }
  return before
}

const describe = (error: unknown): string => (error instanceof Error ? error.message : String(error)).slice(0, 160)

const idOf = (value: unknown): string | null =>
  typeof value === "string" || typeof value === "number" ? String(value) : null

const textOverrides = (color: string): object => ({ color, fontsize: 12, bold: true })

export const drawVerdictPlan = async (
  chart: VerdictChart,
  plan: VerdictPlan,
): Promise<VerdictDrawResult> => {
  if (typeof chart.createShape !== "function") throw new Error("create_shape_unsupported")
  const bars = readBars(chart, plan.market)
  if (bars.times.length === 0) throw new Error("chart_bars_empty")
  const lastTime = bars.times[bars.times.length - 1] ?? 0
  const ids: string[] = []
  let skipped = 0
  let failed = 0
  let firstError: string | null = null

  const keep = (value: unknown): boolean => {
    const id = idOf(value)
    if (id === null) return false
    registry.add(id)
    ids.push(id)
    return true
  }
  const single = async (point: Point, options: object, fallback?: object): Promise<void> => {
    try {
      if (keep(await chart.createShape?.(point, { ...options, ...SAFE_SHAPE_OPTIONS }))) return
    } catch (error) {
      firstError ??= describe(error)
    }
    if (fallback !== undefined) {
      try {
        if (keep(await chart.createShape?.(point, { ...fallback, ...SAFE_SHAPE_OPTIONS }))) return
      } catch (error) {
        firstError ??= describe(error)
      }
    }
    failed += 1
  }
  const multi = async (points: Point[], options: object, fallback?: object): Promise<boolean> => {
    if (typeof chart.createMultipointShape !== "function") {
      firstError ??= "create_multipoint_unsupported"
      return false
    }
    try {
      if (keep(await chart.createMultipointShape(points, { ...options, ...SAFE_SHAPE_OPTIONS }))) return true
    } catch (error) {
      firstError ??= describe(error)
    }
    if (fallback !== undefined) {
      try {
        if (keep(await chart.createMultipointShape(points, { ...fallback, ...SAFE_SHAPE_OPTIONS }))) return true
      } catch (error) {
        firstError ??= describe(error)
      }
    }
    return false
  }

  const drawOne = async (shape: VerdictShape): Promise<void> => {
    switch (shape.kind) {
      case "hline":
        await single(
          { time: lastTime, price: shape.price },
          {
            shape: "horizontal_line",
            text: shape.text,
            overrides: {
              linecolor: shape.color,
              linewidth: 1,
              linestyle: shape.solid ? 0 : 2,
              showLabel: true,
              textcolor: shape.color,
              horzLabelsAlign: "right",
              vertLabelsAlign: "bottom",
              fontsize: 11,
            },
          },
          { shape: "horizontal_line", text: shape.text },
        )
        return
      case "point": {
        const time = timeForDate(bars, shape.date)
        if (time === null) {
          skipped += 1
          return
        }
        await single(
          { time, price: shape.price },
          { shape: "text", text: `● ${shape.text}`, overrides: textOverrides(shape.color) },
          { shape: "text", text: `● ${shape.text}` },
        )
        return
      }
      case "tag": {
        const time = timeForDate(bars, shape.date) ?? lastTime
        const tail = readHighs(chart, 20)
        await single(
          { time, price: tail * 1.03 },
          {
            shape: "text",
            text: shape.text,
            overrides: { ...textOverrides(shape.color), fillBackground: true, backgroundColor: "rgba(16,21,28,0.85)" },
          },
          { shape: "text", text: shape.text },
        )
        return
      }
      case "segment": {
        const a = timeForDate(bars, shape.date)
        const b = timeForDate(bars, shape.date2)
        if (a === null || b === null) {
          skipped += 1
          return
        }
        const ok = await multi(
          [
            { time: a, price: shape.price },
            { time: b, price: shape.price2 },
          ],
          {
            shape: "trend_line",
            text: shape.text,
            overrides: { linecolor: shape.color, linewidth: 3, showLabel: true, textcolor: shape.color },
          },
          { shape: "trend_line" },
        )
        if (!ok) failed += 1
        return
      }
      case "zone": {
        const start = shape.date === null ? lastTime : timeForDate(bars, shape.date)
        if (start === null) {
          skipped += 1
          return
        }
        const end =
          shape.date2 === null
            ? Math.max(start, lastTime) + bars.barSeconds * 8
            : (timeForDate(bars, shape.date2) ?? lastTime)
        const ok = await multi(
          [
            { time: start, price: shape.price },
            { time: end, price: shape.price2 },
          ],
          {
            shape: "rectangle",
            text: shape.text,
            overrides: {
              color: shape.color,
              backgroundColor: shape.color,
              fillBackground: true,
              transparency: 86,
              linewidth: 1,
              linestyle: 2,
              extendRight: shape.date2 === null,
              showLabel: true,
              textColor: shape.color,
              horzLabelsAlign: "left",
              vertLabelsAlign: "top",
            },
          },
          { shape: "rectangle" },
        )
        if (!ok) failed += 1
        return
      }
      case "path": {
        const points: Point[] = []
        for (const [date, price] of shape.points) {
          const time = timeForDate(bars, date)
          if (time !== null) points.push({ time, price })
        }
        if (points.length < 2) {
          skipped += 1
          return
        }
        const ok = await multi(points, {
          shape: "path",
          text: shape.text,
          overrides: { lineColor: shape.color, lineWidth: 2, linecolor: shape.color, linewidth: 2 },
        })
        if (ok) return
        // Fallback: one trend line per leg.
        let legs = 0
        for (let i = 1; i < points.length; i += 1) {
          const a = points[i - 1]
          const b = points[i]
          if (a === undefined || b === undefined) continue
          if (await multi([a, b], { shape: "trend_line", overrides: { linecolor: shape.color, linewidth: 2 } })) legs += 1
        }
        if (legs === 0) failed += 1
        return
      }
    }
  }

  for (const shape of plan.shapes) {
    await drawOne(shape)
  }
  return { ids, drawn: ids.length, skipped, failed, firstError }
}

const readHighs = (chart: VerdictChart, count: number): number => {
  let high = 0
  try {
    const bars = chart.getSeries?.().data().bars()
    if (bars === undefined) return 0
    const first = typeof bars.firstIndex === "function" ? bars.firstIndex() : 0
    const end = first + bars.size()
    for (let i = Math.max(first, end - count); i < end; i += 1) {
      const value = bars.valueAt(i)
      const raw = Array.isArray(value) ? value : (value as { value?: unknown[] } | null)?.value
      const h = Array.isArray(raw) ? raw[2] : null
      if (typeof h === "number" && h > high) high = h
    }
  } catch {
    return high
  }
  return high
}

const shapeIdsOnChart = (chart: VerdictChart): Set<string> | null => {
  if (typeof chart.getAllShapes !== "function") return null
  try {
    return new Set(chart.getAllShapes().map((shape) => String(shape.id)))
  } catch {
    return null
  }
}

// Removes only ids from this module's registry, then re-reads the chart to
// confirm none of them is left. Ids that survived stay in the registry so the
// next clear retries them.
export const clearVerdictShapes = async (chart: VerdictChart | null): Promise<VerdictClearResult> => {
  let removed = 0
  for (const id of [...registry]) {
    try {
      await chart?.removeEntity?.(id)
      removed += 1
    } catch {
      // already gone (user cleared drawings, symbol reloaded) — fine
    }
  }
  const onChart = chart === null ? null : shapeIdsOnChart(chart)
  if (onChart === null) {
    registry.clear()
    return { removed, remaining: null }
  }
  for (const id of [...registry]) {
    if (!onChart.has(id)) registry.delete(id)
  }
  return { removed, remaining: registry.size }
}
