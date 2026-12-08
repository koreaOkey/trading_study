// Drawing tools on the chart: Fibonacci retracement and parallel channel.
// A series primitive draws them (Lightweight Charts plugin examples: trend-line,
// rectangle-drawing-tool); anchors are real time + real price, so they stay put
// when the bar size changes or the price mask is on.

import type {
  CandlestickData,
  IChartApi,
  IPrimitivePaneRenderer,
  IPrimitivePaneView,
  ISeriesApi,
  ISeriesPrimitive,
  SeriesAttachedParameter,
  Time,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";

export type DrawKind = "fib" | "channel";

export interface Anchor {
  t: number; // real unix seconds
  p: number; // real price
}

export interface Drawing {
  id: string;
  kind: DrawKind;
  pts: Anchor[]; // fib: start, end · channel: base 1, base 2, width point
  extend?: boolean; // lines run on to the right edge
}

export const NEEDED: Record<DrawKind, number> = { fib: 2, channel: 3 };
export const KIND_LABEL: Record<DrawKind, string> = { fib: "피보나치 되돌림", channel: "평행 채널" };

/** TradingView default retracement levels (0 at the second point). */
export const FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1, 1.618, 2.618];
const FIB_COLORS: Record<string, string> = {
  "0": "#787B86",
  "0.236": "#F23645",
  "0.382": "#FF9800",
  "0.5": "#4CAF50",
  "0.618": "#089981",
  "0.786": "#00BCD4",
  "1": "#787B86",
  "1.618": "#2962FF",
  "2.618": "#E040FB",
};
const CHANNEL_COLOR = "#2962FF";

export function fibLevels(d: Drawing): { level: number; price: number }[] {
  const [a, b] = d.pts;
  if (!a || !b) return [];
  return FIB_LEVELS.map((level) => ({ level, price: b.p + (a.p - b.p) * level }));
}

/** Real time ↔ fractional bar index on the chart (gaps between sessions kept). */
export class TimeMap {
  constructor(
    private readonly times: number[], // real bar start times, ascending
    private readonly barSeconds: number,
  ) {}

  toLogical(t: number): number {
    const ts = this.times;
    const n = ts.length;
    if (!n) return 0;
    const first = ts[0] as number;
    const last = ts[n - 1] as number;
    if (t <= first) return (t - first) / this.barSeconds;
    if (t >= last) return n - 1 + (t - last) / this.barSeconds;
    let lo = 0;
    let hi = n - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if ((ts[mid] as number) <= t) lo = mid;
      else hi = mid;
    }
    const t0 = ts[lo] as number;
    const t1 = ts[hi] as number;
    // inside a bar: linear over its length; in a gap: hold at the bar end
    const frac = Math.min(1, (t - t0) / Math.min(this.barSeconds, t1 - t0));
    return lo + frac;
  }

  toReal(logical: number): number {
    const ts = this.times;
    const n = ts.length;
    if (!n) return 0;
    const first = ts[0] as number;
    const last = ts[n - 1] as number;
    if (logical <= 0) return first + logical * this.barSeconds;
    if (logical >= n - 1) return last + (logical - (n - 1)) * this.barSeconds;
    const i = Math.floor(logical);
    const t0 = ts[i] as number;
    const t1 = ts[i + 1] as number;
    return t0 + (logical - i) * Math.min(this.barSeconds, t1 - t0);
  }
}

export interface Pt {
  x: number;
  y: number;
}

export function distToSegment(p: Pt, a: Pt, b: Pt): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len = dx * dx + dy * dy;
  const t = len === 0 ? 0 : Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len));
  return Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy));
}

/** Screen lines of a channel: base A→B, the parallel through C, and the middle. */
export function channelLines(
  a: Pt,
  b: Pt,
  c: Pt,
  extendTo: number | null,
): { base: [Pt, Pt]; other: [Pt, Pt]; mid: [Pt, Pt] } {
  const slope = b.x === a.x ? 0 : (b.y - a.y) / (b.x - a.x);
  const yAt = (x: number) => a.y + (x - a.x) * slope;
  const off = c.y - yAt(c.x);
  const x0 = Math.min(a.x, b.x);
  const x1 = extendTo != null ? Math.max(extendTo, a.x, b.x) : Math.max(a.x, b.x);
  const line = (d: number): [Pt, Pt] => [
    { x: x0, y: yAt(x0) + d },
    { x: x1, y: yAt(x1) + d },
  ];
  return { base: line(0), other: line(off), mid: line(off / 2) };
}

