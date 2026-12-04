// Pure logic and schemas for the replay trading practice tab (unit-tested).
import { z } from "zod"

import type { ReplayBar } from "./replayControl"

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

const tradeSideSchema = z.enum(["long", "short"])

const problemSchema = z.object({
  problem_id: z.string(),
  market: z.enum(["kr", "us"]),
  kind: z.enum(["stock", "etf"]),
  tv_symbol: z.string(),
  name: z.string(),
  day: z.string(),
  session_open_utc: z.string(),
  session_close_utc: z.string(),
  replay_start_ms: z.number(),
})

const actionSchema = z.object({
  seq: z.number().int(),
  kind: z.enum(["enter", "exit"]),
  side: tradeSideSchema.nullable(),
  stop: z.number().nullable(),
  target: z.number().nullable(),
  tags: z.array(z.string()),
  bar_time_s: z.number(),
  client_price: z.number(),
  exit_reason: z.enum(["manual", "stop", "target", "session_end"]).nullable(),
})

const openPositionSchema = z.object({
  side: tradeSideSchema,
  entry_bar_time_s: z.number(),
  client_price: z.number(),
  stop: z.number(),
  target: z.number().nullable(),
})

const directionSchema = z.object({
  predicted: z.enum(["up", "down", "range", "none"]),
  actual_move_atr: z.number().nullable(),
  correct: z.boolean().nullable(),
})

const tradeScoreSchema = z.object({
  index: z.number().int(),
  side: tradeSideSchema,
  tags: z.array(z.string()),
  entry_time_s: z.number(),
  entry_price: z.number(),
  stop: z.number(),
  target: z.number().nullable(),
  exit_time_s: z.number(),
  exit_price: z.number(),
  exit_reason: z.enum(["manual", "stop", "target", "session_end"]),
  r_multiple: z.number(),
  holding_bars: z.number().int(),
  mfe_r: z.number(),
  mae_r: z.number(),
  entry_location: z.number().nullable(),
  exit_efficiency: z.number().nullable(),
  post_exit_continued_r: z.number().nullable(),
  post_exit_reversed_r: z.number().nullable(),
  post_exit_label: z.enum(["continued", "reversed", "flat"]).nullable(),
  aligned_with_bias: z.boolean().nullable(),
  luck_percentile: z.number().nullable(),
  warnings: z.array(z.string()),
})

const scoreSchema = z.object({
  bar_count: z.number().int(),
  day_open: z.number(),
  day_close: z.number(),
  total_r: z.number(),
  day_type: z.string(),
  big_picture: z
    .object({
      bias: z.enum(["up", "down", "range", "none"]),
      atr_price: z.number(),
      day: directionSchema,
      next_day: directionSchema,
      levels: z.array(
        z.object({
          price: z.number(),
          role: z.enum(["support", "resistance"]),
          outcome: z.enum(["untouched", "held", "broken", "touched_unresolved"]),
        }),
      ),
      level_hit_rate: z.number().nullable(),
    })
    .nullable(),
  trades: z.array(tradeScoreSchema),
  invalid_trades: z.array(z.object({ action_seq: z.number(), reason: z.string() })),
})

export const sessionViewSchema = z.object({
  session_id: z.string(),
  evidence_origin: z.string(),
  phase: z.enum(["issued", "trading", "finished"]),
  problem: problemSchema,
  big_picture: z
    .object({
      trend: z.string(),
      expectation: z.string(),
      key_levels: z.array(z.object({ price: z.number() })),
      scenario: z.string(),
    })
    .nullable(),
  actions: z.array(actionSchema),
  open_position: openPositionSchema.nullable(),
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
})

export type SessionView = z.infer<typeof sessionViewSchema>
export type OpenPosition = z.infer<typeof openPositionSchema>
export type SessionScore = z.infer<typeof scoreSchema>
export type TradeScoreView = z.infer<typeof tradeScoreSchema>

export const sessionBounds = (session: SessionView): { openSec: number; closeSec: number } => ({
  openSec: Math.floor(Date.parse(session.problem.session_open_utc) / 1000),
  closeSec: Math.floor(Date.parse(session.problem.session_close_utc) / 1000),
})

// ── integrity ───────────────────────────────────────────────────────────
export type IntegrityCode =
  | "time_jump_forward"
  | "time_went_backwards"
  | "advanced_before_lock"
  | "symbol_changed"
  | "replay_stopped"

// doStep / autoplay reveal one bar at a time; a poll may see several bars at
// fast autoplay, but never this many 1-minute bars at once.
export const MAX_STEP_JUMP_SEC = 15 * 60
export const LOCK_GRACE_SEC = 60

