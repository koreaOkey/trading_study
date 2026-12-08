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

import type { DragText, Line } from "./orders";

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
}

interface Handle {
  line: Line;
  pl: IPriceLine;
  el: HTMLElement;
  text: HTMLElement;
}

interface Drag {
  handle: Handle;
  origin: number;
  pointer: number;
  last: DragText | null;
}

export const css = (name: string): string =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const LONG_PRESS_MS = 480;
const CHIP_HEIGHT = 30;
const LONG_PRESS_SLOP = 10;

export class ChartView {
  readonly chart: IChartApi;
  readonly candles: ISeriesApi<"Candlestick">;
  private readonly markers: ISeriesMarkersPluginApi<Time>;
  private readonly handles = new Map<string, Handle>();
  private drag: Drag | null = null;
  private avg: IPriceLine | null = null;
  private data: CandlestickData<Time>[] = [];
  private showFuture = true;
  private press: { x: number; y: number; timer: number } | null = null;
  private frameId = 0;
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
        panes: { separatorColor: css("--line") },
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
      handleScroll: { vertTouchDrag: false },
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
    box.addEventListener("pointerdown", (e) => this.pressStart(e));
    box.addEventListener("pointermove", (e) => this.pressMove(e));
    box.addEventListener("pointerup", () => this.pressEnd());
    box.addEventListener("pointercancel", () => this.pressEnd());
    box.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      this.fireLongPress(e.clientX, e.clientY);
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
  }

  bars(): CandlestickData<Time>[] {
    return this.data;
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
        shape: m.buy ? "arrowUp" : "arrowDown",
        color: m.buy ? css("--up") : css("--down"),
        text: m.text,
        size: 1,
      }));
    this.markers.setMarkers(list);
  }

  setAverage(price: number | null): void {
    if (price == null) {
      if (this.avg) this.candles.removePriceLine(this.avg);
      this.avg = null;
      return;
    }
    if (this.avg) this.avg.applyOptions({ price });
    else
      this.avg = this.candles.createPriceLine({
        price,
        color: css("--ink"),
        lineWidth: 1,
        lineStyle: LineStyle.Solid,
        axisLabelVisible: true,
        title: "평단",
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
      if (handle && handle.line.kind === line.kind && handle.line.removable === line.removable) {
        handle.line = line;
        handle.pl.applyOptions({ price: line.price });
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
    return css(line.kind === "buy" ? "--up" : line.kind === "sell" ? "--down" : "--warn");
  }

  private addHandle(line: Line): void {
    const pl = this.candles.createPriceLine({
      price: line.price,
      color: this.color(line),
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: true,
      title: "",
    });
    const el = document.createElement("div");
    el.className = `handle ${line.kind}${line.plan ? " plan" : ""}`;
    const chip = document.createElement("span");
    chip.className = "chip";
    const grip = document.createElement("i");
    grip.setAttribute("aria-hidden", "true");
    grip.textContent = "⇅";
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
    el.addEventListener("pointerdown", (e) => this.dragStart(e, handle));
    el.addEventListener("pointermove", (e) => this.dragMove(e));
    el.addEventListener("pointerup", (e) => this.dragEnd(e));
    el.addEventListener("pointercancel", (e) => this.dragEnd(e, true));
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
    this.drag = { handle, origin: handle.line.price, pointer: e.pointerId, last: null };
    try {
      handle.el.setPointerCapture(e.pointerId);
    } catch {
      // capture is best effort
    }
    handle.el.classList.add("on");
    this.chart.applyOptions({ handleScroll: false, handleScale: false });
    this.dragMove(e);
  }

  private dragMove(e: PointerEvent): void {
    const drag = this.drag;
    if (!drag || e.pointerId !== drag.pointer) return;
    const rect = this.box.getBoundingClientRect();
    const y = e.clientY - rect.top;
    const raw = this.candles.coordinateToPrice(y);
    if (raw == null) return;
    const text = this.hooks.describe(drag.handle.line, raw, drag.origin);
    drag.last = text;
    drag.handle.line = { ...drag.handle.line, price: text.price };
    drag.handle.pl.applyOptions({ price: text.price });
    drag.handle.text.textContent = this.hooks.label(drag.handle.line);
    this.bubble.hidden = false;
    this.bubble.textContent = text.text;
    this.bubble.className = `bubble${text.outcome === "fill" ? " fill" : ""}${text.outcome === "nohold" ? " warn" : ""}`;
    const w = this.bubble.offsetWidth;
    this.bubble.style.left = `${Math.max(6, Math.min(rect.width - w - 6, e.clientX - rect.left - w / 2))}px`;
    this.bubble.style.top = `${Math.max(4, y - 52)}px`;
  }

  private dragEnd(e: PointerEvent, cancelled = false): void {
    const drag = this.drag;
    if (!drag || e.pointerId !== drag.pointer) return;
    this.drag = null;
    drag.handle.el.classList.remove("on");
    this.bubble.hidden = true;
    this.chart.applyOptions({
      handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
      handleScale: true,
    });
    const last = drag.last;
    if (cancelled || !last || last.outcome === "nohold" || last.price === drag.origin) {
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

  private pressStart(e: PointerEvent): void {
    if ((e.target as HTMLElement).closest(".handle")) return;
    if (e.pointerType === "mouse") return; // right click opens the menu
    this.pressEnd();
    const { clientX: x, clientY: y } = e;
    this.press = {
      x,
      y,
      timer: window.setTimeout(() => {
        this.press = null;
        this.fireLongPress(x, y);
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

  private frame(): void {
    let axis = 56;
    let timeAxis = 28;
    try {
      axis = this.chart.priceScale("right").width();
      timeAxis = this.chart.timeScale().height();
    } catch {
      // chart not laid out yet
    }
    const paneHeight = this.chart.panes()[0]?.getHeight() ?? this.box.clientHeight - timeAxis;
    // Chips closer than one chip height are staggered sideways (small phones).
    const placed: { y: number; right: number; width: number }[] = [];
    const shown = [...this.handles.values()]
      .map((handle) => ({ handle, y: this.candles.priceToCoordinate(handle.line.price) }))
      .sort((a, b) => (a.y ?? 0) - (b.y ?? 0));
    for (const { handle, y } of shown) {
      if (y == null || y < -4 || y > paneHeight + 4) {
        handle.el.hidden = true;
        continue;
      }
      handle.el.hidden = false;
      const width = (handle.el.firstElementChild as HTMLElement | null)?.offsetWidth ?? 120;
      let right = axis;
      for (const other of placed) {
        if (Math.abs(other.y - y) < CHIP_HEIGHT && right < other.right + other.width + 6) {
          right = other.right + other.width + 6;
        }
      }
      placed.push({ y, right, width: width + 6 });
      handle.el.style.top = `${y}px`;
      handle.el.style.right = `${right}px`;
    }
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
