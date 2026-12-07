// MAIN-world replay control for the practice mode. Only methods measured on the
// MacBook (12/4, TradingView Premium) are used: replayApi().enterReplay,
// selectDate(ms), doStep, toggleAutoplay, changeAutoplayDelay, stopReplay,
// currentDate, isReplayAvailable, isReplayStarted; chart().setSymbol,
// setResolution, createShape, removeEntity, getSeries. Every call is
// feature-checked so a TradingView change surfaces as an error string instead
// of an exception in the page.
import { PAGE_REPLAY_EVENT, PAGE_REPLAY_REQUEST_EVENT } from "./bridgeProtocol"
import { clearVerdictShapes, drawVerdictPlan } from "./pageVerdict"
import type { VerdictChart } from "./pageVerdict"
import type {
  ReplayBarRow,
  ReplayCommand,
  ReplayRequest,
  ReplayResponse,
  ReplayState,
} from "./bridgeProtocol"

type WatchedValue<T> = { readonly value: () => T }
type MaybeWatched<T> = T | WatchedValue<T>

type ReplayApi = {
  readonly isReplayAvailable?: () => MaybeWatched<boolean>
  readonly isReplayStarted: () => MaybeWatched<boolean>
  readonly currentDate: () => MaybeWatched<number | null>
  readonly enterReplay?: () => unknown
  readonly selectDate?: (timeMs: number) => unknown
  readonly doStep?: () => unknown
  readonly toggleAutoplay?: () => unknown
  readonly changeAutoplayDelay?: (delayMs: number) => unknown
  readonly stopReplay?: () => unknown
}

type SeriesBars = {
  readonly size: () => number
  readonly firstIndex?: () => number
  readonly valueAt: (index: number) => unknown
}

type Chart = {
  readonly symbol: () => string
  readonly resolution: () => string
  readonly setSymbol?: (symbol: string, callback?: () => void) => unknown
  readonly setResolution?: (resolution: string, callback?: () => void) => unknown
  readonly getSeries?: () => { readonly data: () => { readonly bars: () => SeriesBars } }
  readonly createShape?: (point: { time: number; price: number }, options: object) => unknown
  readonly removeEntity?: (id: string) => unknown
}

type Api = {
  readonly activeChart: () => Chart
  readonly chart?: (index: number) => Chart
  readonly chartsCount?: () => number
  readonly replayApi: () => Promise<ReplayApi>
  readonly layoutName?: () => string
}

const unwrap = <T>(value: MaybeWatched<T>): T =>
  typeof value === "object" && value !== null && "value" in value
    ? (value as WatchedValue<T>).value()
    : (value as T)

const sleep = (ms: number): Promise<void> =>
  new Promise((resolve) => window.setTimeout(resolve, ms))

const getApi = (): Api => {
  const api = (window as Window & { readonly TradingViewApi?: Api }).TradingViewApi
  if (api === undefined) throw new Error("tradingview_api_unavailable")
  return api
}

const getChart = (api: Api, index: number | null): Chart => {
  if (index === null) return api.activeChart()
  if (typeof api.chart !== "function") throw new Error("chart_index_unsupported")
  return api.chart(index)
}

const toSeconds = (value: number | null): number | null => {
  if (value === null || !Number.isFinite(value)) return null
  return value > 10_000_000_000 ? Math.floor(value / 1000) : Math.floor(value)
}

const rowFrom = (value: unknown): ReplayBarRow | null => {
  const raw = Array.isArray(value)
    ? value
    : typeof value === "object" && value !== null && "value" in value &&
        Array.isArray((value as { value: unknown }).value)
      ? ((value as { value: unknown[] }).value)
      : null
  if (raw === null || raw.length < 5) return null
  const nums = raw.slice(0, 6).map((cell) =>
    typeof cell === "number" && Number.isFinite(cell) ? cell : null,
  )
  const [time, open, high, low, close] = nums
  if (time == null || open == null || high == null || low == null || close == null) return null
  return [time, open, high, low, close, nums[5] ?? null]
}

const seriesRows = (chart: Chart): ReplayBarRow[] => {
  if (typeof chart.getSeries !== "function") return []
  const bars = chart.getSeries().data().bars()
  const first = typeof bars.firstIndex === "function" ? bars.firstIndex() : 0
  const rows: ReplayBarRow[] = []
  for (let index = first; index < first + bars.size(); index += 1) {
    const row = rowFrom(bars.valueAt(index))
    if (row !== null) rows.push(row)
  }
  return rows
}

const lastRow = (chart: Chart): ReplayBarRow | null => {
  if (typeof chart.getSeries !== "function") return null
  const bars = chart.getSeries().data().bars()
  const size = bars.size()
  if (size === 0) return null
  const first = typeof bars.firstIndex === "function" ? bars.firstIndex() : 0
  return rowFrom(bars.valueAt(first + size - 1))
}

