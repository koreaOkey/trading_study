// "매매 연습" tab v2: style → random big-move day → plan lock (big picture +
// trade plan) → trade on decision bars (scaled fills by the server engine)
// → finish → score. Stored apart from the journal (practice_replay).
import { createElement } from "./dom"
import type { ReplayCommand, ReplayLine } from "./bridgeProtocol"
import { practiceRequestMessageResponseSchema } from "./messageProtocol"
import {
  ALIGNMENT_LABEL,
  CLIENT_VERSION,
  EXIT_RULE_LABEL,
  FRACTIONS,
  PRESET_TAGS,
  alignmentOf,
  bankSummarySchema,
  currentCloseFor,
  describeFill,
  describePosition,
  describeScore,
  evaluateTimeChange,
  exchangeTime,
  holdEndSec,
  horizonLabel,
  isSwing,
  nextOpenAfter,
  parseNeedMore,
  parsePlan,
  parsePrice,
  practiceErrorLabel,
  presetsSchema,
  readFromSec,
  resolutionLabel,
  resolutionSeconds,
  sameResolution,
  scoringResolutionOf,
  sessionIndexAt,
  sessionViewSchema,
  stopPrice,
  symbolMatches,
  windowBounds,
} from "./practiceModel"
import type { IntegrityCode, LiveView, Preset, SessionView, SetupInfo } from "./practiceModel"
import { sendReplayCommand } from "./replayControl"
import type { ReplayBar, ReplayResult, ReplayStateView } from "./replayControl"
import { getSettings } from "./storage"

const levelRow = (kind: "entry" | "target", index: number): string => `
  <label>${kind === "entry" ? "진입가" : "목표가"} ${index}<input data-pr-${kind}-price inputmode="decimal" autocomplete="off" /></label>
  <label>비중 %<input data-pr-${kind}-weight inputmode="decimal" autocomplete="off" value="${kind === "entry" && index === 1 ? "100" : ""}" /></label>`

export const practicePanelMarkup = (): string => `
  <div class="fj-tab-panel fj-practice" data-tab-panel="practice" hidden>
    <div class="fj-csv-status" data-pr-status data-csv-state="unknown" role="status" aria-live="polite"></div>
    <section class="fj-section" data-pr-start>
      <div class="fj-section-title">새 판 · 과거 큰 움직임 날 무작위</div>
      <div class="fj-pr-line" data-pr-layout>레이아웃 확인 중…</div>
      <label class="fj-pr-check"><input type="checkbox" data-pr-layout-ok />
        지금 차트는 연습 전용 레이아웃이다 (종목·봉이 자동으로 바뀝니다)</label>
      <label class="fj-pr-check"><input type="checkbox" data-pr-dual disabled />
        2창 모드 (왼쪽 큰 흐름 · 오른쪽 판단 봉, 실험)</label>
      <div class="fj-grid">
        <label>매매 종류<select data-pr-style></select></label>
        <label>시장<select data-pr-market>
          <option value="any" selected>국장·미장</option>
          <option value="kr">국장</option>
          <option value="us">미장</option>
        </select></label>
        <label class="fj-field-wide" data-pr-setup-field hidden>셋업<select data-pr-setup>
          <option value="any" selected>전체 (돌파·눌림목·RSI(2) 고르게)</option>
          <option value="breakout">돌파</option>
          <option value="pullback">눌림목</option>
          <option value="rsi2">RSI(2) 과매도 반등</option>
        </select></label>
      </div>
      <button class="fj-register-csv" type="button" data-pr-new>문제 받기</button>
      <div class="fj-pr-line" data-pr-bank></div>
    </section>
    <section class="fj-section" data-pr-problem hidden>
      <div class="fj-section-title">문제</div>
      <div class="fj-pr-headline" data-pr-headline></div>
      <div class="fj-pr-result" data-pr-setup-box hidden></div>
      <div class="fj-pr-line" data-pr-replay></div>
      <button class="fj-register-csv" type="button" data-pr-prepare>차트 준비 (종목·큰 흐름 봉·리플레이 시작)</button>
    </section>
    <section class="fj-section" data-pr-plan hidden>
      <div class="fj-section-title" data-pr-plan-title>1단계 · 큰 그림과 매매 계획 (시가 전에 잠금)</div>
      <div class="fj-grid">
        <label>큰 흐름 봉<select data-pr-context></select></label>
        <label>판단 봉<select data-pr-decision></select></label>
        <label class="fj-field-wide" data-pr-exit-field hidden>청산 방식<select data-pr-exit></select></label>
        <label class="fj-field-wide" data-pr-horizon-field>평가 기간<select data-pr-horizon></select></label>
      </div>
      <div class="fj-field-label">큰 흐름</div>
      <div class="fj-segments" role="group" data-pr-trend>
        <button type="button" data-value="up">상승</button>
        <button type="button" data-value="down">하락</button>
        <button type="button" data-value="range">박스</button>
      </div>
      <div class="fj-field-label" data-pr-today-label>오늘 예상 (오늘 시가 대비 종가)</div>
      <div class="fj-segments" role="group" data-pr-today>
        <button type="button" data-value="up">오름</button>
        <button type="button" data-value="down">내림</button>
        <button type="button" data-value="range">박스</button>
      </div>
      <div class="fj-pr-line" data-pr-align>큰 흐름과 방향: -</div>
      <div class="fj-field-label">매매 계획</div>
      <div class="fj-segments" role="group" data-pr-side>
        <button type="button" data-value="long">롱</button>
        <button type="button" data-value="short">숏</button>
        <button type="button" data-value="watch">관망</button>
      </div>
      <div data-pr-orders>
        <div class="fj-grid">${levelRow("entry", 1)}${levelRow("entry", 2)}${levelRow("entry", 3)}</div>
        <div class="fj-grid">
          <label class="fj-field-wide" data-pr-stop-choice-field hidden>손절 기준<select data-pr-stop-choice></select></label>
          <label class="fj-field-wide">손절가 (포지션 전체)<input data-pr-plan-stop inputmode="decimal" autocomplete="off" /></label>
        </div>
        <div class="fj-pr-line" data-pr-stop-note hidden></div>
        <div class="fj-grid">${levelRow("target", 1)}${levelRow("target", 2)}</div>
      </div>
      <div class="fj-pr-tags" data-pr-plan-tags></div>
      <input class="fj-pr-input" data-pr-scenario maxlength="300" placeholder="시나리오 한 줄" autocomplete="off" />
      <button class="fj-register-csv" type="button" data-pr-lock>계획 잠금 → 매매 시작</button>
    </section>
    <section class="fj-section" data-pr-trade hidden>
      <div class="fj-section-title">2단계 · 매매</div>
      <div class="fj-pr-headline" data-pr-bar></div>
      <div class="fj-pr-line" data-pr-position></div>
      <div class="fj-pr-orders" data-pr-pending></div>
      <div class="fj-pr-controls">
        <button class="fj-register-csv" type="button" data-pr-step>한 봉 ▶</button>
        <button class="fj-register-csv" type="button" data-pr-play>자동 ⏯</button>
        <button class="fj-register-csv" type="button" data-pr-session-end>이 장 끝까지</button>
        <button class="fj-register-csv" type="button" data-pr-next-session>다음 장 시작</button>
      </div>
      <div class="fj-segments" role="group" data-pr-fraction>
        ${FRACTIONS.map((f) => `<button type="button" data-value="${f}">${Math.round(f * 100)}%</button>`).join("")}
      </div>
      <div class="fj-pr-controls">
        <button class="fj-register-csv fj-pr-long" type="button" data-pr-buy>매수</button>
        <button class="fj-register-csv fj-pr-short" type="button" data-pr-sell>매도</button>
      </div>
      <div class="fj-pr-controls">
        <input class="fj-pr-input" data-pr-stop inputmode="decimal" placeholder="새 손절가" autocomplete="off" />
        <button class="fj-register-csv" type="button" data-pr-move-stop>손절 이동</button>
      </div>
      <div class="fj-pr-tags" data-pr-tags></div>
      <input class="fj-pr-input" data-pr-note maxlength="300" placeholder="이유 (자유 입력)" autocomplete="off" />
      <div class="fj-pr-result" data-pr-fills></div>
      <button class="fj-register-csv fj-register-csv-secondary" type="button" data-pr-finish>판 끝내기 (평가 기간 끝까지 진행 후 채점)</button>
      <div class="fj-pr-line" data-pr-swing-hint hidden>스윙: 계획 주문은 D1부터 걸립니다. D0 종가에 바로 사려면 지금(D0 봉) 매수를 누르세요.</div>
    </section>
    <section class="fj-section" data-pr-result hidden>
      <div class="fj-section-title">채점</div>
      <div class="fj-pr-result" data-pr-score></div>
      <div class="fj-pr-controls">
        <button class="fj-register-csv" type="button" data-pr-reset>새 문제</button>
        <button class="fj-register-csv fj-register-csv-secondary" type="button" data-pr-stop-replay>리플레이 끝내기</button>
      </div>
    </section>
  </div>`

