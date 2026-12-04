// "매매 연습" tab: random big-move day → big picture lock → 1-minute replay
// trading → server scoring. Stored apart from the journal (practice_replay).
import { createElement } from "./dom"
import type { ReplayCommand, ReplayLine } from "./bridgeProtocol"
import { practiceRequestMessageResponseSchema } from "./messageProtocol"
import {
  PRESET_TAGS,
  bankSummarySchema,
  describeScore,
  evaluateTimeChange,
  exchangeTime,
  findExitHit,
  formatR,
  isOneMinute,
  parsePrice,
  practiceErrorLabel,
  sessionBounds,
  sessionViewSchema,
  symbolMatches,
  unrealizedR,
  validateEntry,
} from "./practiceModel"
import type { IntegrityCode, SessionView } from "./practiceModel"
import { sendReplayCommand } from "./replayControl"
import type { ReplayBar, ReplayResult, ReplayStateView } from "./replayControl"
import { getSettings } from "./storage"

export const practicePanelMarkup = (): string => `
  <div class="fj-tab-panel fj-practice" data-tab-panel="practice" hidden>
    <div class="fj-csv-status" data-pr-status data-csv-state="unknown" role="status" aria-live="polite"></div>
    <section class="fj-section" data-pr-start>
      <div class="fj-section-title">새 판 · 과거 큰 움직임 날 무작위</div>
      <div class="fj-pr-line" data-pr-layout>레이아웃 확인 중…</div>
      <label class="fj-pr-check"><input type="checkbox" data-pr-layout-ok />
        지금 차트는 연습 전용 레이아웃이다 (종목·타임프레임이 자동으로 바뀝니다)</label>
      <label class="fj-pr-check"><input type="checkbox" data-pr-dual disabled />
        2창 모드 (왼쪽 큰 TF · 오른쪽 1분, 실험)</label>
      <label class="fj-note-label">시장
        <select data-pr-market>
          <option value="any" selected>국장·미장 무작위</option>
          <option value="kr">국장</option>
          <option value="us">미장</option>
        </select>
      </label>
      <button class="fj-register-csv" type="button" data-pr-new>문제 받기</button>
      <div class="fj-pr-line" data-pr-bank></div>
    </section>
    <section class="fj-section" data-pr-problem hidden>
      <div class="fj-section-title">문제</div>
      <div class="fj-pr-headline" data-pr-headline></div>
      <div class="fj-pr-line" data-pr-replay></div>
      <button class="fj-register-csv" type="button" data-pr-prepare>차트 준비 (종목·일봉·리플레이 시작)</button>
    </section>
    <section class="fj-section" data-pr-big hidden>
      <div class="fj-section-title">1단계 · 큰 그림 (일봉·60분 등 자유롭게 보고 잠그기)</div>
      <div class="fj-field-label">큰 흐름</div>
      <div class="fj-segments" role="group" data-pr-trend>
        <button type="button" data-value="up">상승</button>
        <button type="button" data-value="down">하락</button>
        <button type="button" data-value="range">박스</button>
      </div>
      <div class="fj-field-label">오늘 예상</div>
      <div class="fj-segments" role="group" data-pr-expect>
        <button type="button" data-value="continuation">추세 지속</button>
        <button type="button" data-value="reversal">반전</button>
        <button type="button" data-value="range">박스</button>
      </div>
      <div class="fj-grid">
        <label>핵심 가격 1<input data-pr-level inputmode="decimal" autocomplete="off" /></label>
        <label>핵심 가격 2<input data-pr-level inputmode="decimal" autocomplete="off" /></label>
        <label>핵심 가격 3<input data-pr-level inputmode="decimal" autocomplete="off" /></label>
      </div>
      <label class="fj-note-label">시나리오 한 줄
        <input class="fj-pr-input" data-pr-scenario maxlength="300" autocomplete="off" />
      </label>
      <button class="fj-register-csv" type="button" data-pr-lock>큰 그림 잠금 → 1분봉 매매</button>
    </section>
    <section class="fj-section" data-pr-trade hidden>
      <div class="fj-section-title">2단계 · 1분봉 매매</div>
      <div class="fj-pr-headline" data-pr-bar></div>
      <div class="fj-pr-line" data-pr-position></div>
      <div class="fj-pr-controls">
        <button class="fj-register-csv" type="button" data-pr-step>한 봉 ▶</button>
        <button class="fj-register-csv" type="button" data-pr-play>자동 재생 ⏯</button>
      </div>
      <div class="fj-grid">
        <label>손절가 (필수)<input data-pr-stop inputmode="decimal" autocomplete="off" /></label>
        <label>목표가 (선택)<input data-pr-target inputmode="decimal" autocomplete="off" /></label>
      </div>
      <div class="fj-pr-tags" data-pr-tags></div>
      <input class="fj-pr-input" data-pr-note maxlength="300" placeholder="이유 (자유 입력)" autocomplete="off" />
      <div class="fj-pr-controls">
        <button class="fj-register-csv fj-pr-long" type="button" data-pr-long>롱</button>
        <button class="fj-register-csv fj-pr-short" type="button" data-pr-short>숏</button>
        <button class="fj-register-csv" type="button" data-pr-exit>청산</button>
      </div>
      <button class="fj-register-csv fj-register-csv-secondary" type="button" data-pr-finish>판 끝내기 (장 마감까지 진행 후 채점)</button>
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

class PracticeApiError extends Error {}

const practiceCall = async (
  method: "GET" | "POST",
  path: string,
  body?: unknown,
): Promise<unknown> => {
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

const sessionCall = async (
  method: "GET" | "POST",
  path: string,
  body?: unknown,
): Promise<SessionView> => sessionViewSchema.parse(await practiceCall(method, path, body))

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
    : {
        bar: {
          time_s: bar[0],
          open: bar[1],
          high: bar[2],
          low: bar[3],
          close: bar[4],
          volume: bar[5],
        },
      }),
})

export const bindPracticeTab = (root: HTMLElement): void => {
  const q = <T extends HTMLElement>(selector: string): T | null => root.querySelector<T>(selector)
  const status = q<HTMLElement>("[data-pr-status]")
  const sections = {
    start: q<HTMLElement>("[data-pr-start]"),
    problem: q<HTMLElement>("[data-pr-problem]"),
    big: q<HTMLElement>("[data-pr-big]"),
    trade: q<HTMLElement>("[data-pr-trade]"),
    result: q<HTMLElement>("[data-pr-result]"),
  }
  const layoutLine = q<HTMLElement>("[data-pr-layout]")
  const layoutOk = q<HTMLInputElement>("[data-pr-layout-ok]")
  const dualToggle = q<HTMLInputElement>("[data-pr-dual]")
  const marketSelect = q<HTMLSelectElement>("[data-pr-market]")
  const bankLine = q<HTMLElement>("[data-pr-bank]")
  const headline = q<HTMLElement>("[data-pr-headline]")
  const replayLine = q<HTMLElement>("[data-pr-replay]")
  const barLine = q<HTMLElement>("[data-pr-bar]")
  const positionLine = q<HTMLElement>("[data-pr-position]")
  const stopInput = q<HTMLInputElement>("[data-pr-stop]")
  const targetInput = q<HTMLInputElement>("[data-pr-target]")
  const noteInput = q<HTMLInputElement>("[data-pr-note]")
  const scenarioInput = q<HTMLInputElement>("[data-pr-scenario]")
  const scoreBox = q<HTMLElement>("[data-pr-score]")
  const tagBox = q<HTMLElement>("[data-pr-tags]")

  let session: SessionView | null = null
  let replay: ReplayStateView | null = null
  let previousTime: number | null = null
  let lastCheckedBar: number | null = null
  let lineIds: string[] = []
  let busy = false
  let polling = false
  let fastForwarding = false
  let prepared = false
  let dual = false
  const sentIntegrity = new Set<string>()
  const selectedTags = new Set<string>()
  const big = { trend: "", expectation: "" }

  const setStatus = (message: string, state = "unknown"): void => {
    if (status === null) return
    status.textContent = message
    status.dataset["csvState"] = state
  }

  const chartFor = (phase: "big" | "trade"): number | null => (dual ? (phase === "big" ? 0 : 1) : null)
  const activeChart = (): number | null =>
    chartFor(session?.phase === "trading" ? "trade" : "big")

  const command = async (cmd: ReplayCommand, chart: number | null = activeChart()): Promise<ReplayResult> => {
    const result = await sendReplayCommand(cmd, chart)
    if (result.state !== null) replay = result.state
    if (!result.ok) throw new Error(result.error ?? "replay_command_failed")
    return result
  }

  // ── tags ──
  if (tagBox !== null) {
    tagBox.replaceChildren(
      ...PRESET_TAGS.map((tag) => {
        const button = createElement("button", "fj-pr-tag", tag)
        button.type = "button"
        button.setAttribute("aria-pressed", "false")
        button.addEventListener("click", (event) => {
          if (!event.isTrusted) return
          if (selectedTags.has(tag)) selectedTags.delete(tag)
          else selectedTags.add(tag)
          button.setAttribute("aria-pressed", selectedTags.has(tag) ? "true" : "false")
          button.dataset["selected"] = selectedTags.has(tag) ? "true" : "false"
        })
        return button
      }),
    )
  }

  const bindSegments = (selector: string, key: "trend" | "expectation"): void => {
    const group = q<HTMLElement>(selector)
    if (group === null) return
    for (const button of Array.from(group.querySelectorAll<HTMLButtonElement>("button"))) {
      button.addEventListener("click", (event) => {
        if (!event.isTrusted) return
        big[key] = button.dataset["value"] ?? ""
        for (const other of Array.from(group.querySelectorAll<HTMLButtonElement>("button"))) {
          const on = other === button
          other.dataset["selected"] = on ? "true" : "false"
          other.setAttribute("aria-pressed", on ? "true" : "false")
        }
      })
    }
  }
  bindSegments("[data-pr-trend]", "trend")
  bindSegments("[data-pr-expect]", "expectation")

  // ── rendering ──
  const show = (name: keyof typeof sections, visible: boolean): void => {
    const section = sections[name]
    if (section !== null) section.hidden = !visible
  }

  const renderReplay = (): void => {
    if (session === null || replay === null) return
    const market = session.problem.market
    const time = replay.currentTimeSec
    const timeText = time === null ? "-" : `${new Date(time * 1000).toISOString().slice(0, 10)} ${exchangeTime(time, market)}`
    if (replayLine !== null) {
      replayLine.textContent =
        `차트 ${replay.symbol || "?"} · ${replay.resolution || "?"} · ` +
        `${replay.replayStarted ? `리플레이 ${timeText}` : "리플레이 꺼짐"}`
    }
    const bar = replay.lastBar
    if (barLine !== null) {
      barLine.textContent =
        bar === null
          ? "봉 없음"
          : `${exchangeTime(bar[0], market)} · 종가 ${bar[4]} (고 ${bar[2]} / 저 ${bar[3]})` +
            (isOneMinute(replay.resolution) ? "" : " · ⚠ 1분봉으로 바꿔야 매매 가능")
    }
    const position = session.open_position
    if (positionLine !== null) {
      if (position === null) {
        positionLine.textContent = `포지션 없음 · 매매 ${session.actions.filter((a) => a.kind === "enter").length}회`
      } else {
        const r = bar === null ? null : unrealizedR(position, bar[4])
        positionLine.textContent =
          `${position.side === "long" ? "롱" : "숏"} ${position.client_price} · 손절 ${position.stop}` +
          (position.target === null ? "" : ` · 목표 ${position.target}`) +
          ` · 평가 ${formatR(r)}`
      }
    }
  }

  const render = (): void => {
    const phase = session?.phase ?? null
    show("start", phase === null)
    show("problem", phase === "issued" || phase === "trading")
    show("big", phase === "issued")
    show("trade", phase === "trading")
    show("result", phase === "finished")
    // re-running selectDate after the lock would rewind the replay
    const prepareButton = q<HTMLButtonElement>("[data-pr-prepare]")
    if (prepareButton !== null) prepareButton.hidden = phase !== "issued"
    if (session !== null && headline !== null) {
      const p = session.problem
      headline.textContent =
        `${p.market === "kr" ? "국장" : "미장"} ${p.kind === "etf" ? "ETF" : "종목"} · ${p.tv_symbol}` +
        `${p.name ? ` ${p.name}` : ""} · ${p.day}` +
        (session.skipped ? " · ⚠ 건너뜀(통계 제외)" : "")
    }
    if (phase === "finished" && session !== null && scoreBox !== null) {
      scoreBox.replaceChildren(...describeScore(session).map((line) => createElement("div", "fj-pr-score-line", line)))
    }
    renderReplay()
  }

  const refreshStartInfo = async (): Promise<void> => {
    try {
      const result = await sendReplayCommand({ op: "state" }, null)
      const state = result.state
      if (state !== null) replay = state
      const remembered = await storageGet(LAYOUT_KEY)
      if (layoutLine !== null) {
        layoutLine.textContent =
          state === null
            ? "TradingView 차트 정보를 읽지 못했습니다"
            : `레이아웃: ${state.layoutName ?? "(이름 못 읽음)"} · 차트 ${state.chartsCount}개`
      }
      if (layoutOk !== null && state?.layoutName != null && remembered === state.layoutName) layoutOk.checked = true
      if (dualToggle !== null) dualToggle.disabled = (state?.chartsCount ?? 1) < 2
    } catch {
      // informational only
    }
    try {
      const summary = bankSummarySchema.parse(await practiceCall("GET", "/api/practice/bank"))
      if (bankLine !== null) {
        bankLine.textContent = summary.available
          ? `문제 ${summary.total}개 (국장 ${summary.by_market["kr"] ?? 0} · 미장 ${summary.by_market["us"] ?? 0}) · 푼 문제 ${summary.played}`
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
      session = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/integrity`, {
        code,
        detail: detail.slice(0, 200),
        replay_time_s: replay?.currentTimeSec ?? null,
      })
      setStatus(`⚠ 무결성: ${code} — 이 판은 누적 통계에서 빠집니다`, "warning")
      render()
    } catch (error) {
      sentIntegrity.delete(code)
      setStatus(describeError(error), "error")
    }
  }

  const eraseLines = async (): Promise<void> => {
    if (lineIds.length === 0) return
    const ids = lineIds
    lineIds = []
    try {
      await command({ op: "erase", ids }, chartFor("trade"))
    } catch {
      // cosmetic
    }
  }

  const drawLines = async (lines: ReplayLine[]): Promise<void> => {
    try {
      const result = await command({ op: "draw", lines }, chartFor("trade"))
      lineIds = [...result.ids]
    } catch {
      // cosmetic — trading continues without lines
    }
  }

  const submitExit = async (
    reason: "manual" | "stop" | "target",
    state: ReplayStateView,
    bar: ReplayBar,
  ): Promise<void> => {
    if (session === null) return
    session = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/actions`, {
      kind: "exit",
      exit_reason: reason,
      replay: snapshotOf(state, bar),
    })
    await eraseLines()
    render()
  }

  // ── polling: integrity + live stop/target ──
  const checkLiveExit = async (state: ReplayStateView): Promise<void> => {
    const position = session?.open_position ?? null
    const last = state.lastBar
    if (position === null || last === null || !isOneMinute(state.resolution)) return
    const from = lastCheckedBar ?? position.entry_bar_time_s
    if (last[0] <= from) return
    let bars: readonly ReplayBar[] = [last]
    if (last[0] - from > 60) {
      const read = await command({ op: "readBars", fromSec: from + 1, toSec: last[0] }, chartFor("trade"))
      bars = read.rows
    }
    lastCheckedBar = last[0]
    const hit = findExitHit(position, bars)
    if (hit !== null) {
      await submitExit(hit.reason, state, hit.bar)
      setStatus(`${hit.reason === "stop" ? "손절" : "목표"} 체결 @ ${hit.reason === "stop" ? position.stop : position.target}`, hit.reason === "stop" ? "warning" : "ready")
    }
  }

  const poll = async (): Promise<void> => {
    if (polling || session === null || session.phase === "finished") return
    polling = true
    try {
      const result = await sendReplayCommand({ op: "state" }, activeChart())
      if (result.state === null) return
      replay = result.state
      const { openSec } = sessionBounds(session)
      const state = result.state
      const relevant = prepared && symbolMatches(state.symbol, session.problem.tv_symbol)
      if (session.phase === "trading" && !fastForwarding) {
        if (!symbolMatches(state.symbol, session.problem.tv_symbol)) {
          await reportIntegrity("symbol_changed", `${state.symbol} ≠ ${session.problem.tv_symbol}`)
        } else if (!state.replayStarted) {
          await reportIntegrity("replay_stopped", "replay stopped during trading")
        }
      }
      if (relevant && state.replayStarted) {
        const phase = session.phase === "trading" ? "trading" : "issued"
        const code = evaluateTimeChange(previousTime, state.currentTimeSec, {
          phase,
          openSec,
          suspended: fastForwarding,
        })
        if (code !== null) await reportIntegrity(code, `${previousTime ?? "-"} → ${state.currentTimeSec ?? "-"}`)
        previousTime = state.currentTimeSec
        if (session.phase === "trading" && !fastForwarding && !busy) await checkLiveExit(state)
      }
      renderReplay()
    } catch (error) {
      setStatus(describeError(error), "error")
    } finally {
      polling = false
    }
  }
  window.setInterval(() => void poll(), POLL_MS)

  // ── actions ──
  const guarded = (handler: () => Promise<void>) => (event: Event): void => {
    if (!event.isTrusted || busy) return
    busy = true
    void handler()
      .catch((error: unknown) => setStatus(describeError(error), "error"))
      .finally(() => {
        busy = false
        render()
      })
  }

  const on = (selector: string, handler: () => Promise<void>): void => {
    q<HTMLButtonElement>(selector)?.addEventListener("click", guarded(handler))
  }

  const resetLocal = (): void => {
    previousTime = null
    lastCheckedBar = null
    lineIds = []
    prepared = false
    fastForwarding = false
    sentIntegrity.clear()
  }

  on("[data-pr-new]", async () => {
    if (layoutOk?.checked !== true) {
      setStatus("연습 전용 레이아웃인지 먼저 확인하세요 (자동으로 종목이 바뀝니다)", "warning")
      return
    }
    if (replay?.layoutName != null) await storageSet(LAYOUT_KEY, replay.layoutName)
    dual = dualToggle?.checked === true && !dualToggle.disabled
    resetLocal()
    const market = marketSelect?.value ?? "any"
    session = await sessionCall("POST", "/api/practice/sessions", { market })
    await storageSet(SESSION_KEY, session.session_id)
    setStatus("문제를 받았습니다 — 차트 준비를 누르세요", "ready")
  })

  on("[data-pr-prepare]", async () => {
    if (session === null) return
    setStatus("차트 준비 중…", "unknown")
    const symbol = session.problem.tv_symbol
    if (dual) {
      await command({ op: "setup", symbol, resolution: "D" }, 0)
      await command({ op: "setup", symbol, resolution: "1" }, 1)
      await command({ op: "start", timeMs: session.problem.replay_start_ms }, 0)
      const right = await sendReplayCommand({ op: "state" }, 1)
      const target = Math.floor(session.problem.replay_start_ms / 1000)
      const synced = right.state?.currentTimeSec != null && right.state.currentTimeSec <= target
      if (!synced) await command({ op: "start", timeMs: session.problem.replay_start_ms }, 1)
    } else {
      await command({ op: "setup", symbol, resolution: "D" }, null)
      await command({ op: "start", timeMs: session.problem.replay_start_ms }, null)
    }
    prepared = true
    previousTime = replay?.currentTimeSec ?? null
    setStatus("준비됨 — 큰 그림을 보고 잠그세요 (잠그기 전에는 앞으로 진행하지 마세요)", "ready")
  })

  on("[data-pr-lock]", async () => {
    if (session === null) return
    if (!big.trend || !big.expectation) {
      setStatus("큰 흐름과 오늘 예상을 고르세요", "warning")
      return
    }
    const levels = Array.from(root.querySelectorAll<HTMLInputElement>("[data-pr-level]"))
      .map((input) => parsePrice(input.value))
      .filter((value): value is number => value !== null)
    if (levels.length === 0) {
      setStatus("핵심 가격을 1개 이상 적으세요", "warning")
      return
    }
    const state = (await command({ op: "state" }, chartFor("big"))).state
    if (state === null) throw new Error("tradingview_api_unavailable")
    session = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/big-picture`, {
      trend: big.trend,
      expectation: big.expectation,
      key_levels: levels.slice(0, 3).map((price) => ({ price })),
      scenario: scenarioInput?.value.trim() ?? "",
      replay: snapshotOf(state, null),
    })
    if (!dual) await command({ op: "resolution", resolution: "1" }, null)
    const after = (await command({ op: "state" }, chartFor("trade"))).state
    previousTime = after?.currentTimeSec ?? previousTime
    setStatus("잠김 — 1분봉에서 진행하며 매매하세요", "ready")
  })

  on("[data-pr-step]", async () => {
    await command({ op: "step", count: 1 }, chartFor("trade"))
  })

  on("[data-pr-play]", async () => {
    await command({ op: "autoplay", delayMs: null }, chartFor("trade"))
  })

  const enter = (side: "long" | "short") => async (): Promise<void> => {
    if (session === null) return
    const state = (await command({ op: "state" }, chartFor("trade"))).state
    const bar = state?.lastBar ?? null
    if (state === null || bar === null) throw new Error("tradingview_api_unavailable")
    if (!isOneMinute(state.resolution)) {
      setStatus("1분봉에서만 진입할 수 있습니다", "warning")
      return
    }
    const stop = parsePrice(stopInput?.value ?? "")
    const target = parsePrice(targetInput?.value ?? "")
    const check = validateEntry(side, bar[4], stop, target)
    if (!check.ok) {
      setStatus(check.error, "warning")
      return
    }
    session = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/actions`, {
      kind: "enter",
      side,
      stop,
      target,
      tags: [...selectedTags],
      note: noteInput?.value.trim() ?? "",
      replay: snapshotOf(state),
    })
    lastCheckedBar = bar[0]
    const lines: ReplayLine[] = [
      { price: bar[4], color: "#7170ff", text: `${side === "long" ? "롱" : "숏"} 진입` },
      { price: stop ?? bar[4], color: "#ff6363", text: "손절" },
    ]
    if (target !== null) lines.push({ price: target, color: "#10b981", text: "목표" })
    await drawLines(lines)
    setStatus(`${side === "long" ? "롱" : "숏"} 진입 @ ${bar[4]}`, "ready")
  }
  on("[data-pr-long]", enter("long"))
  on("[data-pr-short]", enter("short"))

  on("[data-pr-exit]", async () => {
    if (session?.open_position == null) {
      setStatus("청산할 포지션이 없습니다", "warning")
      return
    }
    const state = (await command({ op: "state" }, chartFor("trade"))).state
    const bar = state?.lastBar ?? null
    if (state === null || bar === null) throw new Error("tradingview_api_unavailable")
    // a stop/target touched by bars not yet checked takes precedence
    await checkLiveExit(state)
    if (session.open_position === null) return
    await submitExit("manual", state, bar)
    setStatus(`청산 @ ${bar[4]}`, "ready")
  })

  on("[data-pr-finish]", async () => {
    if (session === null) return
    const { openSec, closeSec } = sessionBounds(session)
    fastForwarding = true
    try {
      setStatus("장 마감까지 진행 중…", "unknown")
      const chart = chartFor("trade")
      if (replay !== null && !isOneMinute(replay.resolution)) {
        await command({ op: "resolution", resolution: "1" }, chart)
      }
      await command({ op: "fastForward", untilSec: closeSec - 60, maxSteps: 600 }, chart)
      const read = await command({ op: "readBars", fromSec: openSec, toSec: closeSec }, chart)
      setStatus("채점 중…", "unknown")
      session = await sessionCall("POST", `/api/practice/sessions/${session.session_id}/finish`, {
        bars: read.rows,
      })
      await eraseLines()
      setStatus(session.skipped ? "채점 완료 — 건너뜀 판(통계 제외)" : "채점 완료", "ready")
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
    const stored = await storageGet(SESSION_KEY)
    if (stored === null) {
      render()
      return
    }
    try {
      session = await sessionCall("GET", `/api/practice/sessions/${encodeURIComponent(stored)}`)
      const state = (await sendReplayCommand({ op: "state" }, null)).state
      replay = state
      prepared = state !== null && state.replayStarted && symbolMatches(state.symbol, session.problem.tv_symbol)
      previousTime = prepared ? (state?.currentTimeSec ?? null) : null
      lastCheckedBar = session.open_position?.entry_bar_time_s ?? null
      for (const event of session.integrity) sentIntegrity.add(event.code)
      if (session.phase !== "finished") setStatus("진행 중인 판을 이어갑니다", "ready")
    } catch {
      session = null
      await storageSet(SESSION_KEY, null)
    }
    render()
  })()
}