const readLayoutName = (api: Api): string | null => {
  try {
    const name = api.layoutName?.()
    if (typeof name === "string" && name.length > 0) return name
  } catch {
    // fall through to the DOM
  }
  const button = document.querySelector<HTMLElement>('[data-name="save-load-menu"]')
  const text = button?.textContent?.trim() ?? ""
  return text.length > 0 ? text.slice(0, 80) : null
}

const readState = async (api: Api, chart: Chart): Promise<ReplayState> => {
  const replay = await api.replayApi()
  let lastBar: ReplayBarRow | null = null
  try {
    lastBar = lastRow(chart)
  } catch {
    lastBar = null
  }
  return {
    symbol: chart.symbol(),
    resolution: chart.resolution(),
    replayAvailable:
      typeof replay.isReplayAvailable === "function" ? unwrap(replay.isReplayAvailable()) : null,
    replayStarted: unwrap(replay.isReplayStarted()),
    currentTimeSec: toSeconds(unwrap(replay.currentDate())),
    lastBar,
    layoutName: readLayoutName(api),
    chartsCount: typeof api.chartsCount === "function" ? api.chartsCount() : 1,
  }
}

const normalizeResolution = (value: string): string => {
  const upper = value.toUpperCase()
  return upper === "1D" ? "D" : upper
}

const sameSymbol = (current: string, wanted: string): boolean => {
  const code = (value: string): string => value.split(":").pop()?.toUpperCase() ?? ""
  return current.toUpperCase() === wanted.toUpperCase() || code(current) === code(wanted)
}

const waitFor = async (predicate: () => boolean, timeoutMs: number): Promise<boolean> => {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      if (predicate()) return true
    } catch {
      // keep waiting while the chart reloads
    }
    await sleep(100)
  }
  return false
}

const setResolution = async (chart: Chart, resolution: string): Promise<void> => {
  if (normalizeResolution(chart.resolution()) === normalizeResolution(resolution)) return
  if (typeof chart.setResolution !== "function") throw new Error("set_resolution_unsupported")
  await chart.setResolution(resolution)
  const ok = await waitFor(
    () => normalizeResolution(chart.resolution()) === normalizeResolution(resolution),
    15_000,
  )
  if (!ok) throw new Error("resolution_change_timeout")
}

const stepOnce = async (api: Api, chart: Chart): Promise<boolean> => {
  const replay = await api.replayApi()
  if (typeof replay.doStep !== "function") throw new Error("do_step_unsupported")
  const before = toSeconds(unwrap(replay.currentDate()))
  const beforeBar = lastRow(chart)?.[0] ?? null
  await replay.doStep()
  return waitFor(() => {
    const now = toSeconds(unwrap(replay.currentDate()))
    const bar = lastRow(chart)?.[0] ?? null
    return now !== before || bar !== beforeBar
  }, 1_500)
}

type CommandResult = {
  rows?: ReplayBarRow[]
  ids?: string[]
  verdict?: NonNullable<ReplayResponse["verdict"]>
}

