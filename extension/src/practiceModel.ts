// Pure logic and schemas for the replay trading practice tab v2 (unit-tested).
// The server is the only fill engine; this module only validates input,
// detects replay-time anomalies and formats what the server returns.
import { z } from "zod"

export const PRESET_TAGS = [
  "지지 반등",
  "저항 돌파",
  "저항 반락",
  "추세 추종",
  "역추세",
  "거래량 급증",
  "VWAP",
  "이평 지지",
  "갭 메우기",
  "패턴",
  "감",
] as const

export const FRACTIONS = [0.25, 0.5, 1] as const

const sideSchema = z.enum(["long", "short", "watch"])
const levelSchema = z.object({ price: z.number(), weight: z.number() })
const windowSchema = z.object({ day: z.string(), open_utc: z.string(), close_utc: z.string() })

const styleSchema = z.enum(["scalp", "swing"])

// Extension v3 understands the swing flow (server gates swing on it).
export const CLIENT_VERSION = 3

export const presetSchema = z.object({
  style: styleSchema,
  label: z.string(),
  enabled: z.boolean(),
  decision_resolutions: z.array(z.string()),
  context_resolutions: z.array(z.string()),
  scoring_resolution: z.string(),
  horizons: z.array(z.number()),
  default_horizon: z.number(),
  note: z.string(),
  trend_exits: z.array(z.string()).optional(),
  trend_cap_days: z.number().nullable().optional(),
})
export const presetsSchema = z.array(presetSchema)
export type Preset = z.infer<typeof presetSchema>

const stopChoiceSchema = z.object({
  key: z.enum(["box", "pct8", "atr1", "atr2", "none"]),
  label: z.string(),
  ratio: z.number().nullable(),
})
export type StopChoice = z.infer<typeof stopChoiceSchema>

const setupInfoSchema = z.object({
  setup: z.enum(["breakout", "pullback", "rsi2"]),
  label: z.string(),
  conditions: z.array(z.string()),
  backtest: z.string(),
  no_edge: z.boolean(),
  default_horizon: z.number(),
  recommend_trend_exit: z.boolean(),
  reference_rule: z.string(),
  stops: z.array(stopChoiceSchema).min(1),
  stop_note: z.string(),
  atr_ratio: z.number(),
  decision_resolutions: z.array(z.string()),
})
export type SetupInfo = z.infer<typeof setupInfoSchema>

const problemSchema = z.object({
  problem_id: z.string(),
  market: z.enum(["kr", "us"]),
  kind: z.enum(["stock", "etf"]),
  style: styleSchema,
  tv_symbol: z.string(),
  name: z.string(),
  day: z.string(),
  windows: z.array(windowSchema).min(1),
  replay_start_ms: z.number(),
  setup: setupInfoSchema.nullable().optional(),
})

const planSchema = z.object({
  trend: z.enum(["up", "down", "range"]),
  today: z.enum(["up", "down", "range"]),
  alignment: z.enum(["aligned", "counter", "na"]),
  side: sideSchema,
  entries: z.array(levelSchema),
  stop: z.number().nullable(),
  targets: z.array(levelSchema),
  style: styleSchema,
  horizon_days: z.number(),
  decision_resolution: z.string(),
  context_resolution: z.string(),
  exit_rule: z.enum(["fixed", "ma20", "ma10"]).optional(),
  scoring_resolution: z.string().nullable().optional(),
  risk_unit: z.number().nullable().optional(),
  no_stop: z.boolean().optional(),
  tags: z.array(z.string()),
  scenario: z.string(),
})

const fillSchema = z.object({
  time_s: z.number(),
  price: z.number(),
  units: z.number(),
  source: z.enum(["plan_entry", "target", "stop", "manual", "hold_end", "rule_exit"]),
  order_id: z.string().nullable(),
  gap: z.boolean(),
})

const pendingSchema = z.object({
  order_id: z.string(),
  kind: z.enum(["entry", "target"]),
  price: z.number(),
  units: z.number(),
  weight: z.number(),
})

