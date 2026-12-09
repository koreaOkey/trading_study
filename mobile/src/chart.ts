// Lightweight Charts 5 chart with a touch layer for dragging order lines.
// Based on the drag-order demo in docs/mobile-ref/plan_page.html.

import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  CrosshairMode,
  LineStyle,
  TickMarkType,
  type AutoscaleInfo,
  type CandlestickData,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";

import { savePaneSplit } from "./dom";
import type { DragText, Line } from "./orders";

export interface LegendItem {
  name: string;
  color: string;
  value: number | null;
  digits?: number;
}

export interface ChartHooks {
  describe(line: Line, raw: number, origin: number): DragText;
  label(line: Line): string;
  onDrop(line: Line, drop: DragText, origin: number): void;
  onCancel(line: Line): void;
  onLongPress(price: number, clientX: number, clientY: number): void;
  onDragStart(): void;
}

export interface Marker {
  time: number; // chart time of the bar
  price: number;
  buy: boolean;
  text: string;
  extreme?: boolean; // 청산 뒤 최고·최저 (circle, accent)
}

interface DragState {
  handle: Handle;
  origin: number;
  pointer: number;
  last: DragText | null;
  x: number; // last finger position (client), to re-describe as new bars arrive
  y: number;
  sx: number; // where the finger went down
  sy: number;
  moved: boolean; // went past the tap slop once: a real drag
  slop: number;
  offset: number; // line y − finger y at the press: the line moves with the finger, no jump
  chipDy: number; // line y − chip y at the press: a chip set off its line stays under the finger
  chipRight: string;
  originSnap: number | null; // the origin as the drag would round it (a press, before any move)
}

/** A line press that never moves this far is a tap, not a drop (a jittery tap on the
 * position line must not turn into a TP; a slipped tap must not leave a limit).
 * Touch 12px: 6px ≈ 1mm on a 2.4× phone was too tight (mini emulator, 12/9). */
const TAP_SLOP_TOUCH = 12;
const TAP_SLOP_MOUSE = 5;

interface Handle {
  line: Line;
  pl: IPriceLine;
  el: HTMLElement;
  text: HTMLElement;
}

export const css = (name: string): string =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const LONG_PRESS_MS = 480;
/** 빠른 주문선: this many px below (buy) / above (sell) the current price. */
const QUICK_GAP = 30;
const LONG_PRESS_SLOP = 10;
const DOUBLE_TAP_MS = 320;
const DEFAULT_SPACING = 6;
// TradingView mobile: one finger pans both ways (the chart area never scrolls
// the page), pinch zooms time, dragging an axis rescales it, double tap resets.
const SCROLL = { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true };
const SCALE = { mouseWheel: true, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true };

export class ChartView {
  readonly chart: IChartApi;
  readonly candles: ISeriesApi<"Candlestick">;
  private readonly markers: ISeriesMarkersPluginApi<Time>;
  private readonly handles = new Map<string, Handle>();
  private drag: DragState | null = null;
  private avg: IPriceLine | null = null;
  private data: CandlestickData<Time>[] = [];
  private showFuture = true;
  private press: { x: number; y: number; timer: number } | null = null;
  private frameId = 0;
  /** Touch drag on the price axis (Lightweight Charts only scales it with a mouse). */
  private axisDrag: { pointer: number; y: number; from: number; to: number } | null = null;
  private lastTap: { t: number; x: number; y: number; zone: string } | null = null;
  /** One-finger pan while the price axis is on autoscale (Lightweight Charts only
   * pans prices vertically once autoscale is off, so the first vertical drag turns it off). */
  private pan: { pointer: number; x: number; y: number; from: number; to: number; on: boolean } | null = null;
  private readonly touches = new Set<number>();
  /** Drawing tool placing/moving a point: no panning, no long press. */
  private locked = false;
  /** Order lines snap to a drawing level near the finger (display price). */
  snap: ((y: number) => number | null) | null = null;
  /** A 빠른 주문선 price from the raw spot: on the tick, at least one tick past the current price. */
  quickPrice: (buy: boolean, raw: number, current: number) => number = (_buy, raw) => raw;
  private readonly grips: HTMLElement[] = [];
  private gripDrag: { index: number; pointer: number; y: number; heights: number[] } | null = null;
  /** 값 줄 (top-left): indicator values at a chart time; price text. */
  legendExtra: ((time: number | null) => LegendItem[]) | null = null;
  priceText: (p: number) => string = (p) => p.toFixed(2);
  private readonly legendEl: HTMLElement;
  private legendTime: number | null = null;
  /** 길게 누르기 = 십자선 (touch); the + on the price axis opens the order menu there. */
  private cross: { pointer: number | null; y: number; price: number } | null = null;
  private hover: { y: number; price: number } | null = null;
  private hoverTimer = 0;
  private readonly plus: HTMLButtonElement;
  private touchInput = false;
  /** Called after bars change (indicators hook in here). */
  onData: ((data: CandlestickData<Time>[]) => void) | null = null;

