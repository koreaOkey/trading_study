// 화면 기록 (docs/mobile-replay.md §9.12): what the phone showed at each action,
// sent to /sessions/{id}/views with a small JPEG thumbnail. Until the backend has
// the route, records wait on this device (localStorage) and go up later.

import type { IChartApi } from "lightweight-charts";

import { ApiError, api } from "./api";
import type { Drawing } from "./drawings";
import type { Line } from "./orders";

export type ViewKind =
  | "plan_lock"
  | "res"
  | "place_limit"
  | "place_trigger"
  | "move_order"
  | "cancel"
  | "buy"
  | "sell"
  | "move_stop"
  | "draw_add"
  | "draw_edit"
  | "draw_delete"
  | "draw_clear"
  | "auto_start"
  | "auto_stop"
  | "fill"
  | "undo"
  | "finish";

export const VIEW_LABEL: Record<string, string> = {
  plan_lock: "계획 잠금",
  res: "봉 단위",
  place_limit: "지정가 걸기",
  place_trigger: "조건부 걸기",
  move_order: "주문 옮김",
  cancel: "주문 취소",
  buy: "매수",
  sell: "매도",
  move_stop: "손절 이동",
  draw_add: "그림 추가",
  draw_edit: "그림 고침",
  draw_delete: "그림 지움",
  draw_clear: "그림 전부 지움",
  auto_start: "빨리 감기 시작",
  auto_stop: "빨리 감기 멈춤",
  fill: "체결",
  undo: "되돌림",
  finish: "판 끝내기",
};

/** One screen state (what is needed to put the chart back exactly). */
export interface ViewSnap {
  kind: ViewKind;
  label: string;
  cursor_s: number | null;
  res: string;
  at_client_ms: number;
  range: { from: number; to: number } | null; // visible time range (chart time)
  price: { auto: boolean; lo: number | null; hi: number | null };
  ind: { ich: boolean; vp: boolean; lower: boolean };
  panes: number[];
  drawings: Drawing[];
  lines: Line[]; // display prices
  fills: number; // fills so far
  position: number;
  thumb?: string | null; // data:image/jpeg;base64,…
}

/** A timeline row: a recorded view, or one rebuilt from intents/fills. */
export interface ViewItem extends Partial<Omit<ViewSnap, "kind" | "thumb">> {
  seq: number;
  kind: string;
  label: string;
  cursor_s: number | null;
  res: string;
  thumb?: boolean | string | null;
  rebuilt?: boolean; // no screen record: from the server's intents/fills
  note?: string; // the order's memo (rebuilt from intents)
  fillTime?: number; // rebuilt fill: its real time
}

const MAX_QUEUE = 80;

export function thumbnail(chart: IChartApi, edge = 480): string | null {
  try {
    const shot = chart.takeScreenshot();
    const k = Math.min(1, edge / Math.max(shot.width, shot.height));
    const c = document.createElement("canvas");
    c.width = Math.max(1, Math.round(shot.width * k));
    c.height = Math.max(1, Math.round(shot.height * k));
    c.getContext("2d")?.drawImage(shot, 0, 0, c.width, c.height);
    return c.toDataURL("image/jpeg", 0.62);
  } catch {
    return null;
  }
}

export class ViewRecorder {
  private chain: Promise<void> = Promise.resolve();
  private serverOk = true;

  constructor(private readonly sid: string) {}

  private key(): string {
    return `trfj.views.${this.sid}`;
  }

  private queued(): ViewSnap[] {
    try {
      return JSON.parse(localStorage.getItem(this.key()) ?? "[]") as ViewSnap[];
    } catch {
      return [];
    }
  }

  private keep(list: ViewSnap[]): void {
    const trimmed = list.slice(-MAX_QUEUE);
    try {
      localStorage.setItem(this.key(), JSON.stringify(trimmed));
    } catch {
      // storage full: keep the records, drop the pictures
      try {
        localStorage.setItem(this.key(), JSON.stringify(trimmed.map((v) => ({ ...v, thumb: null }))));
      } catch {
        // give up on this one
      }
    }
  }