let counter = 0;
const newId = () => `d${Date.now().toString(36)}${(counter++).toString(36)}`;

export interface DrawHooks {
  disp(real: number): number;
  real(disp: number): number;
  fmt(disp: number): string;
  onChange(drawings: Drawing[]): void;
  /** Stop/start chart panning while placing or moving a point. */
  lock(on: boolean): void;
}

type Mode =
  | { kind: "idle" }
  | { kind: "place"; tool: DrawKind; placed: Anchor[] }
  | { kind: "move"; id: string; index: number; pointer: number; dx: number; dy: number };

const FINGER_LIFT = 64; // px: the touch point is drawn above the finger
const ANCHOR_HIT = 22;
const LINE_HIT = 14;
const MAGNET_PX = 28;

export class DrawLayer implements ISeriesPrimitive<Time> {
  drawings: Drawing[] = [];
  selected: string | null = null;
  magnet = true;
  private mode: Mode = { kind: "idle" };
  private cursor: Pt | null = null;
  private params: SeriesAttachedParameter<Time> | null = null;
  private readonly view: IPrimitivePaneView;
  private data: CandlestickData<Time>[] = [];
  private map = new TimeMap([], 300);
  private tap: { x: number; y: number; t: number; pointer: number } | null = null;
  readonly bar: HTMLElement;

  constructor(
    private readonly chart: IChartApi,
    private readonly series: ISeriesApi<"Candlestick">,
    private readonly box: HTMLElement,
    host: HTMLElement,
    private readonly hooks: DrawHooks,
  ) {
    const renderer: IPrimitivePaneRenderer = { draw: (target) => this.draw(target) };
    this.view = { zOrder: () => "top", renderer: () => renderer };
    series.attachPrimitive(this);
    this.bar = document.createElement("div");
    this.bar.className = "drawbar";
    this.bar.hidden = true;
    host.append(this.bar);
    // Capture phase: runs before the order-line handles and the long press.
    (window as unknown as { __trfjDraw?: DrawLayer }).__trfjDraw = this; // e2e tests
    box.addEventListener("pointerdown", (e) => this.down(e), true);
    box.addEventListener("pointermove", (e) => this.move(e), true);
    box.addEventListener("pointerup", (e) => this.up(e), true);
    box.addEventListener("pointercancel", (e) => this.up(e, true), true);
  }

  attached(params: SeriesAttachedParameter<Time>): void {
    this.params = params;
  }

  detached(): void {
    this.params = null;
  }

  paneViews(): readonly IPrimitivePaneView[] {
    return [this.view];
  }

  private redraw(): void {
    this.params?.requestUpdate();
  }

  setData(data: CandlestickData<Time>[], barSeconds: number): void {
    this.data = data;
    const times = data.map((d) => Number((d.customValues as { t?: number } | undefined)?.t ?? 0));
    this.map = new TimeMap(times, barSeconds);
    this.redraw();
  }

  set(drawings: Drawing[]): void {
    this.drawings = drawings;
    if (this.selected && !drawings.some((d) => d.id === this.selected)) this.selected = null;
    this.renderBar();
    this.redraw();
  }

  get placing(): boolean {
    return this.mode.kind === "place";
  }

  // ── commands ──────────────────────────────────────────────────────────────
  start(tool: DrawKind): void {
    this.selected = null;
    this.mode = { kind: "place", tool, placed: [] };
    this.cursor = null;
    this.hooks.lock(true);
    this.renderBar();
    this.redraw();
  }

  cancel(): void {
    if (this.mode.kind !== "idle") this.hooks.lock(false);
    this.mode = { kind: "idle" };
    this.cursor = null;
    this.renderBar();
    this.redraw();
  }

  remove(id: string | null = this.selected): void {
    if (!id) return;
    this.selected = null;
    this.changed(this.drawings.filter((d) => d.id !== id));
  }

  clear(): void {
    this.selected = null;
    this.changed([]);
  }