const liveSchema = z.object({
  bar_count: z.number(),
  last_bar_time_s: z.number().nullable(),
  last_close: z.number().nullable(),
  position_units: z.number(),
  average_price: z.number().nullable(),
  stop: z.number().nullable(),
  pending: z.array(pendingSchema),
  fills: z.array(fillSchema),
  stop_moves: z.array(z.object({ time_s: z.number(), old: z.number().nullable(), new: z.number(), change: z.string() })),
  r_unit: z.number().nullable(),
  realized_r: z.number().nullable(),
  unrealized_r: z.number().nullable(),
  hold_end_s: z.number(),
  hold_ended: z.boolean(),
})

const directionSchema = z.object({
  predicted: z.enum(["up", "down", "range"]),
  actual_move_atr: z.number().nullable(),
  correct: z.boolean().nullable(),
})

const scoreSchema = z.object({
  scored_resolution: z.string(),
  bar_count: z.number(),
  sessions_covered: z.number(),
  big_picture: z.object({
    trend: z.string(),
    today: z.string(),
    alignment: z.enum(["aligned", "counter", "na"]),
    atr_price: z.number(),
    d0: directionSchema,
    followups: z.array(directionSchema),
    conclusion_days: z.number(),
    conclusion_held: z.boolean().nullable(),
  }),
  plan_side: sideSchema,
  execution: z.object({
    actual_r: z.number().nullable(),
    plan_r: z.number().nullable(),
    diff_r: z.number().nullable(),
    off_plan_fills: z.number(),
    stop_widened: z.number(),
    stop_tightened: z.number(),
    cancels: z.number(),
    hold_sessions: z.number(),
    overnight: z.boolean(),
    adherent: z.boolean(),
    traded: z.boolean(),
  }),
  split: z
    .object({
      entry_fills: z.number(),
      average_entry: z.number(),
      first_entry: z.number(),
      last_entry: z.number(),
      location: z.number().nullable(),
      improvement_vs_first_r: z.number().nullable(),
      improvement_vs_last_r: z.number().nullable(),
    })
    .nullable(),
  entry_levels: z.array(
    z.object({
      price: z.number(),
      role: z.enum(["support", "resistance"]),
      outcome: z.enum(["untouched", "held", "broken", "touched_unresolved"]),
    }),
  ),
  luck: z
    .object({
      samples: z.number(),
      plan_percentile: z.number().nullable(),
      actual_percentile: z.number().nullable(),
      random_mean_r: z.number().nullable(),
    })
    .nullable(),
  live: liveSchema,
  day_type: z.string(),
  reference: z
    .object({
      setup: z.string(),
      rule: z.string(),
      entry_price: z.number().nullable(),
      exit_price: z.number().nullable(),
      exit_time_s: z.number().nullable(),
      exit_reason: z.string().nullable(),
      r: z.number().nullable(),
      r_unit: z.number().nullable(),
      user_r_in_rule_units: z.number().nullable(),
      diff_r: z.number().nullable(),
      resolved: z.boolean(),
    })
    .nullable()
    .optional(),
  warnings: z.array(z.string()),
})

export const sessionViewSchema = z.object({
  schema_version: z.string(),
  session_id: z.string(),
  evidence_origin: z.string(),
  phase: z.enum(["issued", "trading", "finished"]),
  style: styleSchema,
  preset: presetSchema,
  problem: problemSchema,
  finish_until_s: z.number().nullable().optional(),
  plan: planSchema.nullable(),
  intents: z.array(z.object({ seq: z.number(), kind: z.string(), bar_time_s: z.number() })),
  live: liveSchema.nullable(),
  integrity: z.array(z.object({ code: z.string(), source: z.string(), detail: z.string() })),
  skipped: z.boolean(),
  score: scoreSchema.nullable(),
  day_type: z.string().nullable(),
})

export const bankSummarySchema = z.object({
  available: z.boolean(),
  total: z.number(),
  by_market: z.record(z.number()),
  played: z.number(),
  by_setup: z.record(z.number()).optional(),
})

