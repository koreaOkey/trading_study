// Order lines on the chart and what dragging one means (docs/mobile-replay.md §2.1).

import type { PriceSpace } from "./ticks";
import type { LiveState } from "./types";

export type LineKind = "buy" | "sell" | "stop" | "pos";
export type Outcome = "move" | "fill" | "nohold";

export interface Line {
  id: string; // order id ("E1", "T1", "L4"), "stop", or a plan draft key
  kind: LineKind;
  price: number; // display space
  fraction: number; // of the plan size (1 = 100%)
  exit: boolean; // closes a position (target / opposite-side limit)
  removable: boolean;
  plan?: boolean; // plan-phase draft line (move only, no fills)
  trigger?: boolean; // 조건부: buy fills when the price rises to it (sell: falls)
  title?: string; // 포지션선 text (평가 R)
  n?: number; // plan line number (진입 1, 목표 2)
  quick?: boolean; // 빠른 주문선: rides just below (buy) / above (sell) the current price
}

export function pct(fraction: number): string {
  return `${Math.round(fraction * 100)}%`;
}

export function lineLabel(line: Line, space: PriceSpace, holding: number): string {
  const price = space.fmt(line.price);
  if (line.plan) {
    // Plan lines read differently from live orders: nothing fills until locked.
    if (line.kind === "stop") return `계획 손절 · ${price}`;
    const role = line.exit ? "목표" : "진입";
    return `계획 ${role} ${line.n ?? 1} · ${pct(line.fraction)} · ${price}`;
  }
  if (line.quick) return `빠른 ${line.kind === "buy" ? "매수" : "매도"} ${pct(line.fraction)}`;
  if (line.kind === "pos") return line.title ?? `포지션 · ${price}`;
  if (line.kind === "stop") return `손절(SL) · ${price}`;
  // OKX: "지정가 · 매수 · 50% · 304,500 ×"
  const name = line.kind === "buy" ? "매수" : "매도";
  const type = line.trigger
    ? "조건부"
    : line.id.startsWith("E")
      ? "계획"
      : line.id.startsWith("T")
        ? "목표"
        : line.exit
          ? "청산"
          : "지정가";
  const none = line.exit && holding <= 0 ? " (보유 없음)" : "";
  return `${type} · ${name} ${pct(line.fraction)} · ${price}${none}`;
}

/** Lines for the trading phase from the server's live state. */
export function linesFromLive(live: LiveState, space: PriceSpace): Line[] {
  const lines: Line[] = live.pending.map((order) => ({
    id: order.order_id,
    kind: order.units > 0 ? "buy" : "sell",
    price: space.disp(order.price),
    fraction: Math.abs(order.units),
    exit: order.kind === "target",
    removable: true,
    trigger: order.trigger === true,
  }));
  if (live.stop != null) {
    lines.push({
      id: "stop",
      kind: "stop",
      price: space.disp(live.stop),
      fraction: 1,
      exit: true,
      removable: false,
    });
  }
  return lines;
}

/**
 * Dropping a line at `price` (display) with the market at `current`:
 * a buy line at/above the price (sell line at/below) fills now — unless it
 * is an exit with nothing held, which snaps back.
 */
export function dropOutcome(
  line: Line,
  price: number,
  current: number,
  holding: number,
): Outcome {
  if (line.kind === "stop" || line.kind === "pos" || line.plan) return "move";
  // a limit fills when dropped through the price; a 조건부 when dropped back across it
  const through = (line.kind === "buy") !== (line.trigger === true);
  const crossing = through ? price >= current : price <= current;
  if (!crossing) return "move";
  if (line.exit && holding <= 0) return "nohold";
  return "fill";
}

/** The stop cannot cross the current price (it would trigger at once). */
export function clampStop(
  price: number,
  current: number,
  long: boolean,
  tick: number,
): number {
  return long ? Math.min(price, current - tick) : Math.max(price, current + tick);
}

export interface DragText {
  outcome: Outcome;
  price: number;
  text: string;
}

export function describeDrag(
  line: Line,
  raw: number,
  opts: {
    space: PriceSpace;
    current: number;
    holding: number;
    long: boolean;
    origin: number;
    riskBase: number | null;
    /** The bar the cursor sits on (already finished), display prices. */
    bar?: { high: number; low: number } | null;
  },
): DragText {
  const { space, current, holding, long } = opts;
  let price = space.round(raw);
  if (line.kind === "stop") {
    if (!line.plan) price = space.round(clampStop(price, current, long, space.tick(current)));
    const base = opts.riskBase;
    const widened = long ? price < opts.origin : price > opts.origin;
    const change = price === opts.origin ? "" : widened ? " (넓힘)" : " (좁힘)";
    const risk = base == null ? "" : ` · 1R ${space.fmt(Math.abs(base - price))}`;
    return { outcome: "move", price, text: `손절 ${space.fmt(price)}${risk}${change}` };
  }
  const outcome = dropOutcome(line, price, current, holding);
  const name = line.kind === "buy" ? "매수" : "매도";
  if (outcome === "fill") {
    const size = line.exit ? Math.min(line.fraction, holding) : line.fraction;
    return { outcome, price, text: `놓으면 지금 ${name} ${space.fmt(current)} · ${pct(size)}` };
  }
  if (outcome === "nohold") {
    return { outcome, price, text: `보유가 없어 ${name}할 게 없습니다` };
  }
  const where = `${space.fmt(price)} · ${space.distance(price, current)}`;
  if (line.plan) {
    const role = line.exit ? "목표" : "진입";
    if (line.exit) return { outcome, price, text: `계획 ${role} ${where} · 잠근 뒤 닿으면 체결` };
    // Entry: a buy at/above the price (sell at/below) fills at the next open once locked.
    const now = line.kind === "buy" ? price >= current : price <= current;
    return {
      outcome,
      price,
      text: now
        ? `계획 ${role} ${where} · 잠그면 시가에 바로 체결`
        : `계획 ${role} ${where} · 잠근 뒤 다음 봉이 닿으면 체결`,
    };
  }
  // A limit inside the bar that just finished does not fill on that bar: buying
  // its low after the fact would be hindsight. It waits for the next bar.
  if (line.trigger) {
    const how = line.kind === "buy" ? "올라와 닿으면 매수" : "내려와 닿으면 매도";
    return { outcome, price, text: `조건부 ${name} ${where} · ${how}` };
  }
  const bar = opts.bar;
  const inBar =
    bar != null && (line.kind === "buy" ? price >= bar.low : price <= bar.high);
  if (inBar) {
    const fix = line.kind === "buy" ? "지금 사려면 현재가 위로" : "지금 팔려면 현재가 아래로";
    return {
      outcome,
      price,
      text: `지정가 ${name} ${space.fmt(price)} · 이 봉은 이미 끝난 봉 · 다음 봉이 닿으면 체결, ${fix}`,
    };
  }
  return { outcome, price, text: `지정가 ${name} ${where}` };
}

