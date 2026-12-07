import { describe, expect, test } from "bun:test"

import type { ReplayCommand } from "../src/bridgeProtocol"
import type { ReplayResult } from "../src/replayControl"
import { createVerdictController } from "../src/verdictOverlay"
import type { VerdictPrefs, VerdictView } from "../src/verdictOverlay"
import { sampleDetail } from "./verdictFixture"

const ok = (command: ReplayCommand): ReplayResult => ({
  requestId: "x",
  ok: true,
  error: null,
  state: null,
  rows: [],
  ids: command.op === "verdictDraw" ? ["a", "b"] : [],
  verdict: { drawn: command.op === "verdictDraw" ? 2 : 0, skipped: 0, failed: 0, firstError: null, removed: 0, remaining: 0 },
})

const setup = (enabled: boolean) => {
  const commands: ReplayCommand[] = []
  const fetched: string[] = []
  let saved: VerdictPrefs | null = null
  let last: VerdictView | null = null
  const controller = createVerdictController({
    fetchVerdict: async (key) => {
      fetched.push(key)
      return key === "kr_005930" ? { ok: true, body: sampleDetail() } : { ok: false, error: "not_found", status: 404 }
    },
    sendCommand: async (command) => {
      commands.push(command)
      return ok(command)
    },
    loadPrefs: async () => ({ enabled, sector: "" }),
    savePrefs: async (prefs) => {
      saved = prefs
    },
    render: (view) => {
      last = view
    },
    settle: async () => undefined,
  })
  return { controller, commands, fetched, saved: () => saved, view: () => last as VerdictView | null }
}

describe("verdict controller", () => {
  test("enabled: draws on chart, redraws on symbol change, clears on replay and on toggle off", async () => {
    const t = setup(true)
    await t.controller.start()
    await t.controller.onChart({ symbol: "KRX:005930", resolution: "D", replayActive: false })
    expect(t.commands.map((c) => c.op)).toEqual(["verdictDraw"])
    expect(t.view()?.tag).toContain("판정 2026-12-07")
    // same chart again → nothing
    expect(t.controller.onChart({ symbol: "KRX:005930", resolution: "D", replayActive: false })).toBeNull()
    // symbol without verdict → clear
    await t.controller.onChart({ symbol: "NASDAQ:ZZZZ", resolution: "D", replayActive: false })
    expect(t.commands.map((c) => c.op)).toEqual(["verdictDraw", "verdictClear"])
    expect(t.view()?.status).toBe("판정 없음")
    // back, then interval change → redraw
    await t.controller.onChart({ symbol: "KRX:005930", resolution: "D", replayActive: false })
    await t.controller.onChart({ symbol: "KRX:005930", resolution: "60", replayActive: false })
    expect(t.fetched.filter((k) => k === "kr_005930")).toHaveLength(1) // cached
    // replay → clear
    await t.controller.onChart({ symbol: "KRX:005930", resolution: "60", replayActive: true })
    expect(t.commands.at(-1)?.op).toBe("verdictClear")
    expect(t.view()?.status).toBe("리플레이 중엔 그리지 않음")
    await t.controller.onChart({ symbol: "KRX:005930", resolution: "60", replayActive: false })
    expect(t.commands.at(-1)?.op).toBe("verdictDraw")
    // toggle off → clear, saved
    await t.controller.toggle()
    expect(t.commands.at(-1)?.op).toBe("verdictClear")
    expect(t.saved()).toEqual({ enabled: false, sector: "" })
    expect(t.view()?.enabled).toBe(false)
  })

  test("disabled: never draws until toggled; unsupported market says so", async () => {
    const t = setup(false)
    await t.controller.start()
    await t.controller.onChart({ symbol: "BINANCE:BTCUSDT", resolution: "D", replayActive: false })
    expect(t.commands).toEqual([])
    await t.controller.toggle()
    expect(t.view()?.status).toBe("판정 없음 (지원 안 하는 시장)")
    await t.controller.onChart({ symbol: "KRX:005930", resolution: "D", replayActive: false })
    const draw = t.commands.find((c) => c.op === "verdictDraw")
    expect(draw?.op === "verdictDraw" ? draw.symbol : null).toBe("KRX:005930")
    await t.controller.setSector("wave")
    const lastDraw = t.commands.at(-1)
    expect(lastDraw?.op === "verdictDraw" ? lastDraw.plan.shapes.map((s) => s.kind) : []).toEqual(["path", "tag"])
  })
})