  constructor(
    private readonly box: HTMLElement,
    private readonly layer: HTMLElement,
    private readonly bubble: HTMLElement,
    private readonly future: HTMLElement,
    private readonly hooks: ChartHooks,
  ) {
    this.chart = createChart(box, {
      autoSize: true,
      layout: {
        background: { color: css("--screen") },
        textColor: css("--muted"),
        fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
        fontSize: 11,
        attributionLogo: true, // TradingView attribution (Apache-2.0 NOTICE)
        // Our own 24px grips resize the panes (bigger touch target, split saved per device).
        panes: { separatorColor: css("--line"), enableResize: false },
      },
      grid: {
        vertLines: { color: css("--grid") },
        horzLines: { color: css("--grid") },
      },
      rightPriceScale: { borderColor: css("--line") },
      timeScale: {
        borderColor: css("--line"),
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 8,
      },
      crosshair: { mode: CrosshairMode.Normal },
      handleScroll: SCROLL,
      handleScale: SCALE,
    });
    this.candles = this.chart.addSeries(CandlestickSeries, {
      upColor: css("--up"),
      downColor: css("--down"),
      wickUpColor: css("--up"),
      wickDownColor: css("--down"),
      borderVisible: false,
      autoscaleInfoProvider: (original: () => AutoscaleInfo | null) =>
        this.autoscale(original),
    });
    this.markers = createSeriesMarkers(this.candles, []);
    (window as unknown as { __trfjChart?: IChartApi }).__trfjChart = this.chart; // e2e tests
    (window as unknown as { __trfjView?: unknown }).__trfjView = this; // e2e tests
    box.addEventListener("pointerdown", (e) => this.pressStart(e));
    box.addEventListener("pointermove", (e) => {
      if (e.pointerType === "mouse") this.touchInput = false;
      this.pressMove(e);
    });
    box.addEventListener("pointerup", (e) => {
      this.pressEnd();
      this.tapEnd(e);
    });
    box.addEventListener("pointercancel", () => this.pressEnd());
    box.addEventListener("pointerdown", (e) => this.axisStart(e), true);
    box.addEventListener("pointermove", (e) => this.axisMove(e), true);
    box.addEventListener("pointerup", (e) => this.axisEnd(e), true);
    box.addEventListener("pointercancel", (e) => this.axisEnd(e), true);
    box.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      this.fireLongPress(e.clientX, e.clientY);
    });
    this.legendEl = document.createElement("div");
    this.legendEl.className = "legend";
    box.append(this.legendEl);
    this.plus = document.createElement("button");
    this.plus.type = "button";
    this.plus.className = "plus";
    this.plus.textContent = "+";
    this.plus.hidden = true;
    this.plus.setAttribute("aria-label", "이 가격에 주문");
    this.plus.addEventListener("pointerdown", (e) => e.stopPropagation(), true);
    this.plus.addEventListener("mouseenter", () => window.clearTimeout(this.hoverTimer));
    this.plus.addEventListener("click", (e) => {
      e.stopPropagation();
      const at = this.cross ?? this.hover;
      if (!at) return;
      const r = this.plus.getBoundingClientRect();
      this.hooks.onLongPress(at.price, r.left, r.top + r.height / 2);
      this.exitCross();
    });
    layer.append(this.plus);
    this.chart.subscribeCrosshairMove((param) => {
      const time = param.time == null ? null : Number(param.time);
      if (time !== this.legendTime) {
        this.legendTime = time;
        this.renderLegend();
      }
      if (this.cross) return;
      if (param.point && !this.touchInput) {
        const price = this.candles.coordinateToPrice(param.point.y);
        window.clearTimeout(this.hoverTimer);
        this.hover = price == null ? null : { y: param.point.y, price };
      } else if (this.hover) {
        window.clearTimeout(this.hoverTimer);
        this.hoverTimer = window.setTimeout(() => (this.hover = null), 1500);
      }
    });
    this.frameId = requestAnimationFrame(() => this.frame());
  }

  destroy(): void {
    cancelAnimationFrame(this.frameId);
    this.chart.remove();
    this.layer.replaceChildren();
  }

  /** Lines (and the dragged one at its origin) stay inside the price axis. */
  private autoscale(original: () => AutoscaleInfo | null): AutoscaleInfo | null {
    const base = original();
    if (!base?.priceRange) return base;
    let lo = base.priceRange.minValue;
    let hi = base.priceRange.maxValue;
    for (const handle of this.handles.values()) {
      const price =
        this.drag?.handle === handle ? this.drag.origin : handle.line.price;
      lo = Math.min(lo, price);
      hi = Math.max(hi, price);
    }
    return { priceRange: { minValue: lo, maxValue: hi }, margins: base.margins };
  }

  setFormat(options: {
    precision: number;
    minMove: number;
    time: (t: number) => string;
    tick: (t: number, type: TickMarkType) => string | null;
  }): void {
    this.candles.applyOptions({
      priceFormat: { type: "price", precision: options.precision, minMove: options.minMove },
    });
    this.chart.applyOptions({
      localization: { timeFormatter: (t: Time) => options.time(t as number) },
      timeScale: {
        tickMarkFormatter: (t: Time, type: TickMarkType) => options.tick(t as number, type),
      },
    });
  }

  setFuture(show: boolean): void {
    this.showFuture = show;
  }

  /** Replace all bars (resolution change, first load, review). */
  setBars(data: CandlestickData<Time>[], visible = 90): void {
    this.data = data;
    this.candles.setData(data);
    const n = data.length;
    if (n) this.chart.timeScale().setVisibleLogicalRange({ from: n - visible, to: n + 6 });
    this.onData?.(this.data);
    this.renderLegend();
  }

  /** Bars from the step response: update the forming bar, append new ones. */
  mergeBars(data: CandlestickData<Time>[]): void {
    for (const bar of data) {
      const last = this.data[this.data.length - 1];
      const t = bar.time as number;
      if (last && t < (last.time as number)) continue;
      if (last && t === (last.time as number)) this.data[this.data.length - 1] = bar;
      else this.data.push(bar);
      this.candles.update(bar);
    }
    this.onData?.(this.data);
    this.renderLegend();
  }

  bars(): CandlestickData<Time>[] {
    return this.data;
  }

  lastBar(): { high: number; low: number } | null {
    const bar = this.data[this.data.length - 1];
    return bar ? { high: bar.high, low: bar.low } : null;
  }

  current(): number | null {
    return this.data[this.data.length - 1]?.close ?? null;
  }

  setMarkers(markers: Marker[]): void {
    const list: SeriesMarker<Time>[] = markers
      .sort((a, b) => a.time - b.time)
      .map((m) => ({
        time: m.time as UTCTimestamp,
        position: m.buy ? "atPriceBottom" : "atPriceTop",
        price: m.price,
        shape: m.extreme ? "circle" : m.buy ? "arrowUp" : "arrowDown",
        color: m.extreme ? css("--accent") : m.buy ? css("--up") : css("--down"),
        text: m.text,
        size: 1,
      }));
    this.markers.setMarkers(list);
  }

  setAverage(price: number | null, title = "평단"): void {
    if (price == null) {
      if (this.avg) this.candles.removePriceLine(this.avg);
      this.avg = null;
      return;
    }
    if (this.avg) this.avg.applyOptions({ price, title });
    else
      this.avg = this.candles.createPriceLine({
        price,
        color: css("--ink"),
        lineWidth: 1,
        lineStyle: LineStyle.Solid,
        axisLabelVisible: true,
        title,
      });
  }

  /** Show exactly these lines (the one being dragged is left alone). */
  setLines(lines: Line[]): void {
    const keep = new Set(lines.map((l) => l.id));
    for (const [id, handle] of this.handles) {
      if (!keep.has(id) && this.drag?.handle !== handle) this.removeHandle(id);
    }
    for (const line of lines) {
      const handle = this.handles.get(line.id);
      if (this.drag?.handle === handle && handle) continue;
      if (handle && handle.line.kind === line.kind && handle.line.removable === line.removable && !!handle.line.quick === !!line.quick) {
        // a 빠른 주문선 keeps the price the frame loop gave it (it follows the current price)
        handle.line = line.quick ? { ...line, price: handle.line.price } : line;
        if (!line.quick) handle.pl.applyOptions({ price: line.price });
      } else {
        if (handle) this.removeHandle(line.id);
        this.addHandle(line);
      }
    }
    this.relabel();
  }

  relabel(): void {
    for (const handle of this.handles.values()) {
      handle.text.textContent = this.hooks.label(handle.line);
    }
  }

  private color(line: Line): string {
    return css(line.kind === "buy" ? "--up" : line.kind === "sell" ? "--down" : line.kind === "pos" ? "--ink" : "--warn");
  }

  private addHandle(line: Line): void {
    const pl = this.candles.createPriceLine({
      price: line.price,
      color: this.color(line),
      lineWidth: 1,
      lineStyle: line.kind === "pos" ? LineStyle.Solid : line.quick ? LineStyle.Dotted : line.trigger ? LineStyle.SparseDotted : LineStyle.Dashed,
      // a 빠른 주문선 has no price of its own until dropped (the axis label would read like an order)
      axisLabelVisible: !line.quick,
      title: "",
    });
    const el = document.createElement("div");
    el.className = `handle ${line.kind}${line.plan ? " plan" : ""}${line.trigger ? " trig" : ""}${line.quick ? " quick" : ""}`;
    // for tests and emulators: which line this is (data-price/data-y are kept fresh by the frame loop)
    el.dataset.line = line.id;
    el.dataset.kind = line.kind;
    if (line.quick) el.dataset.quick = line.kind;
    const chip = document.createElement("span");
    chip.className = "chip";
    const grip = document.createElement("i");
    grip.setAttribute("aria-hidden", "true");
    grip.textContent = line.quick ? (line.kind === "buy" ? "⇡" : "⇣") : "⇅";
    const text = document.createElement("span");
    text.className = "t";
    chip.append(grip, text);
    const handle: Handle = { line, pl, el, text };
    if (line.removable) {
      const x = document.createElement("button");
      x.type = "button";
      x.className = "x";
      x.setAttribute("aria-label", "주문 취소");
      x.textContent = "×";
      x.addEventListener("pointerdown", (e) => e.stopPropagation());
      x.addEventListener("click", (e) => {
        e.stopPropagation();
        this.hooks.onCancel(handle.line);
      });
      chip.append(x);
    }
    el.append(chip);
    // move/up/cancel are heard on window while a line is held (see dragStart)
    el.addEventListener("pointerdown", (e) => this.dragStart(e, handle));
    this.layer.append(el);
    this.handles.set(line.id, handle);
  }

  private removeHandle(id: string): void {
    const handle = this.handles.get(id);
    if (!handle) return;
    this.candles.removePriceLine(handle.pl);
    handle.el.remove();
    this.handles.delete(id);
  }

  private dragStart(e: PointerEvent, handle: Handle): void {
    e.preventDefault();
    e.stopPropagation();
    this.pressEnd();
    this.hooks.onDragStart();
    const top = this.box.getBoundingClientRect().top;
    const lineY = this.candles.priceToCoordinate(handle.line.price);
    this.drag = {
      handle,
      origin: handle.line.price,
      pointer: e.pointerId,
      last: null,
      x: e.clientX,
      y: e.clientY,
      sx: e.clientX,
      sy: e.clientY,
      moved: false,
      slop: e.pointerType === "mouse" ? TAP_SLOP_MOUSE : TAP_SLOP_TOUCH,
      offset: lineY == null ? 0 : lineY - (e.clientY - top),
      chipDy: lineY == null ? 0 : lineY - (Number.parseFloat(handle.el.style.top) || lineY),
      chipRight: handle.el.style.right,
      originSnap: null,
    };
    // Capture on the chip (the strip .handle is pointer-events none: WebKit then sends
    // pointerup to whatever is under the finger), and hear the end on window anyway, so a
    // press always ends (mini iOS 12/9: a stuck drag blocked chart panning).
    const chip = (handle.el.firstElementChild as HTMLElement | null) ?? handle.el;
    try {
      chip.setPointerCapture(e.pointerId);
    } catch {
      // capture is best effort
    }
    window.addEventListener("pointermove", this.winMove, true);
    window.addEventListener("pointerup", this.winUp, true);
    window.addEventListener("pointercancel", this.winCancel, true);
    // the pressed chip comes on top (it may sit over a neighbour) but shows nothing else yet
    handle.el.classList.add("held");
    this.chart.applyOptions({ handleScroll: false, handleScale: false });
    this.dragMove(e);
  }

  private readonly winMove = (e: PointerEvent) => this.dragMove(e);
  private readonly winUp = (e: PointerEvent) => this.dragEnd(e);
  private readonly winCancel = (e: PointerEvent) => this.dragEnd(e, true);

  private dragMove(e: PointerEvent): void {
    const drag = this.drag;
    if (!drag || e.pointerId !== drag.pointer) return;
    this.dragAt(drag, e.clientX, e.clientY);
  }

  /** Bars moved on while a line is held (drag-while-playing): redo the bubble at the same finger spot. */
  redrag(): void {
    if (this.drag) this.dragAt(this.drag, this.drag.x, this.drag.y);
  }

  get dragging(): boolean {
    return this.drag != null;
  }

  private dragAt(drag: DragState, clientX: number, clientY: number): void {
    drag.x = clientX;
    drag.y = clientY;
    // Only up/down counts: a price line has no sideways meaning, and a sideways swipe
    // (moving the chart) once took the position line to a rounded price and closed it (mini 12/9 B).
    if (!drag.moved) {
      // the origin as a drop would round it (an average price is not on the tick grid)
      if (drag.originSnap == null) drag.originSnap = this.hooks.describe(drag.handle.line, drag.origin, drag.origin).price;
      if (Math.abs(clientY - drag.sy) <= drag.slop) return;
      drag.moved = true;
    }
    // Until the finger passes the slop up or down nothing shows: no bubble, no rounded
    // price on the chip or axis, no outline (mini 12/9 F: a press read "손절 9,950 (넓힘)").
    drag.handle.el.classList.add("on");
    const rect = this.box.getBoundingClientRect();
    const finger = clientY - rect.top;
    const y = finger + drag.offset;
    const raw = this.snap?.(y) ?? this.candles.coordinateToPrice(y);
    if (raw == null) return;
    const text = this.hooks.describe(drag.handle.line, raw, drag.origin);
    drag.last = text;
    drag.handle.line = { ...drag.handle.line, price: text.price };
    drag.handle.pl.applyOptions({ price: text.price });
    drag.handle.text.textContent = this.hooks.label(drag.handle.line);
    this.bubble.hidden = false;
    this.bubble.textContent = text.text;
    this.bubble.className = `bubble${text.outcome === "fill" ? " fill" : ""}${text.outcome === "nohold" ? " warn" : ""}`;
    // measure at the left edge (full width to wrap in): a long text on a phone wraps
    // instead of running off the screen (iPhone 393px, 7-digit prices)
    this.bubble.style.left = "0px";
    const w = this.bubble.offsetWidth;
    const bh = this.bubble.offsetHeight;
    this.bubble.style.left = `${Math.max(6, Math.min(rect.width - w - 6, clientX - rect.left - w / 2))}px`;
    this.bubble.style.top = `${Math.max(4, y - bh - 22)}px`;
  }

  private dragEnd(e: PointerEvent, cancelled = false): void {
    const drag = this.drag;
    if (!drag || e.pointerId !== drag.pointer) return;
    this.drag = null;
    window.removeEventListener("pointermove", this.winMove, true);
    window.removeEventListener("pointerup", this.winUp, true);
    window.removeEventListener("pointercancel", this.winCancel, true);
    drag.handle.el.classList.remove("on", "held");
    this.bubble.hidden = true;
    this.chart.applyOptions({ handleScroll: SCROLL, handleScale: SCALE });
    const last = drag.last;
    // nothing changes unless the finger let go away from where it went down, at a price that
    // differs from the origin as rounded the same way (an average price is not on the tick grid)
    const back = Math.abs(drag.y - drag.sy) <= drag.slop;
    const same = last != null && (last.price === drag.origin || last.price === drag.originSnap);
    if (cancelled || !last || !drag.moved || back || same || last.outcome === "nohold") {
      drag.handle.line = { ...drag.handle.line, price: drag.origin };
      drag.handle.pl.applyOptions({ price: drag.origin });
      this.relabel();
      return;
    }
    this.hooks.onDrop(drag.handle.line, last, drag.origin);
  }

  /** Put a dropped line back where it was (the server refused the change). */
  restore(id: string, price: number): void {
    const handle = this.handles.get(id);
    if (!handle) return;
    handle.line = { ...handle.line, price };
    handle.pl.applyOptions({ price });
    this.relabel();
  }

  /** Which part of the chart a point is on: price axis, time axis or plot. */
  private zone(clientX: number, clientY: number): "price" | "time" | "plot" | "lower" {
    const rect = this.box.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    let axis = 56;
    let timeAxis = 28;
    try {
      axis = this.chart.priceScale("right").width();
      timeAxis = this.chart.timeScale().height();
    } catch {
      // not laid out yet
    }
    if (y > rect.height - timeAxis) return "time";
    const pane = this.chart.panes()[0]?.getHeight() ?? rect.height;
    if (y > pane) return "lower";
    return x > rect.width - axis ? "price" : "plot";
  }

  lock(on: boolean): void {
    this.locked = on;
    this.pan = null;
    this.axisDrag = null;
    this.pressEnd();
    // The drawing tool draws its own crosshair above the finger: hide the chart's.
    this.chart.applyOptions(
      on
        ? { handleScroll: false, handleScale: false, crosshair: { mode: CrosshairMode.Hidden } }
        : { handleScroll: SCROLL, handleScale: SCALE, crosshair: { mode: CrosshairMode.Normal } },
    );
  }

  private axisStart(e: PointerEvent): void {
    if (e.pointerType === "mouse") return;
    this.touches.add(e.pointerId);
    if (this.locked || this.cross) return;
    if (this.touches.size > 1) {
      this.pan = null; // pinch
      return;
    }
    if (this.drag || this.axisDrag) return;
    if ((e.target as HTMLElement).closest(".handle, button")) return;
    const zone = this.zone(e.clientX, e.clientY);
    if (zone === "plot") {
      const scale = this.candles.priceScale();
      const range = scale.getVisibleRange();
      if (range && scale.options().autoScale) {
        this.pan = { pointer: e.pointerId, x: e.clientX, y: e.clientY, from: range.from, to: range.to, on: false };
      }
      return;
    }
    if (this.zone(e.clientX, e.clientY) !== "price") return;
    const range = this.candles.priceScale().getVisibleRange();
    if (!range) return;
    this.axisDrag = { pointer: e.pointerId, y: e.clientY, from: range.from, to: range.to };
  }

  private axisMove(e: PointerEvent): void {
    if (this.cross && this.cross.pointer === e.pointerId) {
      this.moveCross(e.clientX, e.clientY);
      return;
    }
    const pan = this.pan;
    if (pan && e.pointerId === pan.pointer && !this.drag) {
      const dx = e.clientX - pan.x;
      const dy = e.clientY - pan.y;
      if (!pan.on && Math.abs(dy) > 10 && Math.abs(dy) > Math.abs(dx) * 0.5) {
        pan.on = true;
        this.candles.priceScale().setAutoScale(false);
      }
      if (pan.on) {
        const height = this.chart.panes()[0]?.getHeight() ?? this.box.clientHeight;
        const shift = (dy * (pan.to - pan.from)) / Math.max(1, height);
        this.candles.priceScale().setVisibleRange({ from: pan.from + shift, to: pan.to + shift });
      }
    }
    const a = this.axisDrag;
    if (!a || e.pointerId !== a.pointer) return;
    const dy = e.clientY - a.y;
    if (Math.abs(dy) < 3) return;
    // Drag down = squeeze (wider range), drag up = stretch, like TradingView.
    const factor = Math.exp(dy / 160);
    const mid = (a.from + a.to) / 2;
    const half = ((a.to - a.from) / 2) * factor;
    const scale = this.candles.priceScale();
    scale.setAutoScale(false);
    scale.setVisibleRange({ from: mid - half, to: mid + half });
    this.pressEnd();
  }

  private axisEnd(e: PointerEvent): void {
    this.touches.delete(e.pointerId);
    if (this.cross && this.cross.pointer === e.pointerId) this.cross.pointer = null; // stays until a tap
    if (this.pan && e.pointerId === this.pan.pointer) this.pan = null;
    if (this.axisDrag && e.pointerId === this.axisDrag.pointer) this.axisDrag = null;
  }

  /** Double tap on an axis puts it back (Lightweight Charts does this for mouse only). */
  private tapEnd(e: PointerEvent): void {
    if (e.pointerType === "mouse" || this.locked) return;
    const zone = this.zone(e.clientX, e.clientY);
    const now = performance.now();
    const prev = this.lastTap;
    if (
      prev &&
      prev.zone === zone &&
      now - prev.t < DOUBLE_TAP_MS &&
      Math.hypot(e.clientX - prev.x, e.clientY - prev.y) < 30
    ) {
      this.lastTap = null;
      if (zone === "price") this.candles.priceScale().setAutoScale(true);
      else if (zone === "time") this.resetTime();
      return;
    }
    this.lastTap = { t: now, x: e.clientX, y: e.clientY, zone };
  }

  /** Default bar width, latest bar at the right edge. */
  resetTime(): void {
    const scale = this.chart.timeScale();
    scale.applyOptions({ barSpacing: DEFAULT_SPACING });
    scale.scrollToRealTime();
  }

  /** 자동 맞춤: price autoscale on every pane and the default time view. */
  fit(): void {
    for (const pane of this.chart.panes()) {
      for (const series of pane.getSeries()) series.priceScale().setAutoScale(true);
    }
    this.resetTime();
  }

  /** 최근 봉으로: scroll to the latest bar, keeping the zoom. */
  latest(): void {
    this.chart.timeScale().scrollToRealTime();
  }

  private pressStart(e: PointerEvent): void {
    this.touchInput = e.pointerType !== "mouse";
    if (this.locked || (e.target as HTMLElement).closest(".handle, .grip, .plus")) return;
    if (e.pointerType === "mouse") return; // right click opens the menu
    this.pressEnd();
    if (this.cross) {
      this.exitCross(); // a tap ends the crosshair
      return;
    }
    if (this.zone(e.clientX, e.clientY) !== "plot") return;
    const { clientX: x, clientY: y, pointerId } = e;
    this.press = {
      x,
      y,
      timer: window.setTimeout(() => {
        this.press = null;
        this.enterCross(x, y, pointerId);
      }, LONG_PRESS_MS),
    };
  }

  private pressMove(e: PointerEvent): void {
    if (!this.press) return;
    if (Math.hypot(e.clientX - this.press.x, e.clientY - this.press.y) > LONG_PRESS_SLOP) {
      this.pressEnd();
    }
  }

  private pressEnd(): void {
    if (this.press) window.clearTimeout(this.press.timer);
    this.press = null;
  }

  private fireLongPress(clientX: number, clientY: number): void {
    const rect = this.box.getBoundingClientRect();
    const price = this.candles.coordinateToPrice(clientY - rect.top);
    if (price == null) return;
    navigator.vibrate?.(12);
    this.hooks.onLongPress(price, clientX, clientY);
  }

  /** 값 줄: 시 고 저 종 · 등락 · 범위 of the crosshair bar (else the last), then the lines. */
  renderLegend(): void {
    const data = this.data;
    if (!data.length) {
      this.legendEl.replaceChildren();
      return;
    }
    let i = data.length - 1;
    const t = this.legendTime;
    if (t != null) {
      const k = data.findIndex((d) => Number(d.time) === t);
      if (k >= 0) i = k;
    }
    const bar = data[i]!;
    const prev = data[i - 1];
    const base = prev?.close ?? bar.open;
    const change = base ? ((bar.close - base) / base) * 100 : 0;
    const range = bar.low ? ((bar.high - bar.low) / bar.low) * 100 : 0;
    const cls = bar.close >= bar.open ? "up" : "down";
    const span = (text: string, c = "") => {
      const el = document.createElement("span");
      el.textContent = text;
      if (c) el.className = c;
      return el;
    };
    const ohlc = document.createElement("div");
    ohlc.className = "lg-ohlc";
    ohlc.append(
      span("시"), span(this.priceText(bar.open), cls),
      span("고"), span(this.priceText(bar.high), cls),
      span("저"), span(this.priceText(bar.low), cls),
      span("종"), span(this.priceText(bar.close), cls),
      span(`${change >= 0 ? "+" : "−"}${Math.abs(change).toFixed(2)}%`, change >= 0 ? "up" : "down"),
      span("범위"), span(`${range.toFixed(2)}%`, cls),
    );
    const lines = document.createElement("div");
    lines.className = "lg-lines";
    for (const item of this.legendExtra?.(t ?? Number(bar.time)) ?? []) {
      if (item.value == null) continue;
      const name = span(item.name);
      const value = span(item.digits != null ? item.value.toFixed(item.digits) : this.priceText(item.value));
      value.style.color = item.color;
      lines.append(name, value);
    }
    this.legendEl.replaceChildren(ohlc, lines);
  }

  get crossActive(): boolean {
    return this.cross != null;
  }

  private enterCross(x: number, y: number, pointer: number): void {
    this.pan = null;
    this.axisDrag = null;
    this.chart.applyOptions({ handleScroll: false, handleScale: false });
    this.cross = { pointer, y: 0, price: 0 };
    this.moveCross(x, y);
    navigator.vibrate?.(12);
  }

  private moveCross(clientX: number, clientY: number): void {
    const c = this.cross;
    if (!c) return;
    const rect = this.box.getBoundingClientRect();
    const paneHeight = this.chart.panes()[0]?.getHeight() ?? rect.height;
    const y = Math.max(0, Math.min(paneHeight - 1, clientY - rect.top));
    const price = this.candles.coordinateToPrice(y);
    if (price == null) return;
    const scale = this.chart.timeScale();
    const last = this.data[this.data.length - 1];
    let time = scale.coordinateToTime(clientX - rect.left);
    if (time == null && last) time = last.time;
    if (time == null) return;
    // snap to an existing bar (the crosshair needs one)
    const logical = scale.coordinateToLogical(clientX - rect.left);
    if (logical != null) {
      const bar = this.data[Math.max(0, Math.min(this.data.length - 1, Math.round(logical)))];
      if (bar) time = bar.time;
    }
    c.y = y;
    c.price = price;
    this.chart.setCrosshairPosition(price, time, this.candles);
  }

  exitCross(): void {
    if (!this.cross) return;
    this.cross = null;
    this.chart.clearCrosshairPosition();
    if (!this.locked) this.chart.applyOptions({ handleScroll: SCROLL, handleScale: SCALE });
  }

  /** Separator grips: drag to give the volume/RSI panes more or less height. */
  private placeGrips(axis: number): void {
    const panes = this.chart.panes();
    while (this.grips.length < panes.length - 1) {
      const index = this.grips.length + 1;
      const grip = document.createElement("div");
      grip.className = "grip";
      grip.setAttribute("aria-label", "칸 높이 조절");
      grip.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        e.stopPropagation();
        this.lock(true);
        this.gripDrag = { index, pointer: e.pointerId, y: e.clientY, heights: this.chart.panes().map((p) => p.getHeight()) };
        try {
          grip.setPointerCapture(e.pointerId);
        } catch {
          // best effort
        }
      });
      grip.addEventListener("pointermove", (e) => this.gripMove(e));
      const end = (e: PointerEvent) => {
        if (!this.gripDrag || e.pointerId !== this.gripDrag.pointer) return;
        this.gripDrag = null;
        this.lock(false);
        savePaneSplit(this.chart.panes().map((p) => p.getStretchFactor()));
      };
      grip.addEventListener("pointerup", end);
      grip.addEventListener("pointercancel", end);
      this.layer.append(grip);
      this.grips.push(grip);
    }
    let y = 0;
    this.grips.forEach((grip, i) => {
      const above = panes[i];
      grip.hidden = !panes[i + 1];
      if (!above || grip.hidden) return;
      y += above.getHeight() + (i > 0 ? 1 : 0);
      grip.style.top = `${y}px`;
      grip.style.right = `${axis + 8}px`;
    });
  }

  private gripMove(e: PointerEvent): void {
    const g = this.gripDrag;
    if (!g || e.pointerId !== g.pointer) return;
    const dy = e.clientY - g.y;
    const heights = [...g.heights];
    const above = heights[g.index - 1] ?? 0;
    const below = heights[g.index] ?? 0;
    const min = 36;
    const move = Math.max(min - above, Math.min(below - min, dy));
    heights[g.index - 1] = above + move;
    heights[g.index] = below - move;
    this.chart.panes().forEach((p, i) => p.setStretchFactor(Math.max(1, heights[i] ?? 1)));
  }

  /** 빠른 주문선 ride QUICK_GAP px below (buy) / above (sell) the current price, unless held. */
  private placeQuick(): void {
    const cur = this.current();
    const y0 = cur == null ? null : this.candles.priceToCoordinate(cur);
    for (const handle of this.handles.values()) {
      if (!handle.line.quick || this.drag?.handle === handle) continue;
      if (y0 == null || cur == null) continue;
      const y = y0 + (handle.line.kind === "buy" ? QUICK_GAP : -QUICK_GAP);
      const raw = this.candles.coordinateToPrice(y);
      if (raw == null) continue;
      const price = this.quickPrice(handle.line.kind === "buy", raw, cur);
      if (price !== handle.line.price) {
        handle.line = { ...handle.line, price };
        handle.pl.applyOptions({ price });
      }
    }
  }

  /**
   * Chips never hide each other (mini 12/9: a crowded position chip was fully covered and a
   * press on what was visible of it grabbed a limit line). Quick chips sit on the left edge;
   * order chips by the price axis, staggered sideways, and when there is no room they move
   * up/down to a free spot with a tick back to their line. Only chips take presses.
   */
  private placeChips(axis: number, paneHeight: number): void {
    const width = this.box.clientWidth;
    type Box = { l: number; r: number; t: number; b: number };
    const taken: Box[] = [];
    // buttons laid over the chart ([자동 맞춤] [최근 봉으로], time-unit row): chips stay off them
    // (mini 12/9 C: a chip set below its line went under the button row)
    const own = this.box.getBoundingClientRect();
    const blocks: Box[] = [];
    for (const b of document.querySelectorAll<HTMLElement>(".charttools > button, .ovl .seg")) {
      const r = b.getBoundingClientRect();
      if (!r.width || !r.height) continue;
      blocks.push({ l: r.left - own.left, r: r.right - own.left, t: r.top - own.top, b: r.bottom - own.top });
    }
    taken.push(...blocks);
    const shown: { handle: Handle; y: number }[] = [];
    for (const handle of this.handles.values()) {
      const y = this.candles.priceToCoordinate(handle.line.price);
      if (y == null || y < -4 || y > paneHeight + 4) {
        handle.el.hidden = true;
        continue;
      }
      handle.el.hidden = false;
      const ys = String(Math.round(y));
      if (handle.el.dataset.y !== ys) handle.el.dataset.y = ys;
      const ps = String(handle.line.price);
      if (handle.el.dataset.price !== ps) handle.el.dataset.price = ps;
      shown.push({ handle, y });
    }
    const put = (handle: Handle, top: number, right: number | string, lineY: number) => {
      handle.el.style.top = `${top}px`;
      handle.el.style.right = typeof right === "number" ? `${right}px` : right;
      const off = Math.round(lineY - top);
      handle.el.classList.toggle("off", off !== 0);
      if (off !== 0) {
        handle.el.style.setProperty("--ct", `${off > 0 ? 0 : off}px`);
        handle.el.style.setProperty("--ch", `${Math.abs(off)}px`);
      }
    };
    const size = (handle: Handle) => {
      const chip = handle.el.firstElementChild as HTMLElement | null;
      return { w: chip?.offsetWidth ?? 120, h: chip?.offsetHeight ?? 26 };
    };
    // the line in the hand and the quick chips keep their spot
    for (const { handle, y } of shown) {
      const drag = this.drag?.handle === handle ? this.drag : null;
      if (!handle.line.quick && !drag) continue;
      if (drag) {
        // stays under the finger where it was pressed (a chip set off its line too),
        // on top of everything (z-index), others need not dodge it
        put(handle, y - drag.chipDy, drag.chipRight || axis, y);
        continue;
      }
      const { w, h } = size(handle);
      put(handle, y, axis, y);
      taken.push({ l: 6, r: 6 + w, t: y - h / 2, b: y + h / 2 });
    }
    const rest = shown.filter(({ handle }) => !handle.line.quick && this.drag?.handle !== handle).sort((a, b) => a.y - b.y);
    for (const { handle, y } of rest) {
      const { w, h } = size(handle);
      let done = false;
      for (let k = 0; k <= 8 && !done; k++) {
        const dy = k === 0 ? 0 : (k % 2 ? 1 : -1) * Math.ceil(k / 2) * (h + 3);
        const top = y + dy;
        if (top - h / 2 < 0 || top + h / 2 > paneHeight) continue;
        let right = axis;
        for (let step = 0; step < 4; step++) {
          const r = width - right - 6;
          const box = { l: r - w, r, t: top - h / 2, b: top + h / 2 };
          if (box.l < 2) break;
          const clash = taken.filter((o) => box.l < o.r + 4 && box.r + 4 > o.l && box.t < o.b + 2 && box.b + 2 > o.t);
          if (!clash.length) {
            taken.push(box);
            put(handle, top, right, y);
            done = true;
            break;
          }
          // slide left past the chips in the way
          right = width - Math.min(...clash.map((o) => o.l)) + 6;
        }
      }
      if (!done) {
        put(handle, y, axis, y);
        taken.push({ l: width - axis - 6 - w, r: width - axis - 6, t: y - h / 2, b: y + h / 2 });
      }
    }
  }

  private frame(): void {
    let axis = 56;
    let timeAxis = 28;
    try {
      axis = this.chart.priceScale("right").width();
      timeAxis = this.chart.timeScale().height();
    } catch {
      // chart not laid out yet
    }
    this.placeGrips(axis);
    const at = this.cross ?? this.hover;
    this.plus.hidden = !at || this.locked;
    if (at) {
      this.plus.style.top = `${at.y}px`;
      this.plus.style.right = `${Math.max(0, axis - 26)}px`;
    }
    const paneHeight = this.chart.panes()[0]?.getHeight() ?? this.box.clientHeight - timeAxis;
    this.placeQuick();
    const cur = this.current();
    const curY = cur == null ? null : this.candles.priceToCoordinate(cur);
    this.layer.dataset.current = cur == null ? "" : String(cur);
    this.layer.dataset.currentY = curY == null ? "" : String(Math.round(curY));
    this.placeChips(axis, paneHeight);
    const last = this.data[this.data.length - 1];
    const prev = this.data[this.data.length - 2];
    const scale = this.chart.timeScale();
    const x1 = last ? scale.timeToCoordinate(last.time) : null;
    if (this.showFuture && x1 != null) {
      const x0 = prev ? scale.timeToCoordinate(prev.time) : null;
      const half = x0 != null ? (x1 - x0) / 2 : 4;
      this.future.hidden = false;
      const left = Math.max(0, x1 + half);
      this.future.classList.toggle("narrow", this.box.clientWidth - axis - left < 110);
      this.future.style.left = `${left}px`;
      this.future.style.right = `${axis}px`;
      this.future.style.bottom = `${timeAxis}px`;
    } else {
      this.future.hidden = true;
    }
    this.frameId = requestAnimationFrame(() => this.frame());
  }
}
