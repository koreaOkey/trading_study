// One practice session: chart + panel (plan → trading → score).

import type { CandlestickData, Time, UTCTimestamp } from "lightweight-charts";
import { TickMarkType } from "lightweight-charts";

import { ApiError, api, apiBlobUrl, message, offline, stream } from "./api";
import { ChartView, type Marker } from "./chart";
import { h, prefs, put, savePrefs, seg, signedR, toast, toastAction, toggle, tone } from "./dom";
import { Indicators } from "./indicators";
import { describeDrag, lineLabel, linesFromLive, pct, QUICK_BUY, QUICK_SELL, quickDrop, type DragText, type Line } from "./orders";
import { DrawLayer, type Drawing } from "./drawings";
import { headline } from "./verdict";
import { startNew } from "./newgame";
import { guideSeen, showGuide } from "./guide";
import { newTicket, renderLists, renderTicket, type Body, type TicketContext, type TicketState } from "./ticket";
import { rebuildTimeline, thumbnail, VIEW_LABEL, ViewRecorder, type ViewItem, type ViewKind, type ViewSnap } from "./views";

/** How an intent is written to the 화면 기록, and what to do when it leaves a new order. */
interface Recorded {
  kind: ViewKind;
  label: string;
  placed?: (orderId: string) => void;
}

const barSeconds = (res: string): number => (res === "W" ? 7 * 86_400 : res === "D" ? 86_400 : Number(res) * 60);
import {
  MAX_ENTRIES,
  MAX_TARGETS,
  draftLines,
  draftPayload,
  draftProblem,
  flipSide,
  moveDraft,
  removeDraft,
  weights,
  type Draft,
} from "./plan";
import {
  DayIndex,
  PriceSpace,
  chartTime,
  dateLabel,
  isDaily,
  tzOffset,
  wallDate,
  wallHM,
} from "./ticks";
import type { Bar, ChartBars, Fill, RecordDetail, ServerView, StepResult, VolumeProfileView } from "./types";

export const RES_LABEL: Record<string, string> = {
  "1": "1분",
  "5": "5분",
  "15": "15분",
  "60": "1시간",
  "240": "4시간",
  D: "일",
  W: "주",
};
const MARKET_LABEL: Record<string, string> = { kr: "국장", us: "미장", crypto: "코인" };
const STOP_TEXT: Record<string, string> = {
  fill: "체결돼서 멈춤",
  near_line: "가격이 선 가까이 와서 멈춤",
  session_end: "장 끝",
  next_open: "새 장이 시작돼서 멈춤",
  end: "평가 기간 끝 · 판 끝내기로 채점",
  day_end: "하루 끝",
  "+1h": "1시간 지남",
  "+4h": "4시간 지남",
};
const SOURCE_TEXT: Record<string, string> = {
  plan_entry: "계획 진입",
  limit: "내 지정가",
  target: "목표",
  stop: "손절",
  manual: "직접",
  hold_end: "평가 끝 청산",
  rule_exit: "규칙 청산",
};
const DAY_TYPE: Record<string, string> = {
  trend_up: "추세 상승일",
  trend_down: "추세 하락일",
  rebound: "반등일",
  fade: "밀린 날",
  range: "횡보일",
};
const SPEEDS: Record<string, { n: number | null; delay: number; label: string }> = {
  slow: { n: 1, delay: 450, label: "느리게" },
  normal: { n: 1, delay: 150, label: "배속" }, // × prefs.mult (the ⏩ button)
  jump: { n: null, delay: 0, label: "한 번에" },
};
const MULTS = [1, 2, 4, 8, 16];
const speedKey = (): string => (SPEEDS[prefs().speed] ? prefs().speed : "normal");
const reducedMotion = (): boolean => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const CRYPTO_STOPS = [
  ["", "없음"],
  ["+1h", "+1시간"],
  ["+4h", "+4시간"],
  ["day_end", "하루 끝까지"],
] as const;
const VIEW_TREND = [
  ["up", "상승"],
  ["down", "하락"],
  ["range", "횡보"],
] as const;

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function mondayOf(day: string): string {
  const d = new Date(`${day}T00:00:00Z`);
  const back = (d.getUTCDay() + 6) % 7;
  return new Date(d.getTime() - back * 86_400_000).toISOString().slice(0, 10);
}

export class SessionScreen {
  private view!: ServerView;
  private space!: PriceSpace;
  private cv!: ChartView;
  private ind!: Indicators;
  private res = "5";
  private tz = "UTC";
  private draft: Draft | null = null;
  private auto = false;
  private queue: Promise<unknown> = Promise.resolve();
  private stageEl!: HTMLElement;
  private log: string[] = [];
  private header!: HTMLElement;
  private panel!: HTMLElement;
  private menu!: HTMLElement;
  private dates = new Set<string>();

  constructor(
    private readonly root: HTMLElement,
    private readonly id: string,
    private readonly goHome: () => void,
  ) {}

  // ── setup ───────────────────────────────────────────────────────────────
  async start(): Promise<void> {
    this.view = await api<ServerView>("GET", `/sessions/${this.id}`);
    const s = this.view.session;
    this.tz = ({ kr: "Asia/Seoul", us: "America/New_York" } as Record<string, string>)[s.problem.market] ?? "UTC";
    this.space = new PriceSpace(
      s.problem.market,
      s.server_options?.mask_price ?? false,
      this.view.server.ref_price,
    );
    const saved = prefs().res[s.style];
    const offered = this.view.server.chart_resolutions;
    this.res =
      saved && offered.includes(saved)
        ? saved
        : s.plan?.decision_resolution ?? (offered.includes("5") ? "5" : offered[0] ?? "D");
    this.rec = new ViewRecorder(this.id);
    this.rec.flush();
    this.build();
    await this.loadChart();
    if (s.phase === "issued") this.draft = this.initialDraft();
    this.refresh();
    if (s.phase === "finished") void this.loadTimeline();
    if (s.phase !== "finished" && !guideSeen()) showGuide();
    if (s.phase === "issued" && this.draft && this.draft.trend == null) {
      const big = this.bigRes();
      if (big) void this.viewRes(big, `큰 흐름 보기 · ${RES_LABEL[big] ?? big}봉 (큰 흐름·오늘을 고르면 판단 봉으로)`);
    }
  }

  private build(): void {
    const box = h("div", { class: "chart" });
    const future = h("div", { class: "future", hidden: true }, h("span", {}, "아직 공개 안 됨"));
    const layer = h("div", { class: "layer" });
    const bubble = h("div", { class: "bubble", hidden: true });
    box.append(future, layer, bubble);
    this.banner = h("div", { class: "reconn", hidden: true, role: "status" }, "다시 연결 중…");
    this.menu = h("div", { class: "menu", hidden: true, role: "menu" });
    this.planbar = h("div", { class: "planbar", hidden: true });
    this.tools = h(
      "div",
      { class: "charttools" },
      h("button", { type: "button", title: "가격·시간 배율을 처음대로", onclick: () => this.cv.fit() }, "자동 맞춤"),
      h("button", { type: "button", title: "가장 최근 봉으로 이동", onclick: () => this.cv.latest() }, "최근 봉으로 ⇥"),
    );
    this.header = h("header", { class: "top" });
    this.overlay = h("div", { class: "ovl" });
    this.pop = h("div", { class: "pop", hidden: true });
    this.fsbar = h("div", { class: "fsbar" });
    this.sheetRow = h("div", { class: "sheet-row" });
    this.sheetBody = h("div", { class: "sheet-body" });
    const grab = h("button", {
      type: "button",
      class: "grab",
      "aria-label": "패널 펼치기·접기",
      onclick: () => {
        if (this.sheetDragged) return; // the pointerup of a drag
        this.setSheet(this.sheetState === 0 ? 1 : 0);
      },
    });
    this.grabEl = grab;
    this.panel = h("aside", { class: "panel" }, grab, this.sheetRow, this.sheetBody);
    this.sheetDrag(grab);
    this.sheetDrag(this.sheetRow);
    window.addEventListener("resize", this.onResize);
    document.addEventListener("visibilitychange", this.onVisible);
    document.addEventListener("keydown", this.onKey);
    window.addEventListener("online", this.onVisible);
    this.progressEl = h("div", { class: "progress", role: "progressbar", "aria-label": "판 진행" });
    const stage = (this.stageEl = h("div", { class: "stage" }, box, this.progressEl, this.banner, this.overlay, this.planbar, this.tools, this.pop, this.menu, this.fsbar));
    this.sess = h("div", { class: "sess" }, this.header, stage, h("div", { class: "sheet-space" }), this.panel);
    put(this.root, this.sess);
    this.cv = new ChartView(box, layer, bubble, future, {
      describe: (line, raw, origin) => {
        if (line.quick) return this.quick(line, raw);
        if (line.kind === "pos") return this.describePos(raw, origin);
        if (!line.plan && !this.ordersOpen()) {
          return { outcome: "nohold", price: origin, text: "첫 봉을 넘긴 뒤 주문을 옮길 수 있습니다 · 한 봉 ▶" };
        }
        return describeDrag(line, raw, this.dragContext(origin, line));
      },
      label: (line) => lineLabel(line, this.space, this.holding(line)),
      onDrop: (line, drop, origin) => this.drop(line, drop.price, origin),
      onCancel: (line) => this.cancelLine(line),
      onLongPress: (price, x, y) => this.openMenu(price, x, y),
      // Default: holding a line pauses play. With 끄는 동안 진행 계속, play goes on
      // (the server decides the fill at its own cursor when the line is let go).
      onDragStart: () => {
        if (!(prefs().dragPlay && this.view.session.phase === "trading")) this.stopAuto();
      },
    });
    this.ind = new Indicators(this.cv.chart, this.view.session.problem.market, this.cv.candles);
    this.cv.legendExtra = (t) => this.ind.legend(t);
    this.cv.priceText = (p) => this.space.fmt(p);
    this.ind.setResolution(this.res);
    this.ind.onChange = () => this.renderHeader();
    this.ind.profileSource = async (fromS, toS) => {
      const p = await api<VolumeProfileView>(
        "GET",
        `/sessions/${this.id}/profile?from_s=${Math.floor(fromS)}&to_s=${Math.ceil(toS)}`,
      );
      if (p.lo == null || p.step == null || p.poc == null || !p.bars) return null;
      return { lo: this.space.disp(p.lo), step: this.space.disp(p.step), rows: p.rows, poc: p.poc };
    };
    this.draw = new DrawLayer(this.cv.chart, this.cv.candles, box, stage, {
      disp: (real) => this.space.disp(real),
      real: (disp) => this.space.real(disp),
      fmt: (disp) => this.space.fmt(disp),
      onChange: (list) => this.saveDrawings(list),
      lock: (on) => this.cv.lock(on),
    });
    this.cv.snap = (y) => this.draw.snap(y);
    this.cv.quickPrice = (buy, raw, cur) => {
      const tick = this.space.tick(cur);
      const p = this.space.round(raw);
      return buy ? Math.min(p, this.space.round(cur - tick)) : Math.max(p, this.space.round(cur + tick));
    };
    this.cv.onData = (data) => {
      this.ind.update(data);
      this.draw.setData(data, barSeconds(this.res));
    };
    void this.loadDrawings();
    document.addEventListener("pointerdown", this.closeMenu);
  }

  private destroyed = false;

  destroy(): void {
    this.auto = false;
    if (this.destroyed) return;
    this.destroyed = true;
    this.cv?.destroy();
    document.removeEventListener("pointerdown", this.closeMenu);
    window.removeEventListener("resize", this.onResize);
    document.removeEventListener("visibilitychange", this.onVisible);
    document.removeEventListener("keydown", this.onKey);
    window.removeEventListener("online", this.onVisible);
    this.playAbort?.abort();
    this.releaseWake();
  }