  toggleExtend(): void {
    const id = this.selected;
    this.changed(this.drawings.map((d) => (d.id === id ? { ...d, extend: !d.extend } : d)));
  }

  private changed(next: Drawing[]): void {
    this.drawings = next;
    this.hooks.onChange(next);
    this.renderBar();
    this.redraw();
  }

  // ── coordinates ───────────────────────────────────────────────────────────
  private plotWidth(): number {
    try {
      return this.box.clientWidth - this.chart.priceScale("right").width();
    } catch {
      return this.box.clientWidth;
    }
  }

  /** Screen point of a drawing's anchor (e2e tests). */
  anchorScreen(id: string, index: number): Pt | null {
    const a = this.drawings.find((d) => d.id === id)?.pts[index];
    return a ? this.toScreen(a) : null;
  }

  private toScreen(a: Anchor): Pt | null {
    const x = this.chart.timeScale().logicalToCoordinate(this.map.toLogical(a.t) as never);
    const y = this.series.priceToCoordinate(this.hooks.disp(a.p));
    return x == null || y == null ? null : { x, y };
  }

  private toAnchor(p: Pt): Anchor | null {
    const logical = this.chart.timeScale().coordinateToLogical(p.x);
    const disp = this.series.coordinateToPrice(p.y);
    if (logical == null || disp == null) return null;
    return { t: Math.round(this.map.toReal(logical)), p: this.hooks.real(disp) };
  }

  /** Bar high/low magnet: snap to the nearest extreme of the bar under x. */
  private magnetize(p: Pt): Pt {
    if (!this.magnet || !this.data.length) return p;
    const logical = this.chart.timeScale().coordinateToLogical(p.x);
    if (logical == null) return p;
    const i = Math.round(logical);
    const bar = this.data[i];
    if (!bar) return p;
    let best: Pt | null = null;
    for (const price of [bar.high, bar.low]) {
      const y = this.series.priceToCoordinate(price);
      if (y == null || Math.abs(y - p.y) > MAGNET_PX) continue;
      if (!best || Math.abs(y - p.y) < Math.abs(best.y - p.y)) best = { x: p.x, y };
    }
    const x = this.chart.timeScale().logicalToCoordinate(i as never);
    return best ? { x: x ?? p.x, y: best.y } : p;
  }

  private local(e: PointerEvent, lift: boolean): Pt {
    const rect = this.box.getBoundingClientRect();
    const up = lift && e.pointerType !== "mouse" ? FINGER_LIFT : 0;
    return { x: e.clientX - rect.left, y: Math.max(2, e.clientY - rect.top - up) };
  }

  // ── pointer handling ──────────────────────────────────────────────────────
  private inPlot(e: PointerEvent): boolean {
    const rect = this.box.getBoundingClientRect();
    const pane = this.chart.panes()[0]?.getHeight() ?? rect.height;
    return e.clientX - rect.left < this.plotWidth() && e.clientY - rect.top < pane;
  }

  private down(e: PointerEvent): void {
    const target = e.target as HTMLElement;
    if (this.mode.kind === "place") {
      if (target.closest("button")) return;
      e.stopPropagation();
      e.preventDefault();
      this.capture(e);
      this.cursor = this.magnetize(this.local(e, true));
      this.redraw();
      return;
    }
    if (target.closest(".handle, button") || !this.inPlot(e)) return;
    const pt = this.local(e, false);
    const sel = this.drawings.find((d) => d.id === this.selected);
    if (sel) {
      const index = this.nearestAnchor(sel, pt);
      if (index != null) {
        const at = this.toScreen(sel.pts[index] as Anchor);
        e.stopPropagation();
        e.preventDefault();
        this.capture(e);
        this.hooks.lock(true);
        this.mode = { kind: "move", id: sel.id, index, pointer: e.pointerId, dx: (at?.x ?? pt.x) - pt.x, dy: (at?.y ?? pt.y) - pt.y };
        return;
      }
    }
    this.tap = { x: e.clientX, y: e.clientY, t: performance.now(), pointer: e.pointerId };
  }

  private capture(e: PointerEvent): void {
    try {
      this.box.setPointerCapture(e.pointerId);
    } catch {
      // best effort
    }
  }