export type SessionView = z.infer<typeof sessionViewSchema>
export type LiveView = z.infer<typeof liveSchema>
export type PlanView = z.infer<typeof planSchema>

// ── session windows ─────────────────────────────────────────────────────
export const windowBounds = (session: SessionView): { open: number; close: number }[] =>
  session.problem.windows.map((window) => ({
    open: Math.floor(Date.parse(window.open_utc) / 1000),
    close: Math.floor(Date.parse(window.close_utc) / 1000),
  }))

export const isSwing = (session: SessionView): boolean => session.style === "swing"

// Close of the last session the plan may hold. Scalp: D(horizon_days - 1).
// Swing: D(horizon_days) — D0 is the setup day already on screen.
export const holdEndSec = (session: SessionView): number => {
  const bounds = windowBounds(session)
  const horizon = session.plan?.horizon_days ?? bounds.length
  if (isSwing(session)) return bounds[Math.max(1, Math.min(horizon, bounds.length - 1))]?.close ?? 0
  return bounds[Math.max(1, Math.min(horizon, bounds.length)) - 1]?.close ?? 0
}

// Bars the server scores on ("1" scalp, "D"/"60" swing).
export const scoringResolutionOf = (session: SessionView): string =>
  session.plan?.scoring_resolution ?? session.preset.scoring_resolution

// Daily bars may be stamped before the session open (00:00 UTC); read from a
// day earlier so the D0 bar is included. The server re-stamps them.
export const readFromSec = (session: SessionView, resolution: string): number => {
  const open = windowBounds(session)[0]?.open ?? 0
  return resolutionSeconds(resolution) >= 86_400 ? open - 86_400 : open
}

export const stopPrice = (choice: StopChoice | undefined, d0Close: number | null): number | null =>
  choice === undefined || choice.ratio === null || d0Close === null ? null : roundPrice(choice.ratio * d0Close)

export const roundPrice = (value: number): number => {
  const digits = value >= 1000 ? 0 : value >= 10 ? 2 : 4
  const factor = 10 ** digits
  return Math.round(value * factor) / factor
}

export const parseNeedMore = (message: string): number | null => {
  const match = /^need_more_bars:(\d+)$/u.exec(message)
  return match === null ? null : Number(match[1])
}

export const resolutionLabel = (resolution: string): string => {
  const value = resolution.toUpperCase()
  if (value === "D" || value === "1D") return "일봉"
  if (value === "W" || value === "1W") return "주봉"
  const minutes = Number(value)
  if (!Number.isFinite(minutes)) return resolution
  return minutes >= 60 && minutes % 60 === 0 ? `${minutes / 60}시간` : `${minutes}분`
}

export const sameResolution = (a: string, b: string): boolean => {
  const norm = (v: string): string => (v.trim().toUpperCase() === "1D" ? "D" : v.trim().toUpperCase())
  return norm(a) === norm(b)
}

export const sessionIndexAt = (session: SessionView, timeSec: number): number | null => {
  const index = windowBounds(session).findIndex((w) => w.open <= timeSec && timeSec <= w.close)
  return index < 0 ? null : index
}

export const nextOpenAfter = (session: SessionView, timeSec: number): number | null =>
  windowBounds(session).find((w) => w.open > timeSec)?.open ?? null

export const currentCloseFor = (session: SessionView, timeSec: number): number | null =>
  windowBounds(session).find((w) => w.open <= timeSec && timeSec <= w.close)?.close ?? null

// ── integrity ───────────────────────────────────────────────────────────
export type IntegrityCode =
  | "time_jump_forward"
  | "time_went_backwards"
  | "advanced_before_lock"
  | "symbol_changed"
  | "replay_stopped"

// doStep / autoplay reveal one bar at a time; at the fastest autoplay (10x,
// 100 ms, measured 12/4) a 400 ms poll sees ~4 bars. 15 bars of the chart's
// resolution is far above that.
export const MAX_STEP_BARS = 15
export const LOCK_GRACE_SEC = 60