export type TimeCheckContext = {
  readonly phase: "issued" | "trading"
  readonly openSec: number
  readonly suspended: boolean
}

export const evaluateTimeChange = (
  previous: number | null,
  next: number | null,
  context: TimeCheckContext,
): IntegrityCode | null => {
  if (context.suspended || next === null) return null
  if (context.phase === "issued") {
    return next > context.openSec + LOCK_GRACE_SEC ? "advanced_before_lock" : null
  }
  if (previous === null || next === previous) return null
  if (next < previous) return "time_went_backwards"
  if (previous < context.openSec && next <= context.openSec + MAX_STEP_JUMP_SEC) return null
  return next - previous > MAX_STEP_JUMP_SEC ? "time_jump_forward" : null
}

export const symbolMatches = (chartSymbol: string, problemSymbol: string): boolean => {
  const code = (value: string): string => value.split(":").pop()?.toUpperCase() ?? ""
  return code(chartSymbol) === code(problemSymbol)
}

export const isOneMinute = (resolution: string): boolean => resolution.trim() === "1"

// ── live stop / target (same rule as the server: stop first) ─────────────
export type ExitHit = { readonly reason: "stop" | "target"; readonly bar: ReplayBar }

export const findExitHit = (
  position: OpenPosition,
  bars: readonly ReplayBar[],
): ExitHit | null => {
  for (const bar of bars) {
    if (bar[0] <= position.entry_bar_time_s) continue
    const [, , high, low] = bar
    if (position.side === "long") {
      if (low <= position.stop) return { reason: "stop", bar }
      if (position.target !== null && high >= position.target) return { reason: "target", bar }
    } else {
      if (high >= position.stop) return { reason: "stop", bar }
      if (position.target !== null && low <= position.target) return { reason: "target", bar }
    }
  }
  return null
}

export const unrealizedR = (position: OpenPosition, close: number): number | null => {
  const risk = Math.abs(position.client_price - position.stop)
  if (risk <= 0) return null
  const sign = position.side === "long" ? 1 : -1
  return ((close - position.client_price) * sign) / risk
}

export type EntryCheck = { ok: true } | { ok: false; error: string }

export const validateEntry = (
  side: "long" | "short",
  close: number,
  stop: number | null,
  target: number | null,
): EntryCheck => {
  if (stop === null || !Number.isFinite(stop) || stop <= 0) return { ok: false, error: "손절가를 입력하세요" }
  const sign = side === "long" ? 1 : -1
  if ((close - stop) * sign <= 0) {
    return { ok: false, error: side === "long" ? "롱 손절가는 현재가보다 낮아야 합니다" : "숏 손절가는 현재가보다 높아야 합니다" }
  }
  if (target !== null && (target - close) * sign <= 0) {
    return { ok: false, error: side === "long" ? "롱 목표가는 현재가보다 높아야 합니다" : "숏 목표가는 현재가보다 낮아야 합니다" }
  }
  return { ok: true }
}

export const parsePrice = (raw: string): number | null => {
  const value = Number(raw.replaceAll(",", "").trim())
  return raw.trim().length > 0 && Number.isFinite(value) && value > 0 ? value : null
}