export const QUICK_BUY = "QB";
export const QUICK_SELL = "QS";
const MAX_HOLD = 2; // 최대 보유 200% (engine MAX_POSITION_UNITS)

export interface QuickContext {
  space: PriceSpace;
  current: number; // display
  held: number; // signed position units (+ long)
  planSign: 1 | -1 | 0; // long / short / watch
  fraction: number; // 주문표 slider value (of the plan size)
  firstBar: boolean; // a bar was revealed since the lock (market fills allowed)
  bar?: { high: number; low: number } | null;
}

export interface QuickDrop extends DragText {
  /** What to send: place_limit (the server turns one through the price into a buy/sell now). */
  body: { kind: "place_limit"; side: "buy" | "sell"; fraction: number; price: number } | null;
  now: boolean; // fills at once (지금 봉 종가)
  size: number; // what actually fills / rests, of the plan size
}

/**
 * 빠른 주문선 dropped at `raw` (display). OKX-style: drag the buy line up through
 * the price = buy now; leave it below = a limit there. The sell line the other way.
 * Sizes follow the engine: the same direction adds up to 200%, the other way only
 * closes what is held (a market sell while flat opens a short, as the 주문표 does;
 * an opposite limit while flat would never fill, so it is refused).
 */
export function quickDrop(side: "buy" | "sell", raw: number, ctx: QuickContext): QuickDrop {
  const { space, current, held } = ctx;
  const price = space.round(raw);
  const buy = side === "buy";
  const name = buy ? "매수" : "매도";
  const f = Math.round(Math.max(0, ctx.fraction) * 1000) / 1000;
  const send = { kind: "place_limit" as const, side, fraction: f, price: space.real(price) };
  const no = (text: string): QuickDrop => ({ outcome: "nohold", price, text, body: null, now: false, size: 0 });
  if (f <= 0) return no("비중이 0%입니다 · 주문표 슬라이더에서 고르세요");
  const crossing = buy ? price >= current : price <= current;
  const now = crossing && ctx.firstBar;
  const sign = buy ? 1 : -1;
  // limits: the direction of the position (or of the plan when flat) adds, the other way exits
  const base = held !== 0 ? Math.sign(held) : ctx.planSign;
  const closing = now ? held !== 0 && Math.sign(held) !== sign : base !== 0 && base !== sign;
  if (closing && held === 0) {
    const plan = ctx.planSign > 0 ? "롱" : "숏";
    const fix = buy ? "지금 사려면 현재가 위로" : "지금 팔려면(숏) 현재가 아래로";
    return no(`${plan} 계획 · 보유가 없어 이 ${name} 지정가는 체결되지 않습니다 · ${fix}`);
  }
  const room = closing ? Math.abs(held) : MAX_HOLD - (Math.sign(held) === sign ? Math.abs(held) : 0);
  const size = Math.min(f, room);
  if (size <= 1e-9) return no(`최대 보유 200%라 더 ${name}할 수 없습니다`);
  const tag = closing ? " (청산)" : held === 0 && ctx.planSign !== 0 && ctx.planSign !== sign ? " (계획 반대 진입)" : "";
  if (now) {
    return { outcome: "fill", price, text: `놓으면 지금 ${name} ${space.fmt(current)} · ${pct(size)}${tag}`, body: send, now: true, size };
  }
  const where = `${space.fmt(price)} · ${space.distance(price, current)}`;
  if (!ctx.firstBar) {
    return { outcome: "move", price, text: `놓으면 지정가 ${name} ${pct(size)} ${where}${tag} · 첫 봉 시가가 넘으면 시가에 체결`, body: send, now: false, size };
  }
  const bar = ctx.bar;
  const inBar = bar != null && (buy ? price >= bar.low : price <= bar.high);
  const wait = inBar ? ` · 끝난 봉 안이라 다음 봉이 닿으면 체결, 지금 ${buy ? "사려면 현재가 위로" : "팔려면 현재가 아래로"}` : "";
  return { outcome: "move", price, text: `놓으면 지정가 ${name} ${pct(size)} ${where}${tag}${wait}`, body: send, now: false, size };
}
