import { describe, expect, test } from "bun:test"
import { existsSync, readdirSync, readFileSync } from "node:fs"

import { buildVerdictPlan, verdictDetailSchema, verdictKeyFromSymbol } from "../src/verdictPlan"
import { sampleDetail } from "./verdictFixture"

describe("verdictKeyFromSymbol", () => {
  test("maps TradingView symbols to trading-ta-knowledge file keys", () => {
    expect(verdictKeyFromSymbol("KRX:005930")).toEqual({ key: "kr_005930", market: "kr" })
    expect(verdictKeyFromSymbol("005930")).toEqual({ key: "kr_005930", market: "kr" })
    expect(verdictKeyFromSymbol("KRX:0007C0")).toEqual({ key: "kr_0007C0", market: "kr" })
    expect(verdictKeyFromSymbol("NASDAQ:AAPL")).toEqual({ key: "us_AAPL", market: "us" })
    expect(verdictKeyFromSymbol("NYSE:BRK.B")).toEqual({ key: "us_BRK-B", market: "us" })
    expect(verdictKeyFromSymbol("AAPL")).toEqual({ key: "us_AAPL", market: "us" })
    expect(verdictKeyFromSymbol("BINANCE:BTCUSDT")).toBeNull()
    expect(verdictKeyFromSymbol("KRX:KOSPI")).toBeNull()
    expect(verdictKeyFromSymbol("")).toBeNull()
  })
})

describe("buildVerdictPlan", () => {
  test("turns evidence marks into numbered shapes, merges equal price lines, adds the as_of tag", () => {
    const plan = buildVerdictPlan(sampleDetail(), { key: "kr_005930", market: "kr" })
    expect(plan.asOf).toBe("2026-12-07")
    expect(plan.tag).toBe("판정 2026-12-07 · 합친 판정 중립 +0.00 (추세·상대강도)")
    expect(plan.sectors).toEqual(["trend", "sr", "wave"])
    const kinds = plan.shapes.map((shape) => shape.kind)
    // 236,170 and 236,200 are within 0.05% → one line; rsi-pane point dropped
    expect(kinds.filter((kind) => kind === "hline")).toHaveLength(1)
    expect(kinds).toContain("zone")
    expect(kinds).toContain("path")
    expect(kinds[kinds.length - 1]).toBe("tag")
    const texts = plan.shapes.map((shape) => shape.text)
    expect(texts).toContain("추세① 데드크로스")
    expect(texts).toContain("추세② SMA100 236,170 / 지지·저항① 저항 236,200")
    expect(texts).toContain("기울기") // second mark of 추세② carries no badge
    expect(texts).toContain("파동③ 꼭지점")
    expect(texts.some((text) => text.includes("보조창"))).toBe(false)
  })

  test("sector filter keeps only that sector", () => {
    const plan = buildVerdictPlan(sampleDetail(), { key: "kr_005930", market: "kr" }, { sectors: ["wave"] })
    expect(plan.shapes.map((shape) => shape.kind)).toEqual(["path", "tag"])
  })

  test("proposal sizing adds 진입/손절 lines", () => {
    const detail = verdictDetailSchema.parse({ ...sampleDetail(), proposal: { sizing: { entry: 177.57, stop: 170.1 } } })
    const plan = buildVerdictPlan(detail, { key: "us_PLTR", market: "us" }, { sectors: ["proposal"] })
    expect(plan.shapes.map((shape) => shape.text)).toEqual(["진입 177.57", "손절 170.10", plan.tag])
  })

  const live = `${process.env.HOME}/trading-ta-knowledge/web/verdictsdata/stocks`
  test.skipIf(!existsSync(live))("every published verdict file parses and plans", () => {
    const files = readdirSync(live).filter((name) => name.endsWith(".json"))
    expect(files.length).toBeGreaterThan(100)
    let maxShapes = 0
    for (const name of files) {
      const raw: unknown = JSON.parse(readFileSync(`${live}/${name}`, "utf8"))
      const parsed = verdictDetailSchema.safeParse(raw)
      expect(parsed.success).toBe(true)
      if (!parsed.success) continue
      const market = name.startsWith("kr_") ? "kr" : "us"
      const plan = buildVerdictPlan(parsed.data, { key: name.slice(0, -5), market })
      if (plan.failure === null) expect(plan.asOf).toMatch(/^\d{4}-\d{2}-\d{2}$/u)
      maxShapes = Math.max(maxShapes, plan.shapes.length)
    }
    expect(maxShapes).toBeLessThan(200) // fits the bridge's 400-id response cap
  })
})