const runCommand = async (
  api: Api,
  chart: Chart,
  command: ReplayCommand,
): Promise<CommandResult> => {
  switch (command.op) {
    case "state":
      return {}
    case "setup": {
      if (!sameSymbol(chart.symbol(), command.symbol)) {
        if (typeof chart.setSymbol !== "function") throw new Error("set_symbol_unsupported")
        await chart.setSymbol(command.symbol)
        const ok = await waitFor(() => sameSymbol(chart.symbol(), command.symbol), 20_000)
        if (!ok) throw new Error("symbol_change_timeout")
      }
      await setResolution(chart, command.resolution)
      return {}
    }
    case "start": {
      const replay = await api.replayApi()
      if (!unwrap(replay.isReplayStarted())) {
        if (typeof replay.enterReplay !== "function") throw new Error("enter_replay_unsupported")
        await replay.enterReplay()
        await waitFor(() => unwrap(replay.isReplayStarted()), 10_000)
      }
      if (typeof replay.selectDate !== "function") throw new Error("select_date_unsupported")
      await replay.selectDate(command.timeMs)
      const target = Math.floor(command.timeMs / 1000)
      await waitFor(() => {
        const now = toSeconds(unwrap(replay.currentDate()))
        return now !== null && now <= target && now > target - 7 * 86_400
      }, 15_000)
      return {}
    }
    case "resolution":
      await setResolution(chart, command.resolution)
      return {}
    case "step": {
      for (let i = 0; i < Math.max(1, Math.min(command.count, 50)); i += 1) {
        if (!(await stepOnce(api, chart))) break
      }
      return {}
    }
    case "autoplay": {
      const replay = await api.replayApi()
      if (command.delayMs !== null && typeof replay.changeAutoplayDelay === "function") {
        await replay.changeAutoplayDelay(command.delayMs)
      }
      if (typeof replay.toggleAutoplay !== "function") throw new Error("autoplay_unsupported")
      await replay.toggleAutoplay()
      return {}
    }
    case "fastForward": {
      let stalls = 0
      for (let i = 0; i < command.maxSteps; i += 1) {
        const replay = await api.replayApi()
        const now = toSeconds(unwrap(replay.currentDate()))
        const bar = lastRow(chart)?.[0] ?? null
        if ((now !== null && now >= command.untilSec) || (bar !== null && bar >= command.untilSec)) break
        if (await stepOnce(api, chart)) {
          stalls = 0
        } else {
          stalls += 1
          if (stalls >= 5) break
        }
      }
      return {}
    }
    case "readBars":
      return {
        rows: seriesRows(chart).filter(
          (row) => row[0] >= command.fromSec && row[0] <= command.toSec,
        ),
      }
    case "draw": {
      if (typeof chart.createShape !== "function") throw new Error("create_shape_unsupported")
      const time = lastRow(chart)?.[0] ?? Math.floor(Date.now() / 1000)
      const ids: string[] = []
      for (const line of command.lines) {
        const id = await chart.createShape(
          { time, price: line.price },
          {
            shape: "horizontal_line",
            lock: true,
            disableSelection: true,
            disableSave: true,
            disableUndo: true,
            text: line.text,
            overrides: {
              linecolor: line.color,
              linewidth: 1,
              linestyle: 2,
              showLabel: true,
              textcolor: line.color,
              horzLabelsAlign: "right",
            },
          },
        )
        if (typeof id === "string" || typeof id === "number") ids.push(String(id))
      }
      return { ids }
    }
    case "erase":
      for (const id of command.ids) {
        try {
          await chart.removeEntity?.(id)
        } catch {
          // already removed by the user
        }
      }
      return {}
    case "stop": {
      const replay = await api.replayApi()
      await replay.stopReplay?.()
      return {}
    }
    case "verdictClear": {
      const cleared = await clearVerdictShapes(chart as unknown as VerdictChart)
      return { verdict: { drawn: 0, skipped: 0, failed: 0, firstError: null, ...cleared } }
    }
    case "verdictDraw": {
      // Always start from a clean slate: a redraw never stacks on old shapes.
      const cleared = await clearVerdictShapes(chart as unknown as VerdictChart)
      if (!sameSymbol(chart.symbol(), command.symbol)) throw new Error("symbol_changed")
      await waitFor(() => (lastRow(chart) ?? null) !== null, 10_000)
      const drawn = await drawVerdictPlan(chart as unknown as VerdictChart, command.plan)
      return { ids: drawn.ids, verdict: { ...drawn, ...cleared } }
    }
  }
}

const describe = (error: unknown): string =>
  error instanceof Error ? error.message : String(error)

export const handleReplayRequest = async (request: ReplayRequest): Promise<void> => {
  let detail: ReplayResponse
  try {
    const api = getApi()
    const chart = getChart(api, request.chart)
    const result = await runCommand(api, chart, request.command)
    detail = {
      requestId: request.requestId,
      ok: true,
      error: null,
      state: await readState(api, chart),
      rows: result.rows ?? [],
      ids: result.ids ?? [],
      ...(result.verdict === undefined ? {} : { verdict: result.verdict }),
    }
  } catch (error) {
    let state: ReplayState | null = null
    try {
      const api = getApi()
      state = await readState(api, getChart(api, request.chart))
    } catch {
      state = null
    }
    detail = {
      requestId: request.requestId,
      ok: false,
      error: describe(error).slice(0, 300),
      state,
      rows: [],
      ids: [],
    }
  }
  document.dispatchEvent(new CustomEvent<ReplayResponse>(PAGE_REPLAY_EVENT, { detail }))
}

const isReplayRequest = (detail: unknown): detail is ReplayRequest =>
  typeof detail === "object" &&
  detail !== null &&
  "requestId" in detail &&
  typeof detail.requestId === "string" &&
  "command" in detail &&
  typeof detail.command === "object" &&
  detail.command !== null &&
  "op" in detail.command

export const bindReplayRequests = (): void => {
  document.addEventListener(PAGE_REPLAY_REQUEST_EVENT, (event) => {
    if (event instanceof CustomEvent && isReplayRequest(event.detail)) {
      const chart = (event.detail as { chart?: unknown }).chart
      void handleReplayRequest({
        ...event.detail,
        chart: typeof chart === "number" ? chart : null,
      })
    }
  })
}
