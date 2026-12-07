// Chart-agent verdict → TradingView drawing plan. Pure functions only: the
// content script builds the plan, the MAIN world (pageVerdict.ts) maps the
// plan's dates onto the chart's bars and creates the shapes.
//
// Source of the meaning: trading-ta-knowledge web/verdicts_next.html
// buildChart() / V_EVID draw() — evidence marks (point · hline · zone ·
// segment · path) with tone colors, evidence numbers on the first mark of each
// evidence, and stockLevels() price lines (진입 기준 · 손절). Moving-average
// lines and candle-pattern triangles are left out on purpose: TradingView has
// its own indicators, and candles are "표시 전용, 우위 검증 안 됨".
import { z } from "zod"

export const VERDICT_BASE_URL = "http://100.115.233.17:8767"
export const VERDICT_KEY_PATTERN = /^(kr|us)_[A-Za-z0-9-]{1,16}$/u

export type VerdictMarket = "kr" | "us"

export type VerdictKey = {
  readonly key: string
  readonly market: VerdictMarket
}

const KR_EXCHANGES = new Set(["KRX", "KOSPI", "KOSDAQ", "KRX_DLY"])
const US_EXCHANGES = new Set([
  "NASDAQ",
  "NYSE",
  "AMEX",
  "NYSEARCA",
  "NYSEAMERICAN",
  "ARCA",
  "BATS",
  "CBOE",
  "CBOEUS",
  "OTC",
  "NYSEMKT",
  "NASDAQ_DLY",
  "NYSE_DLY",
])

// TradingView symbol → verdict file key. Rules from trading-ta-knowledge:
// kr id = 6-char KRX code (005930, 0007C0); us id = Yahoo ticker where class
// shares use "-" (TradingView BRK.B → us_BRK-B, theme_watchlist.stock_id +
// build_themes BRK/A → BRK-A).
export const verdictKeyFromSymbol = (raw: string): VerdictKey | null => {
  const value = raw.trim().toUpperCase()
  if (value.length === 0) return null
  const parts = value.split(":")
  const exchange = parts.length > 1 ? (parts[0] ?? "") : ""
  const ticker = parts[parts.length - 1] ?? ""
  if (ticker.length === 0 || ticker.length > 16) return null
  const krCode = /^[0-9][0-9A-Z]{5}$/u.test(ticker)
  if (KR_EXCHANGES.has(exchange) || (exchange === "" && krCode)) {
    return krCode ? { key: `kr_${ticker}`, market: "kr" } : null
  }
  if (exchange !== "" && !US_EXCHANGES.has(exchange)) return null
  const us = ticker.replace(/[./]/gu, "-")
  if (!/^[A-Z][A-Z0-9-]{0,11}$/u.test(us)) return null
  return { key: `us_${us}`, market: "us" }
}

// ── verdict detail (only the fields the drawing uses; everything else passes) ──
const markSchema = z
  .object({
    kind: z.string(),
    t: z.string().nullable().optional(),
    price: z.number().nullable().optional(),
    t2: z.string().nullable().optional(),
    price2: z.number().nullable().optional(),
    points: z.array(z.tuple([z.string(), z.number()])).nullable().optional(),
    text: z.string().nullable().optional(),
    pane: z.string().nullable().optional(),
    tone: z.string().nullable().optional(),
  })
  .passthrough()

const evidenceSchema = z
  .object({
    n: z.number(),
    marks: z.array(markSchema).nullable().optional(),
  })
  .passthrough()

const sectorVerdictSchema = z
  .object({
    as_of: z.string().nullable().optional(),
    direction: z.string().nullable().optional(),
    abstained: z.boolean().nullable().optional(),
    evidence: z.array(evidenceSchema).nullable().optional(),
    payload: z.record(z.unknown()).nullable().optional(),
  })
  .passthrough()

export const verdictDetailSchema = z
  .object({
    row: z
      .object({
        id: z.string(),
        mk: z.string(),
        name: z.string().nullable().optional(),
        bar: z.string().nullable().optional(),
        summary: z.string().nullable().optional(),
        status: z.string().nullable().optional(),
        reason: z.string().nullable().optional(),
      })
      .passthrough(),
    verdicts: z.record(sectorVerdictSchema.nullable()).nullable().optional(),
    combined: z
      .object({
        score: z.number().nullable().optional(),
        direction: z.string().nullable().optional(),
        scored_sectors: z.array(z.string()).nullable().optional(),
        conflict: z.boolean().nullable().optional(),
      })
      .passthrough()
      .nullable()
      .optional(),
    proposal: z
      .object({
        sizing: z
          .object({ entry: z.number().nullable().optional(), stop: z.number().nullable().optional() })
          .passthrough()
          .nullable()
          .optional(),
      })
      .passthrough()
      .nullable()
      .optional(),
  })
  .passthrough()

