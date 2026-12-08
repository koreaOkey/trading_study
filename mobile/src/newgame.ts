// 새 판 시작 (§10 item 13): 진행 중인 판이 있으면 이어 하기/끝내기를 묻고, 7일 넘은 진행 중 판은 숨긴다.

import { api } from "./api";
import { choose } from "./dom";
import type { ServerView, SessionSummary } from "./types";

export const STALE_DAYS = 7;
const PHASE = { issued: "계획 전", trading: "매매 중", finished: "끝" } as const;
const MARKET = { kr: "국장", us: "미장", crypto: "코인" } as const;

export function fresh(rows: SessionSummary[], now = Date.now()): { shown: SessionSummary[]; hidden: number } {
  const cut = now - STALE_DAYS * 86_400_000;
  const shown = rows.filter((r) => Date.parse(r.created_at_utc) >= cut);
  return { shown, hidden: rows.length - shown.length };
}

export interface NewBody {
  market: string;
  style: string;
  mode: string;
  setup: string;
  options: { mask_symbol: boolean; mask_date: boolean; mask_price: boolean | null };
}

/** Ask about an open session first; then create. Returns the new session id (null = not started). */
export async function startNew(body: NewBody, skip?: string): Promise<string | null> {
  const rows = await api<SessionSummary[]>("GET", "/sessions?active=true&limit=30");
  const open = fresh(rows.filter((r) => r.session_id !== skip)).shown;
  const last = open[0];
  if (last) {
    const what = `${last.style === "scalp" ? "단타" : "스윙"} · ${MARKET[last.market]} · ${PHASE[last.phase]}`;
    const opts: [string, string, string?][] = [["resume", "이어 하기", "pri"]];
    if (last.phase === "trading") opts.push(["finish", "끝내고 새 판"]);
    opts.push(["new", "그냥 새 판"]);
    const pick = await choose(
      "진행 중인 판이 있습니다",
      `${what}${open.length > 1 ? ` (외 ${open.length - 1}판)` : ""}. 끝내면 남은 기간은 걸린 주문대로 서버가 진행해 채점합니다.`,
      opts,
    );
    if (pick == null) return null;
    if (pick === "resume") return last.session_id;
    if (pick === "finish") await api("POST", `/sessions/${last.session_id}/finish`);
  }
  const view = await api<ServerView>("POST", "/sessions", body);
  return view.session.session_id;
}
