import type { VerdictPlan } from "./verdictPlan"

export const PAGE_METADATA_EVENT = "fractal-replay-journal:page-metadata"
export const PAGE_METADATA_REQUEST_EVENT = "fractal-replay-journal:request-page-metadata"

export type PageChartMetadata = {
  readonly symbol: string
  readonly timeframe: string
  readonly replayActive: boolean
  readonly replayTimestamp: number | null
  readonly requestId: string | null
}

export type PageMetadataRequest = {
  readonly requestId: string | null
}

export const PAGE_BARS_EVENT = "fractal-replay-journal:page-bars"
export const PAGE_BARS_REQUEST_EVENT = "fractal-replay-journal:request-page-bars"

export type PageBarsPayload = {
  readonly requestId: string
  readonly symbol: string
  readonly timeframe: string
  readonly columns: readonly string[]
  readonly rows: ReadonlyArray<ReadonlyArray<number | null>>
  readonly error: string | null
}

export type PageBarsRequest = {
  readonly requestId: string
  readonly fullHistory?: boolean
}

export const PAGE_BARS_PROGRESS_EVENT = "fractal-replay-journal:page-bars-progress"

export type PageBarsProgress = {
  readonly requestId: string
  readonly loadedBars: number
}

// ── Replay practice: commands executed against TradingViewApi in the MAIN world ──
export const PAGE_REPLAY_REQUEST_EVENT = "fractal-replay-journal:request-replay"
export const PAGE_REPLAY_EVENT = "fractal-replay-journal:replay"

export type ReplayLine = {
  readonly price: number
  readonly color: string
  readonly text: string
}

export type ReplayCommand =
  | { readonly op: "state" }
  | { readonly op: "setup"; readonly symbol: string; readonly resolution: string }
  | { readonly op: "start"; readonly timeMs: number }
  | { readonly op: "resolution"; readonly resolution: string }
  | { readonly op: "step"; readonly count: number }
  | { readonly op: "autoplay"; readonly delayMs: number | null }
  | { readonly op: "fastForward"; readonly untilSec: number; readonly maxSteps: number }
  | { readonly op: "readBars"; readonly fromSec: number; readonly toSec: number }
  | { readonly op: "draw"; readonly lines: readonly ReplayLine[] }
  | { readonly op: "erase"; readonly ids: readonly string[] }
  | { readonly op: "stop" }
  | { readonly op: "verdictDraw"; readonly symbol: string; readonly plan: VerdictPlan }
  | { readonly op: "verdictClear" }

export type ReplayRequest = {
  readonly requestId: string
  // Chart index for two-pane layouts; null = TradingViewApi.activeChart().
  readonly chart: number | null
  readonly command: ReplayCommand
}

export type ReplayBarRow = readonly [number, number, number, number, number, number | null]

export type ReplayState = {
  readonly symbol: string
  readonly resolution: string
  readonly replayAvailable: boolean | null
  readonly replayStarted: boolean
  readonly currentTimeSec: number | null
  readonly lastBar: ReplayBarRow | null
  readonly layoutName: string | null
  readonly chartsCount: number
}

export type ReplayResponse = {
  readonly requestId: string
  readonly ok: boolean
  readonly error: string | null
  readonly state: ReplayState | null
  readonly rows: readonly ReplayBarRow[]
  readonly ids: readonly string[]
  // verdictDraw / verdictClear only
  readonly verdict?: {
    readonly drawn: number
    readonly skipped: number
    readonly failed: number
    readonly firstError: string | null
    readonly removed: number
    readonly remaining: number | null
  }
}
