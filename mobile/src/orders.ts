// Order lines on the chart and what dragging one means (docs/mobile-replay.md §2.1).

import type { PriceSpace } from "./ticks";
import type { LiveState } from "./types";

export type LineKind = "buy" | "sell" | "stop";
export type Outcome = "move" | "fill" | "nohold";

export interface Line {
  id: string; // order id ("E1", "T1", "L4"), "stop", or a plan draft key
  kind: LineKind;
  price: number; // display space
  fraction: number; // of the plan size (1 = 100%)
  exit: boolean; // closes a position (target / opposite-side limit)
  removable: boolean;
  plan?: boolean; // plan-phase draft line (move only, no fills)
}

export function pct(fraction: number): string {
  return `${Math.round(fraction * 100)}%`;
}

export function lineLabel(line: Line, space: PriceSpace, holding: number): string {
  const price = space.fmt(line.price);
  if (line.kind === "stop") return `손절 · ${price}`;
  const name = line.kind === "buy" ? "매수" : "매도";
  const role = line.plan ? (line.exit ? "목표 " : "진입 ") : "";
  const none = !line.plan && line.exit && holding <= 0 ? " (보유 없음)" : "";
  return `${role}${name} ${pct(line.fraction)} · ${price}${none}`;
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
  if (line.kind === "stop" || line.plan) return "move";
  const crossing = line.kind === "buy" ? price >= current : price <= current;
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
  const kind = line.plan ? (line.exit ? "목표" : "진입") : "지정가";
  return {
    outcome,
    price,
    text: `${kind} ${name} ${space.fmt(price)} · ${space.distance(price, current)}`,
  };
}