const SESSION_KEY = "practiceSessionId"
const LAYOUT_KEY = "practiceLayoutName"
const POLL_MS = 400
const LINE_COLORS = { entry: "#7170ff", target: "#10b981", stop: "#ff6363", average: "#fbbf24" } as const

class PracticeApiError extends Error {}

const practiceCall = async (method: "GET" | "POST", path: string, body?: unknown): Promise<unknown> => {
  const settings = await getSettings()
  const raw: unknown = await chrome.runtime.sendMessage({
    kind: "practice-request",
    settings,
    method,
    path,
    ...(body === undefined ? {} : { body }),
  })
  const parsed = practiceRequestMessageResponseSchema.parse(raw)
  if (!parsed.ok) throw new PracticeApiError(parsed.error)
  return parsed.body
}

const sessionCall = async (method: "GET" | "POST", path: string, body?: unknown): Promise<SessionView> =>
  sessionViewSchema.parse(await practiceCall(method, path, body))

const storageGet = async (key: string): Promise<string | null> => {
  try {
    const stored = await chrome.storage.local.get(key)
    const value: unknown = stored[key]
    return typeof value === "string" ? value : null
  } catch {
    return null
  }
}

const storageSet = async (key: string, value: string | null): Promise<void> => {
  try {
    if (value === null) await chrome.storage.local.remove(key)
    else await chrome.storage.local.set({ [key]: value })
  } catch {
    // per-browser convenience only
  }
}

const describeError = (error: unknown): string =>
  practiceErrorLabel(error instanceof Error ? error.message : String(error))

const snapshotOf = (state: ReplayStateView, bar: ReplayBar | null = state.lastBar) => ({
  replay_time_s: state.currentTimeSec ?? (bar === null ? 0 : bar[0]),
  resolution: state.resolution,
  ...(bar === null
    ? {}
    : { bar: { time_s: bar[0], open: bar[1], high: bar[2], low: bar[3], close: bar[4], volume: bar[5] } }),
})

const linesFor = (live: LiveView): ReplayLine[] => {
  const lines: ReplayLine[] = live.pending.map((order) => ({
    price: order.price,
    color: order.kind === "entry" ? LINE_COLORS.entry : LINE_COLORS.target,
    text: `${order.order_id} ${Math.round(Math.abs(order.units) * 100)}%`,
  }))
  if (live.stop !== null) lines.push({ price: live.stop, color: LINE_COLORS.stop, text: "손절" })
  if (live.position_units !== 0 && live.average_price !== null) {
    lines.push({ price: live.average_price, color: LINE_COLORS.average, text: "평단" })
  }
  return lines
}

const fillSelect = (select: HTMLSelectElement | null, values: readonly (string | number)[], label: (v: string) => string): void => {
  if (select === null) return
  select.replaceChildren(
    ...values.map((value, index) => {
      const option = document.createElement("option")
      option.value = String(value)
      option.textContent = label(String(value))
      option.selected = index === 0
      return option
    }),
  )
}