export const resolutionSeconds = (resolution: string): number => {
  const value = resolution.trim().toUpperCase()
  if (/^\d+$/u.test(value)) return Number(value) * 60
  const match = value.match(/^(\d*)([SDWM])$/u)
  if (match === null) return 60
  const amount = match[1] ? Number(match[1]) : 1
  switch (match[2]) {
    case "S":
      return amount
    case "D":
      return amount * 86_400
    case "W":
      return amount * 7 * 86_400
    default:
      return amount * 31 * 86_400
  }
}

export type TimeCheckContext = {
  readonly phase: "issued" | "trading"
  readonly opens: readonly number[]
  readonly resolution: string
  readonly suspended: boolean
  // Window whose open the plan must be locked before (swing: D1).
  readonly lockWindow?: number
}

export const evaluateTimeChange = (
  previous: number | null,
  next: number | null,
  context: TimeCheckContext,
): IntegrityCode | null => {
  if (context.suspended || next === null) return null
  const lockOpen = context.opens[context.lockWindow ?? 0] ?? 0
  if (context.phase === "issued") {
    return next > lockOpen + LOCK_GRACE_SEC ? "advanced_before_lock" : null
  }
  if (previous === null || next === previous) return null
  if (next < previous) return "time_went_backwards"
  const allowance = MAX_STEP_BARS * Math.max(60, resolutionSeconds(context.resolution))
  if (next - previous <= allowance) return null
  // stepping over the overnight gap into the next session's first bars
  if (context.opens.some((open) => previous < open && open <= next && next <= open + allowance)) return null
  return "time_jump_forward"
}

export const symbolMatches = (chartSymbol: string, problemSymbol: string): boolean => {
  const code = (value: string): string => value.split(":").pop()?.toUpperCase() ?? ""
  return code(chartSymbol) === code(problemSymbol)
}

export const isOneMinute = (resolution: string): boolean => resolution.trim() === "1"

export const alignmentOf = (trend: string, today: string): "aligned" | "counter" | "na" => {
  if (trend === "range" || today === "range" || !trend || !today) return "na"
  return trend === today ? "aligned" : "counter"
}

// ── plan input ──────────────────────────────────────────────────────────
export const parsePrice = (raw: string): number | null => {
  const value = Number(raw.replaceAll(",", "").trim())
  return raw.trim().length > 0 && Number.isFinite(value) && value > 0 ? value : null
}

export type LevelInput = { readonly price: string; readonly weight: string }
export type PlanInput = {
  readonly side: "long" | "short" | "watch" | ""
  readonly entries: readonly LevelInput[]
  readonly stop: string
  readonly targets: readonly LevelInput[]
  // Swing RSI(2): plan without a stop (server sets 1R = 2 ATR).
  readonly noStop?: boolean
}
export type ParsedPlan =
  | {
      ok: true
      entries: { price: number; weight: number }[]
      stop: number | null
      targets: { price: number; weight: number }[]
    }
  | { ok: false; error: string }

const parseLevels = (rows: readonly LevelInput[]): { price: number; weight: number }[] | string => {
  const levels: { price: number; weight: number }[] = []
  for (const row of rows) {
    const price = parsePrice(row.price)
    if (price === null) {
      if (row.price.trim().length > 0) return "가격 형식을 확인하세요"
      continue
    }
    const weight = row.weight.trim() === "" ? Number.NaN : Number(row.weight)
    if (!Number.isFinite(weight) || weight <= 0 || weight > 100) return "비중은 1~100%로 적으세요"
    levels.push({ price, weight })
  }
  return levels
}

