// 기록 tab (docs/mobile-replay.md §9.12): played sessions of both feeds (phone =
// server replay, MacBook = TradingView), filters, cumulative statistics, and a
// detail card for MacBook sessions (phone sessions open the review screen).

import { ApiError, api, message } from "./api";
import { h, put, seg, signedR, toast, tone } from "./dom";
import type { GroupStats, RecordDetail, RecordRow, RecordStats, SessionSummary } from "./types";

const MARKET: Record<string, string> = { kr: "국장", us: "미장", crypto: "코인" };
const STYLE: Record<string, string> = { scalp: "단타", swing: "스윙" };
const FEED: Record<string, string> = { server: "폰", tradingview: "맥북" };
const PHASE: Record<string, string> = { issued: "계획 전", trading: "매매 중", finished: "끝" };
const RES: Record<string, string> = { "1": "1분", "5": "5분", "15": "15분", "60": "1시간", "240": "4시간", D: "일", W: "주" };

interface Filter {
  market: string;
  style: string;
  period: string; // "" | "7" | "30" | "90"
  result: string; // "" | win | loss | none
  feed: string; // "" | server | tradingview
}

const FILTER_KEY = "trfj.recfilter";

function loadFilter(): Filter {
  const base: Filter = { market: "", style: "", period: "", result: "", feed: "" };
  try {
    return { ...base, ...(JSON.parse(localStorage.getItem(FILTER_KEY) ?? "{}") as Partial<Filter>) };
  } catch {
    return base;
  }
}