  /** Waiting on this device (backend without the route yet). */
  get pending(): number {
    return this.queued().length;
  }

  add(snap: ViewSnap): void {
    this.chain = this.chain.then(() => this.send(snap)).catch(() => undefined);
  }

  /** Send what waited on this device (call on open). */
  flush(): void {
    this.chain = this.chain.then(async () => void (await this.drain())).catch(() => undefined);
  }

  private async post(snap: ViewSnap): Promise<boolean> {
    try {
      await api("POST", `/sessions/${this.sid}/views`, snap);
      return true;
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 405)) this.serverOk = false;
      // The server will never take this one (bad record, too many): drop it, don't block the queue.
      if (error instanceof ApiError && (error.status === 422 || error.status === 409 || error.status === 413)) return true;
      return false;
    }
  }

  private async drain(): Promise<boolean> {
    const list = this.queued();
    while (list.length) {
      if (!(await this.post(list[0]!))) {
        this.keep(list);
        return false;
      }
      list.shift();
    }
    localStorage.removeItem(this.key());
    this.serverOk = true;
    return true;
  }

  private async send(snap: ViewSnap): Promise<void> {
    if (this.queued().length && !(await this.drain())) {
      this.keep([...this.queued(), snap]);
      return;
    }
    if (!(await this.post(snap))) this.keep([...this.queued(), snap]);
  }

  get onServer(): boolean {
    return this.serverOk;
  }

  /** Records still on this device (shown in review before the restart). */
  local(): ViewSnap[] {
    return this.queued();
  }
}

interface RebuildIntent {
  seq: number;
  kind: string;
  price?: number | null;
  stop?: number | null;
  fraction?: number | null;
  side?: string | null;
  note?: string;
  replay_time_s: number;
}

interface RebuildFill {
  time_s: number;
  price: number;
  units: number;
  source: string;
}

/**
 * No screen record (sessions played before 화면 기록): rebuild a timeline from
 * the plan lock, the server's intents and the fills; resolution = decision bar.
 */
export function rebuildTimeline(
  planCursor: number | null,
  decisionRes: string,
  intents: RebuildIntent[],
  fills: RebuildFill[],
  fmt: (realPrice: number) => string,
  barSeconds = 60,
): ViewItem[] {
  const out: ViewItem[] = [];
  if (planCursor != null) out.push({ seq: 0, kind: "plan_lock", label: "계획 잠금", cursor_s: planCursor, res: decisionRes, rebuilt: true });
  for (const it of intents) {
    const price = it.price ?? it.stop ?? null;
    const what =
      it.kind === "buy" || it.kind === "sell"
        ? `${VIEW_LABEL[it.kind]} ${Math.round((it.fraction ?? 1) * 100)}%`
        : it.kind === "place_limit"
          ? `${it.side === "sell" ? "매도" : "매수"} 지정가 걸기`
          : VIEW_LABEL[it.kind] ?? it.kind;
    out.push({
      seq: 0,
      kind: it.kind,
      label: `${what}${price != null ? ` ${fmt(price)}` : ""}${it.note ? ` · ${it.note}` : ""}`,
      cursor_s: it.replay_time_s,
      res: decisionRes,
      rebuilt: true,
      note: it.note || undefined,
    });
  }
  for (const f of fills) {
    out.push({
      seq: 0,
      kind: "fill",
      label: `체결 ${f.units > 0 ? "매수" : "매도"} ${fmt(f.price)} · ${Math.round(Math.abs(f.units) * 100)}%`,
      cursor_s: f.time_s + barSeconds, // the fill bar is out once it closed
      res: decisionRes,
      rebuilt: true,
      fillTime: f.time_s,
    });
  }
  out.sort((a, b) => (a.cursor_s ?? 0) - (b.cursor_s ?? 0));
  return out.map((v, i) => ({ ...v, seq: i }));
}