export const parsePlan = (input: PlanInput): ParsedPlan => {
  if (input.side === "") return { ok: false, error: "방향(롱/숏/관망)을 고르세요" }
  if (input.side === "watch") return { ok: true, entries: [], stop: null, targets: [] }
  const entries = parseLevels(input.entries)
  if (typeof entries === "string") return { ok: false, error: entries }
  if (entries.length === 0) return { ok: false, error: "진입가를 1개 이상 적으세요" }
  const weightSum = entries.reduce((sum, level) => sum + level.weight, 0)
  if (Math.abs(weightSum - 100) > 0.5) return { ok: false, error: `진입 비중 합이 100%가 아닙니다 (${weightSum}%)` }
  const stop = input.noStop === true ? null : parsePrice(input.stop)
  if (stop === null && input.noStop !== true) return { ok: false, error: "손절가를 적으세요" }
  const sign = input.side === "long" ? 1 : -1
  if (stop !== null && entries.some((level) => (level.price - stop) * sign <= 0)) {
    return { ok: false, error: input.side === "long" ? "롱 손절가는 모든 진입가보다 낮아야 합니다" : "숏 손절가는 모든 진입가보다 높아야 합니다" }
  }
  const targets = parseLevels(input.targets)
  if (typeof targets === "string") return { ok: false, error: targets }
  if (targets.reduce((sum, level) => sum + level.weight, 0) > 100.5) return { ok: false, error: "목표 비중 합이 100%를 넘습니다" }
  const worst = sign > 0 ? Math.max(...entries.map((l) => l.price)) : Math.min(...entries.map((l) => l.price))
  if (targets.some((level) => (level.price - worst) * sign <= 0)) {
    return { ok: false, error: input.side === "long" ? "롱 목표가는 진입가보다 높아야 합니다" : "숏 목표가는 진입가보다 낮아야 합니다" }
  }
  return { ok: true, entries, stop, targets }
}