export type VerdictDetail = z.infer<typeof verdictDetailSchema>

// ── plan ──
export type VerdictShape =
  | { readonly kind: "hline"; readonly price: number; readonly text: string; readonly color: string; readonly solid: boolean }
  | { readonly kind: "point"; readonly date: string; readonly price: number; readonly text: string; readonly color: string }
  | {
      readonly kind: "segment"
      readonly date: string
      readonly price: number
      readonly date2: string
      readonly price2: number
      readonly text: string
      readonly color: string
    }
  | {
      readonly kind: "zone"
      readonly date: string | null
      readonly date2: string | null
      readonly price: number
      readonly price2: number
      readonly text: string
      readonly color: string
    }
  | {
      readonly kind: "path"
      readonly points: ReadonlyArray<readonly [string, number]>
      readonly text: string
      readonly color: string
    }
  | { readonly kind: "tag"; readonly date: string; readonly text: string; readonly color: string }

export type VerdictPlan = {
  readonly key: string
  readonly market: VerdictMarket
  readonly asOf: string
  readonly tag: string
  readonly summary: string
  // set when the chart agent could not compute this symbol (row.status "fail")
  readonly failure: string | null
  readonly sectors: readonly string[]
  readonly shapes: readonly VerdictShape[]
}

// Same palette as verdicts_next.html :root (TONE map → CSS variables).
export const TONE_COLORS: Readonly<Record<string, string>> = {
  entry: "#e6edf3",
  up: "#5fe0c8",
  down: "#f0a35e",
  invalid: "#e3b341",
  warn: "#e3b341",
  info: "#8ab4ff",
}

export const SECTOR_ORDER = ["trend", "sr", "wave", "rs_theme", "gc", "obv", "proposal", "bear"] as const

export const SECTOR_NAMES: Readonly<Record<string, string>> = {
  trend: "추세",
  sr: "지지·저항",
  wave: "파동",
  rs_theme: "상대강도",
  gc: "GC",
  obv: "OBV·MACD",
  proposal: "제안",
  bear: "반대 논리",
}

const DIRECTION_NAMES: Readonly<Record<string, string>> = {
  bullish: "상승",
  bearish: "하락",
  neutral: "중립",
}

const CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"

export const evidenceBadge = (sector: string, n: number): string => {
  const name = SECTOR_NAMES[sector] ?? sector
  const num = n >= 1 && n <= 20 ? (CIRCLED[n - 1] ?? String(n)) : String(n)
  return `${name}${num}`
}

const colorOf = (tone: string | null | undefined): string =>
  TONE_COLORS[tone ?? ""] ?? TONE_COLORS["info"] ?? "#8ab4ff"

const day = (value: string | null | undefined): string | null =>
  typeof value === "string" && /^\d{4}-\d{2}-\d{2}/u.test(value) ? value.slice(0, 10) : null

const finite = (value: number | null | undefined): value is number =>
  typeof value === "number" && Number.isFinite(value) && value > 0

const formatPrice = (price: number, market: VerdictMarket): string =>
  market === "kr"
    ? Math.round(price).toLocaleString("en-US")
    : price.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })

const orderedSectors = (verdicts: Record<string, unknown>): string[] => {
  const known = SECTOR_ORDER.filter((key) => key in verdicts)
  const rest = Object.keys(verdicts).filter((key) => !(SECTOR_ORDER as readonly string[]).includes(key)).sort()
  return [...known, ...rest]
}

export const verdictAsOf = (detail: VerdictDetail): string => {
  const dates = Object.values(detail.verdicts ?? {})
    .map((verdict) => day(verdict?.as_of))
    .filter((value): value is string => value !== null)
    .sort()
  return dates[dates.length - 1] ?? day(detail.row.bar) ?? ""
}

export const combinedLabel = (detail: VerdictDetail): string => {
  const combined = detail.combined
  if (combined === null || combined === undefined) return "합친 판정 없음"
  const direction = DIRECTION_NAMES[combined.direction ?? ""] ?? combined.direction ?? "-"
  const score = typeof combined.score === "number" ? ` ${combined.score >= 0 ? "+" : ""}${combined.score.toFixed(2)}` : ""
  const sectors = (combined.scored_sectors ?? []).map((key) => SECTOR_NAMES[key] ?? key).join("·")
  const conflict = combined.conflict === true ? " · 충돌" : ""
  return `합친 판정 ${direction}${score}${sectors.length > 0 ? ` (${sectors})` : ""}${conflict}`
}

const SAME_PRICE = 0.0005

export type PlanOptions = {
  // null or empty = every sector.
  readonly sectors?: readonly string[] | null
}

