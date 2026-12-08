// Indicators drawn from the bars the phone has (docs/mobile-replay.md §6.1).
// Lines follow the user's TradingView settings (docs/mobile-ref/*.pine).

import {
  HistogramSeries,
  LineSeries,
  LineStyle,
  type CandlestickData,
  type IChartApi,
  type IPriceLine,
  type IPrimitivePaneRenderer,
  type IPrimitivePaneView,
  type ISeriesApi,
  type ISeriesPrimitive,
  type SeriesAttachedParameter,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";

import { ema, ichimoku, rsi, sma, volumeProfile, vwma, type Profile, type Series } from "./calc";
import { css } from "./chart";
import { h, paneSplit, prefs, savePrefs, toggle } from "./dom";
import type { Market } from "./types";

const SHIFT = 25; // Ichimoku displacement 26 → plotted 25 bars ahead / behind

interface LineDef {
  key: string;
  title: string;
  color: string;
  width: 1 | 2 | 3 | 4;
  style: LineStyle;
  calc: (c: number[], v: number[]) => Series;
}

const LINES: LineDef[] = [
  { key: "ema50", title: "EMA 50", color: "#4CAF50", width: 2, style: LineStyle.Dashed, calc: (c) => ema(c, 50) },
  { key: "ema200", title: "EMA 200", color: "#F23645", width: 2, style: LineStyle.Dashed, calc: (c) => ema(c, 200) },
  { key: "sma50", title: "SMA 50", color: "#4CAF50", width: 2, style: LineStyle.Solid, calc: (c) => sma(c, 50) },
  { key: "sma200", title: "SMA 200", color: "#F23645", width: 2, style: LineStyle.Solid, calc: (c) => sma(c, 200) },
  { key: "vwma100", title: "VWMA 100", color: "#B8B8B8", width: 3, style: LineStyle.Dotted, calc: (c, v) => vwma(c, v, 100) },
];
const CRYPTO_LINES: LineDef[] = [
  { key: "sma400", title: "SMA 400", color: "#E040FB", width: 2, style: LineStyle.Solid, calc: (c) => sma(c, 400) },
];
// TradingView Ichimoku defaults.
const ICH = {
  conversion: "#2962FF",
  base: "#B71C1C",
  lagging: "#43A047",
  spanA: "#A5D6A7",
  spanB: "#EF9A9A",
  cloudUp: "rgba(67, 160, 71, 0.12)",
  cloudDown: "rgba(244, 67, 54, 0.12)",
};

function rgba(color: string, alpha: number): string {
  const hex = color.replace("#", "");
  if (hex.length !== 6) return color;
  const n = Number.parseInt(hex, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

const quiet = { priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false } as const;

/** Lines must not stretch the price axis (candles stay readable on a phone). */
const noScale = { autoscaleInfoProvider: () => null } as const;

function lineData(times: number[], values: Series, shift = 0) {
  const out: ({ time: UTCTimestamp; value: number } | { time: UTCTimestamp })[] = [];
  for (let i = 0; i < times.length; i++) {
    const j = i - shift;
    const v = j >= 0 && j < values.length ? values[j] : null;
    out.push(v == null ? { time: times[i] as UTCTimestamp } : { time: times[i] as UTCTimestamp, value: v });
  }
  return out;
}

// ── Ichimoku cloud fill between the (shifted) leading spans ───────────────
class CloudPrimitive implements ISeriesPrimitive<Time> {
  points: { time: number; a: number; b: number }[] = [];
  private params: SeriesAttachedParameter<Time> | null = null;
  private readonly view: IPrimitivePaneView;

  constructor() {
    const renderer: IPrimitivePaneRenderer = {
      draw: (target: CanvasRenderingTarget2D) => this.draw(target),
    };
    this.view = { zOrder: () => "bottom", renderer: () => renderer };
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

  private draw(target: CanvasRenderingTarget2D): void {
    const p = this.params;
    if (!p) return;
    const scale = p.chart.timeScale();
    target.useMediaCoordinateSpace(({ context }) => {
      let prev: { x: number; ya: number; yb: number; up: boolean } | null = null;
      for (const pt of this.points) {
        const x = scale.timeToCoordinate(pt.time as UTCTimestamp);
        const ya = p.series.priceToCoordinate(pt.a);
        const yb = p.series.priceToCoordinate(pt.b);
        if (x == null || ya == null || yb == null) {
          prev = null;
          continue;
        }
        const up = pt.a >= pt.b;
        if (prev) {
          context.fillStyle = up ? ICH.cloudUp : ICH.cloudDown;
          context.beginPath();
          context.moveTo(prev.x, prev.ya);
          context.lineTo(x, ya);
          context.lineTo(x, yb);
          context.lineTo(prev.x, prev.yb);
          context.closePath();
          context.fill();
        }
        prev = { x, ya, yb, up };
      }
    });
  }
}

// ── Volume profile of the visible bars (right side, 75 rows, POC) ─────────
class ProfilePrimitive implements ISeriesPrimitive<Time> {
  bars: { high: number; low: number; volume: number }[] = [];
  /** Server profile from 1-minute bars (4h·D·W charts); null = from `bars`. */
  fixed: Profile | null = null;
  private params: SeriesAttachedParameter<Time> | null = null;
  private readonly view: IPrimitivePaneView;

  constructor() {
    const renderer: IPrimitivePaneRenderer = {
      draw: (target: CanvasRenderingTarget2D) => this.draw(target),
    };
    this.view = { zOrder: () => "bottom", renderer: () => renderer };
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

  redraw(): void {
    this.params?.requestUpdate();
  }

  private visible(): Profile | null {
    if (this.fixed) return this.fixed;
    const range = this.params?.chart.timeScale().getVisibleLogicalRange();
    if (!range) return null;
    const from = Math.max(0, Math.floor(range.from));
    const to = Math.min(this.bars.length - 1, Math.ceil(range.to));
    if (to <= from) return null;
    return volumeProfile(this.bars.slice(from, to + 1), 75);
  }

  private draw(target: CanvasRenderingTarget2D): void {
    const p = this.params;
    const profile = this.visible();
    if (!p || !profile) return;
    const peak = Math.max(...profile.rows);
    if (!(peak > 0)) return;
    target.useMediaCoordinateSpace(({ context, mediaSize }) => {
      const maxWidth = Math.min(mediaSize.width * 0.28, 170);
      const right = mediaSize.width;
      profile.rows.forEach((volume, r) => {
        const y1 = p.series.priceToCoordinate(profile.lo + r * profile.step);
        const y2 = p.series.priceToCoordinate(profile.lo + (r + 1) * profile.step);
        if (y1 == null || y2 == null || !volume) return;
        const w = (volume / peak) * maxWidth;
        context.fillStyle = r === profile.poc ? "rgba(255, 152, 0, 0.55)" : "rgba(41, 98, 255, 0.22)";
        context.fillRect(right - w, Math.min(y1, y2) + 0.5, w, Math.max(1, Math.abs(y2 - y1) - 1));
      });
      const poc = p.series.priceToCoordinate(profile.lo + (profile.poc + 0.5) * profile.step);
      if (poc != null) {
        context.strokeStyle = "rgba(255, 152, 0, 0.6)";
        context.lineWidth = 1;
        context.beginPath();
        context.moveTo(0, poc);
        context.lineTo(right, poc);
        context.stroke();
      }
    });
  }
}

interface Lower {
  volume: ISeriesApi<"Histogram">;
  volumeMa: ISeriesApi<"Line">;
  rsi: ISeriesApi<"Line">;
  rsiMa: ISeriesApi<"Line">;
  bands: IPriceLine[];
}

interface Ich {
  conversion: ISeriesApi<"Line">;
  base: ISeriesApi<"Line">;
  lagging: ISeriesApi<"Line">;
  spanA: ISeriesApi<"Line">;
  spanB: ISeriesApi<"Line">;
  cloud: CloudPrimitive;
}

export class Indicators {
  private readonly lines = new Map<string, ISeriesApi<"Line">>();
  private lower: Lower | null = null;
  private ich: Ich | null = null;
  private profile: ProfilePrimitive | null = null;
  private data: CandlestickData<Time>[] = [];
  private barSeconds = 300;
  private res = "5";
  private profileTimer = 0;
  private profileToken = 0;
  onChange: (() => void) | null = null;
  /** Server volume profile (real 1-minute bars) for [fromS, toS), display prices. */
  profileSource: ((fromS: number, toS: number) => Promise<Profile | null>) | null = null;

  constructor(
    readonly chart: IChartApi,
    readonly market: Market,
    private readonly candles: ISeriesApi<"Candlestick">,
  ) {
    for (const def of this.defs()) {
      this.lines.set(
        def.key,
        chart.addSeries(LineSeries, {
          color: def.color,
          // phones: a touch thinner (§10 item 11)
          lineWidth: (window.innerWidth < 700 ? Math.max(1, def.width - 1) : def.width) as 1 | 2 | 3 | 4,
          lineStyle: def.style,
          title: "",
          ...quiet,
          ...noScale,
        }),
      );
    }
    this.apply();
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => this.scheduleProfile());
  }

  /** 4h·D·W: one chart bar spans many minutes, so ask the server (1-minute bars). */
  private serverProfile(): boolean {
    return !!this.profile && !!this.profileSource && ["240", "D", "W"].includes(this.res);
  }

  private scheduleProfile(): void {
    if (!this.profile) return;
    if (!this.serverProfile()) {
      if (this.profile.fixed) {
        this.profile.fixed = null;
        this.profile.redraw();
      }
      return;
    }
    window.clearTimeout(this.profileTimer);
    this.profileTimer = window.setTimeout(() => void this.fetchProfile(), 350);
  }

  private async fetchProfile(): Promise<void> {
    const range = this.chart.timeScale().getVisibleLogicalRange();
    const data = this.data;
    if (!range || !data.length || !this.profileSource || !this.profile) return;
    const real = (i: number): number =>
      Number((data[Math.max(0, Math.min(data.length - 1, i))]?.customValues as { t?: number } | undefined)?.t ?? 0);
    const fromS = real(Math.floor(range.from));
    const toS = real(Math.ceil(range.to)) + this.barSeconds;
    const token = ++this.profileToken;
    let profile: Profile | null = null;
    try {
      profile = await this.profileSource(fromS, toS);
    } catch {
      profile = null; // fall back to the chart bars
    }
    if (token !== this.profileToken || !this.profile) return;
    this.profile.fixed = this.serverProfile() ? profile : null;
    this.profile.redraw();
  }

  private stocks(): boolean {
    return this.market !== "crypto";
  }

  private defs(): LineDef[] {
    return this.stocks() ? LINES : [...LINES, ...CRYPTO_LINES];
  }

  /** Bar length in seconds (for the Ichimoku slots ahead of the last bar). */
  setResolution(res: string): void {
    this.res = res;
    this.barSeconds = res === "W" ? 7 * 86_400 : res === "D" ? 86_400 : Number(res) * 60;
  }

  private override: { ich: boolean; vp: boolean; lower: boolean } | null = null;

  private settings(): { ich: boolean; vp: boolean; lower: boolean } {
    if (this.override) return this.override;
    const p = prefs();
    return { ich: p.ind.ich, vp: p.ind.vp, lower: p.ind.lower };
  }

  /** 매매 다시 보기: show the indicators as they were (null = this device's settings). */
  setOverride(ind: { ich: boolean; vp: boolean; lower: boolean } | null): void {
    this.override = ind;
    this.apply();
    this.update(this.data);
  }

  /** Create / remove optional parts to match the chips. */
  private apply(): void {
    const s = this.settings();
    if (this.stocks() && s.ich && !this.ich) this.ich = this.makeIchimoku();
    if ((!this.stocks() || !s.ich) && this.ich) this.dropIchimoku();
    if (this.stocks() && s.vp && !this.profile) {
      this.profile = new ProfilePrimitive();
      this.candles.attachPrimitive(this.profile);
    }
    if ((!this.stocks() || !s.vp) && this.profile) {
      this.candles.detachPrimitive(this.profile);
      this.profile = null;
    }
    if (s.lower && !this.lower) this.lower = this.makeLower();
    if (!s.lower && this.lower) this.dropLower();
  }

  private makeIchimoku(): Ich {
    const line = (color: string) =>
      this.chart.addSeries(LineSeries, { color, lineWidth: 1, title: "", ...quiet, ...noScale });
    const spanA = line(ICH.spanA);
    const cloud = new CloudPrimitive();
    spanA.attachPrimitive(cloud);
    return {
      conversion: line(ICH.conversion),
      base: line(ICH.base),
      lagging: line(ICH.lagging),
      spanA,
      spanB: line(ICH.spanB),
      cloud,
    };
  }

  private dropIchimoku(): void {
    const i = this.ich;
    if (!i) return;
    i.spanA.detachPrimitive(i.cloud);
    for (const s of [i.conversion, i.base, i.lagging, i.spanA, i.spanB]) this.chart.removeSeries(s);
    this.ich = null;
  }

  private makeLower(): Lower {
    const volume = this.chart.addSeries(
      HistogramSeries,
      { priceFormat: { type: "volume" }, title: "", ...quiet },
      1,
    );
    const volumeMa = this.chart.addSeries(
      LineSeries,
      { color: "#2962FF", lineWidth: 1, title: "", ...quiet },
      1,
    );
    const rsiLine = this.chart.addSeries(
      LineSeries,
      { color: "#7E57C2", lineWidth: 1, title: "", priceFormat: { type: "price", precision: 1, minMove: 0.1 }, priceLineVisible: false, crosshairMarkerVisible: false },
      2,
    );
    const rsiMa = this.chart.addSeries(LineSeries, { color: "#FDD835", lineWidth: 1, title: "", ...quiet }, 2);
    rsiLine.applyOptions({
      autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
    });
    const bands = [70, 50, 30].map((price) =>
      rsiLine.createPriceLine({
        price,
        color: css("--muted"),
        lineWidth: 1,
        lineStyle: price === 50 ? LineStyle.Dotted : LineStyle.Dashed,
        axisLabelVisible: false,
        title: "",
      }),
    );
    // Lower panes start small (the price pane is what matters); the user can
    // drag the separators (ChartView grips) and the split is kept per device.
    const saved = paneSplit();
    const panes = this.chart.panes();
    panes[0]?.setStretchFactor(saved?.[0] ?? (window.innerWidth < 760 ? 6 : 4.5));
    panes[1]?.setStretchFactor(saved?.[1] ?? 0.7);
    panes[2]?.setStretchFactor(saved?.[2] ?? 0.8);
    return { volume, volumeMa, rsi: rsiLine, rsiMa, bands };
  }

  private dropLower(): void {
    const l = this.lower;
    if (!l) return;
    for (const s of [l.rsiMa, l.rsi, l.volumeMa, l.volume]) this.chart.removeSeries(s);
    this.lower = null;
  }

  update(data: CandlestickData<Time>[]): void {
    this.data = data;
    const times = data.map((d) => d.time as number);
    const close = data.map((d) => d.close);
    const high = data.map((d) => d.high);
    const low = data.map((d) => d.low);
    const volume = data.map((d) => Number((d.customValues as { v?: number } | undefined)?.v ?? 0));
    this.times = times;
    this.vals.clear();
    for (const def of this.defs()) {
      const v = def.calc(close, volume);
      this.vals.set(def.key, v);
      this.lines.get(def.key)?.setData(lineData(times, v));
    }
    if (this.ich) {
      const ich = ichimoku(high, low);
      // Leading spans: value of bar i drawn at bar i+25 (slots after the last bar too).
      const last = times[times.length - 1] ?? 0;
      const ahead = Array.from({ length: SHIFT }, (_, k) => last + (k + 1) * this.barSeconds);
      const all = [...times, ...ahead];
      this.ich.conversion.setData(lineData(times, ich.conversion));
      this.ich.base.setData(lineData(times, ich.base));
      // Lagging span: close of bar i drawn 25 bars back.
      this.ich.lagging.setData(lineData(times, close.slice(SHIFT)));
      this.ich.spanA.setData(lineData(all, ich.spanA, SHIFT));
      this.ich.spanB.setData(lineData(all, ich.spanB, SHIFT));
      this.ich.cloud.points = [];
      for (let i = 0; i < all.length; i++) {
        const a = ich.spanA[i - SHIFT];
        const b = ich.spanB[i - SHIFT];
        if (a != null && b != null) this.ich.cloud.points.push({ time: all[i] ?? 0, a, b });
      }
    }
    if (this.profile) {
      this.profile.bars = data.map((d, i) => ({ high: d.high, low: d.low, volume: volume[i] ?? 0 }));
      this.scheduleProfile();
    }
    if (this.lower) {
      const up = rgba(css("--up"), 0.5);
      const down = rgba(css("--down"), 0.5);
      this.lower.volume.setData(
        data.map((d, i) => ({ time: d.time, value: volume[i] ?? 0, color: d.close >= d.open ? up : down })),
      );
      this.lower.volumeMa.setData(lineData(times, sma(volume, 20)));
      const r = rsi(close, 14);
      this.vals.set("rsi", r);
      this.lower.rsi.setData(lineData(times, r));
      this.lower.rsiMa.setData(lineData(times, sma(r, 14)));
    }
  }

  private times: number[] = [];
  private readonly vals = new Map<string, (number | null)[]>();

  /** 값 줄: each shown line's name, color and value at chart time t (or the last bar). */
  legend(time: number | null): { name: string; color: string; value: number | null; digits?: number }[] {
    const t = this.times;
    if (!t.length) return [];
    let i = t.length - 1;
    if (time != null) {
      let lo = 0;
      let hi = t.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if ((t[mid] ?? 0) <= time) lo = mid;
        else hi = mid - 1;
      }
      i = lo;
    }
    const out: { name: string; color: string; value: number | null; digits?: number }[] = this.defs().map((d) => ({ name: d.title, color: d.color, value: this.vals.get(d.key)?.[i] ?? null }));
    if (this.lower) out.push({ name: "RSI 14", color: "#7E57C2", value: this.vals.get("rsi")?.[i] ?? null, digits: 1 });
    return out;
  }

  /** Chips that fold the heavier parts (phone screens are small). */
  chips(): HTMLElement {
    const s = this.settings();
    const flip = (key: "ich" | "vp" | "lower", on: boolean) => {
      savePrefs({ ind: { ...prefs().ind, [key]: on } });
      this.apply();
      this.update(this.data);
      this.onChange?.();
    };
    return h(
      "div",
      { class: "row wrap chips" },
      h("span", { class: "chipnote" }, this.stocks() ? "EMA·SMA 50/200 · VWMA 100" : "EMA·SMA 50/200 · SMA 400 · VWMA 100"),
      this.stocks() ? toggle("일목", s.ich, (v) => flip("ich", v)) : null,
      this.stocks() ? toggle("거래량 프로필", s.vp, (v) => flip("vp", v)) : null,
      toggle("거래량·RSI", s.lower, (v) => flip("lower", v)),
    );
  }
}
