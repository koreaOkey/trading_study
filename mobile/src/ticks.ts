// Tick sizes, the price mask (display space) and exchange-local chart time.

import type { Market } from "./types";

/** KRX tick table after the 2023-01-25 revision (KOSPI·KOSDAQ the same). */
export function krTick(price: number): number {
  if (price < 2_000) return 1;
  if (price < 5_000) return 5;
  if (price < 20_000) return 10;
  if (price < 50_000) return 50;
  if (price < 200_000) return 100;
  if (price < 500_000) return 500;
  return 1_000;
}

export function decimalsOf(tick: number): number {
  if (tick >= 1) return 0;
  return Math.min(8, Math.ceil(-Math.log10(tick) - 1e-9));
}

export function roundTo(price: number, tick: number): number {
  return Number((Math.round(price / tick) * tick).toFixed(decimalsOf(tick)));
}

/**
 * Prices the user sees. With the mask on, display = real × k where the
 * reference price (server `ref_price`) shows as 100; orders go back as real
 * prices (display / k), so the server never sees display prices.
 */
export class PriceSpace {
  readonly k: number;

  constructor(
    readonly market: Market,
    readonly masked: boolean,
    refPrice: number | null,
  ) {
    this.k = masked && refPrice ? 100 / refPrice : 1;
  }

  disp(real: number): number {
    return real * this.k;
  }

  real(display: number): number {
    return display / this.k;
  }

  /** Tick in display space. */
  tick(display: number): number {
    if (this.masked) return 0.01;
    if (this.market === "kr") return krTick(display);
    if (this.market === "us") return display < 1 ? 0.0001 : 0.01;
    return 0.01; // Binance spot BTC·ETH·SOL/USDT
  }

  round(display: number): number {
    return roundTo(display, this.tick(display));
  }

  precision(sample: number): number {
    return decimalsOf(this.tick(sample));
  }

  fmt(display: number | null | undefined): string {
    if (display == null || !Number.isFinite(display)) return "—";
    const digits = this.precision(display);
    return display.toLocaleString("en-US", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  /** "12원 아래 · 0.8%" style distance from the current price. */
  distance(display: number, current: number): string {
    const diff = display - current;
    const pct = current ? (Math.abs(diff) / current) * 100 : 0;
    const unit = this.market === "kr" && !this.masked ? "원" : "";
    const where = diff >= 0 ? "위" : "아래";
    return `현재가보다 ${this.fmt(Math.abs(diff))}${unit} ${where} · ${pct.toFixed(2)}%`;
  }
}

const offsetCache = new Map<string, number>();

/** Seconds to add to UTC to get wall-clock time in `tz` at `utcS`. */
export function tzOffset(tz: string, utcS: number): number {
  if (tz === "UTC") return 0;
  const hour = Math.floor(utcS / 3600);
  const key = `${tz}:${hour}`;
  const hit = offsetCache.get(key);
  if (hit !== undefined) return hit;
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: tz,
    hourCycle: "h23",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).formatToParts(new Date(hour * 3600 * 1000));
  const get = (type: string): number =>
    Number(parts.find((p) => p.type === type)?.value ?? 0);
  const wall = Date.UTC(
    get("year"),
    get("month") - 1,
    get("day"),
    get("hour"),
    get("minute"),
    get("second"),
  );
  const offset = Math.round((wall - hour * 3600 * 1000) / 1000);
  offsetCache.set(key, offset);
  return offset;
}

export function isDaily(res: string): boolean {
  return res === "D" || res === "W";
}

/** Chart x value: exchange wall-clock seconds (daily/weekly bars: as stamped). */
export function chartTime(res: string, utcS: number, tz: string): number {
  return isDaily(res) ? utcS : utcS + tzOffset(tz, utcS);
}

/** YYYY-MM-DD of a wall-clock (already shifted) timestamp. */
export function wallDate(wallS: number): string {
  return new Date(wallS * 1000).toISOString().slice(0, 10);
}

export function wallHM(wallS: number): string {
  return new Date(wallS * 1000).toISOString().slice(11, 16);
}

/** Trading-day labels relative to D0 ("D-3", "D0", "D2") for the date mask. */
export class DayIndex {
  private readonly days: string[];
  private readonly zero: number;

  constructor(dates: Iterable<string>, d0: string) {
    this.days = [...new Set(dates)].sort();
    this.zero = this.days.filter((d) => d < d0).length;
  }

  label(date: string, prefix = "D"): string {
    let i = this.days.indexOf(date);
    if (i < 0) i = this.days.filter((d) => d < date).length;
    const n = i - this.zero;
    return `${prefix}${n > 0 ? "+" : ""}${n}`;
  }
}

const WEEKDAYS = ["일", "월", "화", "수", "목", "금", "토"];

export function dateLabel(date: string): string {
  const day = new Date(`${date}T00:00:00Z`).getUTCDay();
  return `${date} (${WEEKDAYS[day]})`;
}