// ── formatting ──────────────────────────────────────────────────────────
export const exchangeTime = (sec: number, market: "kr" | "us"): string =>
  new Intl.DateTimeFormat("ko-KR", {
    timeZone: market === "kr" ? "Asia/Seoul" : "America/New_York",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(sec * 1000))

export const formatR = (value: number | null | undefined): string =>
  value === null || value === undefined ? "-" : `${value >= 0 ? "+" : ""}${value.toFixed(2)}R`

const pct = (units: number): string => `${Math.round(Math.abs(units) * 100)}%`

export const ALIGNMENT_LABEL = { aligned: "순방향", counter: "역방향", na: "해당 없음" } as const
const SOURCE_LABEL = {
  plan_entry: "지정가",
  target: "목표",
  stop: "손절",
  manual: "수동",
  hold_end: "보유 끝",
  rule_exit: "규칙 청산",
} as const
const OUTCOME_LABEL = {
  untouched: "안 닿음",
  held: "반응함",
  broken: "뚫림",
  touched_unresolved: "닿고 미결",
} as const
const TODAY_LABEL = { up: "오름", down: "내림", range: "박스" } as const
export const DAY_TYPE_LABEL: Record<string, string> = {
  trend_up: "상승 추세형",
  trend_down: "하락 추세형",
  rebound: "반등형",
  fade: "반락형",
  range: "박스형",
}

const mark = (value: boolean | null): string => (value === null ? "-" : value ? "✓" : "✗")

export const EXIT_RULE_LABEL = { fixed: "고정 기간", ma20: "추세 끝까지 (20일선 종가 이탈)", ma10: "추세 끝까지 (10일선 종가 이탈)" } as const

export const horizonLabel = (plan: PlanView): string => {
  const rule = plan.exit_rule ?? "fixed"
  if (rule !== "fixed") return `${EXIT_RULE_LABEL[rule]}, 최대 ${plan.horizon_days}거래일`
  return plan.style === "swing" ? `${plan.horizon_days}거래일 보유` : `평가 ${plan.horizon_days}일`
}

export const describePosition = (live: LiveView): string => {
  const pos = live.position_units
  const head =
    pos === 0
      ? "포지션 없음"
      : `${pos > 0 ? "롱" : "숏"} ${pct(pos)} · 평단 ${live.average_price ?? "-"}`
  return (
    `${head} · 손절 ${live.stop ?? "-"} · 실현 ${formatR(live.realized_r)}` +
    (pos === 0 ? "" : ` · 평가 ${formatR(live.unrealized_r)}`)
  )
}

export const describeFill = (fill: z.infer<typeof fillSchema>, market: "kr" | "us"): string =>
  `${exchangeTime(fill.time_s, market)} ${fill.units > 0 ? "매수" : "매도"} ${pct(fill.units)} @ ${fill.price}` +
  ` (${SOURCE_LABEL[fill.source]}${fill.order_id ? ` ${fill.order_id}` : ""}${fill.gap ? ", 갭" : ""})`

export const describeScore = (session: SessionView): string[] => {
  const score = session.score
  if (score === null) return []
  const market = session.problem.market
  const big = score.big_picture
  const ex = score.execution
  const lines: string[] = [
    `${session.problem.tv_symbol} ${session.problem.day} · ${DAY_TYPE_LABEL[score.day_type] ?? score.day_type}` +
      ` · ${resolutionLabel(score.scored_resolution)} ${score.bar_count}개 (${score.sessions_covered}장)` +
      (session.plan
        ? ` · 판단 ${resolutionLabel(session.plan.decision_resolution)} · ${horizonLabel(session.plan)}`
        : ""),
  ]
  if (session.skipped) lines.push("⚠ 건너뜀 — 리플레이 시각 이상으로 누적 통계에서 제외")
  lines.push(
    isSwing(session)
      ? `큰 그림 · 평가 기간 예상 ${TODAY_LABEL[big.d0.predicted]} (${ALIGNMENT_LABEL[big.alignment]}) · ` +
          `D0 종가→끝 ${mark(big.d0.correct)} ${big.d0.actual_move_atr?.toFixed(2) ?? "-"}ATR`
      : `큰 그림 · 오늘 ${TODAY_LABEL[big.d0.predicted]} (${ALIGNMENT_LABEL[big.alignment]}) · ` +
          `D0 ${mark(big.d0.correct)} ${big.d0.actual_move_atr?.toFixed(2) ?? "-"}ATR` +
          big.followups.map((call, i) => ` · D${i + 1} ${mark(call.correct)}`).join("") +
          ` · ${big.conclusion_days}일 결론 ${mark(big.conclusion_held)}`,
  )
  if (score.plan_side === "watch") {
    lines.push(ex.traded ? `관망 계획 · 실제 ${formatR(ex.actual_r)} (계획 밖 체결 ${ex.off_plan_fills})` : "관망 — 매매 없음")
  } else {
    lines.push(
      `계획대로 ${formatR(ex.plan_r)} · 실제 ${formatR(ex.actual_r)} · 차이 ${formatR(ex.diff_r)}` +
        ` · ${ex.adherent ? "계획 준수" : "계획 이탈"}`,
    )
    lines.push(
      `계획 밖 체결 ${ex.off_plan_fills} · 취소 ${ex.cancels} · 손절 넓힘 ${ex.stop_widened}/좁힘 ${ex.stop_tightened}` +
        ` · 보유 ${ex.hold_sessions}장${ex.overnight ? " (오버나잇)" : ""}`,
    )
  }
  if (score.split !== null) {
    const s = score.split
    lines.push(
      `분할 ${s.entry_fills}번 · 평단 ${s.average_entry} · 위치 ${s.location === null ? "-" : s.location.toFixed(2)} (0=최적)` +
        ` · 1차가 대비 ${formatR(s.improvement_vs_first_r)} · 마지막가 대비 ${formatR(s.improvement_vs_last_r)}`,
    )
  }
  if (score.entry_levels.length > 0) {
    lines.push(
      `진입가 반응 ` +
        score.entry_levels.map((l) => `${l.price} ${OUTCOME_LABEL[l.outcome]}`).join(" · ") +
        ` (ATR ${big.atr_price.toFixed(2)})`,
    )
  }
  const reference = score.reference ?? null
  const setup = session.problem.setup ?? null
  if (reference !== null && setup !== null) {
    lines.push(`셋업 ${setup.label} · ${setup.backtest}`)
    lines.push(
      `기준 규칙 (${reference.rule}) ${formatR(reference.r)}` +
        (reference.resolved ? "" : " (미결 — 끝까지 못 감)") +
        ` · 내 결과 (규칙 1R 기준) ${formatR(reference.user_r_in_rule_units)} · 차이 ${formatR(reference.diff_r)}`,
    )
  }
  if (score.luck !== null) {
    lines.push(
      (isSwing(session) ? "운 (무작위 시작 1,000회 대비, 실력 아님) · " : "무작위 1,000회 대비 백분위 · ") +
        `계획 ${score.luck.plan_percentile?.toFixed(0) ?? "-"} · ` +
        `실제 ${score.luck.actual_percentile?.toFixed(0) ?? "-"} (무작위 평균 ${formatR(score.luck.random_mean_r)})`,
    )
  }
  for (const fill of score.live.fills) lines.push(`· ${describeFill(fill, market)}`)
  if (score.warnings.length > 0) lines.push(`경고: ${score.warnings.join(", ")}`)
  return lines
}

const KNOWN_CODES = [
  "stop_on_wrong_side",
  "target_on_wrong_side",
  "entries_and_stop_required",
  "entry_weights_must_sum_100",
  "target_weights_over_100",
  "watch_plan_has_orders",
  "no_stop_plan_has_stop",
] as const

export const practiceErrorLabel = (raw: string): string => {
  const code = KNOWN_CODES.find((known) => raw.includes(known)) ?? raw
  switch (code) {
    case "problem_bank_missing":
      return "문제 모음이 없습니다 — spark에서 scripts/build_practice_bank.py 를 먼저 돌리세요"
    case "no_problem_available":
      return "남은 문제가 없습니다"
    case "legacy_session_v1":
      return "예전(v1) 판이라 이어갈 수 없습니다 — 새 문제를 받으세요"
    case "stop_on_wrong_side":
      return "손절가 방향이 맞지 않습니다"
    case "target_on_wrong_side":
      return "목표가 방향이 맞지 않습니다"
    case "entries_and_stop_required":
      return "진입가와 손절가가 필요합니다"
    case "entry_weights_must_sum_100":
      return "진입 비중 합이 100%여야 합니다"
    case "target_weights_over_100":
      return "목표 비중 합이 100%를 넘습니다"
    case "watch_plan_has_orders":
      return "관망 계획에는 주문을 넣지 않습니다"
    case "stop_required":
      return "먼저 손절가를 정하세요 (손절 이동)"
    case "order_not_pending":
      return "이미 체결됐거나 없는 주문입니다"
    case "after_hold_end":
      return "최대 보유 시간이 끝났습니다"
    case "bar_outside_session":
      return "현재 봉이 정규장 밖입니다"
    case "not_trading":
    case "plan_not_locked":
      return "계획을 먼저 잠그세요"
    case "style_not_available":
      return "아직 준비 중인 매매 종류입니다"
    case "client_update_required":
      return "확장을 업데이트해야 하는 매매 종류입니다"
    case "exit_rule_not_offered":
      return "고를 수 없는 청산 방식입니다"
    case "no_stop_not_offered":
      return "손절 없는 계획은 스윙 RSI(2)에서만 됩니다"
    case "no_stop_plan_has_stop":
      return "손절 없음을 골랐으면 손절가를 비우세요"
    case "horizon_not_offered":
      return "고를 수 없는 평가 기간입니다"
    case "resolution_not_offered":
      return "고를 수 없는 봉입니다"
    case "resolution_mismatch":
      return "차트를 판단 봉으로 바꾼 뒤 다시 누르세요"
    case "insufficient_bars":
      return "채점할 봉을 충분히 읽지 못했습니다 — 채점 봉으로 바꾼 뒤 다시 시도하세요"
    case "replay_bridge_timeout":
      return "TradingView 응답이 없습니다 — 페이지를 새로고침해 보세요"
    case "tradingview_api_unavailable":
      return "TradingView 차트 API를 찾지 못했습니다"
    default:
      return code
  }
}
