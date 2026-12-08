// Indicator math (TradingView built-ins), on the bars the phone has — up to the cursor.
// docs/mobile-replay.md §6.3: SMA/VWMA plain, EMA α = 2/(n+1) seeded with the
// SMA, RSI = Wilder RMA (seeded with the SMA), Ichimoku = (highest+lowest)/2.

export type Series = (number | null)[];

export function sma(values: Series, n: number): Series {
  const out: Series = new Array(values.length).fill(null);
  let sum = 0;
  let count = 0; // non-null values in the window
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (v != null) {
      sum += v;
      count++;
    }
    if (i >= n) {
      const old = values[i - n];
      if (old != null) {
        sum -= old;
        count--;
      }
    }
    if (i >= n - 1 && count === n) out[i] = sum / n;
  }
  return out;
}

/** ta.ema: na until n values, the first value is their SMA. */
export function ema(values: Series, n: number): Series {
  const out: Series = new Array(values.length).fill(null);
  const alpha = 2 / (n + 1);
  let prev: number | null = null;
  let seed = 0;
  let seen = 0;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (v == null) continue;
    if (prev == null) {
      seed += v;
      seen++;
      if (seen === n) {
        prev = seed / n;
        out[i] = prev;
      }
      continue;
    }
    prev = alpha * v + (1 - alpha) * prev;
    out[i] = prev;
  }
  return out;
}

/** ta.rma (Wilder): α = 1/n, seeded with the SMA of the first n values. */
export function rma(values: Series, n: number): Series {
  const out: Series = new Array(values.length).fill(null);
  let prev: number | null = null;
  let seed = 0;
  let seen = 0;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (v == null) continue;
    if (prev == null) {
      seed += v;
      seen++;
      if (seen === n) {
        prev = seed / n;
        out[i] = prev;
      }
      continue;
    }
    prev = (v + (n - 1) * prev) / n;
    out[i] = prev;
  }
  return out;
}

export function vwma(close: number[], volume: number[], n: number): Series {
  const pv = sma(
    close.map((c, i) => c * (volume[i] ?? 0)),
    n,
  );
  const v = sma(volume, n);
  return pv.map((x, i) => {
    const d = v[i];
    return x == null || d == null || d === 0 ? null : x / d;
  });
}

export function rsi(close: number[], n: number): Series {
  const up: Series = [null];
  const down: Series = [null];
  for (let i = 1; i < close.length; i++) {
    const change = (close[i] ?? 0) - (close[i - 1] ?? 0);
    up.push(Math.max(change, 0));
    down.push(Math.max(-change, 0));
  }
  const ru = rma(up, n);
  const rd = rma(down, n);
  return ru.map((u, i) => {
    const d = rd[i];
    if (u == null || d == null) return null;
    if (d === 0) return 100;
    if (u === 0) return 0;
    return 100 - 100 / (1 + u / d);
  });
}

/** (highest high + lowest low) / 2 over n bars. */
export function donchian(high: number[], low: number[], n: number): Series {
  const out: Series = new Array(high.length).fill(null);
  for (let i = n - 1; i < high.length; i++) {
    let hi = -Infinity;
    let lo = Infinity;
    for (let j = i - n + 1; j <= i; j++) {
      hi = Math.max(hi, high[j] ?? -Infinity);
      lo = Math.min(lo, low[j] ?? Infinity);
    }
    out[i] = (hi + lo) / 2;
  }
  return out;
}

export interface Ichimoku {
  conversion: Series;
  base: Series;
  spanA: Series; // unshifted (value at i is drawn 25 bars later)
  spanB: Series;
}

export function ichimoku(
  high: number[],
  low: number[],
  conv = 9,
  base = 26,
  spanB = 52,
): Ichimoku {
  const c = donchian(high, low, conv);
  const b = donchian(high, low, base);
  return {
    conversion: c,
    base: b,
    spanA: c.map((x, i) => {
      const y = b[i];
      return x == null || y == null ? null : (x + y) / 2;
    }),
    spanB: donchian(high, low, spanB),
  };
}

export interface Profile {
  lo: number;
  step: number;
  rows: number[]; // volume per price row, bottom → top
  poc: number; // index of the largest row
}

/**
 * Volume profile of the given bars: each bar's volume is spread evenly over
 * the rows its high–low range covers (TradingView's visible-range profile
 * uses lower-timeframe bars; this is the same idea on the bars at hand).
 */
export function volumeProfile(
  bars: { high: number; low: number; volume: number }[],
  rowCount = 75,
): Profile | null {
  if (!bars.length) return null;
  let lo = Infinity;
  let hi = -Infinity;
  for (const b of bars) {
    lo = Math.min(lo, b.low);
    hi = Math.max(hi, b.high);
  }
  if (!(hi > lo)) return null;
  const step = (hi - lo) / rowCount;
  const rows = new Array<number>(rowCount).fill(0);
  for (const b of bars) {
    if (!(b.volume > 0)) continue;
    const first = Math.min(rowCount - 1, Math.floor((b.low - lo) / step));
    const last = Math.min(rowCount - 1, Math.floor((b.high - lo) / step));
    const share = b.volume / (last - first + 1);
    for (let r = first; r <= last; r++) rows[r] = (rows[r] ?? 0) + share;
  }
  let poc = 0;
  for (let r = 1; r < rowCount; r++) if ((rows[r] ?? 0) > (rows[poc] ?? 0)) poc = r;
  return { lo, step, rows, poc };
}
