// 판정 그리기 — floating toggle on the TradingView chart that draws the chart
// agent's verdict evidence (verdictPlan.ts) through the MAIN-world bridge
// (pageVerdict.ts). The on/off state and the sector filter live in
// chrome.storage.local, so the drawing comes back after a reload and follows
// symbol / interval changes. While replay is running nothing is drawn: the
// verdict is "today's" and would leak the future into practice.
import { PAGE_METADATA_EVENT } from "./bridgeProtocol"
import type { ReplayCommand } from "./bridgeProtocol"
import { fetchVerdictMessageResponseSchema } from "./messageProtocol"
import type { FetchVerdictMessageResponse } from "./messageProtocol"
import { sendReplayCommand } from "./replayControl"
import type { ReplayResult } from "./replayControl"
import {
  buildVerdictPlan,
  SECTOR_NAMES,
  verdictDetailSchema,
  verdictKeyFromSymbol,
} from "./verdictPlan"
import type { VerdictDetail } from "./verdictPlan"

export const VERDICT_STORAGE_KEY = "verdictOverlay"

export type VerdictPrefs = {
  readonly enabled: boolean
  // "" = all sectors
  readonly sector: string
}

export type VerdictView = {
  readonly enabled: boolean
  readonly busy: boolean
  readonly status: string
  readonly tag: string
  readonly sectors: readonly string[]
  readonly sector: string
}

export type ChartSnapshot = {
  readonly symbol: string
  readonly resolution: string
  readonly replayActive: boolean
}

export type VerdictDeps = {
  readonly fetchVerdict: (key: string) => Promise<FetchVerdictMessageResponse>
  readonly sendCommand: (command: ReplayCommand) => Promise<ReplayResult>
  readonly loadPrefs: () => Promise<VerdictPrefs>
  readonly savePrefs: (prefs: VerdictPrefs) => Promise<void>
  readonly render: (view: VerdictView) => void
  readonly now?: () => number
  // wait after a chart change so TradingView finishes loading the new bars
  readonly settle?: () => Promise<void>
}

const CACHE_MS = 10 * 60_000

const ERRORS: Readonly<Record<string, string>> = {
  not_found: "판정 없음",
  symbol_changed: "종목이 바뀌는 중",
  chart_bars_empty: "차트 봉이 아직 없음",
  create_shape_unsupported: "TradingView 그리기 API 없음",
  tradingview_api_unavailable: "TradingView API 없음",
  replay_bridge_timeout: "차트 응답 없음",
  "Failed to fetch": "판정 서버 연결 실패 (테일넷 확인)",
}

const explain = (error: string | null): string => {
  if (error === null) return "알 수 없는 오류"
  return ERRORS[error] ?? (error.startsWith("http_") ? `판정 서버 ${error.slice(5)} 오류` : error.slice(0, 80))
}