function query(f: Filter): string {
  const q = new URLSearchParams();
  if (f.market) q.set("market", f.market);
  if (f.style) q.set("style", f.style);
  if (f.feed) q.set("feed", f.feed);
  if (f.result) q.set("result", f.result);
  if (f.period) {
    const since = new Date(Date.now() - Number(f.period) * 86_400_000);
    q.set("since", since.toISOString().slice(0, 10));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

const waiting = (what: string) =>
  h("p", { class: "warn small" }, `서버 업데이트 대기 · ${what}: 백엔드를 다시 시작하면 보입니다.`);

function isMissingRoute(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 405);
}

const r1 = (v: number | null | undefined) => (v == null ? "—" : signedR(v));

function filterBar(f: Filter, redraw: () => void): HTMLElement {
  const set = (k: keyof Filter) => (v: string) => {
    f[k] = v;
    localStorage.setItem(FILTER_KEY, JSON.stringify(f));
    redraw();
  };
  const small = { small: true };
  return h(
    "div",
    { class: "filters" },
    seg([["", "전체"], ["kr", "국장"], ["us", "미장"], ["crypto", "코인"]], f.market, set("market"), small),
    seg([["", "전체"], ["scalp", "단타"], ["swing", "스윙"]], f.style, set("style"), small),
    seg([["", "전 기간"], ["7", "7일"], ["30", "30일"], ["90", "90일"]], f.period, set("period"), small),
    seg([["", "결과 전체"], ["win", "이익"], ["loss", "손실"], ["none", "체결 없음"]], f.result, set("result"), small),
    seg([["", "봉 원본 전체"], ["server", "폰(서버)"], ["tradingview", "맥북(TradingView)"]], f.feed, set("feed"), small),
  );
}

function rowView(r: RecordRow, onFinish: (id: string) => void): HTMLElement {
  const open = r.phase !== "finished";
  const hideName = open && r.mask_symbol;
  const hideDay = open && r.mask_date;
  const name = hideName ? `${MARKET[r.market]} · 종목 가림` : r.name;
  const leader = r.theme_label && !hideName ? `${r.theme_label} ${r.leader_rank ?? ""}위` : null;
  const meta = [MARKET[r.market], STYLE[r.style], leader, FEED[r.feed] ?? r.feed].filter(Boolean).join(" · ");
  const href = r.feed === "server" ? `#s/${r.session_id}` : `#r/${r.session_id}`;
  const result = r.traded && r.actual_r != null ? (r.actual_r > 0 ? "win" : "loss") : "flat";
  return h(
    "li",
    { class: `rec ${result}` },
    h(
      "a",
      { href },
      h(
        "div",
        { class: "rec-top" },
        h("span", { class: "muted small" }, hideDay ? "날짜 가림" : r.day),
        h("b", {}, name),
        h("span", { class: `badge ${r.phase}` }, PHASE[r.phase] ?? r.phase),
      ),
      h("div", { class: "muted small" }, meta),
      r.phase === "finished"
        ? h(
            "div",
            { class: "rec-r" },
            h("span", {}, "실제 ", h("b", { class: tone(r.actual_r) }, r1(r.traded ? r.actual_r : null))),
            h("span", {}, "계획 ", h("b", { class: tone(r.plan_r) }, r1(r.plan_r))),
            h("span", {}, "차이 ", h("b", { class: tone(r.diff_r) }, r1(r.diff_r))),
            r.adherent == null ? null : h("span", { class: r.adherent ? "ok" : "warn" }, r.adherent ? "계획 준수" : "계획 이탈"),
          )
        : null,
    ),
    open && r.feed === "server"
      ? h(
          "div",
          { class: "row rec-act" },
          h("a", { class: "btn", href }, "이어 하기"),
          r.phase === "trading" ? h("button", { type: "button", class: "btn", onclick: () => onFinish(r.session_id) }, "판 끝내기") : null,
        )
      : null,
  );
}

async function finishFromList(id: string, redraw: () => void): Promise<void> {
  if (!confirm("남은 기간은 지금 걸린 주문대로 서버가 끝까지 진행해 채점합니다. 끝낼까요?")) return;
  try {
    await api("POST", `/sessions/${id}/finish`);
    toast("채점했습니다", "info");
    redraw();
  } catch (error) {
    toast(message(error));
  }
}

export async function renderRecordList(target: HTMLElement): Promise<void> {
  const f = loadFilter();
  const body = h("div", {}, h("p", { class: "muted small" }, "불러오는 중…"));
  const redraw = () => void renderRecordList(target);
  put(
    target,
    filterBar(f, redraw),
    h("div", { class: "row rec-links" }, h("a", { class: "btn", href: "#r/stats" }, "누적 통계 →")),
    body,
  );
  try {
    const rows = await api<RecordRow[]>("GET", `/records${query(f)}`);
    const live = rows.filter((r) => r.phase !== "finished");
    const done = rows.filter((r) => r.phase === "finished");
    const list = (xs: RecordRow[]) => h("ul", { class: "list recs" }, ...xs.map((r) => rowView(r, (id) => void finishFromList(id, redraw))));
    put(
      body,
      live.length ? h("h2", {}, `진행 중 ${live.length}`) : null,
      live.length ? list(live.slice(0, 5)) : null,
      live.length > 5
        ? h("button", { type: "button", class: "btn more", onclick: (e: Event) => (e.currentTarget as HTMLElement).replaceWith(list(live.slice(5))) }, `진행 중 ${live.length - 5}개 더 보기`)
        : null,
      h("h2", {}, `끝난 판 ${done.length}`),
      done.length ? list(done) : h("p", { class: "muted small" }, "조건에 맞는 끝난 판이 없습니다."),
    );
  } catch (error) {
    if (!isMissingRoute(error)) {
      put(body, h("p", { class: "warn small" }, message(error)));
      return;
    }
    // Backend before the restart: the phone's own sessions, without R.
    try {
      const rows = await api<SessionSummary[]>("GET", "/sessions?active=false&limit=200");
      put(
        body,
        waiting("R·필터·맥북 판"),
        h(
          "ul",
          { class: "list recs" },
          ...rows.map((r) =>
            h(
              "li",
              { class: "rec flat" },
              h(
                "a",
                { href: `#s/${r.session_id}` },
                h("div", { class: "rec-top" }, h("span", { class: "muted small" }, new Date(r.created_at_utc).toLocaleDateString("ko-KR")), h("b", {}, `${STYLE[r.style]} · ${MARKET[r.market]}`), h("span", { class: `badge ${r.phase}` }, PHASE[r.phase])),
              ),
              r.phase === "trading" ? h("div", { class: "row rec-act" }, h("button", { type: "button", class: "btn", onclick: () => void finishFromList(r.session_id, redraw) }, "판 끝내기")) : null,
            ),
          ),
        ),
      );
    } catch (inner) {
      put(body, h("p", { class: "warn small" }, message(inner)));
    }
  }
}

function merge(groups: (GroupStats | undefined)[]): GroupStats {
  let sessions = 0;
  let total = 0;
  let wins = 0;
  for (const g of groups) {
    if (!g || !g.sessions) continue;
    sessions += g.sessions;
    total += g.total_r;
    wins += (g.win_rate ?? 0) * g.sessions;
  }
  return { sessions, total_r: total, mean_r: sessions ? total / sessions : null, win_rate: sessions ? wins / sessions : null };
}

function table(title: string, rows: [string, GroupStats][]): HTMLElement | null {
  const shown = rows.filter(([, g]) => g.sessions);
  if (!shown.length) return null;
  return h(
    "section",
    {},
    h("h3", {}, title),
    h(
      "table",
      { class: "stat-table" },
      h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", {}, "판"), h("th", {}, "승률"), h("th", {}, "평균"), h("th", {}, "합계"))),
      h(
        "tbody",
        {},
        ...shown.map(([k, g]) =>
          h(
            "tr",
            {},
            h("td", {}, k),
            h("td", {}, String(g.sessions)),
            h("td", {}, g.win_rate == null ? "—" : `${Math.round(g.win_rate * 100)}%`),
            h("td", { class: tone(g.mean_r) }, r1(g.mean_r)),
            h("td", { class: tone(g.total_r) }, signedR(g.total_r)),
          ),
        ),
      ),
    ),
  );
}

function byKey(styles: Record<string, import("./types").StyleStats>, pick: (s: import("./types").StyleStats) => Record<string, GroupStats>, label: (k: string) => string): [string, GroupStats][] {
  const keys = new Set<string>();
  for (const s of Object.values(styles)) for (const k of Object.keys(pick(s))) keys.add(k);
  return [...keys].map((k) => [label(k), merge(Object.values(styles).map((s) => pick(s)[k]))] as [string, GroupStats]).sort((a, b) => b[1].sessions - a[1].sessions);
}

function curveSvg(points: RecordStats["curve"]): HTMLElement {
  const W = 360;
  const H = 140;
  const ys = [0, ...points.map((p) => p.cumulative_r)];
  const lo = Math.min(...ys);
  const hi = Math.max(...ys);
  const span = hi - lo || 1;
  const x = (i: number) => (points.length ? (i / points.length) * (W - 8) + 4 : 4);
  const y = (v: number) => H - 6 - ((v - lo) / span) * (H - 12);
  const path = ys.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("class", "curve");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `누적 R 곡선, 마지막 ${ys[ys.length - 1]?.toFixed(2)}R`);
  const zero = document.createElementNS(ns, "line");
  zero.setAttribute("x1", "0");
  zero.setAttribute("x2", String(W));
  zero.setAttribute("y1", String(y(0)));
  zero.setAttribute("y2", String(y(0)));
  zero.setAttribute("class", "zero");
  const line = document.createElementNS(ns, "path");
  line.setAttribute("d", path);
  line.setAttribute("class", (ys[ys.length - 1] ?? 0) >= 0 ? "up" : "down");
  svg.append(zero, line);
  return h("div", { class: "curve-box" }, svg as unknown as HTMLElement, h("div", { class: "muted small row between" }, h("span", {}, "첫 판"), h("span", {}, `${lo.toFixed(1)}R ~ ${hi.toFixed(1)}R`), h("span", {}, "최근")));
}