  private move(e: PointerEvent): void {
    const mode = this.mode;
    if (mode.kind === "place") {
      e.stopPropagation();
      this.cursor = this.magnetize(this.local(e, true));
      this.redraw();
      return;
    }
    if (this.tap && Math.hypot(e.clientX - this.tap.x, e.clientY - this.tap.y) > 8) this.tap = null;
    if (mode.kind !== "move" || e.pointerId !== mode.pointer) return;
    e.stopPropagation();
    const p = this.local(e, false);
    const at = this.magnetize({ x: p.x + mode.dx, y: p.y + mode.dy });
    const anchor = this.toAnchor(at);
    if (!anchor) return;
    this.drawings = this.drawings.map((d) =>
      d.id === mode.id ? { ...d, pts: d.pts.map((a, i) => (i === mode.index ? anchor : a)) } : d,
    );
    this.cursor = at;
    this.redraw();
  }

  private up(e: PointerEvent, cancelled = false): void {
    const mode = this.mode;
    if (mode.kind === "place") {
      e.stopPropagation();
      if (cancelled || !this.cursor) return;
      const anchor = this.toAnchor(this.cursor);
      if (!anchor) return;
      const placed = [...mode.placed, anchor];
      if (placed.length < NEEDED[mode.tool]) {
        this.mode = { ...mode, placed };
        this.renderBar();
        this.redraw();
        return;
      }
      const drawing: Drawing = { id: newId(), kind: mode.tool, pts: placed, extend: mode.tool === "channel" };
      this.mode = { kind: "idle" };
      this.cursor = null;
      this.hooks.lock(false);
      this.selected = drawing.id;
      this.changed([...this.drawings, drawing]);
      return;
    }
    if (mode.kind === "move" && e.pointerId === mode.pointer) {
      e.stopPropagation();
      this.mode = { kind: "idle" };
      this.cursor = null;
      this.hooks.lock(false);
      this.changed(this.drawings);
      return;
    }
    const tap = this.tap;
    this.tap = null;
    if (!tap || cancelled || tap.pointer !== e.pointerId || performance.now() - tap.t > 450) return;
    const hit = this.hitDrawing(this.local(e, false));
    if (hit !== this.selected && (hit || this.selected)) {
      this.selected = hit;
      this.renderBar();
      this.redraw();
    }
  }

  private nearestAnchor(d: Drawing, p: Pt): number | null {
    let best: number | null = null;
    let dist = ANCHOR_HIT;
    d.pts.forEach((a, i) => {
      const s = this.toScreen(a);
      if (!s) return;
      const r = Math.hypot(s.x - p.x, s.y - p.y);
      if (r < dist) {
        dist = r;
        best = i;
      }
    });
    return best;
  }

  /** The drawing under a tap (lines within 14px, or inside a channel). */
  hitDrawing(p: Pt): string | null {
    let best: string | null = null;
    let dist = LINE_HIT;
    for (const d of [...this.drawings].reverse()) {
      for (const [a, b] of this.segments(d)) {
        const r = distToSegment(p, a, b);
        if (r < dist) {
          dist = r;
          best = d.id;
        }
      }
      if (!best && d.kind === "channel") {
        const g = this.channel(d);
        if (g && p.x >= g.base[0].x && p.x <= g.base[1].x) {
          const t = (p.x - g.base[0].x) / Math.max(1, g.base[1].x - g.base[0].x);
          const y1 = g.base[0].y + t * (g.base[1].y - g.base[0].y);
          const y2 = g.other[0].y + t * (g.other[1].y - g.other[0].y);
          if (p.y >= Math.min(y1, y2) && p.y <= Math.max(y1, y2)) best = d.id;
        }
      }
    }
    return best;
  }

  /** Order-line magnet: a Fibonacci level or channel line near y at the last bar. */
  snap(y: number): number | null {
    const last = this.data.length - 1;
    if (last < 0) return null;
    const x = this.chart.timeScale().logicalToCoordinate(last as never);
    let best: { y: number; price: number | null } | null = null;
    const take = (cy: number, price: number | null) => {
      if (Math.abs(cy - y) <= 10 && (!best || Math.abs(cy - y) < Math.abs(best.y - y))) best = { y: cy, price };
    };
    for (const d of this.drawings) {
      if (d.kind === "fib") {
        for (const { price } of fibLevels(d)) {
          const disp = this.hooks.disp(price);
          const cy = this.series.priceToCoordinate(disp);
          if (cy != null) take(cy, disp);
        }
      } else if (x != null) {
        const g = this.channel({ ...d, extend: true });
        if (!g) continue;
        for (const [a, b] of [g.base, g.other, g.mid]) {
          if (b.x === a.x) continue;
          take(a.y + ((x - a.x) * (b.y - a.y)) / (b.x - a.x), null);
        }
      }
    }
    const found = best as { y: number; price: number | null } | null;
    if (!found) return null;
    return found.price ?? this.series.coordinateToPrice(found.y);
  }

