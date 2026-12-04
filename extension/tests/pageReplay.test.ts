import { describe, expect, test } from "bun:test"

import { PAGE_REPLAY_EVENT } from "../src/bridgeProtocol"
import type { ReplayCommand, ReplayResponse } from "../src/bridgeProtocol"
import { handleReplayRequest } from "../src/pageReplay"

const T0 = 1_722_816_000 // 09:00 KST

// Fake TradingView: previous-day bar, then 30 one-minute bars of the session.
const makeFake = () => {
  const times = [T0 - 17 * 3600 - 60, ...Array.from({ length: 30 }, (_, i) => T0 + i * 60)]
  const state = { symbol: "NASDAQ:AAPL", resolution: "D", started: false, index: times.length - 1, shapes: 0 }
  const row = (i: number) => [times[i], 100 + i, 101 + i, 99 + i, 100.5 + i, 10]
  const chart = {
    symbol: () => state.symbol,
    resolution: () => state.resolution,
    setSymbol: (symbol: string) => {
      state.symbol = symbol
    },
    setResolution: (resolution: string) => {
      state.resolution = resolution
    },
    getSeries: () => ({
      data: () => ({
        bars: () => ({
          size: () => state.index + 1,
          firstIndex: () => 0,
          valueAt: (i: number) => row(i),
        }),
      }),
    }),
    createShape: () => `shape-${(state.shapes += 1)}`,
    removeEntity: () => undefined,
  }
  const replay = {
    isReplayAvailable: () => true,
    isReplayStarted: () => ({ value: () => state.started }),
    currentDate: () => ({ value: () => (times[state.index] ?? 0) }),
    enterReplay: () => {
      state.started = true
    },
    selectDate: (ms: number) => {
      const target = ms / 1000
      let found = 0
      times.forEach((time, i) => {
        if (time < target) found = i
      })
      state.index = found
    },
    doStep: () => {
      state.index = Math.min(state.index + 1, times.length - 1)
    },
    stopReplay: () => {
      state.started = false
      state.index = times.length - 1
    },
  }
  const api = {
    activeChart: () => chart,
    chartsCount: () => 1,
    replayApi: async () => replay,
    layoutName: () => "연습",
  }
  return { api, state }
}

const install = (api: unknown): EventTarget => {
  const target = new EventTarget()
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: Object.assign(target, { querySelector: () => null }),
  })
  Object.defineProperty(globalThis, "window", {
    configurable: true,
    value: { TradingViewApi: api, setTimeout, clearTimeout },
  })
  return target
}

const run = async (events: EventTarget, command: ReplayCommand): Promise<ReplayResponse> => {
  const requestId = crypto.randomUUID()
  const response = new Promise<ReplayResponse>((resolve) => {
    events.addEventListener(PAGE_REPLAY_EVENT, (event) => {
      const detail = (event as CustomEvent<ReplayResponse>).detail
      if (detail.requestId === requestId) resolve(detail)
    })
  })
  await handleReplayRequest({ requestId, chart: null, command })
  return response
}

describe("page replay bridge", () => {
  test("sets up the symbol, starts replay at the open and steps bar by bar", async () => {
    const { api, state } = makeFake()
    const events = install(api)

    const setup = await run(events, { op: "setup", symbol: "KRX:005930", resolution: "D" })
    expect(setup.ok).toBe(true)
    expect(state.symbol).toBe("KRX:005930")

    const started = await run(events, { op: "start", timeMs: T0 * 1000 })
    expect(started.ok).toBe(true)
    expect(started.state?.replayStarted).toBe(true)
    expect(started.state?.currentTimeSec).toBe(T0 - 17 * 3600 - 60)
    expect(started.state?.layoutName).toBe("연습")

    const stepped = await run(events, { op: "step", count: 2 })
    expect(stepped.state?.currentTimeSec).toBe(T0 + 60)
    expect(stepped.state?.lastBar?.[0]).toBe(T0 + 60)

    const forwarded = await run(events, { op: "fastForward", untilSec: T0 + 29 * 60, maxSteps: 100 })
    expect(forwarded.state?.currentTimeSec).toBe(T0 + 29 * 60)

    const read = await run(events, { op: "readBars", fromSec: T0, toSec: T0 + 3600 })
    expect(read.rows).toHaveLength(30)
    expect(read.rows[0]?.[0]).toBe(T0)

    const drawn = await run(events, {
      op: "draw",
      lines: [{ price: 100, color: "#fff", text: "진입" }],
    })
    expect(drawn.ids).toEqual(["shape-1"])
  })

  test("reports a missing API as an error instead of throwing", async () => {
    const events = install(undefined)
    const response = await run(events, { op: "state" })
    expect(response.ok).toBe(false)
    expect(response.error).toBe("tradingview_api_unavailable")
  })
})