export const buildVerdictPlan = (
  detail: VerdictDetail,
  key: VerdictKey,
  options: PlanOptions = {},
): VerdictPlan => {
  const verdicts = detail.verdicts ?? {}
  const allSectors = orderedSectors(verdicts)
  const wanted = options.sectors && options.sectors.length > 0 ? new Set(options.sectors) : null
  const market = key.market
  const shapes: VerdictShape[] = []
  const hlines: Array<{ price: number; texts: string[]; color: string; solid: boolean }> = []
  const addHline = (price: number, text: string, color: string, solid: boolean): void => {
    const same = hlines.find((line) => Math.abs(line.price / price - 1) < SAME_PRICE)
    if (same !== undefined) {
      if (!same.texts.includes(text)) same.texts.push(text)
      return
    }
    hlines.push({ price, texts: [text], color, solid })
  }

  for (const sector of allSectors) {
    if (wanted !== null && !wanted.has(sector)) continue
    const verdict = verdicts[sector]
    for (const evidence of verdict?.evidence ?? []) {
      let badged = false
      const label = (text: string | null | undefined): string => {
        const body = (text ?? "").trim()
        if (badged) return body
        badged = true
        const badge = evidenceBadge(sector, evidence.n)
        return body.length > 0 ? `${badge} ${body}` : badge
      }
      for (const mark of evidence.marks ?? []) {
        if (mark.pane !== undefined && mark.pane !== null && mark.pane !== "price") continue
        const color = colorOf(mark.tone)
        const t = day(mark.t)
        const t2 = day(mark.t2)
        switch (mark.kind) {
          case "hline":
            if (finite(mark.price)) addHline(mark.price, label(mark.text), color, false)
            break
          case "point":
            if (t !== null && finite(mark.price)) {
              shapes.push({ kind: "point", date: t, price: mark.price, text: label(mark.text), color })
            }
            break
          case "segment":
            if (t !== null && t2 !== null && finite(mark.price) && finite(mark.price2)) {
              shapes.push({
                kind: "segment",
                date: t,
                price: mark.price,
                date2: t2,
                price2: mark.price2,
                text: label(mark.text),
                color,
              })
            }
            break
          case "zone":
            if (finite(mark.price) && finite(mark.price2)) {
              shapes.push({
                kind: "zone",
                date: t,
                date2: t2,
                price: mark.price,
                price2: mark.price2,
                text: label(mark.text),
                color,
              })
            }
            break
          case "path": {
            const points = (mark.points ?? [])
              .map((point) => [day(point[0]), point[1]] as const)
              .filter((point): point is readonly [string, number] => point[0] !== null && finite(point[1]))
            if (points.length >= 2) shapes.push({ kind: "path", points, text: label(mark.text), color })
            break
          }
          default:
            break
        }
      }
    }
  }

  // stockLevels(): proposal entry/stop, else the trend rule's stop when the
  // trend verdict is bullish. Shown whenever the proposal/trend layer is on.
  const levelsOn = wanted === null || wanted.has("proposal") || wanted.has("trend")
  const sizing = detail.proposal?.sizing
  if (levelsOn && sizing !== null && sizing !== undefined && finite(sizing.entry) && finite(sizing.stop)) {
    addHline(sizing.entry, `진입 ${formatPrice(sizing.entry, market)}`, colorOf("entry"), true)
    addHline(sizing.stop, `손절 ${formatPrice(sizing.stop, market)}`, colorOf("down"), true)
  } else if (levelsOn) {
    const trend = verdicts["trend"]
    const stop = trend?.payload?.["stop"]
    if (trend !== null && trend !== undefined && trend.abstained !== true && trend.direction === "bullish" && typeof stop === "number" && finite(stop)) {
      addHline(stop, `손절(추세 규칙) ${formatPrice(stop, market)}`, colorOf("down"), true)
    }
  }

  const lines: VerdictShape[] = hlines.map((line) => ({
    kind: "hline",
    price: line.price,
    text: line.texts.join(" / ").slice(0, 120),
    color: line.color,
    solid: line.solid,
  }))
  const asOf = verdictAsOf(detail)
  const tag = `판정 ${asOf || "?"} · ${combinedLabel(detail)}`
  const all = [...lines, ...shapes]
  if (asOf.length > 0) all.push({ kind: "tag", date: asOf, text: tag, color: colorOf("info") })
  return {
    key: key.key,
    market,
    asOf,
    tag,
    summary: (detail.row.summary ?? "").slice(0, 200),
    failure: detail.row.status === "fail" ? (detail.row.reason ?? "계산 실패").slice(0, 120) : null,
    sectors: allSectors,
    shapes: all,
  }
}