  /** §10 item 16: iPad·keyboard — Space 한 봉, P 재생/멈춤, B/S 주문표, F 다음 체결까지, Esc 닫기. */
  private readonly onKey = (e: KeyboardEvent): void => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.isComposing) return;
    const t = e.target as HTMLElement | null;
    if (t && (t.closest("input, textarea, select, [contenteditable]") || document.querySelector(".modal-back"))) return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (key === "Escape") {
      if (!this.menu.hidden) this.menu.hidden = true;
      else if (this.sheetState > 0) this.setSheet(0);
      else return;
      e.preventDefault();
      return;
    }
    const s = this.view.session;
    if (s.phase !== "trading" || this.view.server.at_end) return;
    const acts: Record<string, () => void> = {
      " ": () => this.stepOne(),
      p: () => void this.toggleAuto(),
      b: () => this.openTicket("buy"),
      s: () => this.openTicket("sell"),
      f: () => this.stepToFill(),
      // Korean keyboard layout: the same keys
      ㅔ: () => void this.toggleAuto(),
      ㅠ: () => this.openTicket("buy"),
      ㄴ: () => this.openTicket("sell"),
      ㄹ: () => this.stepToFill(),
    };
    const act = acts[key];
    if (!act) return;
    e.preventDefault();
    act();
  };

  private readonly closeMenu = (e: PointerEvent): void => {
    if (!this.menu.hidden && !this.menu.contains(e.target as Node)) this.menu.hidden = true;
    const t = e.target as HTMLElement;
    if (!this.pop.hidden && !this.pop.contains(t) && !t.closest(".pill")) this.pop.hidden = true;
  };

  // ── sheet, full screen, popovers ──────────────────────────────────────────
  private sess!: HTMLElement;
  private overlay!: HTMLElement;
  private pop!: HTMLElement;
  private popKind = "";
  private fsbar!: HTMLElement;
  private sheetRow!: HTMLElement;
  private sheetBody!: HTMLElement;
  private sheetOpen = false;
  private sheetPhase = "";
  private fs = false;
  private draw!: DrawLayer;

  // Sheet: one fixed-height panel that slides (translateY) over the chart, so the
  // chart never re-lays out. Snap points: 0 = the one-row strip, 1 = ~1/3 of the
  // screen, 2 = nearly full. A finger drag moves it; release snaps to the nearest.
  private sheetState: 0 | 1 | 2 = 0;
  private sheetDragged = false;
  private grabEl!: HTMLElement;
  private bodyTimer = 0;
  private readonly onResize = (): void => this.placeSheet(this.sheetSizes()[this.sheetState] ?? 0, false);

  private wide(): boolean {
    return window.matchMedia("(min-width: 760px) and (min-height: 560px)").matches;
  }

  private rowHeight(): number {
    const pad = parseFloat(getComputedStyle(this.panel).paddingBottom) || 0;
    return this.grabEl.offsetHeight + this.sheetRow.offsetHeight + pad + 1;
  }

  private sheetSizes(): [number, number, number] {
    const H = this.sess.clientHeight || window.innerHeight;
    const row = this.rowHeight();
    return [row, Math.max(row + 120, Math.round(H * 0.36)), Math.round(H * 0.88)];
  }

  private placeSheet(visible: number, animate: boolean): void {
    const panel = this.panel;
    window.clearTimeout(this.bodyTimer);
    if (this.wide()) {
      panel.style.transform = "";
      panel.style.height = "";
      this.sheetBody.style.height = "";
      return;
    }
    const [row, , full] = this.sheetSizes();
    const now = full - (new DOMMatrixReadOnly(getComputedStyle(panel).transform).m42 || 0);
    panel.classList.toggle("anim", animate);
    panel.style.height = `${full}px`;
    panel.style.transform = `translateY(${full - visible}px)`;
    const body = `${Math.max(0, visible - row)}px`;
    // Growing: give the body its height at once; shrinking: after the slide.
    if (!animate || visible >= now) this.sheetBody.style.height = body;
    else this.bodyTimer = window.setTimeout(() => (this.sheetBody.style.height = body), 240);
  }

  private setSheet(state: 0 | 1 | 2 | boolean): void {
    const next: 0 | 1 | 2 = state === true ? 1 : state === false ? 0 : state;
    this.sheetState = next;
    this.sheetOpen = next > 0;
    this.panel.classList.toggle("open", next > 0);
    this.placeSheet(this.sheetSizes()[next], true);
  }

  /** The sheet follows the finger; on release it snaps (a flick goes one step). */
  private sheetDrag(el: HTMLElement): void {
    let d: { id: number; y: number; base: number; last: number; t: number; v: number } | null = null;
    el.addEventListener("pointerdown", (e) => {
      if (this.wide() || (e.target as HTMLElement).closest(".btn")) return;
      const [, , full] = this.sheetSizes();
      const base = full - (this.sheetSizes()[this.sheetState] ?? 0);
      d = { id: e.pointerId, y: e.clientY, base, last: e.clientY, t: performance.now(), v: 0 };
      this.sheetDragged = false;
      try {
        el.setPointerCapture(e.pointerId);
      } catch {
        // best effort
      }
    });
    el.addEventListener("pointermove", (e) => {
      if (!d || e.pointerId !== d.id) return;
      const dy = e.clientY - d.y;
      if (!this.sheetDragged && Math.abs(dy) < 6) return;
      this.sheetDragged = true;
      const [row, , full] = this.sheetSizes();
      const now = performance.now();
      d.v = (e.clientY - d.last) / Math.max(1, now - d.t);
      d.last = e.clientY;
      d.t = now;
      const y = Math.max(0, Math.min(full - row, d.base + dy));
      this.panel.classList.remove("anim");
      this.panel.style.transform = `translateY(${y}px)`;
      this.sheetBody.style.height = `${Math.max(0, full - y - row)}px`;
    });
    const end = (e: PointerEvent) => {
      if (!d || e.pointerId !== d.id) return;
      const drag = d;
      d = null;
      if (!this.sheetDragged) return;
      const sizes = this.sheetSizes();
      const visible = sizes[2] - (drag.base + (e.clientY - drag.y));
      let next = sizes.reduce((best, h, i) => (Math.abs(h - visible) < Math.abs((sizes[best] ?? 0) - visible) ? i : best), 0) as 0 | 1 | 2;
      if (Math.abs(drag.v) > 0.6) next = Math.max(0, Math.min(2, this.sheetState + (drag.v < 0 ? 1 : -1))) as 0 | 1 | 2;
      this.setSheet(next);
      window.setTimeout(() => (this.sheetDragged = false), 50);
    };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
  }

  private toggleFull(): void {
    this.fs = !this.fs;
    this.sess.classList.toggle("fs", this.fs);
    this.pop.hidden = true;
    const doc = document as Document & { webkitFullscreenElement?: Element };
    try {
      if (this.fs && !document.fullscreenElement) void document.documentElement.requestFullscreen?.().catch(() => undefined);
      else if (!this.fs && (document.fullscreenElement || doc.webkitFullscreenElement)) void document.exitFullscreen?.().catch(() => undefined);
    } catch {
      // not supported (iPhone Safari): the in-page full screen still applies
    }
    this.renderFsbar();
  }

  private renderFsbar(): void {
    const s = this.view.session;
    const trading = s.phase === "trading" && !this.view.server.at_end;
    put(
      this.fsbar,
      ...(trading ? this.playButtons("", false) : []),
      h("button", { type: "button", "aria-label": "전체 화면 끝", onclick: () => this.toggleFull() }, "⤡"),
    );
  }

  private openPop(kind: string): void {
    if (!this.pop.hidden && this.popKind === kind) {
      this.pop.hidden = true;
      return;
    }
    this.popKind = kind;
    this.renderPop();
    this.pop.hidden = false;
  }

  private renderPop(): void {
    const item = (label: string, fn: () => void, cls = "") =>
      h("button", { type: "button", class: `item ${cls}`, onclick: () => ((this.pop.hidden = true), fn()) }, label);
    if (this.popKind === "ind") {
      put(this.pop, h("span", { class: "k" }, "지표"), this.ind.chips());
      return;
    }
    const n = this.draw.drawings.length;
    put(
      this.pop,
      h("span", { class: "k" }, "그리기 · 손가락 위쪽 십자선으로 점을 찍습니다"),
      item("피보나치 되돌림 (점 2개)", () => this.draw.start("fib")),
      item("평행 채널 (기준선 2점 + 폭)", () => this.draw.start("channel")),
      h(
        "div",
        { class: "row" },
        h("span", { class: "k" }, "봉 고가·저가에 붙기"),
        h(
          "button",
          {
            type: "button",
            class: `mag${this.draw.magnet ? " on" : ""}`,
            "aria-pressed": String(this.draw.magnet),
            onclick: () => ((this.draw.magnet = !this.draw.magnet), this.renderPop()),
          },
          `자석 ${this.draw.magnet ? "켬" : "끔"}`,
        ),
      ),
      n ? item(`전체 지우기 (${n}개)`, () => this.draw.clear(), "danger") : null,
    );
  }

  // ── drawings: server (판 기록) when the backend has the route, else this device ──
  private drawServer = true;
  private drawTimer = 0;

  private drawKey(): string {
    return `trfj.draw.${this.id}`;
  }

  private localDrawings(): Drawing[] {
    try {
      const v = JSON.parse(localStorage.getItem(this.drawKey()) ?? "[]") as unknown;
      return Array.isArray(v) ? (v as Drawing[]) : [];
    } catch {
      return [];
    }
  }

  private drawIds: string[] = [];
  private finalDrawings: Drawing[] = [];

  private async loadDrawings(): Promise<void> {
    const local = this.localDrawings();
    let list = local;
    try {
      const doc = await api<{ drawings: Drawing[] }>("GET", `/sessions/${this.id}/drawings`);
      list = doc.drawings.length || !local.length ? doc.drawings : local;
      if (!doc.drawings.length && local.length) this.saveDrawings(local);
    } catch {
      this.drawServer = false; // older backend: keep them on this device
    }
    this.drawIds = list.map((d) => d.id);
    this.finalDrawings = list;
    if (!this.destroyed && !this.review) this.draw.set(list);
  }

  private saveDrawings(list: Drawing[]): void {
    if (this.review) return; // 매매 다시 보기 shows old versions; never save them
    const ids = list.map((d) => d.id);
    const kind: ViewKind =
      !list.length && this.drawIds.length > 1
        ? "draw_clear"
        : ids.length > this.drawIds.length
          ? "draw_add"
          : ids.length < this.drawIds.length
            ? "draw_delete"
            : "draw_edit";
    this.drawIds = ids;
    this.finalDrawings = list;
    this.record(kind);
    localStorage.setItem(this.drawKey(), JSON.stringify(list));
    if (!this.pop.hidden && this.popKind === "draw") this.renderPop();
    if (!this.drawServer) return;
    window.clearTimeout(this.drawTimer);
    this.drawTimer = window.setTimeout(() => {
      api("PUT", `/sessions/${this.id}/drawings`, { drawings: list }).catch(() => {
        this.drawServer = false;
      });
    }, 400);
  }

  private masked(): { symbol: boolean; date: boolean } {
    const o = this.view.session.server_options;
    const open = this.view.session.phase !== "finished";
    return { symbol: open && !!o?.mask_symbol, date: open && !!o?.mask_date };
  }

  /** Long side for stop/exit rules: the position when there is one (a 빠른 매수 in a short
   * plan makes a long), else the plan. */
  private long(): boolean {
    const units = this.view.session.live?.position_units ?? 0;
    if (units !== 0 && this.view.session.phase === "trading") return units > 0;
    const side = this.view.session.plan?.side ?? this.draft?.side ?? "long";
    return side !== "short";
  }

  /** What a line could close: a sell closes a long, a buy closes a short. */
  private holding(line?: Line): number {
    const units = this.view.session.live?.position_units ?? 0;
    if (line?.kind === "sell") return Math.max(0, units);
    if (line?.kind === "buy") return Math.max(0, -units);
    return Math.max(0, this.long() ? units : -units);
  }

  private dragContext(origin: number, line?: Line) {
    const live = this.view.session.live;
    let riskBase: number | null = null;
    if (live?.average_price != null && live.position_units !== 0) {
      riskBase = this.space.disp(live.average_price);
    } else if (this.draft?.entries.length) {
      const w = weights(this.draft.entries.length);
      riskBase = this.draft.entries.reduce((sum, p, i) => sum + p * (w[i] ?? 0), 0) / 100;
    }
    return {
      space: this.space,
      current: this.cv.current() ?? origin,
      holding: this.holding(line),
      long: this.long(),
      origin,
      riskBase,
      bar: this.cv.lastBar(),
    };
  }

  // ── chart data ────────────────────────────────────────────────────────────
  private candles(bars: Bar[]): CandlestickData<Time>[] {
    const k = this.space.k;
    return bars.map(([t, o, hi, lo, c, v]) => ({
      time: chartTime(this.res, t, this.tz) as UTCTimestamp,
      open: o * k,
      high: hi * k,
      low: lo * k,
      close: c * k,
      customValues: { v, t },
    }));
  }

  private async loadChart(revealFrom: number | null = null): Promise<void> {
    const chart = await api<ChartBars>(
      "GET",
      `/sessions/${this.id}/chart?res=${encodeURIComponent(this.res)}`,
    );
    this.tz = chart.tz;
    const data = this.candles(chart.bars);
    this.dates = new Set(data.map((d) => wallDate(d.time as number)));
    const sample = data[data.length - 1]?.close ?? 100;
    const precision = this.space.precision(sample);
    this.cv.setFormat({
      precision,
      minMove: 10 ** -precision,
      time: (t) => this.timeLabel(t),
      tick: (t, type) => this.tickLabel(t, type),
    });
    this.ind.setResolution(this.res);
    const visible = isDaily(this.res) ? 120 : 100;
    const rest = revealFrom == null ? [] : data.filter((d) => (d.time as number) > revealFrom);
    if (!rest.length || reducedMotion()) {
      this.cv.setBars(data, visible);
      this.cv.setFuture(this.view.session.phase !== "finished" && !this.view.server.at_end);
      this.drawState();
      return;
    }
    // Reveal: the bars after the cursor flow in over ~1.5 s.
    this.cv.setBars(data.slice(0, data.length - rest.length), visible);
    this.cv.setFuture(false);
    this.drawState();
    const chunks = Math.min(15, rest.length);
    const per = Math.ceil(rest.length / chunks);
    for (let i = 0; i < rest.length; i += per) {
      this.cv.mergeBars(rest.slice(i, i + per));
      this.cv.chart.timeScale().scrollToRealTime();
      await sleep(1500 / chunks);
    }
    this.drawState();
  }

  private merge(chart: ChartBars | null): void {
    if (!chart || chart.res !== this.res) return;
    const data = this.candles(chart.bars);
    for (const d of data) this.dates.add(wallDate(d.time as number));
    this.cv.mergeBars(data);
  }

  private dayIndex(): DayIndex {
    const d0 = this.view.session.problem.day;
    return new DayIndex(this.dates, this.res === "W" ? mondayOf(d0) : d0);
  }

  private timeLabel(t: number): string {
    const date = wallDate(t);
    const day = this.masked().date ? this.dayIndex().label(date, this.res === "W" ? "W" : "D") : dateLabel(date);
    return isDaily(this.res) ? day : `${day} ${wallHM(t)}`;
  }

  private tickLabel(t: number, type: TickMarkType): string | null {
    const date = wallDate(t);
    if (type === TickMarkType.Time || type === TickMarkType.TimeWithSeconds) return wallHM(t);
    if (this.masked().date) return this.dayIndex().label(date, this.res === "W" ? "W" : "D");
    if (type === TickMarkType.Year) return date.slice(0, 4);
    if (type === TickMarkType.Month) return date.slice(0, 7);
    return date.slice(5);
  }

  private cursorLabel(cursor: number | null): string {
    const s = this.view.session;
    if (cursor == null) return "";
    const masked = this.masked().date;
    const windows = s.problem.windows;
    for (let i = 0; i < windows.length; i++) {
      const w = windows[i];
      if (!w) continue;
      const open = Date.parse(w.open_utc) / 1000;
      const close = Date.parse(w.close_utc) / 1000;
      const name = masked ? `D${i}` : `${w.day.slice(5)} D${i}`;
      if (cursor <= open) return `${name} 시작 전`;
      if (cursor <= close + 60) {
        if (cursor >= close) return `${name} ${s.problem.market === "crypto" ? "하루 끝" : "장 끝"}`;
        return `${name} ${wallHM(cursor + tzOffset(this.tz, cursor))}`;
      }
    }
    return "평가 끝";
  }

  /** Lines, fill markers and the average line from the server state. */
  private drawState(): void {
    if (this.review) {
      this.drawReview();
      return;
    }
    const s = this.view.session;
    const live = s.live;
    if (s.phase === "issued" && this.draft) {
      this.cv.setLines(draftLines(this.draft));
    } else if (s.phase === "trading" && live) {
      const lines = this.view.server.at_end ? [] : linesFromLive(live, this.space);
      const pos = this.positionLine();
      if (pos) lines.push(pos);
      const quick = this.quickLines();
      lines.push(...quick);
      if (quick.length) this.quickTip();
      // A move sent while play goes on: keep the line where it was dropped until the server answers.
      const pend = this.pendingMove;
      this.cv.setLines(pend ? lines.map((l) => (l.id === pend.id ? { ...l, price: pend.price } : l)) : lines);
      this.cv.redrag();
    } else {
      this.cv.setLines([]);
    }
    const avg =
      live && live.position_units !== 0 && live.average_price != null && s.phase !== "finished"
        ? this.space.disp(live.average_price)
        : null;
    // Trading: the position line (draggable for TP/SL) shows the average instead.
    this.cv.setAverage(s.phase === "trading" ? null : avg, live?.unrealized_r != null ? `평가 ${signedR(live.unrealized_r, 1)}` : "평단");
    const fills = (s.phase === "finished" ? s.score?.live?.fills : live?.fills) ?? live?.fills ?? [];
    const marks = this.markers(fills);
    const after = this.afterExit();
    if (after) {
      marks.push({ time: after.hi.time, price: after.hi.price, buy: false, text: "청산 뒤 최고", extreme: true });
      marks.push({ time: after.lo.time, price: after.lo.price, buy: true, text: "청산 뒤 최저", extreme: true });
    }
    this.cv.setMarkers(marks);
  }

  // ── 화면 기록 ─────────────────────────────────────────────────────────
  private rec!: ViewRecorder;

  private liveLines(): Line[] {
    const s = this.view.session;
    if (s.phase === "issued" && this.draft) return draftLines(this.draft);
    if (s.phase === "trading" && s.live && !this.view.server.at_end) return linesFromLive(s.live, this.space);
    return [];
  }

  private intentLabel(body: Record<string, unknown>): string {
    const kind = String(body.kind);
    const price = (body.price ?? body.stop) as number | undefined;
    const at = price != null ? ` ${this.space.fmt(this.space.disp(price))}` : "";
    if (kind === "buy" || kind === "sell") return `${VIEW_LABEL[kind]} ${pct(Number(body.fraction ?? 1))} (바로)`;
    if (kind === "place_limit") return `${body.side === "sell" ? "매도" : "매수"} 지정가 걸기${at}`;
    return `${VIEW_LABEL[kind] ?? kind}${at}`;
  }

  /** What the screen shows right now, after an action (never during review). */
  private record(kind: ViewKind, label = ""): void {
    if (this.review || !this.rec || this.destroyed) return;
    const s = this.view.session;
    if (s.phase === "issued" && kind !== "plan_lock") return;
    const live = s.live;
    let range: ViewSnap["range"] = null;
    let price: ViewSnap["price"] = { auto: true, lo: null, hi: null };
    try {
      const r = this.cv.chart.timeScale().getVisibleRange();
      if (r) range = { from: Number(r.from), to: Number(r.to) };
      const ps = this.cv.chart.priceScale("right");
      const pr = ps.getVisibleRange();
      price = { auto: ps.options().autoScale, lo: pr?.from ?? null, hi: pr?.to ?? null };
    } catch {
      // not laid out yet
    }
    this.rec.add({
      kind,
      label: label || VIEW_LABEL[kind] || kind,
      cursor_s: s.cursor_s,
      res: this.res,
      at_client_ms: Date.now(),
      range,
      price,
      ind: { ...prefs().ind },
      panes: this.cv.chart.panes().map((p) => Math.round(p.getStretchFactor() * 1000) / 1000),
      drawings: this.draw.drawings.map((d) => ({ ...d, pts: d.pts.map((pt) => ({ ...pt })) })),
      lines: this.liveLines(),
      fills: live?.fills.length ?? 0,
      position: live?.position_units ?? 0,
      thumb: thumbnail(this.cv.chart),
    });
  }

  // ── 매매 다시 보기 (finished sessions) ────────────────────────────────
  private timeline: ViewItem[] | null = null;
  private timelineNote = "";
  private review: { i: number; after: boolean; playing: boolean; cut: number } | null = null;
  private reviewItem: ViewItem | null = null;
  private thumbs = new Map<number, string>();

  private async loadTimeline(): Promise<void> {
    const s = this.view.session;
    let items: ViewItem[] = [];
    let serverViews = true;
    try {
      const rows = await api<ViewItem[]>("GET", `/sessions/${this.id}/views`);
      items = rows.map((v) => ({ ...v, thumb: v.thumb ? true : null }));
    } catch (error) {
      serverViews = !(error instanceof ApiError && (error.status === 404 || error.status === 405));
    }
    const local = this.rec.local();
    if (local.length) {
      const start = items.length;
      items = [...items, ...local.map((v, i) => ({ ...v, seq: start + i, thumb: v.thumb ?? null }))];
    }
    const decision = s.plan?.decision_resolution ?? this.res;
    if (items.length) {
      this.timelineNote = serverViews
        ? local.length
          ? `화면 기록 ${items.length}개 (${local.length}개는 아직 이 기기에만 있음)`
          : `화면 기록 ${items.length}개`
        : `서버 업데이트 대기 · 이 기기에 있는 화면 기록 ${items.length}개만 보입니다`;
    } else {
      // No screen record: rebuild from the server's intents and fills.
      let intents: RecordDetail["session"]["intents"] = [];
      try {
        intents = (await api<RecordDetail>("GET", `/records/${this.id}`)).session.intents;
      } catch {
        // older backend: fills only
      }
      const fills = s.score?.live?.fills ?? s.live?.fills ?? [];
      const sec = 60; // fills are stamped with their 1-minute scoring bar
      items = rebuildTimeline(
        s.plan?.replay_time_s ?? null,
        decision,
        intents,
        fills,
        (real) => this.space.fmt(this.space.disp(real)),
        sec,
      );
      this.timelineNote = `화면 기록 없음 · 서버의 주문·체결로 복원 (봉 단위 = 판단 봉 ${RES_LABEL[decision] ?? decision}${intents.length ? "" : " · 주문 기록은 서버 업데이트 뒤"})`;
    }
    this.timeline = items;
    if (!this.destroyed) this.refresh();
  }

  private async thumbUrl(item: ViewItem): Promise<string | null> {
    if (typeof item.thumb === "string") return item.thumb;
    if (item.thumb !== true) return null;
    const hit = this.thumbs.get(item.seq);
    if (hit) return hit;
    const url = await apiBlobUrl(`/sessions/${this.id}/views/${item.seq}/thumb`);
    if (url) this.thumbs.set(item.seq, url);
    return url;
  }

  private chartAt(res: string, until: number | null): Promise<ChartBars> {
    const q = until == null ? "" : `&until=${until}`;
    return api<ChartBars>("GET", `/sessions/${this.id}/chart?res=${encodeURIComponent(res)}${q}`);
  }

  /** Put the chart back exactly as it was at timeline item i. */
  private async restoreAt(i: number, keepRange = false): Promise<void> {
    const items = this.timeline ?? [];
    const it = items[i];
    if (!it) return;
    const after = this.review?.after ?? false;
    this.review = { i, after, playing: this.review?.playing ?? false, cut: 0 };
    this.reviewItem = it;
    const offered = this.view.server.chart_resolutions;
    this.res = offered.includes(it.res) ? it.res : this.res;
    this.ind.setResolution(this.res);
    const at = it.cursor_s ?? this.view.session.cursor_s ?? 0;
    const [chart, full] = await Promise.all([this.chartAt(this.res, at), after ? this.chartAt(this.res, null) : null]);
    let data = this.candles(chart.bars);
    // A backend without ?until: cut here (bars that started before the cursor).
    if (chart.cursor_s > at) data = data.filter((d) => Number((d.customValues as { t: number }).t) < at);
    const cut = data.length;
    if (full) {
      const last = Number((data[cut - 1]?.customValues as { t?: number } | undefined)?.t ?? 0);
      const fade = "rgba(140, 148, 165, 0.38)";
      const rest = this.candles(full.bars)
        .filter((d) => Number((d.customValues as { t: number }).t) > last)
        .map((d) => ({ ...d, color: fade, wickColor: fade, borderColor: fade }));
      data = [...data, ...rest];
    }
    this.review.cut = cut;
    const kept = keepRange ? this.cv.chart.timeScale().getVisibleRange() : null;
    this.cv.setBars(data, isDaily(this.res) ? 120 : 100);
    if (kept) this.cv.chart.timeScale().setVisibleRange(kept);
    this.cv.setFuture(false);
    this.ind.setOverride(it.ind ?? null);
    if (it.panes?.length) {
      const panes = this.cv.chart.panes();
      it.panes.forEach((f, k) => panes[k]?.setStretchFactor(f));
    }
    if (!keepRange) {
      if (it.range) this.cv.chart.timeScale().setVisibleRange({ from: it.range.from as UTCTimestamp, to: it.range.to as UTCTimestamp });
      else this.cv.chart.timeScale().setVisibleLogicalRange({ from: cut - 100, to: cut + 6 });
      const ps = this.cv.chart.priceScale("right");
      if (it.price && !it.price.auto && it.price.lo != null && it.price.hi != null) {
        ps.setAutoScale(false);
        ps.setVisibleRange({ from: it.price.lo, to: it.price.hi });
      } else ps.setAutoScale(true);
    }
    this.draw.set(it.drawings ?? this.finalDrawings);
    this.refresh();
    this.sheetBody.querySelector(`[data-seq="${it.seq}"]`)?.scrollIntoView({ block: "nearest" });
  }

  private drawReview(): void {
    const it = this.reviewItem;
    const review = this.review;
    if (!it || !review) return;
    this.cv.setLines((it.lines ?? []).map((l) => ({ ...l, removable: false })));
    this.cv.setAverage(null);
    const at = it.cursor_s ?? 0;
    const fills = (this.view.session.score?.live?.fills ?? []).filter((f) => f.time_s < at);
    const marks = this.markers(fills);
    const bars = this.cv.bars();
    const bar = bars[Math.max(0, review.cut - 1)];
    if (bar) marks.push({ time: bar.time as number, price: bar.high, buy: false, text: `▶ ${it.label}`, extreme: true });
    this.cv.setMarkers(marks);
  }

  private async exitReview(): Promise<void> {
    this.review = null;
    this.reviewItem = null;
    this.ind.setOverride(null);
    const s = this.view.session;
    this.res = prefs().res[s.style] && this.view.server.chart_resolutions.includes(prefs().res[s.style]!) ? prefs().res[s.style]! : this.res;
    this.cv.chart.priceScale("right").setAutoScale(true);
    await this.loadChart();
    this.draw.set(this.finalDrawings);
    this.refresh();
  }

  private toggleAfter(): void {
    if (!this.review) return;
    this.review.after = !this.review.after;
    void this.restoreAt(this.review.i, true);
  }

  /** ▶ 재생: from this action on, follow my resolution/zoom and let the bars flow (배속). */
  private async play(): Promise<void> {
    const items = this.timeline ?? [];
    if (!items.length) return;
    if (this.review?.playing) {
      this.review.playing = false;
      this.refresh();
      return;
    }
    let i = this.review ? this.review.i : 0;
    await this.restoreAt(i);
    if (!this.review) return;
    this.review.playing = true;
    this.review.after = false;
    this.refresh();
    const full = new Map<string, CandlestickData<Time>[]>();
    while (this.review?.playing && i < items.length - 1) {
      const next = items[i + 1]!;
      const res = this.res;
      if (!full.has(res)) full.set(res, this.candles((await this.chartAt(res, null)).bars));
      const all = full.get(res)!;
      const from = Number((this.cv.bars().at(-1)?.customValues as { t?: number } | undefined)?.t ?? 0);
      const to = next.cursor_s ?? from;
      const flow = all.filter((d) => {
        const t = Number((d.customValues as { t: number }).t);
        return t > from && t < to;
      });
      const mult = prefs().mult || 1;
      const per = Math.max(1, Math.ceil(flow.length / 40)); // at most ~40 frames between two actions
      for (let k = 0; k < flow.length && this.review?.playing; k += per) {
        this.cv.mergeBars(flow.slice(k, k + per));
        await sleep(110 / mult);
      }
      if (!this.review?.playing) break;
      i += 1;
      await this.restoreAt(i, next.res === res && !next.range);
      await sleep(500 / mult);
    }
    if (this.review) this.review.playing = false;
    this.refresh();
  }

  private renderTimeline(): HTMLElement | null {
    const items = this.timeline;
    if (!items) return this.section("매매 다시 보기", h("p", { class: "muted small" }, "불러오는 중…"));
    if (!items.length) return this.section("매매 다시 보기", h("p", { class: "muted small" }, "행동 기록이 없습니다."));
    const review = this.review;
    const i = review?.i ?? -1;
    const list = h(
      "ol",
      { class: "timeline" },
      ...items.map((it, k) => {
        const img = h("img", { alt: "", loading: "lazy", hidden: true });
        void this.thumbUrl(it).then((url) => {
          if (url) {
            (img as HTMLImageElement).src = url;
            img.hidden = false;
          }
        });
        return h(
          "li",
          { class: k === i ? "on" : "", "data-seq": String(it.seq), onclick: () => void this.restoreAt(k) },
          h("span", { class: "t" }, this.cursorLabel(it.cursor_s)),
          h("span", { class: "l" }, it.label, it.res ? h("small", { class: "muted" }, ` · ${RES_LABEL[it.res] ?? it.res}`) : null),
          img,
        );
      }),
    );
    return this.section(
      "매매 다시 보기",
      h("p", { class: "muted small" }, this.timelineNote),
      h(
        "div",
        { class: "row wrap tl-ctl" },
        h("button", { type: "button", class: "btn", disabled: i <= 0, onclick: () => void this.restoreAt(i - 1) }, "◀ 이전 행동"),
        h("button", { type: "button", class: "btn", disabled: i >= items.length - 1, onclick: () => void this.restoreAt(i + 1) }, "다음 행동 ▶"),
        h("button", { type: "button", class: `btn${review?.playing ? " on" : ""}`, onclick: () => void this.play() }, review?.playing ? "⏸ 멈춤" : `▶ 재생 ${prefs().mult || 1}×`),
        review ? toggle("이 뒤 봉 보기", review.after, () => this.toggleAfter()) : null,
        review ? h("button", { type: "button", class: "btn", onclick: () => void this.exitReview() }, "전체 보기") : null,
      ),
      list,
    );
  }

  /** 내 계획 (그때 고른 이유·메모 포함). */
  private renderMyPlan(): HTMLElement | null {
    const plan = this.view.session.plan;
    if (!plan) return null;
    const VIEW: Record<string, string> = { up: "상승", down: "하락", range: "횡보", sideways: "횡보" };
    const SIDE: Record<string, string> = { long: "롱(사서 팔기)", short: "숏", watch: "관망" };
    const price = (v: number) => this.space.fmt(this.space.disp(v));
    const notes = (this.timeline ?? []).filter((t) => t.note).map((t) => `${this.cursorLabel(t.cursor_s)} ${t.note}`);
    return this.section(
      "내 계획",
      h(
        "ul",
        { class: "plain small" },
        h("li", {}, `큰 흐름 ${VIEW[plan.trend] ?? plan.trend} · 오늘 ${VIEW[plan.today] ?? plan.today} · ${SIDE[plan.side] ?? plan.side} · 판단 봉 ${RES_LABEL[plan.decision_resolution] ?? plan.decision_resolution}`),
        plan.entries.length ? h("li", {}, `진입 ${plan.entries.map((e) => `${price(e.price)} (${e.weight}%)`).join(", ")}`) : null,
        plan.stop != null ? h("li", {}, `손절 ${price(plan.stop)}`) : plan.no_stop ? h("li", {}, "손절 없음") : null,
        plan.targets.length ? h("li", {}, `목표 ${plan.targets.map((e) => `${price(e.price)} (${e.weight}%)`).join(", ")}`) : null,
        plan.scenario ? h("li", {}, `고른 이유: ${plan.scenario}`) : null,
        plan.tags?.length ? h("li", { class: "muted" }, `태그 ${plan.tags.join(" · ")}`) : null,
        ...notes.map((n) => h("li", { class: "muted" }, `메모: ${n}`)),
      ),
    );
  }

  /**
   * Finished trade that went back to flat before the evaluation end: the highest
   * and lowest bar after the last exit, and what holding on would have meant in R
   * (from the average exit price, in the session's 1R).
   */
  private afterExit(): {
    hi: { time: number; price: number };
    lo: { time: number; price: number };
    missedR: number | null;
    avoidedR: number | null;
  } | null {
    const s = this.view.session;
    const live = s.score?.live ?? s.live;
    if (s.phase !== "finished" || !live || !s.plan || s.plan.side === "watch") return null;
    if (Math.abs(live.position_units) > 1e-6) return null;
    const sign = s.plan.side === "long" ? 1 : -1;
    const exits = live.fills.filter((f) => f.units * sign < 0 && f.source !== "hold_end");
    const last = exits[exits.length - 1];
    if (!last) return null;
    const t0 = chartTime(this.res, last.time_s, this.tz);
    const bars = this.cv.bars().filter((d) => (d.time as number) > t0);
    if (!bars.length) return null;
    let hi = bars[0]!;
    let lo = bars[0]!;
    for (const b of bars) {
      if (b.high > hi.high) hi = b;
      if (b.low < lo.low) lo = b;
    }
    const size = exits.reduce((a, f) => a + Math.abs(f.units), 0);
    const exitAvg = size ? exits.reduce((a, f) => a + f.price * Math.abs(f.units), 0) / size : last.price;
    const unit = live.r_unit;
    const hiReal = this.space.real(hi.high);
    const loReal = this.space.real(lo.low);
    const fav = sign > 0 ? hiReal - exitAvg : exitAvg - loReal; // further in my direction
    const adv = sign > 0 ? exitAvg - loReal : hiReal - exitAvg; // against me
    return {
      hi: { time: hi.time as number, price: hi.high },
      lo: { time: lo.time as number, price: lo.low },
      missedR: unit ? Math.max(0, fav) / unit : null,
      avoidedR: unit ? Math.max(0, adv) / unit : null,
    };
  }

  private markers(fills: Fill[]): Marker[] {
    const data = this.cv.bars();
    const times = data.map((d) => d.time as number);
    const out: Marker[] = [];
    for (const fill of fills) {
      const t = chartTime(this.res, fill.time_s, this.tz);
      let lo = 0;
      let hi = times.length - 1;
      let found = -1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        if ((times[mid] ?? 0) <= t) {
          found = mid;
          lo = mid + 1;
        } else hi = mid - 1;
      }
      if (found < 0) continue;
      const short: Record<string, string> = { stop: "손절", target: "목표", hold_end: "끝", rule_exit: "규칙" };
      out.push({
        time: times[found] ?? t,
        price: this.space.disp(fill.price),
        buy: fill.units > 0,
        text: short[fill.source] ?? "",
      });
    }
    return out;
  }

  // ── requests ─────────────────────────────────────────────────────────────
  private run<T>(fn: () => Promise<T>): Promise<T | null> {
    const next = this.queue.then(fn).catch((error: unknown) => {
      if (offline(error)) {
        this.reconnect();
        return null;
      }
      toast(message(error));
      return null;
    });
    this.queue = next;
    return next;
  }

  private apply(view: ServerView): void {
    const before = this.view.session.live?.fills.length ?? 0;
    this.view = view;
    const fills = view.session.live?.fills ?? [];
    for (const fill of fills.slice(before)) this.logFill(fill);
    this.refresh();
    if (fills.length > before) {
      const f = fills[fills.length - 1]!;
      this.record("fill", `체결 ${f.units > 0 ? "매수" : "매도"} ${this.space.fmt(this.space.disp(f.price))} · ${pct(Math.abs(f.units))} (${SOURCE_TEXT[f.source] ?? f.source})`);
      this.fillFeedback();
      this.checkDone();
    }
  }

  // ── ⏩ 배속 ────────────────────────────────────────────────────────────
  /** ⏩ / ⏸ with the multiplier; a long press cycles the multiplier too. */
  private ffButton(cls: string, done = false): HTMLElement {
    const mult = speedKey() === "normal" ? `${prefs().mult || 1}×` : SPEEDS[speedKey()]?.label ?? "";
    let timer = 0;
    let long = false;
    const el = h(
      "button",
      {
        type: "button",
        class: `${cls} ff${this.auto ? " on" : ""}`,
        "aria-label": this.auto ? "멈춤" : "재생 (길게: 배속)",
        disabled: done && !this.auto,
        onclick: () => {
          // the long press re-renders this button: its click lands on the new one
          if (long || performance.now() - this.multAt < 900) return void (long = false);
          void this.toggleAuto();
        },
      },
      this.auto ? "⏸" : "⏯",
      h("small", {}, mult),
    );
    el.addEventListener("pointerdown", () => {
      long = false;
      timer = window.setTimeout(() => ((long = true), this.cycleMult()), 550);
    });
    for (const t of ["pointerup", "pointerleave", "pointercancel"]) el.addEventListener(t, () => window.clearTimeout(timer));
    el.addEventListener("contextmenu", (e) => e.preventDefault());
    return el;
  }

  /** 1× → 2× → 4× → 8× → 16× → 1×; takes effect from the next step (also mid-play). */
  private multAt = -1e9;

  private cycleMult(): void {
    this.multAt = performance.now();
    const p = prefs();
    const i = MULTS.indexOf(p.mult || 1);
    const next = MULTS[(i + 1) % MULTS.length] ?? 1;
    savePrefs({ mult: next, ...(speedKey() === "normal" ? {} : { speed: "normal" }) });
    toast(`배속 ${next}×`, "info");
    this.refresh();
  }

  // ── 매매 완료 → 자동 끝내기 ─────────────────────────────────────────────
  private cycleFrom = 0; // fills before this index belong to a trade already "done" (계속 매매)
  private doneCard: HTMLElement | null = null;
  private doneTimer = 0;

  /** Entries in the plan's direction reached 100% and the position is back to 0. */
  private checkDone(): void {
    const s = this.view.session;
    const live = s.live;
    if (s.phase !== "trading" || !live || !s.plan || s.plan.side === "watch") return;
    if (!prefs().autoFinish || this.doneCard || Math.abs(live.position_units) > 1e-6) return;
    const sign = s.plan.side === "long" ? 1 : -1;
    const entered = live.fills
      .slice(this.cycleFrom)
      .reduce((sum, f) => sum + (f.units * sign > 0 ? Math.abs(f.units) : 0), 0);
    if (entered < 0.999) return;
    if (this.auto) this.record("auto_stop", "빨리 감기 멈춤 · 매매 완료");
    this.auto = false;
    const r = live.realized_r ?? 0;
    let left = 3;
    const count = h("span", { class: "muted" }, `${left}초 뒤 채점하고 남은 봉을 공개합니다`);
    const close = () => {
      window.clearInterval(this.doneTimer);
      this.doneCard?.remove();
      this.doneCard = null;
    };
    this.doneCard = h(
      "div",
      { class: "donecard", role: "status" },
      h("b", {}, "매매 완료 · 실현 ", h("span", { class: tone(r) }, signedR(r, 1))),
      count,
      h(
        "div",
        { class: "row" },
        h("button", { type: "button", class: "btn", onclick: () => {
          close();
          this.cycleFrom = this.view.session.live?.fills.length ?? 0;
          this.pushLog("매매 완료 · 계속 매매");
          this.refresh();
        } }, "계속 매매"),
        h("button", { type: "button", class: "btn pri", onclick: () => (close(), this.finishAndReveal()) }, "지금 채점"),
      ),
    );
    this.stageEl.append(this.doneCard);
    this.refresh();
    this.doneTimer = window.setInterval(() => {
      left -= 1;
      if (left > 0) count.textContent = `${left}초 뒤 채점하고 남은 봉을 공개합니다`;
      else {
        close();
        this.finishAndReveal();
      }
    }, 1000);
  }

  /** Finish (server plays the rest and scores), then let the hidden bars flow in. */
  private finishAndReveal(): void {
    this.stopAuto();
    const from = (this.cv.bars().at(-1)?.time as number | undefined) ?? null;
    this.pushLog("매매 완료 · 자동 채점");
    this.record("finish", "매매 완료 · 자동 채점");
    void this.run(async () => {
      this.view = await api<ServerView>("POST", `/sessions/${this.id}/finish`);
      await this.loadChart(from);
      this.refresh();
      void this.loadTimeline();
    });
  }

  private logFill(fill: Fill): void {
    const side = fill.units > 0 ? "매수" : "매도";
    const at = this.fillLabel(fill.time_s);
    this.pushLog(
      `${at} ${side} ${this.space.fmt(this.space.disp(fill.price))} · ${pct(Math.abs(fill.units))} (${SOURCE_TEXT[fill.source] ?? fill.source}${fill.gap ? " · 갭" : ""})`,
    );
  }

  /** "03-22 D1 10:05" (bar start); daily decision bars show the day only. */
  private fillLabel(timeS: number): string {
    const windows = this.view.session.problem.windows;
    const masked = this.masked().date;
    let i = windows.findIndex((w) => timeS < Date.parse(w.close_utc) / 1000 + 60);
    if (i < 0) i = windows.length - 1;
    const day = windows[i]?.day ?? "";
    const name = masked ? `D${i}` : `${day.slice(5)} D${i}`;
    if (isDaily(this.view.session.plan?.decision_resolution ?? "")) return name;
    return `${name} ${wallHM(timeS + tzOffset(this.tz, timeS))}`;
  }

  private pushLog(text: string): void {
    this.log.unshift(text);
    this.log = this.log.slice(0, 8);
  }

  private pendingMove: { id: string; price: number } | null = null;

  private intent(body: Record<string, unknown>, restore?: () => void, record?: Recorded): void {
    this.stopAuto();
    this.send(body, restore, record);
  }

  private send(body: Record<string, unknown>, restore?: () => void, record?: Recorded): void {
    void this.run(async () => {
      try {
        const seq = this.view.session.intents.length;
        const fills = this.view.session.live?.fills.length ?? 0;
        const pending = new Set((this.view.session.live?.pending ?? []).map((o) => o.order_id));
        const view = await api<ServerView>("POST", `/sessions/${this.id}/intents`, body);
        this.apply(view);
        this.record(record?.kind ?? (body.kind as ViewKind), record?.label ?? this.intentLabel(body));
        const now = view.session.live?.fills ?? [];
        if (now.length > fills && !this.auto) this.offerUndo(seq, now.slice(fills));
        else if (record?.placed) {
          const added = (view.session.live?.pending ?? []).find((o) => !pending.has(o.order_id));
          if (added) record.placed(added.order_id);
        }
      } catch (error) {
        restore?.();
        throw error;
      }
    });
  }

  private until(): string[] {
    const p = prefs();
    // Daily decision bars: every step is a new session, so "새 장" would stop each bar.
    const daily = isDaily(this.view.session.plan?.decision_resolution ?? "");
    const out = ["fill", ...(p.near ? ["near_line"] : [])];
    if (this.view.session.problem.market === "crypto") {
      // No sessions in crypto: stop by time (+1h/+4h) or at the end of the UTC day.
      if (!daily && p.cryptoStop) out.push(p.cryptoStop);
    } else if (p.newDay && !daily) out.push("next_open");
    return out;
  }

  private async step(n: number | null, until: string[], flowMs = 0): Promise<StepResult> {
    const result = await api<StepResult>("POST", `/sessions/${this.id}/step`, {
      ...(n == null ? {} : { n }),
      until,
      res: this.res,
    });
    const chart = result.chart;
    if (flowMs > 0 && chart && chart.res === this.res && chart.bars.length > 1) {
      // Several bars in one response (배속): show them one by one, evenly.
      const data = this.candles(chart.bars);
      for (const d of data) {
        this.dates.add(wallDate(d.time as number));
        this.cv.mergeBars([d]);
        await sleep(flowMs / data.length);
      }
    } else this.merge(chart);
    this.apply({ session: result.session, server: result.server });
    return result;
  }

  private stepOne(): void {
    this.stopAuto();
    void this.run(async () => {
      const r = await this.step(1, []);
      if (r.stopped_by === "end") {
        this.pushLog(STOP_TEXT.end ?? "");
        this.refresh();
      }
    });
  }

  // ── 주문표 (OKX) ─────────────────────────────────────────────────────────
  private tk: TicketState = newTicket();

  private ticketContext(): TicketContext {
    const s = this.view.session;
    const plan = s.plan;
    return {
      space: this.space,
      market: s.problem.market,
      current: this.cv.current() ?? (s.live?.last_close != null ? this.space.disp(s.live.last_close) : 0),
      live: s.live,
      planSide: (plan?.side ?? "long") as "long" | "short" | "watch",
      planStop: plan?.stop != null ? this.space.disp(plan.stop) : null,
      planTarget: plan?.targets[0] ? this.space.disp(plan.targets[0].price) : null,
      firstBar: this.firstBar(),
      done: this.view.server.at_end,
      fmtTime: (t) => this.cursorLabel(t + 60),
      send: (bodies, label) => this.sendMany(bodies, label),
      rerender: () => this.refresh(),
      sourceText: SOURCE_TEXT,
    };
  }

  /** Row [매수/롱]: tap = 주문표; long press = pick 25·50·75·100% first (§10 item 10). */
  private sideButton(side: "buy" | "sell", done: boolean): HTMLElement {
    let timer = 0;
    let long = false;
    const el = h(
      "button",
      {
        type: "button",
        class: `btn ${side}`,
        disabled: done,
        title: "길게 누르면 비중 고르기",
        onclick: () => {
          if (long) return void (long = false);
          this.openTicket(side);
        },
      },
      side === "buy" ? "매수/롱" : "매도/숏",
      h("small", { class: "sz" }, pct(this.tk.fraction)),
    );
    el.addEventListener("pointerdown", () => {
      long = false;
      timer = window.setTimeout(() => {
        long = true;
        navigator.vibrate?.(10);
        this.sizePicker(side, el);
      }, 500);
    });
    for (const t of ["pointerup", "pointerleave", "pointercancel"]) el.addEventListener(t, () => window.clearTimeout(timer));
    el.addEventListener("contextmenu", (e) => e.preventDefault());
    return el;
  }

  private sizePicker(side: "buy" | "sell", anchor: HTMLElement): void {
    const close = () => (this.menu.hidden = true);
    put(
      this.menu,
      h("div", { class: "menu-head" }, `${side === "buy" ? "매수/롱" : "매도/숏"} 비중 (계획 대비)`),
      h(
        "div",
        { class: "menu-grid four" },
        ...[0.25, 0.5, 0.75, 1].map((f) =>
          h("button", { type: "button", class: `${side}${Math.abs(this.tk.fraction - f) < 1e-6 ? " on" : ""}`, onclick: () => {
            close();
            this.tk.fraction = f;
            savePrefs({ size: f });
            this.openTicket(side);
          } }, pct(f)),
        ),
      ),
    );
    this.menu.hidden = false;
    const stage = this.stageEl.getBoundingClientRect();
    const a = anchor.getBoundingClientRect();
    const w = this.menu.offsetWidth;
    this.menu.style.left = `${Math.max(6, Math.min(stage.width - w - 6, a.left - stage.left + a.width / 2 - w / 2))}px`;
    this.menu.style.top = `${Math.max(6, a.top - stage.top - this.menu.offsetHeight - 10)}px`;
  }

  /** [매수/롱][매도/숏] in the row: open the 주문표 at half height with that side. */
  private openTicket(side: "buy" | "sell"): void {
    this.stopAuto();
    Object.assign(this.tk, { tab: "open", side, price: null });
    this.refresh();
    if (this.sheetState === 0) this.setSheet(1);
    this.sheetBody.scrollTo({ top: 0 });
  }

  /** Several intents in order (entry + TP + SL, 모두 청산); one undo covers all. */
  private sendMany(bodies: Body[], label: string): void {
    this.stopAuto();
    void this.run(async () => {
      const seq = this.view.session.intents.length;
      const fills = this.view.session.live?.fills.length ?? 0;
      for (const body of bodies) {
        const view = await api<ServerView>("POST", `/sessions/${this.id}/intents`, body);
        this.apply(view);
        this.record(body.kind as ViewKind, this.intentLabel(body));
      }
      this.pushLog(label);
      Object.assign(this.tk, { price: null, tpsl: false, tp: null, sl: null });
      this.refresh();
      const now = this.view.session.live?.fills ?? [];
      if (now.length > fills) this.offerUndo(seq, now.slice(fills));
      else toast(`주문 · ${label}`, "info");
    });
  }

  /** 빠른 주문선 (⚙ to turn off): 매수 just below the price, 매도 just above (OKX drag-to-trade). */
  private quickLines(): Line[] {
    const s = this.view.session;
    if (!prefs().quick || s.phase !== "trading" || this.view.server.at_end || this.review) return [];
    const cur = this.cv.current();
    if (cur == null) return [];
    const f = this.quickFraction();
    const tick = this.space.tick(cur);
    const base = { fraction: f, exit: false, removable: false, quick: true };
    return [
      { ...base, id: QUICK_BUY, kind: "buy", price: this.space.round(cur - tick) },
      { ...base, id: QUICK_SELL, kind: "sell", price: this.space.round(cur + tick) },
    ];
  }

  /** Once per device: say what the two new lines are (people who already saw the 첫 안내). */
  private quickTip(): void {
    try {
      if (localStorage.getItem("trfj.quickTip") === "1" || !guideSeen()) return;
      localStorage.setItem("trfj.quickTip", "1");
    } catch {
      return;
    }
    toastAction("새 기능 · 빨간 '빠른 매수'를 위로 끌어 현재가를 넘기면 바로 매수, 파란 '빠른 매도'를 아래로 끌어 넘기면 바로 매도 · 안 넘기면 지정가 · ⚙에서 끔", "알겠어요", () => undefined, 9000);
  }

  /** The 주문표 slider value (also what a long press on 매수/매도 picks). */
  private quickFraction(): number {
    return this.tk.fraction > 0 ? this.tk.fraction : prefs().size || 0.25;
  }

  private quickContext() {
    const live = this.view.session.live;
    const side = this.view.session.plan?.side;
    return {
      space: this.space,
      current: this.cv.current() ?? 0,
      held: live?.position_units ?? 0,
      planSign: (side === "long" ? 1 : side === "short" ? -1 : 0) as 1 | -1 | 0,
      fraction: this.quickFraction(),
      firstBar: this.firstBar(),
      bar: this.cv.lastBar(),
    };
  }

  private quick(line: Line, raw: number) {
    return quickDrop(line.kind === "buy" ? "buy" : "sell", raw, this.quickContext());
  }

  private dropQuick(line: Line, price: number): void {
    const d = this.quick(line, price);
    if (!d.body) {
      toast(d.text, "info");
      return;
    }
    const name = d.body.side === "buy" ? "매수" : "매도";
    const label = d.now
      ? `빠른 주문선 · 지금 ${name} ${pct(d.size)}`
      : `빠른 주문선 · 지정가 ${name} ${pct(d.size)} · ${this.space.fmt(d.price)}`;
    const record: Recorded = {
      kind: (d.now ? d.body.side : "place_limit") as ViewKind,
      label,
      // a drag that leaves a limit says so, with 취소 (a slipped tap once left 25% limits silently)
      placed: (id) =>
        toastAction(`지정가 ${name} ${pct(d.size)} 걸림 · ${this.space.fmt(d.price)}`, "취소", () =>
          this.intent({ kind: "cancel", order_id: id }),
        5000),
    };
    // 끄는 동안 진행 계속: play goes on and the server decides at its own cursor
    if (this.auto && prefs().dragPlay) this.send(d.body, undefined, record);
    else this.intent(d.body, undefined, record);
  }

  /** 포지션선: the average price, dragged up/down for TP/SL (OKX). */
  private positionLine(): Line | null {
    const live = this.view.session.live;
    if (!live || live.position_units === 0 || live.average_price == null || this.view.server.at_end) return null;
    const held = live.position_units;
    return {
      id: "pos",
      kind: "pos",
      price: this.space.disp(live.average_price),
      fraction: Math.abs(held),
      exit: false,
      removable: false,
      // narrow phones: a short chip, so it does not cover the 빠른 주문선 and 손절 chips near the price
      title:
        this.stageEl.clientWidth < 560
          ? `${held > 0 ? "롱" : "숏"} ${pct(Math.abs(held))} · ${signedR(live.unrealized_r ?? 0, 1)} ↕`
          : `포지션 ${held > 0 ? "롱" : "숏"} ${pct(Math.abs(held))} · 평가 ${signedR(live.unrealized_r ?? 0, 1)} · ↕ TP/SL`,
    };
  }

  private describePos(raw: number, origin: number): DragText {
    const live = this.view.session.live;
    const price = this.space.round(raw);
    const held = live?.position_units ?? 0;
    const r = live?.r_unit;
    const gain = (held > 0 ? price > origin : price < origin);
    const cur = this.cv.current() ?? origin;
    // past the current price: a TP there is a sell (buy) now, an SL there is refused
    const past = held > 0 ? price <= cur : price >= cur;
    const name = held > 0 ? "매도" : "매수";
    if (gain && past) {
      const tp = live?.pending.find((o) => o.kind === "target");
      const size = tp ? Math.min(Math.abs(tp.units), Math.abs(held)) : Math.abs(held);
      const nowR = r ? ` · ${signedR(((this.space.real(cur) - this.space.real(origin)) * held) / r, 1)}` : "";
      return { outcome: "fill", price, text: `놓으면 지금 ${name} ${this.space.fmt(cur)} · ${pct(size)} (현재가 ${held > 0 ? "아래" : "위"} 익절 = 바로 체결)${nowR}` };
    }
    // an SL must stay on the losing side of the current price (long: below it)
    const badStop = held > 0 ? price >= cur : price <= cur;
    if (!gain && badStop) {
      return { outcome: "nohold", price, text: `손절은 현재가 ${held > 0 ? "아래" : "위"}에만 · 지금 ${name}하려면 빠른 ${name}선을 끄세요` };
    }
    const rText = r ? ` · ${signedR(((this.space.real(price) - this.space.real(origin)) * held) / r, 1)}` : "";
    return {
      outcome: "move",
      price,
      text: gain ? `놓으면 익절(TP) 지정가 ${name} ${pct(Math.abs(held))} · ${this.space.fmt(price)}${rText}` : `놓으면 손절(SL) ${this.space.fmt(price)}${rText}`,
    };
  }

  private dropPos(price: number, origin: number): void {
    const live = this.view.session.live;
    if (!live || live.position_units === 0) return;
    const held = live.position_units;
    const gain = held > 0 ? price > origin : price < origin;
    if (gain) {
      const target = live.pending.find((o) => o.kind === "target");
      this.sendMany(
        [target ? { kind: "move_order", order_id: target.order_id, price: this.space.real(price) } : { kind: "place_limit", side: held > 0 ? "sell" : "buy", fraction: Math.abs(held), price: this.space.real(price) }],
        `TP ${this.space.fmt(price)}`,
      );
    } else {
      const cur = this.cv.current() ?? origin;
      const bad = held > 0 ? price >= cur : price <= cur;
      if (bad) {
        toast("손절은 현재가 너머에 둘 수 없습니다", "info");
        return;
      }
      this.sendMany([{ kind: "move_stop", stop: this.space.real(price) }], `SL ${this.space.fmt(price)}`);
    }
  }

  /** A bar was revealed since the lock (market orders and fills start there). */
  private firstBar(): boolean {
    const srv = this.view.server;
    return srv.first_bar ?? srv.orders_open ?? true;
  }

  /** ▶ 한 봉 · ⏯ 재생/멈춤 (길게: 배속) · ⏭ 다음 체결까지. */
  private playButtons(cls: string, done: boolean): HTMLElement[] {
    const c = cls ? `${cls} ` : "";
    return [
      this.tapButton(h("button", { type: "button", class: `${c}pri step1`, "aria-label": "한 봉", title: "한 봉 (Space)", disabled: done }, "▶"), "step1", () => this.stepOne()),
      this.ffButton(cls, done),
      this.tapButton(h("button", { type: "button", class: `${c}tofill`, "aria-label": "다음 체결까지", title: "다음 체결까지 (F)", disabled: done }, "⏭"), "tofill", () => this.stepToFill()),
    ];
  }

  private tapDown: { key: string; x: number; y: number } | null = null;
  private tapFired = 0;

  /**
   * A button that is redrawn on every step (▶ ⏭): a quick second tap whose press lands on
   * the old button and release on the new one has no click (mini 12/9 E). Fire on the
   * release instead, on whichever copy of the button is under the finger; click stays for
   * the keyboard.
   */
  private tapButton(el: HTMLElement, key: string, fn: () => void): HTMLElement {
    el.addEventListener("pointerdown", (e) => {
      if (e.button > 0) return;
      this.tapDown = { key, x: e.clientX, y: e.clientY };
    });
    el.addEventListener("pointerup", (e) => {
      const d = this.tapDown;
      this.tapDown = null;
      if ((el as HTMLButtonElement).disabled || !d || d.key !== key) return;
      if (Math.hypot(e.clientX - d.x, e.clientY - d.y) > 14) return; // slid off: not a tap
      this.tapFired = performance.now();
      fn();
    });
    el.addEventListener("click", () => {
      if (performance.now() - this.tapFired < 600) return; // already done on the release
      fn();
    });
    return el;
  }

  private stepToFill(): void {
    this.stopAuto();
    void this.run(async () => {
      const r = await this.step(null, ["fill"]);
      const crypto = this.view.session.problem.market === "crypto";
      const key = crypto && r.stopped_by === "session_end" ? "day_end" : r.stopped_by;
      this.pushLog(STOP_TEXT[key] ?? key);
      this.record("auto_stop", `다음 체결까지 · ${STOP_TEXT[key] ?? key}`);
      this.refresh();
    });
  }

  /** 체결 피드백: a short buzz (Android) or a flash of the chart (iOS has no vibrate). */
  private fillFeedback(): void {
    if (typeof navigator.vibrate === "function" && navigator.vibrate([18, 40, 18])) return;
    const el = this.stageEl;
    el.classList.remove("flash");
    void el.offsetWidth;
    el.classList.add("flash");
    window.setTimeout(() => el.classList.remove("flash"), 450);
  }

  /** 바로 체결 → "체결 · 되돌리기" 3초. Allowed while the cursor has not moved. */
  private offerUndo(fromSeq: number, fills: Fill[]): void {
    const f = fills[fills.length - 1]!;
    const text = `체결 ${f.units > 0 ? "매수" : "매도"} ${this.space.fmt(this.space.disp(f.price))}`;
    toastAction(text, "되돌리기", () => {
      void this.run(async () => {
        try {
          const view = await api<ServerView>("POST", `/sessions/${this.id}/undo`, { from_seq: fromSeq });
          this.apply(view);
          this.pushLog(`되돌림 · ${text}`);
          this.refresh();
          this.record("undo", `되돌림 · ${text}`);
          toast("되돌렸습니다 (채점에서 빠짐)", "info");
        } catch (error) {
          if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
            toast("되돌리기는 서버 업데이트 뒤에 됩니다", "info");
            return;
          }
          if (error instanceof ApiError && error.status === 409) {
            toast("봉이 넘어가 되돌릴 수 없습니다", "info");
            return;
          }
          throw error;
        }
      });
    });
  }

  private stopAuto(): void {
    if (!this.auto) return;
    this.auto = false;
    this.playAbort?.abort();
    this.releaseWake();
    this.record("auto_stop");
    this.refresh();
  }

  /** The play ended by itself (fill, session end, …): log why, stop. */
  private endAuto(result: StepResult | null): void {
    this.auto = false;
    this.releaseWake();
    if (result) {
      const crypto = this.view.session.problem.market === "crypto";
      const key = crypto && result.stopped_by === "session_end" ? "day_end" : result.stopped_by;
      this.pushLog(STOP_TEXT[key] ?? key);
      this.record("auto_stop", `빨리 감기 멈춤 · ${STOP_TEXT[key] ?? key}`);
    }
    if (result?.server.at_end && result.stopped_by !== "end") this.pushLog(STOP_TEXT.end ?? "");
    this.refresh();
  }

  private async toggleAuto(): Promise<void> {
    if (this.auto) {
      this.stopAuto();
      return;
    }
    this.auto = true;
    this.record("auto_start", `빨리 감기 시작 · ${speedKey() === "normal" ? `${prefs().mult || 1}×` : SPEEDS[speedKey()]?.label ?? ""}`);
    this.refresh();
    void this.holdWake();
    if (speedKey() !== "jump" && this.streamOk && (await this.playStream())) return;
    while (this.auto) {
      // Read every round: the multiplier can change while playing.
      const key = speedKey();
      const speed = SPEEDS[key] ?? SPEEDS.normal!;
      const mult = key === "normal" ? prefs().mult || 1 : 1;
      const n = speed.n == null ? null : speed.n * mult;
      const result = await this.run(() => this.step(n, this.until(), mult > 1 ? speed.delay : 0));
      if (!this.auto) break;
      if (!result || result.stopped_by !== "n" || result.server.at_end) {
        this.endAuto(result);
        break;
      }
      if (mult === 1) await sleep(speed.delay);
    }
  }

  // ── §10 item 14: 배속 streamed by the server ─────────────────────────────
  private streamOk = true;
  private playAbort: AbortController | null = null;

  /** false = the backend has no /play (old server): use the step loop. */
  private async playStream(): Promise<boolean> {
    let last: StepResult | null = null;
    while (this.auto) {
      const key = speedKey();
      const mult = key === "slow" ? 1 / 3 : prefs().mult || 1;
      const abort = (this.playAbort = new AbortController());
      let restart = false;
      try {
        const job = this.queue.then(async () => {
          for await (const r of stream<StepResult>(`/sessions/${this.id}/play`, { mult, until: this.until(), res: this.res }, abort.signal)) {
            last = r;
            // e2e: bars streamed / events (speed check)
            const w = window as unknown as { __trfjPlay?: { bars: number; events: number } };
            w.__trfjPlay = { bars: (w.__trfjPlay?.bars ?? 0) + r.moved_bars, events: (w.__trfjPlay?.events ?? 0) + 1 };
            this.merge(r.chart);
            this.apply({ session: r.session, server: r.server });
            if (!this.auto) {
              abort.abort();
              break;
            }
            const now = speedKey() === "slow" ? 1 / 3 : prefs().mult || 1;
            if (now !== mult) {
              restart = true;
              abort.abort();
              break;
            }
          }
        });
        this.queue = job.catch(() => undefined);
        await job;
      } catch (error) {
        if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
          this.streamOk = false;
          return false;
        }
        if (abort.signal.aborted) {
          // paused (or a new multiplier): the server may have moved one more frame
          await this.run(() => this.resync());
          if (restart) continue;
          return true;
        }
        if (offline(error)) {
          this.auto = false;
          this.releaseWake();
          this.reconnect();
          return true;
        }
        toast(message(error));
        this.endAuto(null);
        return true;
      }
      if (restart || !this.auto) await this.run(() => this.resync());
      if (restart) continue;
      if (!this.auto) return true;
      const result = last as StepResult | null;
      if (result && (result.stopped_by !== "n" || result.server.at_end)) {
        this.endAuto(result);
        return true;
      }
      // the stream ended without a stop reason (30 min cap): go on
    }
    return true;
  }

  /** Put the screen back on the server's state (after a pause or a reconnect). */
  private async resync(): Promise<void> {
    const before = this.view.session.cursor_s;
    const view = await api<ServerView>("GET", `/sessions/${this.id}`);
    if (view.session.cursor_s !== before) {
      this.apply(view);
      await this.loadChart();
    } else this.apply(view);
    this.refresh();
  }

  // ── §10 item 15: wake lock, "다시 연결 중" ─────────────────────────────────
  private wake: { release(): Promise<void> } | null = null;

  /** Back on screen / network back: the wake lock is gone after hiding; match the server. */
  private readonly onVisible = (): void => {
    if (document.visibilityState !== "visible" || this.destroyed) return;
    if (this.auto && !this.wake) void this.holdWake();
    if (!this.auto && this.view.session.phase === "trading") void this.run(() => this.resync());
  };

  private async holdWake(): Promise<void> {
    try {
      const nav = navigator as Navigator & { wakeLock?: { request(type: "screen"): Promise<{ release(): Promise<void> }> } };
      this.wake = (await nav.wakeLock?.request("screen")) ?? null;
    } catch {
      this.wake = null;
    }
  }

  private releaseWake(): void {
    void this.wake?.release().catch(() => undefined);
    this.wake = null;
  }

  private banner!: HTMLElement;
  private reconnecting = false;

  private reconnect(): void {
    if (this.reconnecting || this.destroyed) return;
    this.reconnecting = true;
    this.banner.hidden = false;
    const tryOnce = async (): Promise<void> => {
      if (this.destroyed) return;
      try {
        const view = await api<ServerView>("GET", `/sessions/${this.id}`);
        this.view = view;
        await this.loadChart();
        this.reconnecting = false;
        this.banner.hidden = true;
        this.refresh();
        toast("다시 연결됨 · 서버 상태로 맞췄습니다", "info");
      } catch {
        window.setTimeout(() => void tryOnce(), 2500);
      }
    };
    window.setTimeout(() => void tryOnce(), 1200);
  }

  private async changeRes(res: string): Promise<void> {
    if (res === this.res) return;
    this.stopAuto();
    this.res = res;
    savePrefs({ res: { ...prefs().res, [this.view.session.style]: res } });
    await this.run(() => this.loadChart());
    this.refresh();
    if (this.view.session.phase !== "finished") this.record("res", `봉 단위 → ${RES_LABEL[res] ?? res}`);
  }

  private finish(): void {
    const s = this.view.session;
    if (s.phase === "trading" && !this.view.server.at_end) {
      const ok = confirm(
        "평가 기간이 남았습니다. 끝내면 남은 기간은 지금 걸린 주문대로 서버가 끝까지 진행해 채점합니다. 끝낼까요?",
      );
      if (!ok) return;
    }
    this.stopAuto();
    this.record("finish");
    void this.run(async () => {
      this.view = await api<ServerView>("POST", `/sessions/${this.id}/finish`);
      await this.loadChart();
      this.refresh();
      void this.loadTimeline();
    });
  }

  // ── plan ───────────────────────────────────────────────────────────────
  private atr(): number {
    const atr = this.view.server.atr_price;
    const cur = this.cv.current() ?? 100;
    return atr ? this.space.disp(atr) : cur * 0.02;
  }

  private initialDraft(): Draft {
    const s = this.view.session;
    const cur = this.cv.current() ?? 100;
    const setup = s.problem.setup;
    const choice = setup?.stops[0];
    const noStop = choice?.key === "none";
    // §10 item 8: prices only — entry = now, stop = 1 ATR below, target = 2R (views stay empty).
    let stop: number | null = this.space.round(cur - this.atr());
    if (choice?.ratio) stop = this.space.round(cur * choice.ratio);
    if (noStop) stop = null;
    const target = stop != null && stop < cur ? this.space.round(cur + 2 * (cur - stop)) : null;
    const horizon = setup?.default_horizon ?? s.preset.default_horizon;
    return {
      trend: null,
      today: null,
      side: "long",
      entries: [this.space.round(cur)],
      stop,
      noStop,
      targets: target != null ? [target] : [],
      decision: this.view.server.decision_resolutions.includes(this.res)
        ? this.res
        : this.view.server.decision_resolutions[0] ?? "5",
      exit: setup?.recommend_trend_exit && s.preset.trend_exits[0] ? `r:${s.preset.trend_exits[0]}` : `h:${horizon}`,
    };
  }

  /** §10 item 7: the big-picture bars while choosing 큰 흐름, then the decision bars. */
  private autoRes: "big" | "done" | null = null;

  private bigRes(): string | null {
    const offered = this.view.server.chart_resolutions;
    const want = this.view.session.style === "swing" ? ["W", "D"] : ["240", "60"];
    return want.find((r) => offered.includes(r)) ?? null;
  }

  private async viewRes(res: string, note: string): Promise<void> {
    if (!this.view.server.chart_resolutions.includes(res)) return;
    this.autoRes = this.autoRes ?? "big";
    if (res !== this.res) {
      this.res = res;
      await this.run(() => this.loadChart());
      this.refresh();
    }
    toast(note, "info");
  }

  private pickView(draft: Draft): void {
    this.setDraft(draft);
    if (this.autoRes === "big" && draft.trend != null && draft.today != null) {
      this.autoRes = "done";
      void this.viewRes(draft.decision, `판단 봉 ${RES_LABEL[draft.decision] ?? draft.decision}으로 돌아왔습니다`);
    }
  }

  private setDraft(draft: Draft): void {
    this.draft = draft;
    this.refresh();
  }

  private drop(line: Line, price: number, origin: number): void {
    if (this.review) {
      this.cv.restore(line.id, origin);
      toast("매매 다시 보기 중에는 주문을 바꿀 수 없습니다", "info");
      return;
    }
    if (line.plan && this.draft) {
      this.setDraft(moveDraft(this.draft, line.id, price));
      return;
    }
    if (line.quick) {
      this.dropQuick(line, price);
      return;
    }
    const restore = () => this.cv.restore(line.id, origin);
    if (line.kind === "pos") {
      restore();
      this.dropPos(price, origin);
      return;
    }
    if (this.auto && prefs().dragPlay) {
      this.dropWhilePlaying(line, price, restore);
      return;
    }
    if (line.kind === "stop") {
      this.intent({ kind: "move_stop", stop: this.space.real(price) }, restore);
    } else {
      this.intent({ kind: "move_order", order_id: line.id, price: this.space.real(price) }, restore);
    }
  }

  /**
   * Drop during auto play: play keeps going. The move is queued behind the step
   * already in flight, so the server may apply it a bar (or a few) later than the
   * screen showed; it decides the fill at its own cursor and we say so.
   */
  private dropWhilePlaying(line: Line, price: number, restore: () => void): void {
    const shown = this.view.session.cursor_s;
    const body =
      line.kind === "stop"
        ? { kind: "move_stop", stop: this.space.real(price) }
        : { kind: "move_order", order_id: line.id, price: this.space.real(price) };
    this.pendingMove = { id: line.id, price };
    void this.run(async () => {
      try {
        const before = this.view.session.live?.fills.length ?? 0;
        const view = await api<ServerView>("POST", `/sessions/${this.id}/intents`, body);
        this.pendingMove = null;
        this.apply(view);
        this.record(body.kind as ViewKind, this.intentLabel(body));
        const at = view.session.cursor_s;
        if (at !== shown) {
          const filled = (view.session.live?.fills.length ?? 0) > before;
          toast(
            `놓는 사이 봉이 넘어가 서버 시각 ${this.cursorLabel(at)} 현재가 기준으로 처리했습니다${filled ? " · 바로 체결" : ""}`,
            "info",
          );
        }
      } catch (error) {
        this.pendingMove = null;
        restore();
        this.refresh();
        throw error;
      }
    });
  }

  private cancelLine(line: Line): void {
    if (line.plan && this.draft) {
      this.setDraft(removeDraft(this.draft, line.id));
      return;
    }
    this.intent({ kind: "cancel", order_id: line.id });
  }

  private lockPlan(): void {
    const draft = this.draft;
    if (!draft) return;
    const problem = draftProblem(draft);
    if (problem) {
      toast(problem);
      this.setSheet(true);
      this.sheetBody.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    const payload = draftPayload(draft, this.space, this.view.session.preset.trend_cap_days);
    void this.run(async () => {
      const view = await api<ServerView>("POST", `/sessions/${this.id}/plan`, payload);
      this.draft = null;
      this.pushLog("계획 잠금");
      this.apply(view);
      this.record("plan_lock");
    });
  }

  // ── long-press menu ──────────────────────────────────────────────────────
  private openMenu(raw: number, x: number, y: number): void {
    const s = this.view.session;
    const price = this.space.round(raw);
    const cur = this.cv.current() ?? price;
    const items: HTMLElement[] = [];
    const close = () => {
      this.menu.hidden = true;
    };
    const add = (label: string, fn: () => void, cls = "") =>
      items.push(
        h("button", { type: "button", class: cls, onclick: () => (close(), fn()) }, label),
      );
    if (s.phase === "issued" && this.draft) {
      const d = this.draft;
      if (d.entries.length < MAX_ENTRIES) add("진입 추가", () => this.setDraft({ ...d, entries: [...d.entries, price] }), "buy");
      if (d.targets.length < MAX_TARGETS) add("목표 추가", () => this.setDraft({ ...d, targets: [...d.targets, price] }), "sell");
      if (!d.noStop) add("손절 여기로", () => this.setDraft({ ...d, stop: price }), "stop");
    } else if (s.phase === "trading" && !this.view.server.at_end) {
      this.stopAuto();
      // Above the price: 지정가 매도 / 조건부 매수(돌파). Below: 지정가 매수 / 조건부 매도(이탈).
      const above = price > cur;
      const limitSide = above ? "sell" : "buy";
      const trigSide = above ? "buy" : "sell";
      const name = (side: "buy" | "sell") => (side === "buy" ? "매수" : "매도");
      for (const f of [0.25, 0.5, 1]) {
        add(`지정가 ${name(limitSide)} ${pct(f)}`, () => this.sendMany([{ kind: "place_limit", side: limitSide, fraction: f, price: this.space.real(price) }], `지정가 ${name(limitSide)} ${pct(f)} · ${this.space.fmt(price)}`), limitSide);
      }
      for (const f of [0.25, 0.5, 1]) {
        add(`조건부 ${name(trigSide)} ${pct(f)}`, () => this.sendMany([{ kind: "place_trigger", side: trigSide, fraction: f, price: this.space.real(price) }], `조건부 ${name(trigSide)} ${pct(f)} · ${this.space.fmt(price)}`), `${trigSide} trig`);
      }
      add("주문표에서 열기", () => {
        Object.assign(this.tk, { tab: "open", type: "limit", side: limitSide, price });
        this.refresh();
        if (this.sheetState === 0) this.setSheet(1);
      }, "wide");
    }
    if (!items.length) return;
    const stage = this.menu.parentElement?.getBoundingClientRect();
    put(this.menu, 
      h("div", { class: "menu-head" }, `${this.space.fmt(price)} · ${this.space.distance(price, cur)}`),
      h("div", { class: "menu-grid" }, ...items),
    );
    this.menu.hidden = false;
    const w = this.menu.offsetWidth;
    const hgt = this.menu.offsetHeight;
    const left = x - (stage?.left ?? 0) - w / 2;
    const top = y - (stage?.top ?? 0) - hgt - 12;
    this.menu.style.left = `${Math.max(6, Math.min((stage?.width ?? w) - w - 6, left))}px`;
    this.menu.style.top = `${Math.max(6, top < 6 ? y - (stage?.top ?? 0) + 16 : top)}px`;
  }

  // ── render ───────────────────────────────────────────────────────────────
  private planbar!: HTMLElement;
  private tools!: HTMLElement;

  /** Orders act at a revealed bar's close: closed right after locking until 한 봉 ▶. */
  private ordersOpen(): boolean {
    const s = this.view.session;
    if (s.phase !== "trading") return false;
    if (this.view.server.orders_open != null) return this.view.server.orders_open;
    const first = s.problem.windows[0];
    return !first || (s.cursor_s ?? 0) > Date.parse(first.open_utc) / 1000;
  }

  /** Plan phase: say plainly that nothing fills yet, with the lock button on the chart. */
  private renderPlanBar(): void {
    const s = this.view.session;
    if (s.phase === "trading" && !this.ordersOpen()) {
      this.planbar.hidden = false;
      put(
        this.planbar,
        h("span", {}, h("b", {}, "매매 시작"), " · 첫 봉(한 봉 ▶)을 넘겨야 주문", h("span", { class: "long" }, "을 옮길 수 있습니다")),
      );
      return;
    }
    if (s.phase === "trading" && !this.firstBar()) {
      this.planbar.hidden = false;
      put(
        this.planbar,
        h("span", {}, h("b", {}, "매매 시작"), " · 주문선은 지금 옮길 수 있고 체결은 첫 봉(▶)부터"),
      );
      return;
    }
    const issued = s.phase === "issued" && !!this.draft;
    this.planbar.hidden = !issued;
    if (!issued || !this.draft) return;
    put(
      this.planbar,
      h("span", {}, h("b", {}, "계획 중"), " · ", h("span", { class: "long" }, "아직 시작 전, "), "체결 없음 · 잠그면 매매 시작"),
    );
  }

  /** §10 item 9: a thin D0→end bar under the header: where the cursor is, fill dots. */
  private progressEl!: HTMLElement;

  private renderProgress(): void {
    const s = this.view.session;
    const el = this.progressEl;
    const first = s.problem.windows[0];
    const end = this.view.server.last_cursor_s ?? this.view.server.hold_end_s;
    if (s.phase === "issued" || !first || end == null) {
      el.hidden = true;
      return;
    }
    const start = Date.parse(first.open_utc) / 1000;
    const span = Math.max(1, end - start);
    const at = (t: number) => `${Math.max(0, Math.min(100, ((t - start) / span) * 100))}%`;
    const cursor = this.reviewItem?.cursor_s ?? s.cursor_s ?? start;
    const fills = (s.phase === "finished" ? s.score?.live?.fills : s.live?.fills) ?? [];
    const bar = h("div", { class: "pg-done" });
    bar.style.width = at(cursor);
    const dots = fills.map((f) => {
      const d = h("span", { class: `pg-dot ${f.units > 0 ? "buy" : "sell"}`, title: `${f.units > 0 ? "매수" : "매도"} ${this.space.fmt(this.space.disp(f.price))}` });
      d.style.left = at(f.time_s);
      return d;
    });
    el.hidden = false;
    el.setAttribute("aria-valuenow", String(Math.round(((cursor - start) / span) * 100)));
    el.replaceChildren(bar, ...dots);
  }

  private refresh(): void {
    this.drawState();
    this.renderProgress();
    this.renderPlanBar();
    this.renderRow();
    const phase = this.view.session.phase;
    if (phase !== this.sheetPhase) {
      // trading starts with the chart; plan/score start at 1/3 so the chart stays visible
      this.sheetPhase = phase;
      this.setSheet(phase === "trading" ? 0 : 1);
    }
    this.renderFsbar();
    this.renderHeader();
    const s = this.view.session;
    if (s.phase === "issued") this.renderPlan();
    else if (s.phase === "trading") this.renderTrading();
    else this.renderScore();
  }

  private renderHeader(): void {
    const s = this.view.session;
    const p = s.problem;
    const mask = this.masked();
    const title = mask.symbol
      ? `${MARKET_LABEL[p.market]} · 종목 가림`
      : `${p.name || p.tv_symbol}`;
    const leader =
      s.leader && !mask.symbol && p.market !== "crypto" ? `${s.leader.theme_label} ${s.leader.rank}위` : null;
    const style = s.style === "scalp" ? "단타" : "스윙";
    const meta = [style, MARKET_LABEL[p.market], leader, this.space.masked ? "가격 가림" : null].filter(Boolean).join(" · ");
    const pill = (label: string, title: string, fn: () => void, on = false) =>
      h("button", { type: "button", class: `pill${on ? " on" : ""}`, title, "aria-label": title, onclick: fn }, label);
    put(
      this.header,
      h("button", { type: "button", class: "back", "aria-label": "처음 화면", onclick: () => this.goHome() }, "‹"),
      h("div", { class: "title" }, h("b", {}, title), h("span", { class: "meta" }, meta)),
      h("span", { class: `cursor${this.reviewItem ? " review" : ""}`, title: "지금 시각" }, this.reviewItem ? `복기 ${this.cursorLabel(this.reviewItem.cursor_s)}` : this.cursorLabel(s.cursor_s)),
      pill("⚙", "지표 켜고 끄기", () => this.openPop("ind")),
      pill("✎", "그리기: 피보나치·평행 채널", () => this.openPop("draw"), this.draw?.placing),
      pill("⤢", "전체 화면", () => this.toggleFull()),
    );
    const res = seg(
      this.view.server.chart_resolutions.map((r) => [r, RES_LABEL[r] ?? r] as const),
      this.res,
      (r) => void this.changeRes(r),
      { small: true },
    );
    put(this.overlay, res);
    if (!this.pop.hidden && this.popKind === "ind") this.renderPop();
  }

  private section(title: string, ...children: (HTMLElement | string | null | false)[]): HTMLElement {
    return h("section", {}, h("h3", {}, title), ...children);
  }

  private renderPlan(): void {
    const d = this.draft;
    if (!d) return;
    const s = this.view.session;
    const preset = s.preset;
    const setup = s.problem.setup;
    const cur = this.cv.current() ?? 0;
    const exits: (readonly [string, string])[] = preset.horizons.map(
      (n) => [`h:${n}`, `${n}일`] as const,
    );
    for (const rule of preset.trend_exits) {
      exits.push([`r:${rule}`, `${rule === "ma20" ? "20" : "10"}일선 이탈까지`] as const);
    }
    const ew = weights(d.entries.length);
    const tw = weights(d.targets.length);
    const sign = d.side === "long" ? 1 : -1;
    const avgEntry = d.entries.reduce((sum, p, i) => sum + p * (ew[i] ?? 0), 0) / 100;
    const risk = d.stop != null && !d.noStop ? Math.abs(avgEntry - d.stop) : null;
    const levelRow = (label: string, cls: string, price: number, extra: string, id?: string) =>
      h(
        "div",
        { class: `lvl ${cls}` },
        h("span", { class: "k" }, label),
        h("b", {}, this.space.fmt(price)),
        h("span", { class: "muted" }, extra),
        id
          ? h("button", { type: "button", class: "x", "aria-label": `${label} 지우기`, onclick: () => this.setDraft(removeDraft(d, id)) }, "×")
          : null,
      );
    const levels = h(
      "div",
      { class: "levels" },
      ...d.entries.map((p, i) =>
        levelRow(`진입 ${ew[i]}%`, d.side === "long" ? "buy" : "sell", p, this.space.distance(p, cur), d.entries.length > 1 ? `pe${i}` : undefined),
      ),
      d.noStop
        ? h("div", { class: "lvl stop" }, h("span", { class: "k" }, "손절"), h("b", {}, "없음 (1R = 2ATR)"))
        : d.stop != null
          ? levelRow("손절", "stop", d.stop, risk ? `1R ${this.space.fmt(risk)} · ${((risk / avgEntry) * 100).toFixed(2)}%` : "")
          : null,
      ...d.targets.map((p, i) =>
        levelRow(
          `목표 ${tw[i]}%`,
          d.side === "long" ? "sell" : "buy",
          p,
          risk ? `${(((p - avgEntry) * sign) / risk).toFixed(1)}R` : "",
          `pt${i}`,
        ),
      ),
    );
    const atr = this.atr();
    const problem = draftProblem(d);
    put(this.sheetBody, 
      this.section(
        "계획",
        h(
          "div",
          { class: "field" },
          h("span", { class: "k" }, s.style === "scalp" ? "큰 흐름 (4시간·1시간)" : "큰 흐름 (주·일봉)"),
          seg(VIEW_TREND, d.trend, (v) => this.pickView({ ...d, trend: v })),
        ),
        h(
          "div",
          { class: "field" },
          h("span", { class: "k" }, s.style === "scalp" ? "오늘 (D0 종가 vs 시가)" : "앞으로"),
          seg(VIEW_TREND, d.today, (v) => this.pickView({ ...d, today: v })),
        ),
        h(
          "div",
          { class: "field" },
          h("span", { class: "k" }, "방향"),
          seg(
            [
              ["long", "롱 (사서 팔기)"],
              ["short", "숏"],
            ] as const,
            d.side,
            (v) => v !== d.side && this.setDraft(flipSide(d, this.space)),
          ),
        ),
        h(
          "div",
          { class: "field" },
          h("span", { class: "k" }, "판단 봉 (빨리 감기 단위)"),
          seg(
            this.view.server.decision_resolutions.map((r) => [r, RES_LABEL[r] ?? r] as const),
            d.decision,
            (v) => this.setDraft({ ...d, decision: v }),
            { small: true },
          ),
        ),
        h(
          "div",
          { class: "field" },
          h("span", { class: "k" }, "평가 기간"),
          seg(exits, d.exit, (v) => this.setDraft({ ...d, exit: v }), { small: true }),
        ),
      ),
      setup
        ? this.section(
            `셋업 · ${setup.label}`,
            // Random swing: the condition names the theme — hidden with the symbol mask.
            this.masked().symbol && setup.setup === "none"
              ? null
              : h("ul", { class: "conds" }, ...setup.conditions.map((c) => h("li", {}, c))),
            h("p", { class: "muted small" }, setup.backtest),
            h("p", { class: "muted small" }, `기준 규칙: ${setup.reference_rule}`),
            h(
              "div",
              { class: "field" },
              h("span", { class: "k" }, "손절 정하기"),
              h(
                "div",
                { class: "seg small" },
                ...setup.stops.map((c) =>
                  h(
                    "button",
                    {
                      type: "button",
                      onclick: () =>
                        this.setDraft(
                          c.ratio == null
                            ? { ...d, noStop: true, stop: null }
                            : { ...d, noStop: false, stop: this.space.round(cur * c.ratio) },
                        ),
                    },
                    c.label,
                  ),
                ),
              ),
              setup.stop_note ? h("p", { class: "muted small" }, setup.stop_note) : null,
            ),
          )
        : null,
      this.section(
        "가격",
        levels,
        h(
          "div",
          { class: "row" },
          h(
            "button",
            {
              type: "button",
              class: "btn",
              disabled: d.entries.length >= MAX_ENTRIES,
              onclick: () => this.setDraft({ ...d, entries: [...d.entries, this.space.round(cur - sign * 0.25 * atr)] }),
            },
            "+ 진입",
          ),
          h(
            "button",
            {
              type: "button",
              class: "btn",
              disabled: d.targets.length >= MAX_TARGETS,
              onclick: () => this.setDraft({ ...d, targets: [...d.targets, this.space.round(Math.max(...d.entries) + sign * atr)] }),
            },
            "+ 목표",
          ),
          d.noStop
            ? h("button", { type: "button", class: "btn", onclick: () => this.setDraft({ ...d, noStop: false, stop: this.space.round(cur - sign * atr) }) }, "+ 손절")
            : null,
        ),
        h("p", { class: "muted small" }, `선을 끌어 가격을 옮기고, 차트를 길게 눌러 그 가격에 선을 더합니다. ATR ${this.space.fmt(atr)}`),
      ),
      h("div", { class: "sticky" }, problem ? h("p", { class: "warn small" }, problem) : null, h("button", { type: "button", class: "btn pri wide", disabled: !!problem, onclick: () => this.lockPlan() }, "계획 잠금 → 매매 시작")),
    );
  }

  /** One row under the chart: summary + the buttons used every bar. */
  private renderRow(): void {
    const s = this.view.session;
    const live = s.live;
    if (s.phase === "issued") {
      const problem = this.draft ? draftProblem(this.draft) : null;
      put(
        this.sheetRow,
        h("span", { class: "sum" }, h("b", {}, "계획 중"), " · 체결 없음", h("br", {}), problem ?? "준비됨"),
        h("button", { type: "button", class: `btn pri${problem ? " dim" : ""}`, onclick: () => this.lockPlan() }, "계획 잠금 → 매매 시작"),
      );
      return;
    }
    if (s.phase === "trading") {
      const done = this.view.server.at_end;
      const size = prefs().size;
      const held = live && live.position_units !== 0 && live.average_price != null;
      put(
        this.sheetRow,
        h(
          "span",
          { class: "sum" },
          h("b", {}, `보유 ${pct(Math.abs(live?.position_units ?? 0))}`),
          held ? ` · ${this.space.fmt(this.space.disp(live.average_price as number))}` : "",
          h("br", {}),
          h("span", { class: tone(live?.unrealized_r) }, signedR(live?.unrealized_r ?? 0, 1)),
          " · 실현 ",
          h("span", { class: tone(live?.realized_r) }, signedR(live?.realized_r ?? 0, 1)),
        ),
        ...this.playButtons("btn", done),
        this.sideButton("buy", done),
        this.sideButton("sell", done),
      );
      return;
    }
    const ex = s.score?.execution;
    put(
      this.sheetRow,
      h("span", { class: "sum" }, "실제 ", h("b", { class: tone(ex?.actual_r) }, signedR(ex?.actual_r)), h("br", {}), "계획대로 ", h("b", { class: tone(ex?.plan_r) }, signedR(ex?.plan_r))),
      h("button", { type: "button", class: "btn pri", onclick: () => void this.nextProblem() }, "다음 문제"),
    );
  }

  /** §10 item 13: a new problem with this session's settings. */
  private async nextProblem(): Promise<void> {
    const s = this.view.session;
    const o = s.server_options;
    const q = prefs();
    const mode = s.issue_mode ?? q.mode[s.style] ?? "random";
    await this.run(async () => {
      const sid = await startNew(
        {
          market: s.problem.market,
          style: s.style,
          mode,
          setup: mode === "setup" ? q.setup : "any",
          options: {
            mask_symbol: o?.mask_symbol ?? q.maskSymbol,
            mask_date: o?.mask_date ?? q.maskDate,
            mask_price: s.problem.market === "crypto" && q.maskPrice === "crypto" ? null : (o?.mask_price ?? false),
          },
        },
        this.id,
      );
      if (sid) location.hash = `#s/${sid}`;
    });
  }

  private renderTrading(): void {
    const s = this.view.session;
    const live = s.live;
    const server = this.view.server;
    const p = prefs();
    const done = server.at_end;
    const stat = (label: string, value: string, cls = "") =>
      h("div", { class: "stat" }, h("span", {}, label), h("b", { class: cls }, value));
    const pending = live?.pending ?? [];
    const crypto = s.problem.market === "crypto";
    const daily = isDaily(s.plan?.decision_resolution ?? "");
    const stops = [
      "체결되면",
      p.near ? "선 가까이" : null,
      !crypto && !daily && p.newDay ? "새 장" : null,
      crypto && !daily && p.cryptoStop ? CRYPTO_STOPS.find(([k]) => k === p.cryptoStop)?.[1] : null,
    ].filter(Boolean);
    const tctx = this.ticketContext();
    put(this.sheetBody, 
      done ? h("p", { class: "warn small" }, "평가 기간이 끝났습니다. 판 끝내기로 채점하세요.") : null,
      renderTicket(tctx, this.tk),
      renderLists(tctx, this.tk, (patch) => {
        Object.assign(this.tk, patch);
        this.refresh();
        this.sheetBody.scrollTo({ top: 0 });
      }),
      h(
        "details",
        { class: "gear" },
        h("summary", {}, `⚙ 빨리 감기 · ${speedKey() === "normal" ? `${p.mult || 1}×` : SPEEDS[speedKey()]?.label ?? ""} · 멈춤: ${stops.join("·")}${p.dragPlay ? " · 끄는 중 계속" : ""}${p.autoFinish ? "" : " · 자동 끝내기 끔"}`),
        seg(
          Object.entries(SPEEDS).map(([k, v]) => [k, k === "normal" ? `배속 ${p.mult || 1}× (⏩ 옆 버튼)` : v.label] as const),
          speedKey(),
          (v) => (savePrefs({ speed: v }), this.refresh()),
          { small: true },
        ),
        h(
          "div",
          { class: "row wrap" },
          h("span", { class: "chipnote" }, "체결되면 멈춤"),
          toggle("선 가까이 오면 멈춤", p.near, (v) => (savePrefs({ near: v }), this.refresh())),
          toggle("끄는 동안 진행 계속", p.dragPlay, (v) => (savePrefs({ dragPlay: v }), this.refresh())),
          toggle("매매 완료 시 자동 끝내기", p.autoFinish, (v) => (savePrefs({ autoFinish: v }), this.refresh())),
          toggle("가상 계좌 환산 보기", p.acct, (v) => (savePrefs({ acct: v }), this.refresh())),
          toggle("빠른 주문선 (현재가 아래 매수·위 매도)", p.quick, (v) => (savePrefs({ quick: v }), this.refresh())),
          h("button", { type: "button", class: "tog", onclick: () => showGuide() }, "사용 안내 다시 보기"),
          crypto || daily
            ? null
            : toggle("새 장이면 멈춤", p.newDay, (v) => (savePrefs({ newDay: v }), this.refresh())),
        ),
        crypto && !daily
          ? h(
              "div",
              { class: "field" },
              h("span", { class: "k" }, "코인: 시간이 되면 멈춤"),
              seg(CRYPTO_STOPS, p.cryptoStop, (v) => (savePrefs({ cryptoStop: v }), this.refresh()), { small: true }),
            )
          : null,
      ),
      this.section("기록", h("ol", { class: "log" }, ...this.log.map((t) => h("li", {}, t)))),
      h("div", { class: "end" }, h("button", { type: "button", class: `btn wide ${done ? "pri" : ""}`, onclick: () => this.finish() }, "판 끝내기 · 채점")),
    );
  }

  private afterExitLine(): HTMLElement | null {
    const a = this.afterExit();
    if (!a) return null;
    const fmt = (v: number) => this.space.fmt(v);
    const r = (v: number | null) => (v == null ? "" : ` ${v.toFixed(1)}R`);
    return h(
      "p",
      { class: "small afterexit" },
      "청산 뒤 더 갔으면: ",
      h("b", { class: "up" }, `최고 ${fmt(a.hi.price)}`),
      ` (놓친 몫${r(a.missedR)}) · `,
      h("b", { class: "down" }, `최저 ${fmt(a.lo.price)}`),
      ` (피한 손실${r(a.avoidedR)})`,
      h("span", { class: "muted" }, ` · 마지막 청산 뒤 ${this.res === "D" ? "일" : this.res + "분"}봉 기준`),
    );
  }

  private renderScore(): void {
    const s = this.view.session;
    const score = s.score;
    const p = s.problem;
    const ex = score?.execution;
    const reasons: string[] = [];
    if (ex) {
      if (ex.off_plan_fills) reasons.push(`계획 밖 체결 ${ex.off_plan_fills}`);
      if (ex.stop_widened) reasons.push(`손절 넓힘 ${ex.stop_widened}`);
      if (ex.cancels) reasons.push(`취소 ${ex.cancels}`);
      if (ex.order_moves) reasons.push(`주문 옮김 ${ex.order_moves}`);
      if (ex.new_limits) reasons.push(`새 지정가 ${ex.new_limits}`);
    }
    const big = score?.big_picture;
    const call = (label: string, c: { correct: boolean | null; actual_move_atr: number | null } | undefined) =>
      c
        ? h(
            "li",
            {},
            `${label}: ${c.correct == null ? "판정 없음" : c.correct ? "맞음" : "틀림"}`,
            c.actual_move_atr != null ? h("span", { class: "muted" }, ` (${c.actual_move_atr > 0 ? "+" : ""}${c.actual_move_atr.toFixed(2)} ATR)`) : null,
          )
        : null;
    const big3 = (label: string, value: string, cls = "") =>
      h("div", { class: "stat" }, h("span", {}, label), h("b", { class: cls }, value));
    const line = headline(score);
    put(this.sheetBody, 
      line ? h("p", { class: `verdict ${tone(ex?.diff_r)}` }, line) : null,
      this.section(
        "채점",
        h(
          "p",
          { class: "reveal" },
          h("b", {}, `${p.name} `),
          h("span", { class: "muted" }, `${p.tv_symbol} · ${dateLabel(p.day)}`),
        ),
        s.leader
          ? h(
              "p",
              { class: "muted small" },
              `${s.leader.theme_label} 대장 ${s.leader.rank}위 (그날 기준${s.leader.top.length ? ` · 1~3위 ${s.leader.top.join(", ")}` : ""})`,
            )
          : null,
        h(
          "div",
          { class: "stats" },
          big3("실제", signedR(ex?.actual_r), tone(ex?.actual_r)),
          big3("계획대로", signedR(ex?.plan_r), tone(ex?.plan_r)),
          big3("차이", signedR(ex?.diff_r), tone(ex?.diff_r)),
        ),
        ex
          ? h(
              "p",
              { class: ex.adherent ? "ok" : "warn" },
              ex.adherent ? "계획대로 매매했습니다." : `계획 이탈 · ${reasons.join(" · ") || "기타"}`,
            )
          : null,
        ex && !ex.traded ? h("p", { class: "muted small" }, "체결이 없었습니다.") : null,
        this.afterExitLine(),
      ),
      big
        ? this.section(
            "큰 그림",
            h(
              "ul",
              { class: "plain" },
              call(s.style === "scalp" ? "오늘 방향" : "D1 방향", big.d0),
              ...big.followups.map((f, i) => call(`D${i + 1}`, f)),
              big.conclusion_held != null
                ? h("li", {}, `${big.conclusion_days}일 결론: ${big.conclusion_held ? "유지" : "깨짐"}`)
                : null,
              score?.day_type ? h("li", { class: "muted" }, `D0 성격: ${DAY_TYPE[score.day_type] ?? score.day_type}`) : null,
            ),
          )
        : null,
      score?.reference
        ? this.section(
            "기준 규칙과 비교",
            h("p", { class: "muted small" }, score.reference.rule),
            h(
              "div",
              { class: "stats" },
              big3("규칙", signedR(score.reference.r), tone(score.reference.r)),
              big3("나 (규칙 1R)", signedR(score.reference.user_r_in_rule_units), tone(score.reference.user_r_in_rule_units)),
              big3("차이", signedR(score.reference.diff_r), tone(score.reference.diff_r)),
            ),
          )
        : null,
      score?.luck && score.luck.samples
        ? this.section(
            "운",
            h(
              "p",
              { class: "small" },
              `같은 판 무작위 진입 ${score.luck.samples}번 중 계획 ${score.luck.plan_percentile?.toFixed(0) ?? "—"} 백분위 · 실제 ${score.luck.actual_percentile?.toFixed(0) ?? "—"} 백분위`,
            ),
          )
        : null,
      this.renderMyPlan(),
      this.renderTimeline(),
      score?.warnings.length ? this.section("알림", h("ul", { class: "plain small" }, ...score.warnings.map((w) => h("li", {}, w)))) : null,
      h(
        "div",
        { class: "sticky row" },
        h("button", { type: "button", class: "btn wide", onclick: () => this.goHome() }, "처음 화면"),
      ),
    );
  }
}