  // ── geometry ──────────────────────────────────────────────────────────────
  private channel(d: Drawing) {
    const [a, b, c] = d.pts.map((p) => this.toScreen(p));
    if (!a || !b || !c) return null;
    return channelLines(a, b, c, d.extend ? this.plotWidth() : null);
  }

  private fibSpan(d: Drawing): { x0: number; x1: number; ys: { level: number; price: number; y: number }[] } | null {
    const [a, b] = d.pts.map((p) => this.toScreen(p));
    if (!a || !b) return null;
    const x0 = Math.min(a.x, b.x);
    const x1 = d.extend ? this.plotWidth() : Math.max(a.x, b.x, x0 + 24);
    const ys = fibLevels(d).flatMap(({ level, price }) => {
      const y = this.series.priceToCoordinate(this.hooks.disp(price));
      return y == null ? [] : [{ level, price, y }];
    });
    return { x0, x1, ys };
  }

  private segments(d: Drawing): [Pt, Pt][] {
    if (d.kind === "fib") {
      const s = this.fibSpan(d);
      return s ? s.ys.map(({ y }) => [{ x: s.x0, y }, { x: s.x1, y }] as [Pt, Pt]) : [];
    }
    const g = this.channel(d);
    return g ? [g.base, g.other] : [];
  }

  /** The drawing being placed, with the cursor as its next point. */
  private preview(): Drawing | null {
    const mode = this.mode;
    if (mode.kind !== "place" || !this.cursor) return null;
    const at = this.toAnchor(this.cursor);
    if (!at || !mode.placed.length) return null;
    const pts = [...mode.placed, at];
    if (mode.tool === "channel" && pts.length === 2) {
      return { id: "preview", kind: "channel", pts: [pts[0] as Anchor, at, at] };
    }
    return { id: "preview", kind: mode.tool, pts, extend: mode.tool === "channel" };
  }