export const bindPracticeTab = (root: HTMLElement): void => {
  const q = <T extends HTMLElement>(selector: string): T | null => root.querySelector<T>(selector)
  const qa = <T extends HTMLElement>(selector: string): T[] => Array.from(root.querySelectorAll<T>(selector))
  const status = q<HTMLElement>("[data-pr-status]")
  const sections = {
    start: q<HTMLElement>("[data-pr-start]"),
    problem: q<HTMLElement>("[data-pr-problem]"),
    plan: q<HTMLElement>("[data-pr-plan]"),
    trade: q<HTMLElement>("[data-pr-trade]"),
    result: q<HTMLElement>("[data-pr-result]"),
  }
  const layoutLine = q<HTMLElement>("[data-pr-layout]")
  const layoutOk = q<HTMLInputElement>("[data-pr-layout-ok]")
  const dualToggle = q<HTMLInputElement>("[data-pr-dual]")
  const styleSelect = q<HTMLSelectElement>("[data-pr-style]")
  const marketSelect = q<HTMLSelectElement>("[data-pr-market]")
  const setupSelect = q<HTMLSelectElement>("[data-pr-setup]")
  const setupField = q<HTMLElement>("[data-pr-setup-field]")
  const setupBox = q<HTMLElement>("[data-pr-setup-box]")
  const exitSelect = q<HTMLSelectElement>("[data-pr-exit]")
  const exitField = q<HTMLElement>("[data-pr-exit-field]")
  const horizonField = q<HTMLElement>("[data-pr-horizon-field]")
  const stopChoiceSelect = q<HTMLSelectElement>("[data-pr-stop-choice]")
  const stopChoiceField = q<HTMLElement>("[data-pr-stop-choice-field]")
  const stopNote = q<HTMLElement>("[data-pr-stop-note]")
  const planStopInput = q<HTMLInputElement>("[data-pr-plan-stop]")
  const contextSelect = q<HTMLSelectElement>("[data-pr-context]")
  const decisionSelect = q<HTMLSelectElement>("[data-pr-decision]")
  const horizonSelect = q<HTMLSelectElement>("[data-pr-horizon]")
  const bankLine = q<HTMLElement>("[data-pr-bank]")
  const headline = q<HTMLElement>("[data-pr-headline]")
  const replayLine = q<HTMLElement>("[data-pr-replay]")
  const alignLine = q<HTMLElement>("[data-pr-align]")
  const ordersBox = q<HTMLElement>("[data-pr-orders]")
  const barLine = q<HTMLElement>("[data-pr-bar]")
  const positionLine = q<HTMLElement>("[data-pr-position]")
  const pendingBox = q<HTMLElement>("[data-pr-pending]")
  const fillsBox = q<HTMLElement>("[data-pr-fills]")
  const stopInput = q<HTMLInputElement>("[data-pr-stop]")
  const noteInput = q<HTMLInputElement>("[data-pr-note]")
  const scenarioInput = q<HTMLInputElement>("[data-pr-scenario]")
  const scoreBox = q<HTMLElement>("[data-pr-score]")

  let presets: Preset[] = []
  let session: SessionView | null = null
  let replay: ReplayStateView | null = null
  let previousTime: number | null = null
  const lastSynced: Record<string, number> = {}
  let lineIds: string[] = []
  let lineSignature = ""
  let busy = false
  let polling = false
  let fastForwarding = false
  let prepared = false
  let dual = false
  let fraction = 1
  let d0Close: number | null = null
  let historyRows: ReplayBar[] = []
  const sentIntegrity = new Set<string>()
  const planTags = new Set<string>()
  const tradeTags = new Set<string>()
  const choice = { trend: "", today: "", side: "" }

  const setStatus = (message: string, state = "unknown"): void => {
    if (status === null) return
    status.textContent = message
    status.dataset["csvState"] = state
  }

  const decisionRes = (): string => session?.plan?.decision_resolution ?? decisionSelect?.value ?? "1"
  const contextRes = (): string => session?.plan?.context_resolution ?? contextSelect?.value ?? "240"
  const chartFor = (phase: "context" | "decision"): number | null => (dual ? (phase === "context" ? 0 : 1) : null)
  const activeChart = (): number | null => chartFor(session?.phase === "trading" ? "decision" : "context")

  const command = async (cmd: ReplayCommand, chart: number | null = activeChart()): Promise<ReplayResult> => {
    const result = await sendReplayCommand(cmd, chart)
    if (result.state !== null) replay = result.state
    if (!result.ok) throw new Error(result.error ?? "replay_command_failed")
    return result
  }

  // ── chips & segments ──
  const bindTags = (selector: string, selected: Set<string>): void => {
    const box = q<HTMLElement>(selector)
    if (box === null) return
    box.replaceChildren(
      ...PRESET_TAGS.map((tag) => {
        const button = createElement("button", "fj-pr-tag", tag)
        button.type = "button"
        button.addEventListener("click", (event) => {
          if (!event.isTrusted) return
          if (selected.has(tag)) selected.delete(tag)
          else selected.add(tag)
          button.dataset["selected"] = selected.has(tag) ? "true" : "false"
          button.setAttribute("aria-pressed", selected.has(tag) ? "true" : "false")
        })
        return button
      }),
    )
  }
  bindTags("[data-pr-plan-tags]", planTags)
  bindTags("[data-pr-tags]", tradeTags)

  const selectSegment = (group: HTMLElement, value: string): void => {
    for (const button of Array.from(group.querySelectorAll<HTMLButtonElement>("button"))) {
      const on = button.dataset["value"] === value
      button.dataset["selected"] = on ? "true" : "false"
      button.setAttribute("aria-pressed", on ? "true" : "false")
    }
  }
  const bindSegments = (selector: string, onPick: (value: string) => void): void => {
    const group = q<HTMLElement>(selector)
    if (group === null) return
    for (const button of Array.from(group.querySelectorAll<HTMLButtonElement>("button"))) {
      button.addEventListener("click", (event) => {
        if (!event.isTrusted) return
        const value = button.dataset["value"] ?? ""
        selectSegment(group, value)
        onPick(value)
      })
    }
  }
  const renderAlignment = (): void => {
    if (alignLine !== null) {
      alignLine.textContent = `큰 흐름과 방향: ${ALIGNMENT_LABEL[alignmentOf(choice.trend, choice.today)]}`
    }
  }
  bindSegments("[data-pr-trend]", (v) => {
    choice.trend = v
    renderAlignment()
  })
  bindSegments("[data-pr-today]", (v) => {
    choice.today = v
    renderAlignment()
  })
  bindSegments("[data-pr-side]", (v) => {
    choice.side = v
    if (ordersBox !== null) ordersBox.hidden = v === "watch"
  })
  bindSegments("[data-pr-fraction]", (v) => {
    fraction = Number(v) || 1
  })
  const fractionGroup = q<HTMLElement>("[data-pr-fraction]")
  if (fractionGroup !== null) selectSegment(fractionGroup, "1")

  const orderedHorizons = (preset: Preset, first: number): number[] =>
    [...preset.horizons].sort((a, b) => (a === first ? -1 : b === first ? 1 : a - b))

  const applyPreset = (preset: Preset | undefined, setup: SetupInfo | null = null): void => {
    if (preset === undefined) return
    const swing = preset.style === "swing"
    if (setupField !== null) setupField.hidden = !swing
    fillSelect(contextSelect, preset.context_resolutions, resolutionLabel)
    fillSelect(decisionSelect, setup?.decision_resolutions ?? preset.decision_resolutions, resolutionLabel)
    const first = setup?.default_horizon ?? preset.default_horizon
    fillSelect(horizonSelect, orderedHorizons(preset, first), (v) =>
      v === "1" ? "당일 (D0 안에 청산)" : swing ? `${v}거래일 보유 (D1~D${v})` : `${v}거래일 이내`,
    )
    if (exitField !== null) exitField.hidden = !swing
    if (swing && exitSelect !== null) {
      const rules = ["fixed", ...(preset.trend_exits ?? [])] as (keyof typeof EXIT_RULE_LABEL)[]
      const ordered = setup?.recommend_trend_exit === true ? [...rules.slice(1), "fixed" as const] : rules
      fillSelect(exitSelect, ordered, (v) => {
        const label = EXIT_RULE_LABEL[v as keyof typeof EXIT_RULE_LABEL] ?? v
        return v === "ma20" && setup?.recommend_trend_exit === true ? `${label} · 추천` : label
      })
    }
    if (stopChoiceField !== null) stopChoiceField.hidden = !swing || setup === null
    if (setup !== null) fillSelect(stopChoiceSelect, setup.stops.map((c) => c.key), (v) => setup.stops.find((c) => c.key === v)?.label ?? v)
    if (stopNote !== null) {
      stopNote.hidden = !swing || !setup?.stop_note
      stopNote.textContent = setup?.stop_note ?? ""
    }
    const todayLabel = q<HTMLElement>("[data-pr-today-label]")
    if (todayLabel !== null) todayLabel.textContent = swing ? "평가 기간 예상 (D0 종가 대비 끝 종가)" : "오늘 예상 (오늘 시가 대비 종가)"
    const planTitle = q<HTMLElement>("[data-pr-plan-title]")
    if (planTitle !== null) {
      planTitle.textContent = swing ? "1단계 · 큰 그림과 매매 계획 (D0 종가를 보고 D1 전에 잠금)" : "1단계 · 큰 그림과 매매 계획 (시가 전에 잠금)"
    }
    syncExitVisibility()
  }

  const currentSetup = (): SetupInfo | null => session?.problem.setup ?? null
  const selectedStopChoice = () => currentSetup()?.stops.find((c) => c.key === stopChoiceSelect?.value)
  const syncExitVisibility = (): void => {
    if (horizonField !== null) horizonField.hidden = (exitSelect?.value ?? "fixed") !== "fixed" && !(exitField?.hidden ?? true)
  }
  const prefillSwingPlan = (): void => {
    if (session === null || !isSwing(session) || d0Close === null) return
    const entry = q<HTMLInputElement>("[data-pr-entry-price]")
    if (entry !== null && entry.value.trim() === "") entry.value = String(d0Close)
    const choice = selectedStopChoice()
    if (planStopInput !== null) {
      const price = stopPrice(choice, d0Close)
      planStopInput.value = price === null ? "" : String(price)
      planStopInput.disabled = choice?.ratio === null
      planStopInput.placeholder = choice?.ratio === null ? "손절 없음 (1R = 2ATR)" : ""
    }
  }
  exitSelect?.addEventListener("change", () => syncExitVisibility())
  stopChoiceSelect?.addEventListener("change", () => prefillSwingPlan())
  contextSelect?.addEventListener("change", (event) => {
    if (!event.isTrusted || session?.phase !== "issued" || !prepared) return
    void command({ op: "resolution", resolution: contextRes() }, chartFor("context")).catch((error: unknown) =>
      setStatus(describeError(error), "error"),
    )
  })

  // ── rendering ──
  const show = (name: keyof typeof sections, visible: boolean): void => {
    const section = sections[name]
    if (section !== null) section.hidden = !visible
  }

  const renderLive = (): void => {
    if (session === null) return
    const market = session.problem.market
    const state = replay
    if (replayLine !== null && state !== null) {
      const time = state.currentTimeSec
      const index = time === null ? null : sessionIndexAt(session, time)
      replayLine.textContent =
        `차트 ${state.symbol || "?"} · ${resolutionLabel(state.resolution || "?")} · ` +
        (state.replayStarted ? `리플레이 ${time === null ? "-" : exchangeTime(time, market)}${index === null ? "" : ` (D${index})`}` : "리플레이 꺼짐")
    }
    const bar = state?.lastBar ?? null
    if (barLine !== null) {
      const index = bar === null ? null : sessionIndexAt(session, bar[0])
      barLine.textContent =
        bar === null
          ? "봉 없음"
          : `${index === null ? "" : `D${index} `}${exchangeTime(bar[0], market)} · 종가 ${bar[4]} (고 ${bar[2]} / 저 ${bar[3]})` +
            (state !== null && !sameResolution(state.resolution, decisionRes())
              ? ` · ⚠ 판단 봉(${resolutionLabel(decisionRes())})으로 바꿔야 주문 가능`
              : "")
    }
    const live = session.live
    if (live === null) return
    if (positionLine !== null) positionLine.textContent = describePosition(live)
    if (pendingBox !== null) {
      pendingBox.replaceChildren(
        ...live.pending.map((order) => {
          const row = createElement("div", "fj-pr-order")
          const label = createElement(
            "span",
            "fj-pr-line",
            `${order.order_id} ${order.kind === "entry" ? "진입" : "목표"} ${order.units > 0 ? "매수" : "매도"} ` +
              `${Math.round(Math.abs(order.units) * 100)}% @ ${order.price}`,
          )
          const cancel = createElement("button", "fj-pr-tag", "취소")
          cancel.type = "button"
          cancel.addEventListener("click", guarded(async () => intentCall({ kind: "cancel", order_id: order.order_id })))
          row.append(label, cancel)
          return row
        }),
      )
    }
    if (fillsBox !== null) {
      fillsBox.replaceChildren(
        ...live.fills.slice(-6).map((fill) => createElement("div", "fj-pr-score-line", describeFill(fill, market))),
      )
    }
  }

  const render = (): void => {
    const phase = session?.phase ?? null
    show("start", phase === null)
    show("problem", phase === "issued" || phase === "trading")
    show("plan", phase === "issued")
    show("trade", phase === "trading")
    show("result", phase === "finished")
    const prepareButton = q<HTMLButtonElement>("[data-pr-prepare]")
    if (prepareButton !== null) prepareButton.hidden = phase !== "issued"
    if (session !== null && headline !== null) {
      const p = session.problem
      headline.textContent =
        `${session.preset.label} · ${p.market === "kr" ? "국장" : "미장"} ${p.kind === "etf" ? "ETF" : "종목"} · ` +
        `${p.tv_symbol}${p.name ? ` ${p.name}` : ""} · D0 ${p.day}` +
        (session.plan ? ` · 판단 ${resolutionLabel(session.plan.decision_resolution)} · ${horizonLabel(session.plan)}` : "") +
        (session.skipped ? " · ⚠ 건너뜀(통계 제외)" : "")
    }
    const setup = session?.problem.setup ?? null
    if (setupBox !== null) {
      setupBox.hidden = setup === null || phase === null
      if (setup !== null) {
        setupBox.replaceChildren(
          createElement("div", "fj-pr-score-line", `셋업 · ${setup.label}`),
          ...setup.conditions.map((line) => createElement("div", "fj-pr-score-line", `· ${line}`)),
          createElement("div", "fj-pr-score-line", (setup.no_edge ? "⚠ " : "") + setup.backtest),
        )
      }
    }
    const swing = session !== null && isSwing(session)
    for (const selector of ["[data-pr-session-end]", "[data-pr-next-session]"]) {
      const button = q<HTMLButtonElement>(selector)
      if (button !== null) button.hidden = swing
    }
    const hint = q<HTMLElement>("[data-pr-swing-hint]")
    if (hint !== null) hint.hidden = !swing
    if (phase === "finished" && session !== null && scoreBox !== null) {
      scoreBox.replaceChildren(...describeScore(session).map((line) => createElement("div", "fj-pr-score-line", line)))
    }
    renderLive()
  }

  const refreshLines = async (): Promise<void> => {
    const live = session?.phase === "trading" ? session.live : null
    const lines = live === null ? [] : linesFor(live)
    const signature = JSON.stringify(lines)
    if (signature === lineSignature) return
    lineSignature = signature
    try {
      if (lineIds.length > 0) await command({ op: "erase", ids: lineIds }, chartFor("decision"))
      lineIds = []
      if (lines.length > 0) lineIds = [...(await command({ op: "draw", lines }, chartFor("decision"))).ids]
    } catch {
      // cosmetic — trading continues without lines
    }
  }

  const applySession = async (next: SessionView): Promise<void> => {
    session = next
    render()
    await refreshLines()
  }

  const refreshStartInfo = async (): Promise<void> => {
    try {
      const result = await sendReplayCommand({ op: "state" }, null)
      if (result.state !== null) replay = result.state
      const remembered = await storageGet(LAYOUT_KEY)
      if (layoutLine !== null) {
        layoutLine.textContent =
          result.state === null
            ? "TradingView 차트 정보를 읽지 못했습니다"
            : `레이아웃: ${result.state.layoutName ?? "(이름 못 읽음)"} · 차트 ${result.state.chartsCount}개`
      }
      if (layoutOk !== null && result.state?.layoutName != null && remembered === result.state.layoutName) layoutOk.checked = true
      if (dualToggle !== null) dualToggle.disabled = (result.state?.chartsCount ?? 1) < 2
    } catch {
      // informational only
    }
    try {
      presets = presetsSchema.parse(await practiceCall("GET", "/api/practice/styles/v3"))
      if (styleSelect !== null) {
        styleSelect.replaceChildren(
          ...presets.map((preset) => {
            const option = document.createElement("option")
            option.value = preset.style
            option.textContent = preset.enabled ? preset.label : `${preset.label} (준비 중)`
            option.disabled = !preset.enabled
            return option
          }),
        )
        styleSelect.value = presets.find((p) => p.enabled)?.style ?? "scalp"
      }
      const summary = bankSummarySchema.parse(await practiceCall("GET", `/api/practice/bank?style=${styleSelect?.value ?? "scalp"}`))
      if (bankLine !== null) {
        bankLine.textContent = summary.available
          ? `문제 ${summary.total}개 (국장 ${summary.by_market["kr"] ?? 0} · 미장 ${summary.by_market["us"] ?? 0})` +
            (summary.by_setup
              ? ` · 돌파 ${summary.by_setup["breakout"] ?? 0} · 눌림목 ${summary.by_setup["pullback"] ?? 0} · RSI(2) ${summary.by_setup["rsi2"] ?? 0}`
              : "") +
            ` · 푼 문제 ${summary.played}`
          : "문제 모음 없음 — spark에서 build_practice_bank.py 실행 필요"
      }
    } catch (error) {
      if (bankLine !== null) bankLine.textContent = describeError(error)
    }
  }

  const reportIntegrity = async (code: IntegrityCode, detail: string): Promise<void> => {
    if (session === null || session.phase === "finished" || sentIntegrity.has(code)) return
    sentIntegrity.add(code)
    try {
      await applySession(
        await sessionCall("POST", `/api/practice/sessions/${session.session_id}/integrity`, {
          code,
          detail: detail.slice(0, 200),
          replay_time_s: replay?.currentTimeSec ?? null,
        }),
      )
      setStatus(`⚠ 무결성: ${code} — 이 판은 누적 통계에서 빠집니다`, "warning")
    } catch (error) {
      sentIntegrity.delete(code)
      setStatus(describeError(error), "error")
    }
  }

  // Upload bars the replay revealed since the last sync (1-minute bars when
  // the chart is on 1 minute, otherwise decision bars for the live view).
  const syncBars = async (state: ReplayStateView): Promise<void> => {
    if (session === null || session.phase !== "trading") return
    const last = state.lastBar
    if (last === null) return
    const scoring = scoringResolutionOf(session)
    const resolution = sameResolution(state.resolution, scoring)
      ? scoring
      : sameResolution(state.resolution, decisionRes())
        ? decisionRes()
        : null
    if (resolution === null) return
    const earliest = readFromSec(session, resolution)
    const from = Math.max((lastSynced[resolution] ?? earliest - 1) + 1, earliest)
    const to = Math.min(last[0], holdEndSec(session))
    if (to < from) return
    const read = await command({ op: "readBars", fromSec: from, toSec: to }, chartFor("decision"))
    lastSynced[resolution] = to
    if (read.rows.length === 0) return
    await applySession(
      await sessionCall("POST", `/api/practice/sessions/${session.session_id}/bars`, {
        resolution,
        bars: read.rows,
      }),
    )
  }

  const poll = async (): Promise<void> => {
    if (polling || session === null || session.phase === "finished") return
    polling = true
    try {
      const result = await sendReplayCommand({ op: "state" }, activeChart())
      if (result.state === null) return
      replay = result.state
      const state = result.state
      const opens = windowBounds(session).map((w) => w.open)
      if (session.phase === "trading" && !fastForwarding) {
        if (!symbolMatches(state.symbol, session.problem.tv_symbol)) {
          await reportIntegrity("symbol_changed", `${state.symbol} ≠ ${session.problem.tv_symbol}`)
        } else if (!state.replayStarted) {
          await reportIntegrity("replay_stopped", "replay stopped during trading")
        }
      }
      if (prepared && symbolMatches(state.symbol, session.problem.tv_symbol) && state.replayStarted) {
        const code = evaluateTimeChange(previousTime, state.currentTimeSec, {
          phase: session.phase === "trading" ? "trading" : "issued",
          opens,
          resolution: state.resolution,
          suspended: fastForwarding,
          lockWindow: isSwing(session) ? 1 : 0,
        })
        if (code !== null) await reportIntegrity(code, `${previousTime ?? "-"} → ${state.currentTimeSec ?? "-"}`)
        previousTime = state.currentTimeSec
        if (session.phase === "trading" && !fastForwarding && !busy) await syncBars(state)
      }
      renderLive()
    } catch (error) {
      setStatus(describeError(error), "error")
    } finally {
      polling = false
    }
  }
  window.setInterval(() => void poll(), POLL_MS)

  // ── actions ──
  function guarded(handler: () => Promise<void>) {
    return (event: Event): void => {
      if (!event.isTrusted || busy) return
      busy = true
      void handler()
        .catch((error: unknown) => setStatus(describeError(error), "error"))
        .finally(() => {
          busy = false
          render()
        })
    }
  }
  const on = (selector: string, handler: () => Promise<void>): void => {
    q<HTMLButtonElement>(selector)?.addEventListener("click", guarded(handler))
  }

  const decisionState = async (): Promise<ReplayStateView> => {
    const state = (await command({ op: "state" }, chartFor("decision"))).state
    if (state === null || state.lastBar === null) throw new Error("tradingview_api_unavailable")
    if (!sameResolution(state.resolution, decisionRes())) throw new Error("resolution_mismatch")
    return state
  }

  async function intentCall(body: Record<string, unknown>): Promise<void> {
    if (session === null) return
    const state = await decisionState()
    await syncBars(state)
    await applySession(
      await sessionCall("POST", `/api/practice/sessions/${session.session_id}/intents`, {
        ...body,
        replay: snapshotOf(state),
      }),
    )
  }

  const resetLocal = (): void => {
    previousTime = null
    for (const key of Object.keys(lastSynced)) delete lastSynced[key]
    lineIds = []
    lineSignature = ""
    d0Close = null
    historyRows = []
    prepared = false
    fastForwarding = false
    sentIntegrity.clear()
  }

  const fastForward = async (untilSec: number, label: string): Promise<void> => {
    fastForwarding = true
    try {
      setStatus(`${label} 진행 중…`, "unknown")
      const now = replay?.currentTimeSec ?? untilSec
      const step = Math.max(60, resolutionSeconds(replay?.resolution ?? "1"))
      // regular-session bars only; a generous bound, the bridge stops at untilSec
      const maxSteps = Math.min(4_000, Math.ceil(Math.max(0, untilSec - now) / step) + 60)
      await command({ op: "fastForward", untilSec, maxSteps }, chartFor("decision"))
      previousTime = replay?.currentTimeSec ?? previousTime
      if (replay !== null) await syncBars(replay)
      setStatus(`${label} 완료`, "ready")
    } finally {
      fastForwarding = false
    }
  }

  styleSelect?.addEventListener("change", () => {
    applyPreset(presets.find((p) => p.style === styleSelect.value))
    void practiceCall("GET", `/api/practice/bank?style=${styleSelect.value}`)
      .then((raw) => {
        const summary = bankSummarySchema.parse(raw)
        if (bankLine !== null) {
          bankLine.textContent = summary.available
            ? `문제 ${summary.total}개 · 푼 문제 ${summary.played}`
            : "문제 모음 없음 — spark에서 문제 모음 스크립트 실행 필요"
        }
      })
      .catch((error: unknown) => {
        if (bankLine !== null) bankLine.textContent = describeError(error)
      })
  })

  on("[data-pr-new]", async () => {
    if (layoutOk?.checked !== true) {
      setStatus("연습 전용 레이아웃인지 먼저 확인하세요 (자동으로 종목이 바뀝니다)", "warning")
      return
    }
    if (replay?.layoutName != null) await storageSet(LAYOUT_KEY, replay.layoutName)
    dual = dualToggle?.checked === true && !dualToggle.disabled
    resetLocal()
    const next = await sessionCall("POST", "/api/practice/sessions", {
      market: marketSelect?.value ?? "any",
      style: styleSelect?.value ?? "scalp",
      setup: setupSelect?.value ?? "any",
      client_version: CLIENT_VERSION,
    })
    applyPreset(next.preset, next.problem.setup ?? null)
    await applySession(next)
    await storageSet(SESSION_KEY, next.session_id)
    setStatus("문제를 받았습니다 — 차트 준비를 누르세요", "ready")
  })

  // Swing: daily bars up to D0 on the chart → D0 close + MA history.
  async function readSwingHistory(chart: number | null): Promise<void> {
    if (session === null) return
    const bounds = windowBounds(session)
    const d0Open = bounds[0]?.open ?? 0
    const state = (await command({ op: "state" }, chart)).state
    if (state === null || !sameResolution(state.resolution, "D")) return
    const read = await command({ op: "readBars", fromSec: d0Open - 200 * 86_400, toSec: (bounds[0]?.close ?? d0Open) }, chart)
    historyRows = [...read.rows]
    const last = historyRows.at(-1) ?? null
    d0Close = last === null ? null : last[4]
    prefillSwingPlan()
  }

  on("[data-pr-prepare]", async () => {
    if (session === null) return
    setStatus("차트 준비 중…", "unknown")
    const symbol = session.problem.tv_symbol
    const start = session.problem.replay_start_ms
    if (dual) {
      await command({ op: "setup", symbol, resolution: contextRes() }, 0)
      await command({ op: "setup", symbol, resolution: decisionSelect?.value ?? "1" }, 1)
      await command({ op: "start", timeMs: start }, 0)
      const right = await sendReplayCommand({ op: "state" }, 1)
      const target = Math.floor(start / 1000)
      if (!(right.state?.currentTimeSec != null && right.state.currentTimeSec <= target)) {
        await command({ op: "start", timeMs: start }, 1)
      }
    } else if (isSwing(session)) {
      // Daily first: D0 close (plan prefill) and the history for the MAs.
      await command({ op: "setup", symbol, resolution: "D" }, null)
      await command({ op: "start", timeMs: start }, null)
      await readSwingHistory(null)
      if (!sameResolution(contextRes(), "D")) await command({ op: "resolution", resolution: contextRes() }, null)
    } else {
      await command({ op: "setup", symbol, resolution: contextRes() }, null)
      await command({ op: "start", timeMs: start }, null)
    }
    if (dual && isSwing(session)) await readSwingHistory(0)
    prepared = true
    previousTime = replay?.currentTimeSec ?? null
    setStatus("준비됨 — 큰 그림을 보고 계획을 잠그세요 (잠그기 전엔 앞으로 진행하지 마세요)", "ready")
  })

  on("[data-pr-lock]", async () => {
    if (session === null) return
    if (!choice.trend || !choice.today) {
      setStatus("큰 흐름과 오늘 예상을 고르세요", "warning")
      return
    }
    const rows = (kind: "entry" | "target") => {
      const prices = qa<HTMLInputElement>(`[data-pr-${kind}-price]`)
      const weights = qa<HTMLInputElement>(`[data-pr-${kind}-weight]`)
      return prices.map((input, i) => ({ price: input.value, weight: weights[i]?.value ?? "" }))
    }
    const swing = isSwing(session)
    const noStop = swing && selectedStopChoice()?.ratio === null
    const exitRule = swing ? (exitSelect?.value ?? "fixed") : "fixed"
    const parsed = parsePlan({
      side: choice.side as "long" | "short" | "watch" | "",
      entries: rows("entry"),
      stop: planStopInput?.value ?? "",
      targets: rows("target"),
      noStop,
    })
    if (!parsed.ok) {
      setStatus(parsed.error, "warning")
      return
    }
    const state = (await command({ op: "state" }, chartFor("context"))).state
    if (state === null) throw new Error("tradingview_api_unavailable")
    const locked = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/plan`, {
      trend: choice.trend,
      today: choice.today,
      side: choice.side,
      entries: parsed.entries,
      stop: parsed.stop,
      targets: parsed.targets,
      horizon_days: exitRule === "fixed" ? Number(horizonSelect?.value ?? 0) || null : null,
      decision_resolution: decisionSelect?.value ?? null,
      context_resolution: contextSelect?.value ?? null,
      ...(swing ? { exit_rule: exitRule, no_stop: noStop && choice.side !== "watch" } : {}),
      tags: [...planTags],
      scenario: scenarioInput?.value.trim() ?? "",
      replay: snapshotOf(state, null),
    })
    if (!dual) await command({ op: "resolution", resolution: locked.plan?.decision_resolution ?? "1" }, null)
    const after = (await command({ op: "state" }, chartFor("decision"))).state
    previousTime = after?.currentTimeSec ?? previousTime
    await applySession(locked)
    if (swing && historyRows.length > 0) {
      // MA history before D0 (+ D0 itself when scoring on daily bars)
      await applySession(
        await sessionCall("POST", `/api/practice/sessions/${locked.session_id}/bars`, { resolution: "D", bars: historyRows }),
      )
      lastSynced["D"] = historyRows.at(-1)?.[0] ?? 0
    }
    setStatus(`잠김 — ${resolutionLabel(decisionRes())}에서 진행하며 매매하세요`, "ready")
  })

  on("[data-pr-step]", async () => {
    await command({ op: "step", count: 1 }, chartFor("decision"))
  })
  on("[data-pr-play]", async () => {
    await command({ op: "autoplay", delayMs: null }, chartFor("decision"))
  })
  on("[data-pr-session-end]", async () => {
    if (session === null || replay?.lastBar == null) return
    const close = currentCloseFor(session, replay.lastBar[0])
    if (close === null) {
      setStatus("지금은 장 사이입니다 — 다음 장 시작을 누르세요", "warning")
      return
    }
    await fastForward(close - resolutionSeconds(replay.resolution), "이 장 끝까지")
  })
  on("[data-pr-next-session]", async () => {
    if (session === null) return
    const now = replay?.lastBar?.[0] ?? replay?.currentTimeSec ?? 0
    const next = nextOpenAfter(session, now)
    if (next === null || next > holdEndSec(session)) {
      setStatus("평가 기간 안에 다음 장이 없습니다", "warning")
      return
    }
    await fastForward(next, "다음 장 시작")
  })

  const trade = (kind: "buy" | "sell") => async (): Promise<void> => {
    await intentCall({ kind, fraction, tags: [...tradeTags], note: noteInput?.value.trim() ?? "" })
    setStatus(`${kind === "buy" ? "매수" : "매도"} ${Math.round(fraction * 100)}%`, "ready")
  }
  on("[data-pr-buy]", trade("buy"))
  on("[data-pr-sell]", trade("sell"))

  on("[data-pr-move-stop]", async () => {
    const stop = parsePrice(stopInput?.value ?? "")
    if (stop === null) {
      setStatus("새 손절가를 적으세요", "warning")
      return
    }
    await intentCall({ kind: "move_stop", stop })
    setStatus(`손절 → ${stop}`, "ready")
  })

  const finishSwing = async (): Promise<void> => {
    if (session === null) return
    const chart = chartFor("decision")
    const scoring = scoringResolutionOf(session)
    const sid = session.session_id
    let until = Math.max(session.finish_until_s ?? holdEndSec(session), replay?.currentTimeSec ?? 0)
    let from = readFromSec(session, scoring)
    fastForwarding = true
    try {
      for (let attempt = 0; attempt < 8; attempt += 1) {
        await fastForward(until, "평가 기간 끝까지")
        fastForwarding = true
        if (replay !== null && !sameResolution(replay.resolution, scoring)) await command({ op: "resolution", resolution: scoring }, chart)
        setStatus(`${resolutionLabel(scoring)} 읽는 중…`, "unknown")
        const read = await command({ op: "readBars", fromSec: from, toSec: until }, chart)
        try {
          const finished = await sessionCall("POST", `/api/practice/sessions/${sid}/finish`, {
            resolution: scoring,
            bars: read.rows,
            final: attempt === 7,
          })
          await applySession(finished)
          await refreshLines()
          setStatus(finished.skipped ? "채점 완료 — 건너뜀 판(통계 제외)" : "채점 완료", "ready")
          return
        } catch (error) {
          const next = parseNeedMore(error instanceof Error ? error.message : "")
          if (next === null) throw error
          from = (read.rows.at(-1)?.[0] ?? from) + 1
          until = next
          setStatus("청산 규칙이 아직 안 끝났습니다 — 더 진행합니다", "unknown")
        }
      }
    } finally {
      fastForwarding = false
    }
  }

  on("[data-pr-finish]", async () => {
    if (session === null) return
    if (isSwing(session)) {
      await finishSwing()
      return
    }
    const bounds = windowBounds(session)
    const holdEnd = holdEndSec(session)
    fastForwarding = true
    try {
      await fastForward(holdEnd, "평가 기간 끝까지")
      fastForwarding = true
      setStatus("1분봉 읽는 중…", "unknown")
      const chart = chartFor("decision")
      if (replay !== null && !sameResolution(replay.resolution, "1")) await command({ op: "resolution", resolution: "1" }, chart)
      const read = await command({ op: "readBars", fromSec: bounds[0]?.open ?? 0, toSec: holdEnd }, chart)
      setStatus("채점 중…", "unknown")
      let finished: SessionView
      try {
        finished = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/finish`, {
          resolution: "1",
          bars: read.rows,
        })
      } catch (error) {
        if (!(error instanceof Error) || error.message !== "insufficient_bars" || sameResolution(decisionRes(), "1")) throw error
        // fall back to the decision bars (server keeps the stop-first rule)
        await command({ op: "resolution", resolution: decisionRes() }, chart)
        const coarse = await command({ op: "readBars", fromSec: bounds[0]?.open ?? 0, toSec: holdEnd }, chart)
        finished = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/finish`, {
          resolution: decisionRes(),
          bars: coarse.rows,
        })
      }
      await applySession(finished)
      await refreshLines()
      setStatus(finished.skipped ? "채점 완료 — 건너뜀 판(통계 제외)" : "채점 완료", "ready")
    } finally {
      fastForwarding = false
    }
  })

  on("[data-pr-reset]", async () => {
    session = null
    resetLocal()
    await storageSet(SESSION_KEY, null)
    setStatus("", "unknown")
    await refreshStartInfo()
  })
  on("[data-pr-stop-replay]", async () => {
    await command({ op: "stop" }, null)
    setStatus("리플레이를 끝냈습니다", "ready")
  })

  // ── resume ──
  void (async () => {
    await refreshStartInfo()
    applyPreset(presets.find((p) => p.style === styleSelect?.value))
    const stored = await storageGet(SESSION_KEY)
    if (stored === null) {
      render()
      return
    }
    try {
      const resumed = await sessionCall("GET", `/api/practice/sessions/${encodeURIComponent(stored)}`)
      applyPreset(resumed.preset, resumed.problem.setup ?? null)
      const state = (await sendReplayCommand({ op: "state" }, null)).state
      replay = state
      prepared = state !== null && state.replayStarted && symbolMatches(state.symbol, resumed.problem.tv_symbol)
      previousTime = prepared ? (state?.currentTimeSec ?? null) : null
      const lastBar = resumed.live?.last_bar_time_s ?? null
      if (lastBar !== null) {
        lastSynced[scoringResolutionOf(resumed)] = lastBar
        if (resumed.plan) lastSynced[resumed.plan.decision_resolution] = lastBar
      }
      for (const event of resumed.integrity) sentIntegrity.add(event.code)
      await applySession(resumed)
      if (resumed.phase !== "finished") setStatus("진행 중인 판을 이어갑니다", "ready")
    } catch (error) {
      session = null
      await storageSet(SESSION_KEY, null)
      setStatus(describeError(error), "warning")
    }
    render()
  })()
}