export const createVerdictController = (deps: VerdictDeps) => {
  const now = deps.now ?? Date.now
  const settle = deps.settle ?? ((): Promise<void> => new Promise((resolve) => window.setTimeout(resolve, 1_200)))
  let prefs: VerdictPrefs = { enabled: false, sector: "" }
  let chart: ChartSnapshot | null = null
  let drawnFor = "" // "<symbol>|<resolution>|<sector>" currently on the chart
  let view: VerdictView = { enabled: false, busy: false, status: "", tag: "", sectors: [], sector: "" }
  const cache = new Map<string, { at: number; detail: VerdictDetail | null; error: string | null }>()
  let queue: Promise<void> = Promise.resolve()
  let generation = 0

  const show = (patch: Partial<VerdictView>): void => {
    view = { ...view, ...patch, enabled: prefs.enabled, sector: prefs.sector }
    deps.render(view)
  }

  const load = async (key: string): Promise<{ detail: VerdictDetail | null; error: string | null }> => {
    const hit = cache.get(key)
    if (hit !== undefined && now() - hit.at < CACHE_MS) return hit
    const response = await deps.fetchVerdict(key)
    let entry: { at: number; detail: VerdictDetail | null; error: string | null }
    if (!response.ok) {
      entry = { at: now(), detail: null, error: response.error }
      // only cache "no verdict for this symbol"; retry transport errors
      if (response.error === "not_found") cache.set(key, entry)
      return entry
    }
    const parsed = verdictDetailSchema.safeParse(response.body)
    entry = parsed.success
      ? { at: now(), detail: parsed.data, error: null }
      : { at: now(), detail: null, error: "판정 파일 형식이 다름" }
    cache.set(key, entry)
    return entry
  }

  const clear = async (status: string): Promise<void> => {
    const result = await deps.sendCommand({ op: "verdictClear" })
    drawnFor = ""
    const left = result.verdict?.remaining ?? null
    show({ busy: false, tag: "", status: left !== null && left > 0 ? `${status} · 못 지운 도형 ${left}개` : status })
  }

  const sync = async (gen: number): Promise<void> => {
    if (gen !== generation) return
    const snap = chart
    if (!prefs.enabled) {
      if (drawnFor !== "") await clear("지움")
      else show({ busy: false, tag: "" })
      return
    }
    if (snap === null) {
      show({ status: "차트 기다리는 중" })
      return
    }
    if (snap.replayActive) {
      if (drawnFor !== "") await clear("리플레이 중엔 그리지 않음")
      else show({ status: "리플레이 중엔 그리지 않음", tag: "" })
      return
    }
    const wanted = `${snap.symbol}|${snap.resolution}|${prefs.sector}`
    if (wanted === drawnFor) return
    const key = verdictKeyFromSymbol(snap.symbol)
    if (key === null) {
      if (drawnFor !== "") await clear("판정 없음 (지원 안 하는 시장)")
      else show({ status: "판정 없음 (지원 안 하는 시장)", tag: "", sectors: [] })
      return
    }
    show({ busy: true, status: "판정 불러오는 중" })
    const { detail, error } = await load(key.key)
    if (gen !== generation) return
    if (detail === null) {
      if (drawnFor !== "") await clear(explain(error))
      else show({ busy: false, status: explain(error), tag: "", sectors: [] })
      return
    }
    const plan = buildVerdictPlan(detail, key, { sectors: prefs.sector === "" ? null : [prefs.sector] })
    if (plan.failure !== null || plan.shapes.length === 0) {
      const why = plan.failure !== null ? `판정 계산 실패: ${plan.failure}` : "그릴 근거 없음"
      if (drawnFor !== "") await clear(why)
      else show({ busy: false, status: why, tag: "", sectors: plan.sectors })
      return
    }
    const result = await deps.sendCommand({ op: "verdictDraw", symbol: snap.symbol, plan })
    if (!result.ok) {
      drawnFor = ""
      show({ busy: false, status: `그리기 실패: ${explain(result.error)}`, tag: plan.tag, sectors: plan.sectors })
      return
    }
    drawnFor = wanted
    const v = result.verdict
    if ((v?.drawn ?? 0) === 0 && (v?.firstError ?? "").startsWith("Cannot create")) {
      show({ busy: false, status: "TradingView가 그리기를 막음 (로그인 필요)", tag: plan.tag, sectors: plan.sectors })
      return
    }
    const notes = [
      `${v?.drawn ?? result.ids.length}개 그림`,
      (v?.skipped ?? 0) > 0 ? `${v?.skipped}개는 불러온 봉보다 앞` : "",
      (v?.failed ?? 0) > 0 ? `${v?.failed}개 실패${v?.firstError ? ` (${v.firstError.slice(0, 40)})` : ""}` : "",
    ].filter((part) => part.length > 0)
    show({ busy: false, status: notes.join(" · "), tag: `${plan.tag}${plan.summary ? `\n${plan.summary}` : ""}`, sectors: plan.sectors })
  }

  const schedule = (wait = false): Promise<void> => {
    generation += 1
    const gen = generation
    queue = queue
      .then(async () => {
        if (wait && gen === generation) await settle()
        await sync(gen)
      })
      .catch((error: unknown) => {
      show({ busy: false, status: explain(error instanceof Error ? error.message : String(error)) })
    })
    return queue
  }

  return {
    async start(): Promise<void> {
      prefs = await deps.loadPrefs()
      show({})
      await schedule()
    },
    onChart(next: ChartSnapshot): Promise<void> | null {
      const changed =
        chart === null ||
        chart.symbol !== next.symbol ||
        chart.resolution !== next.resolution ||
        chart.replayActive !== next.replayActive
      chart = next
      return changed ? schedule(true) : null
    },
    async toggle(): Promise<void> {
      prefs = { ...prefs, enabled: !prefs.enabled }
      await deps.savePrefs(prefs)
      // off: always ask the page to clear (and confirm), even if this content
      // script lost track; on: always redraw.
      drawnFor = prefs.enabled ? "" : "?"
      show({ status: prefs.enabled ? "" : view.status })
      await schedule()
    },
    async setSector(sector: string): Promise<void> {
      prefs = { ...prefs, sector }
      await deps.savePrefs(prefs)
      show({})
      await schedule()
    },
    view: (): VerdictView => view,
  }
}

// ── DOM + chrome wiring ──
const HOST_ID = "fractal-replay-verdict-root"

