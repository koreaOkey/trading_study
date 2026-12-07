import { z } from "zod"

import { PAGE_REPLAY_EVENT, PAGE_REPLAY_REQUEST_EVENT } from "./bridgeProtocol"
import type { ReplayCommand } from "./bridgeProtocol"

const barRowSchema = z.tuple([
  z.number().finite(),
  z.number().finite(),
  z.number().finite(),
  z.number().finite(),
  z.number().finite(),
  z.number().finite().nullable(),
])

export const replayStateSchema = z.object({
  symbol: z.string().max(64),
  resolution: z.string().max(16),
  replayAvailable: z.boolean().nullable(),
  replayStarted: z.boolean(),
  currentTimeSec: z.number().finite().nullable(),
  lastBar: barRowSchema.nullable(),
  layoutName: z.string().max(120).nullable(),
  chartsCount: z.number().int().min(0).max(16),
})

const replayResponseSchema = z.object({
  requestId: z.string().max(64),
  ok: z.boolean(),
  error: z.string().max(400).nullable(),
  state: replayStateSchema.nullable(),
  rows: z.array(barRowSchema).max(5_000),
  ids: z.array(z.string().max(64)).max(400),
  verdict: z
    .object({
      drawn: z.number().int(),
      skipped: z.number().int(),
      failed: z.number().int(),
      firstError: z.string().max(200).nullable(),
      removed: z.number().int(),
      remaining: z.number().int().nullable(),
    })
    .optional(),
})

export type ReplayStateView = z.infer<typeof replayStateSchema>
export type ReplayBar = z.infer<typeof barRowSchema>
export type ReplayResult = z.infer<typeof replayResponseSchema>

const timeoutFor = (command: ReplayCommand): number => {
  switch (command.op) {
    case "fastForward":
      // up to ~1,200 one-minute steps for a 3-day scalp horizon
      return 600_000
    case "setup":
    case "start":
    case "resolution":
      return 40_000
    case "step":
      return 5_000 + command.count * 2_000
    case "verdictDraw":
    case "verdictClear":
      return 30_000
    default:
      return 8_000
  }
}

export const sendReplayCommand = (
  command: ReplayCommand,
  chart: number | null = null,
): Promise<ReplayResult> =>
  new Promise((resolve) => {
    const requestId = crypto.randomUUID()
    const finish = (result: ReplayResult): void => {
      window.clearTimeout(timeoutId)
      document.removeEventListener(PAGE_REPLAY_EVENT, handle)
      resolve(result)
    }
    const handle = (event: Event): void => {
      if (!(event instanceof CustomEvent)) return
      const parsed = replayResponseSchema.safeParse(event.detail)
      if (parsed.success && parsed.data.requestId === requestId) finish(parsed.data)
    }
    const timeoutId = window.setTimeout(
      () =>
        finish({ requestId, ok: false, error: "replay_bridge_timeout", state: null, rows: [], ids: [] }),
      timeoutFor(command),
    )
    document.addEventListener(PAGE_REPLAY_EVENT, handle)
    document.dispatchEvent(
      new CustomEvent(PAGE_REPLAY_REQUEST_EVENT, { detail: { requestId, chart, command } }),
    )
  })