export async function renderRecordStats(target: HTMLElement): Promise<void> {
  const f = loadFilter();
  const body = h("div", {}, h("p", { class: "muted small" }, "불러오는 중…"));
  put(target, filterBar(f, () => void renderRecordStats(target)), h("div", { class: "row rec-links" }, h("a", { class: "btn", href: "#r" }, "← 판 목록")), body);
  try {
    const st = await api<RecordStats>("GET", `/records/stats${query(f)}`);
    const styles = st.stats.by_style;
    const n = st.curve.length;
    const wins = st.curve.filter((p) => p.r > 0).length;
    const total = st.curve.at(-1)?.cumulative_r ?? 0;
    const card = (k: string, v: string, cls = "") => h("div", { class: "stat" }, h("span", {}, k), h("b", { class: cls }, v));
    const luck = Object.values(styles)
      .filter((s) => s.sessions_finished)
      .map((s) => `${STYLE[s.style] ?? s.style} ${s.mean_luck_percentile == null ? `— (${st.luck_min_sessions}판 이상부터)` : `${s.mean_luck_percentile.toFixed(0)} 백분위`}`);
    put(
      body,
      h(
        "div",
        { class: "stats" },
        card("끝난 판", `${st.sessions}`),
        card("체결 판", `${n}`),
        card("승률", n ? `${Math.round((wins / n) * 100)}%` : "—"),
        card("평균 R", n ? signedR(total / n) : "—", tone(n ? total / n : 0)),
        card("합계 R", signedR(total), tone(total)),
        card("실제−계획 평균", r1(st.mean_plan_gap_r), tone(st.mean_plan_gap_r)),
      ),
      n ? h("section", {}, h("h3", {}, "누적 R (판 순서)"), curveSvg(st.curve)) : h("p", { class: "muted small" }, "체결된 끝난 판이 아직 없습니다."),
      table("계획 준수 vs 이탈", [
        ["계획 준수", merge(Object.values(styles).map((s) => s.adherent))],
        ["계획 이탈", merge(Object.values(styles).map((s) => s.deviated))],
      ]),
      table("스타일", Object.values(styles).map((s) => [STYLE[s.style] ?? s.style, s.overall] as [string, GroupStats])),
      table("시장", byKey(styles, (s) => s.by_market, (k) => MARKET[k] ?? k)),
      table("테마", byKey(styles, (s) => s.by_theme, (k) => k)),
      table("판단 봉", byKey(styles, (s) => s.by_decision_resolution, (k) => RES[k] ?? k)),
      table("봉 원본", byKey(styles, (s) => s.by_feed, (k) => FEED[k] ?? k)),
      luck.length ? h("section", {}, h("h3", {}, "운 백분위 평균"), h("p", { class: "small" }, luck.join(" · "))) : null,
      h("p", { class: "muted small" }, "승률·평균은 체결이 있었던 끝난 판 기준입니다. 이익 빨강 · 손실 파랑."),
    );
  } catch (error) {
    put(body, isMissingRoute(error) ? waiting("누적 통계") : h("p", { class: "warn small" }, message(error)));
  }
}