const CSS = `
:host { all: initial; }
.box { position: fixed; left: 64px; bottom: 44px; z-index: 2147483000; display: flex; flex-direction: column;
  gap: 4px; max-width: 360px; font: 12px/1.35 -apple-system, "Apple SD Gothic Neo", "Noto Sans KR", sans-serif;
  color: #e6edf3; pointer-events: none; }
.row { display: flex; gap: 6px; align-items: center; pointer-events: auto; }
button, select { font: inherit; color: #e6edf3; background: #161b22; border: 1px solid #3d4654; border-radius: 6px;
  padding: 4px 9px; cursor: pointer; white-space: nowrap; }
button[aria-pressed="true"] { background: #12362f; border-color: #1f6b5c; color: #b7e8de; }
button:disabled { opacity: .6; cursor: progress; }
select { padding: 4px 4px; max-width: 110px; }
.status { color: #c9d1d9; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 240px;
  background: rgba(16,21,28,.85); border-radius: 4px; padding: 2px 6px; }
.status:empty { display: none; }
.tag { pointer-events: auto; background: rgba(16,21,28,.9); border: 1px solid #3d4654; border-radius: 6px;
  padding: 4px 8px; color: #c9d1d9; white-space: pre-line; }
.tag:empty, select[hidden] { display: none; }
`

const fetchViaBackground = async (key: string): Promise<FetchVerdictMessageResponse> => {
  const raw: unknown = await chrome.runtime.sendMessage({ kind: "fetch-verdict", key })
  const parsed = fetchVerdictMessageResponseSchema.safeParse(raw)
  return parsed.success ? parsed.data : { ok: false, error: "background_no_response" }
}

const loadPrefs = async (): Promise<VerdictPrefs> => {
  try {
    const stored = (await chrome.storage.local.get(VERDICT_STORAGE_KEY))[VERDICT_STORAGE_KEY] as unknown
    if (typeof stored === "object" && stored !== null) {
      const enabled = Reflect.get(stored, "enabled") === true
      const sector = Reflect.get(stored, "sector")
      return { enabled, sector: typeof sector === "string" && sector in SECTOR_NAMES ? sector : "" }
    }
  } catch {
    // storage unavailable → default off
  }
  return { enabled: false, sector: "" }
}

const savePrefs = async (prefs: VerdictPrefs): Promise<void> => {
  await chrome.storage.local.set({ [VERDICT_STORAGE_KEY]: prefs })
}

export const mountVerdictOverlay = (): void => {
  if (document.getElementById(HOST_ID) !== null) return
  const host = document.createElement("div")
  host.id = HOST_ID
  const shadow = host.attachShadow({ mode: "closed" })
  shadow.innerHTML = `<style>${CSS}</style>
    <div class="box">
      <div class="tag" data-tag></div>
      <div class="row">
        <button type="button" data-toggle aria-pressed="false" title="차트 에이전트 판정 근거를 차트 위에 그린다 (레이아웃에 저장되지 않음)">판정 그리기</button>
        <select data-sector title="그릴 판정 갈래" hidden></select>
        <span class="status" data-status></span>
      </div>
    </div>`
  const button = shadow.querySelector<HTMLButtonElement>("[data-toggle]")
  const select = shadow.querySelector<HTMLSelectElement>("[data-sector]")
  const status = shadow.querySelector<HTMLElement>("[data-status]")
  const tag = shadow.querySelector<HTMLElement>("[data-tag]")
  if (button === null || select === null || status === null || tag === null) return

  const render = (view: VerdictView): void => {
    button.textContent = view.enabled ? "그리기 없애기" : "판정 그리기"
    button.setAttribute("aria-pressed", String(view.enabled))
    button.disabled = view.busy
    status.textContent = view.status
    status.title = view.status
    tag.textContent = view.enabled ? view.tag : ""
    const options = ["", ...view.sectors]
    const current = Array.from(select.options).map((option) => option.value).join(",")
    if (current !== options.join(",")) {
      select.replaceChildren(
        ...options.map((value) => {
          const option = document.createElement("option")
          option.value = value
          option.textContent = value === "" ? "전체" : (SECTOR_NAMES[value] ?? value)
          return option
        }),
      )
    }
    select.value = view.sector
    select.hidden = !view.enabled || view.sectors.length === 0
  }

  const controller = createVerdictController({
    fetchVerdict: fetchViaBackground,
    sendCommand: (command) => sendReplayCommand(command),
    loadPrefs,
    savePrefs,
    render,
  })
  button.addEventListener("click", () => void controller.toggle())
  select.addEventListener("change", () => void controller.setSector(select.value))
  document.addEventListener(PAGE_METADATA_EVENT, (event) => {
    if (!(event instanceof CustomEvent)) return
    const detail: unknown = event.detail
    if (typeof detail !== "object" || detail === null) return
    const symbol = Reflect.get(detail, "symbol")
    const resolution = Reflect.get(detail, "timeframe")
    const replayActive = Reflect.get(detail, "replayActive")
    if (typeof symbol !== "string" || symbol.length === 0 || typeof resolution !== "string") return
    void controller.onChart({ symbol, resolution, replayActive: replayActive === true })
  })
  document.documentElement.append(host)
  void controller.start()
}