  // ── drawing ───────────────────────────────────────────────────────────────
  private draw(target: CanvasRenderingTarget2D): void {
    target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
      ctx.save();
      ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, monospace";
      const all = [...this.drawings];
      const pre = this.preview();
      if (pre) all.push(pre);
      for (const d of all) {
        const on = d.id === this.selected || d.id === "preview";
        if (d.kind === "fib") this.drawFib(ctx, d, on);
        else this.drawChannel(ctx, d, on);
        if (d.id === this.selected) this.drawAnchors(ctx, d);
      }
      if (this.mode.kind !== "idle" && this.cursor) this.drawCross(ctx, this.cursor, mediaSize.width, mediaSize.height);
      ctx.restore();
    });
  }

  private drawFib(ctx: CanvasRenderingContext2D, d: Drawing, on: boolean): void {
    const s = this.fibSpan(d);
    if (!s) return;
    const sorted = [...s.ys].sort((a, b) => a.y - b.y);
    for (let i = 0; i + 1 < sorted.length; i++) {
      const a = sorted[i] as { level: number; y: number };
      const b = sorted[i + 1] as { y: number };
      ctx.fillStyle = `${FIB_COLORS[String(a.level)] ?? "#787B86"}14`;
      ctx.fillRect(s.x0, a.y, s.x1 - s.x0, b.y - a.y);
    }
    for (const { level, price, y } of s.ys) {
      const color = FIB_COLORS[String(level)] ?? "#787B86";
      ctx.strokeStyle = color;
      ctx.lineWidth = on ? 2 : 1;
      ctx.beginPath();
      ctx.moveTo(s.x0, y);
      ctx.lineTo(s.x1, y);
      ctx.stroke();
      ctx.fillStyle = color;
      ctx.fillText(`${level} (${this.hooks.fmt(this.hooks.disp(price))})`, Math.max(2, s.x0 + 2), y - 3);
    }
    const [a, b] = d.pts.map((p) => this.toScreen(p));
    if (a && b) {
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = "#787B86";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  private drawChannel(ctx: CanvasRenderingContext2D, d: Drawing, on: boolean): void {
    const g = this.channel(d);
    if (!g) return;
    ctx.fillStyle = `${CHANNEL_COLOR}1f`;
    ctx.beginPath();
    ctx.moveTo(g.base[0].x, g.base[0].y);
    ctx.lineTo(g.base[1].x, g.base[1].y);
    ctx.lineTo(g.other[1].x, g.other[1].y);
    ctx.lineTo(g.other[0].x, g.other[0].y);
    ctx.closePath();
    ctx.fill();
    ctx.strokeStyle = CHANNEL_COLOR;
    ctx.lineWidth = on ? 2.5 : 1.5;
    for (const [a, b] of [g.base, g.other]) {
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    }
    ctx.setLineDash([5, 4]);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(g.mid[0].x, g.mid[0].y);
    ctx.lineTo(g.mid[1].x, g.mid[1].y);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  private drawAnchors(ctx: CanvasRenderingContext2D, d: Drawing): void {
    for (const a of d.pts) {
      const s = this.toScreen(a);
      if (!s) continue;
      ctx.fillStyle = "#ffffff";
      ctx.strokeStyle = CHANNEL_COLOR;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(s.x, s.y, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }
  }

  private drawCross(ctx: CanvasRenderingContext2D, p: Pt, w: number, h: number): void {
    ctx.strokeStyle = "rgba(200, 200, 210, 0.85)";
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(0, p.y);
    ctx.lineTo(w, p.y);
    ctx.moveTo(p.x, 0);
    ctx.lineTo(p.x, h);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#ffffff";
    ctx.strokeStyle = CHANNEL_COLOR;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(p.x, p.y, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    const disp = this.series.coordinateToPrice(p.y);
    if (disp == null) return;
    const text = this.hooks.fmt(disp);
    const tw = ctx.measureText(text).width + 10;
    const bx = Math.min(w - tw - 2, p.x + 10);
    const by = Math.max(0, p.y - 22);
    ctx.fillStyle = CHANNEL_COLOR;
    ctx.fillRect(bx, by, tw, 18);
    ctx.fillStyle = "#ffffff";
    ctx.fillText(text, bx + 5, by + 13);
  }

  // ── action bar ────────────────────────────────────────────────────────────
  private button(label: string, fn: () => void, cls = ""): HTMLButtonElement {
    const b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.textContent = label;
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      fn();
    });
    return b;
  }

  renderBar(): void {
    const mode = this.mode;
    const sel = this.drawings.find((d) => d.id === this.selected);
    const parts: (HTMLElement | string)[] = [];
    if (mode.kind === "place") {
      const n = mode.placed.length + 1;
      const hint =
        mode.tool === "channel" && n === 3 ? "폭 정할 점" : mode.tool === "channel" ? `기준선 점 ${n}/2` : `점 ${n}/2`;
      const text = document.createElement("span");
      text.textContent = `${KIND_LABEL[mode.tool]} · ${hint} · 떼면 찍힘`;
      text.title = "손가락 위쪽 십자선 자리에 점이 찍힙니다";
      parts.push(
        text,
        this.button(`자석 ${this.magnet ? "켬" : "끔"}`, () => {
          this.magnet = !this.magnet;
          this.renderBar();
        }, `mag${this.magnet ? " on" : ""}`),
        this.button("취소", () => this.cancel()),
      );
    } else if (sel) {
      const text = document.createElement("span");
      text.textContent = `${KIND_LABEL[sel.kind]} · 점 끌어 고치기`;
      parts.push(
        text,
        this.button(`연장 ${sel.extend ? "켬" : "끔"}`, () => this.toggleExtend(), sel.extend ? "on" : ""),
        this.button("삭제", () => this.remove(), "danger"),
        this.button("✕", () => {
          this.selected = null;
          this.renderBar();
          this.redraw();
        }),
      );
    }
    this.bar.replaceChildren(...parts);
    this.bar.hidden = parts.length === 0;
  }
}