/** MacBook (TradingView) session: score and plan cards (the chart review is phone-only). */
export async function renderRecordDetail(target: HTMLElement, id: string): Promise<void> {
  put(target, h("p", { class: "muted small" }, "불러오는 중…"));
  try {
    const d = await api<RecordDetail>("GET", `/records/${id}`);
    const r = d.row;
    const ex = d.session.score?.execution;
    const plan = d.session.plan;
    const VIEW: Record<string, string> = { up: "상승", down: "하락", range: "횡보", sideways: "횡보" };
    put(
      target,
      h("div", { class: "row rec-links" }, h("a", { class: "btn", href: "#r" }, "← 판 목록")),
      h("h2", {}, `${r.name} `, h("span", { class: "muted small" }, `${r.tv_symbol} · ${r.day}`)),
      h("p", { class: "muted small" }, [MARKET[r.market], STYLE[r.style], FEED[r.feed] ?? r.feed, r.theme_label ? `${r.theme_label} ${r.leader_rank}위` : null].filter(Boolean).join(" · ")),
      ex
        ? h(
            "div",
            { class: "stats" },
            h("div", { class: "stat" }, h("span", {}, "실제"), h("b", { class: tone(ex.actual_r) }, r1(ex.actual_r))),
            h("div", { class: "stat" }, h("span", {}, "계획대로"), h("b", { class: tone(ex.plan_r) }, r1(ex.plan_r))),
            h("div", { class: "stat" }, h("span", {}, "차이"), h("b", { class: tone(ex.diff_r) }, r1(ex.diff_r))),
          )
        : h("p", { class: "muted small" }, "아직 채점되지 않았습니다."),
      ex ? h("p", { class: ex.adherent ? "ok" : "warn" }, ex.adherent ? "계획대로 매매했습니다." : "계획 이탈") : null,
      r.luck_percentile != null ? h("p", { class: "small" }, `운: 무작위 진입 대비 ${r.luck_percentile.toFixed(0)} 백분위`) : null,
      plan
        ? h(
            "section",
            {},
            h("h3", {}, "내 계획"),
            h(
              "ul",
              { class: "plain small" },
              h("li", {}, `큰 흐름 ${VIEW[plan.trend] ?? plan.trend} · 오늘 ${VIEW[plan.today] ?? plan.today} · ${plan.side}`),
              h("li", {}, `진입 ${plan.entries.map((e) => `${e.price} (${e.weight}%)`).join(", ") || "—"} · 손절 ${plan.stop ?? "—"} · 목표 ${plan.targets.map((e) => e.price).join(", ") || "—"}`),
              plan.scenario ? h("li", {}, `고른 이유: ${plan.scenario}`) : null,
              plan.tags?.length ? h("li", { class: "muted" }, `태그 ${plan.tags.join(" · ")}`) : null,
            ),
          )
        : null,
      d.session.intents.length
        ? h(
            "section",
            {},
            h("h3", {}, "행동"),
            h("ol", { class: "plain small" }, ...d.session.intents.map((it) => h("li", {}, `${new Date(it.replay_time_s * 1000).toISOString().slice(5, 16).replace("T", " ")} UTC · ${it.kind}${it.price ? ` ${it.price}` : it.stop ? ` ${it.stop}` : ""}${it.note ? ` · ${it.note}` : ""}`))),
          )
        : null,
      h("p", { class: "muted small" }, "차트 다시 보기는 폰에서 한 판(서버 리플레이)만 됩니다."),
    );
  } catch (error) {
    put(target, h("div", { class: "row rec-links" }, h("a", { class: "btn", href: "#r" }, "← 판 목록")), isMissingRoute(error) ? waiting("판 상세") : h("p", { class: "warn small" }, message(error)));
  }
}