// ── formatting ──────────────────────────────────────────────────────────
export const exchangeTime = (sec: number, market: "kr" | "us"): string =>
  new Intl.DateTimeFormat("ko-KR", {
    timeZone: market === "kr" ? "Asia/Seoul" : "America/New_York",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(sec * 1000))

export const formatR = (value: number | null): string =>
  value === null ? "-" : `${value >= 0 ? "+" : ""}${value.toFixed(2)}R`

const EXIT_LABEL = { manual: "청산", stop: "손절", target: "목표", session_end: "장 마감" } as const
const POST_LABEL = { continued: "더 감", reversed: "되돌림", flat: "횡보" } as const
const OUTCOME_LABEL = {
  untouched: "안 닿음",
  held: "반응함",
  broken: "뚫림",
  touched_unresolved: "닿고 미결",
} as const
const BIAS_LABEL = { up: "상승", down: "하락", range: "박스", none: "방향 없음" } as const
export const DAY_TYPE_LABEL: Record<string, string> = {
  trend_up: "상승 추세형",
  trend_down: "하락 추세형",
  rebound: "반등형",
  fade: "반락형",
  range: "박스형",
}

const mark = (value: boolean | null): string => (value === null ? "-" : value ? "✓" : "✗")

export const describeTrade = (trade: TradeScoreView, market: "kr" | "us"): string[] => {
  const side = trade.side === "long" ? "롱" : "숏"
  const lines = [
    `#${trade.index + 1} ${side} ${exchangeTime(trade.entry_time_s, market)} ${trade.entry_price} → ` +
      `${exchangeTime(trade.exit_time_s, market)} ${trade.exit_price} (${EXIT_LABEL[trade.exit_reason]}) ` +
      `${formatR(trade.r_multiple)}`,
    `보유 ${trade.holding_bars}봉 · MFE ${formatR(trade.mfe_r)} · MAE ${formatR(trade.mae_r)} · ` +
      `진입 위치 ${trade.entry_location === null ? "-" : trade.entry_location.toFixed(2)} (0=최적)`,
    `청산 효율 ${trade.exit_efficiency === null ? "-" : `${Math.round(trade.exit_efficiency * 100)}%`} · ` +
      `청산 뒤 30봉 ${trade.post_exit_label === null ? "-" : POST_LABEL[trade.post_exit_label]}` +
      (trade.post_exit_continued_r === null
        ? ""
        : ` (더 ${trade.post_exit_continued_r.toFixed(2)}R / 되돌림 ${trade.post_exit_reversed_r?.toFixed(2) ?? "-"}R)`),
    `큰 그림과 ${trade.aligned_with_bias === null ? "무관" : trade.aligned_with_bias ? "같은 쪽" : "반대쪽"} · ` +
      `무작위 진입 대비 백분위 ${trade.luck_percentile === null ? "-" : trade.luck_percentile.toFixed(0)}` +
      (trade.tags.length > 0 ? ` · ${trade.tags.join(", ")}` : ""),
  ]
  if (trade.warnings.length > 0) lines.push(`경고: ${trade.warnings.join(", ")}`)
  return lines
}

export const describeScore = (session: SessionView): string[] => {
  const score = session.score
  if (score === null) return []
  const lines: string[] = [
    `${session.problem.tv_symbol} ${session.problem.day} · ${DAY_TYPE_LABEL[score.day_type] ?? score.day_type} · ` +
      `합계 ${formatR(score.total_r)} · 매매 ${score.trades.length}회`,
  ]
  if (session.skipped) lines.push("⚠ 건너뜀 — 리플레이 시각 이상으로 누적 통계에서 제외")
  const big = score.big_picture
  if (big !== null) {
    lines.push(
      `큰 그림 ${BIAS_LABEL[big.bias]} · 당일 ${mark(big.day.correct)} (${big.day.actual_move_atr?.toFixed(2) ?? "-"} ATR) · ` +
        `다음날 ${mark(big.next_day.correct)} (${big.next_day.actual_move_atr?.toFixed(2) ?? "-"} ATR)`,
    )
    lines.push(
      `핵심 가격 ` +
        big.levels.map((level) => `${level.price} ${OUTCOME_LABEL[level.outcome]}`).join(" · ") +
        ` (ATR ${big.atr_price.toFixed(2)})`,
    )
  }
  for (const trade of score.trades) lines.push(...describeTrade(trade, session.problem.market))
  for (const invalid of score.invalid_trades) lines.push(`무효 매매 seq ${invalid.action_seq}: ${invalid.reason}`)
  return lines
}

export const practiceErrorLabel = (code: string): string => {
  switch (code) {
    case "problem_bank_missing":
      return "문제 모음이 없습니다 — spark에서 scripts/build_practice_bank.py 를 먼저 돌리세요"
    case "no_problem_available":
      return "남은 문제가 없습니다"
    case "stop_on_wrong_side":
      return "손절가 방향이 맞지 않습니다"
    case "target_on_wrong_side":
      return "목표가 방향이 맞지 않습니다"
    case "position_already_open":
      return "이미 포지션이 있습니다 — 청산 후 다시 진입하세요"
    case "no_open_position":
      return "청산할 포지션이 없습니다"
    case "bar_outside_session":
      return "현재 봉이 그날 정규장 밖입니다"
    case "not_trading":
      return "큰 그림을 먼저 잠그세요"
    case "insufficient_bars":
      return "그날 1분봉을 충분히 읽지 못했습니다 — 1분봉으로 바꾼 뒤 다시 시도하세요"
    case "replay_bridge_timeout":
      return "TradingView 응답이 없습니다 — 페이지를 새로고침해 보세요"
    case "tradingview_api_unavailable":
      return "TradingView 차트 API를 찾지 못했습니다"
    default:
      return code
  }
}
