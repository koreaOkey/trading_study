// Plan draft before locking: lines on the chart, checks, the lock payload.

import type { Line } from "./orders";
import type { PriceSpace } from "./ticks";

export interface Draft {
  trend: string | null;
  today: string | null;
  side: "long" | "short";
  entries: number[]; // display prices
  stop: number | null;
  noStop: boolean;
  targets: number[];
  decision: string;
  exit: string; // "h:10" (fixed days) or "r:ma20" (trend exit)
}

export const MAX_ENTRIES = 3;
export const MAX_TARGETS = 2;

/** Equal split that sums to exactly 100 (3 → 34·33·33). */
export function weights(n: number): number[] {
  if (n <= 0) return [];
  const base = Math.floor(100 / n);
  return Array.from({ length: n }, (_, i) => base + (i < 100 - base * n ? 1 : 0));
}

export function draftLines(draft: Draft): Line[] {
  const long = draft.side === "long";
  const ew = weights(draft.entries.length);
  const tw = weights(draft.targets.length);
  const lines: Line[] = draft.entries.map((price, i) => ({
    id: `pe${i}`,
    kind: long ? "buy" : "sell",
    price,
    fraction: (ew[i] ?? 0) / 100,
    exit: false,
    removable: draft.entries.length > 1,
    plan: true,
    n: i + 1,
  }));
  draft.targets.forEach((price, i) =>
    lines.push({
      id: `pt${i}`,
      kind: long ? "sell" : "buy",
      price,
      fraction: (tw[i] ?? 0) / 100,
      exit: true,
      removable: true,
      plan: true,
      n: i + 1,
    }),
  );
  if (draft.stop != null && !draft.noStop) {
    lines.push({
      id: "ps",
      kind: "stop",
      price: draft.stop,
      fraction: 1,
      exit: true,
      removable: false,
      plan: true,
    });
  }
  return lines;
}

/** Move a draft line (id from draftLines) to a new display price. */
export function moveDraft(draft: Draft, id: string, price: number): Draft {
  if (id === "ps") return { ...draft, stop: price };
  const index = Number(id.slice(2));
  if (id.startsWith("pe")) {
    const entries = [...draft.entries];
    entries[index] = price;
    return { ...draft, entries };
  }
  const targets = [...draft.targets];
  targets[index] = price;
  return { ...draft, targets };
}

export function removeDraft(draft: Draft, id: string): Draft {
  const index = Number(id.slice(2));
  if (id.startsWith("pe") && draft.entries.length > 1) {
    return { ...draft, entries: draft.entries.filter((_, i) => i !== index) };
  }
  if (id.startsWith("pt")) {
    return { ...draft, targets: draft.targets.filter((_, i) => i !== index) };
  }
  return draft;
}

/** Long ↔ short: mirror the stop and targets around the first entry. */
export function flipSide(draft: Draft, space: PriceSpace): Draft {
  const pivot = draft.entries[0];
  const side = draft.side === "long" ? "short" : "long";
  if (pivot == null) return { ...draft, side };
  const mirror = (p: number): number => space.round(2 * pivot - p);
  return {
    ...draft,
    side,
    stop: draft.stop == null ? null : mirror(draft.stop),
    targets: draft.targets.map(mirror),
  };
}

/** What is still missing or wrong (null = ready to lock). */
export function draftProblem(draft: Draft): string | null {
  if (!draft.trend) return "큰 흐름을 고르세요.";
  if (!draft.today) return "이번 판 방향을 고르세요.";
  if (!draft.entries.length) return "진입가를 정하세요.";
  const sign = draft.side === "long" ? 1 : -1;
  if (!draft.noStop) {
    if (draft.stop == null) return "손절가를 정하세요.";
    const stop = draft.stop;
    if (draft.entries.some((p) => (p - stop) * sign <= 0)) {
      return "손절은 모든 진입가보다 손실 쪽에 있어야 합니다.";
    }
  }
  const worst = sign > 0 ? Math.max(...draft.entries) : Math.min(...draft.entries);
  if (draft.targets.some((p) => (p - worst) * sign <= 0)) {
    return "목표가는 모든 진입가보다 이익 쪽에 있어야 합니다.";
  }
  return null;
}

export function draftPayload(
  draft: Draft,
  space: PriceSpace,
  trendCapDays: number | null,
): Record<string, unknown> {
  const ew = weights(draft.entries.length);
  const tw = weights(draft.targets.length);
  const [kind, value] = draft.exit.split(":");
  const trendExit = kind === "r";
  return {
    trend: draft.trend,
    today: draft.today,
    side: draft.side,
    entries: draft.entries.map((p, i) => ({ price: space.real(p), weight: ew[i] })),
    stop: draft.noStop || draft.stop == null ? null : space.real(draft.stop),
    no_stop: draft.noStop,
    targets: draft.targets.map((p, i) => ({ price: space.real(p), weight: tw[i] })),
    decision_resolution: draft.decision,
    horizon_days: trendExit ? (trendCapDays ?? 90) : Number(value),
    exit_rule: trendExit ? value : "fixed",
  };
}
