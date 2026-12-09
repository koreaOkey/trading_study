// 공부방 모바일 — server-replay trading practice (docs/mobile-replay.md §5).

import { ApiError, api, message, setToken, takeTokenFromHash, token } from "./api";
import { h, prefs, put, savePrefs, seg, toast, toggle } from "./dom";
import { renderRecordDetail, renderRecordList, renderRecordStats } from "./records";
import { fresh, startNew, STALE_DAYS } from "./newgame";
import { SessionScreen } from "./session";
import type { ServerView, SessionSummary } from "./types";

const app = document.getElementById("app") as HTMLElement;
let screen: SessionScreen | null = null;

const MARKETS = [
  ["any", "아무거나"],
  ["kr", "국장"],
  ["us", "미장"],
  ["crypto", "코인"],
] as const;
const STYLES = [
  ["scalp", "단타"],
  ["swing", "스윙"],
] as const;
const MODES: Record<string, readonly (readonly [string, string])[]> = {
  scalp: [
    ["random", "테마 대장주 · 무작위 날"],
    ["big_move", "큰 움직임 날"],
  ],
  swing: [
    ["random", "테마 대장주 · 무작위 날"],
    ["setup", "셋업 날"],
  ],
};
const SETUPS = [
  ["any", "아무 셋업"],
  ["breakout", "돌파"],
  ["pullback", "눌림목"],
  ["rsi2", "RSI(2)"],
] as const;
const PRICE_MASK = [
  ["crypto", "코인만"],
  ["always", "늘"],
  ["never", "끔"],
] as const;
const PHASE = { issued: "계획 전", trading: "매매 중", finished: "끝" } as const;
const MARKET = { kr: "국장", us: "미장", crypto: "코인" } as const;

function route(): void {
  const match = /^#s\/([0-9a-f]+)$/.exec(location.hash);
  screen?.destroy();
  screen = null;
  if (!token()) {
    renderLogin();
    return;
  }
  if (match?.[1]) {
    const current = new SessionScreen(app, match[1], () => {
      location.hash = "";
    });
    screen = current;
    put(app, h("p", { class: "loading" }, "불러오는 중…"));
    current.start().catch((error: unknown) => {
      if (error instanceof ApiError && error.status === 401) {
        setToken("");
        route();
        return;
      }
      toast(message(error));
      location.hash = "";
    });
    return;
  }
  const rec = /^#r(?:\/([0-9a-z]+))?$/.exec(location.hash);
  if (rec) {
    renderRecords(rec[1] ?? "");
    return;
  }
  void renderHome();
}

function tabs(on: "new" | "rec"): HTMLElement {
  return h(
    "nav",
    { class: "tabs", role: "tablist" },
    h("a", { href: "#", role: "tab", class: on === "new" ? "on" : "", "aria-selected": String(on === "new") }, "새 판"),
    h("a", { href: "#r", role: "tab", class: on === "rec" ? "on" : "", "aria-selected": String(on === "rec") }, "기록"),
  );
}

function renderRecords(sub: string): void {
  const body = h("div", { class: "records" });
  put(
    app,
    h(
      "main",
      { class: "home" },
      h("header", { class: "home-top" }, h("h1", {}, "공부방"), h("span", { class: "muted small" }, sub === "stats" ? "누적 통계" : "판 기록")),
      tabs("rec"),
      body,
    ),
  );
  if (sub === "stats") void renderRecordStats(body);
  else if (sub) void renderRecordDetail(body, sub);
  else void renderRecordList(body);
}

function renderLogin(): void {
  const input = h("input", {
    type: "password",
    autocomplete: "current-password",
    placeholder: "API 토큰",
    "aria-label": "API 토큰",
  });
  const save = () => {
    setToken(input.value);
    route();
  };
  put(app, 
    h(
      "main",
      { class: "home" },
      h("h1", {}, "공부방"),
      h("p", { class: "muted" }, "spark 공부방 서버의 API 토큰을 한 번 넣으면 이 기기에 저장됩니다."),
      h(
        "form",
        { class: "login", onsubmit: (e: Event) => (e.preventDefault(), save()) },
        input,
        h("button", { type: "submit", class: "btn pri" }, "저장"),
      ),
    ),
  );
}

async function renderHome(): Promise<void> {
  const p = prefs();
  const resume = h("div", { class: "resume" }, h("p", { class: "muted small" }, "불러오는 중…"));
  const form = h("section", { class: "new" });
  const drawForm = () => {
    const q = prefs();
    const modes = MODES[q.style] ?? MODES.scalp!;
    const mode = q.mode[q.style] ?? "random";
    put(form, 
      h("h2", {}, "새 판"),
      h("div", { class: "field" }, h("span", { class: "k" }, "시장"), seg(MARKETS, q.market, (v) => (savePrefs({ market: v }), drawForm()))),
      h("div", { class: "field" }, h("span", { class: "k" }, "스타일"), seg(STYLES, q.style, (v) => (savePrefs({ style: v }), drawForm()))),
      h(
        "div",
        { class: "field" },
        h("span", { class: "k" }, "출제"),
        seg(modes, mode, (v) => (savePrefs({ mode: { ...q.mode, [q.style]: v } }), drawForm()), {
          disabled: (v) => v === "setup" && q.market === "crypto",
        }),
      ),
      q.style === "swing" && mode === "setup"
        ? h("div", { class: "field" }, h("span", { class: "k" }, "셋업"), seg(SETUPS, q.setup, (v) => (savePrefs({ setup: v }), drawForm()), { small: true }))
        : null,
      h(
        "div",
        { class: "field" },
        h("span", { class: "k" }, "가리기"),
        h(
          "div",
          { class: "row wrap" },
          toggle("종목", q.maskSymbol, (v) => (savePrefs({ maskSymbol: v }), drawForm())),
          toggle("날짜", q.maskDate, (v) => (savePrefs({ maskDate: v }), drawForm())),
        ),
      ),
      h("div", { class: "field" }, h("span", { class: "k" }, "가격 가림 (기준가 = 100)"), seg(PRICE_MASK, q.maskPrice, (v) => (savePrefs({ maskPrice: v }), drawForm()), { small: true })),
      h("button", { type: "button", class: "btn pri wide", onclick: () => void create() }, "문제 받기"),
      h(
        "p",
        { class: "muted small" },
        mode === "random"
          ? "무작위 날짜에, 그날 기준으로 다시 계산한 테마 대장주(베타·거래대금 순위 1~3위, 점수 0.5 이상) 중 하나를 고릅니다. 코인은 BTC·ETH·SOL."
          : mode === "big_move"
            ? "하루 변동이 ATR보다 큰 날 모음에서 고릅니다."
            : "돌파·눌림목·RSI(2) 조건이 맞은 날 모음(국장·미장)에서 고릅니다.",
      ),
    );
  };
  const create = async () => {
    const q = prefs();
    const mode = q.mode[q.style] ?? "random";
    try {
      const body = {
        market: q.market,
        style: q.style,
        mode: q.market === "crypto" && mode === "setup" ? "random" : mode,
        setup: q.setup,
        options: {
          mask_symbol: q.maskSymbol,
          mask_date: q.maskDate,
          mask_price: q.maskPrice === "crypto" ? null : q.maskPrice === "always",
        },
      };
      const sid = await startNew(body);
      if (sid) location.hash = `#s/${sid}`;
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        setToken("");
        route();
        return;
      }
      toast(message(error));
    }
  };
  drawForm();
  put(app, 
    h(
      "main",
      { class: "home" },
      h("header", { class: "home-top" }, h("h1", {}, "공부방"), h("span", { class: "muted small" }, "매매 연습 · 서버 리플레이")),
      tabs("new"),
      h("section", {}, h("h2", {}, "이어 하기"), resume),
      form,
      h(
        "footer",
        { class: "muted small" },
        h("button", { type: "button", class: "link", onclick: () => (setToken(""), route()) }, "토큰 지우기"),
        " · 차트: ",
        h("a", { href: "https://www.tradingview.com/", target: "_blank", rel: "noopener" }, "TradingView Lightweight Charts™"),
      ),
    ),
  );
  void p;
  try {
    const all = await api<SessionSummary[]>("GET", "/sessions?active=true&limit=30");
    const { shown: rows, hidden } = fresh(all);
    put(resume, 
      hidden ? h("p", { class: "muted small hidden-note" }, `${STALE_DAYS}일 넘은 진행 중 판 ${hidden}개는 숨겼습니다 (지우지 않음 · 기록 탭에 있음).`) : null,
      rows.length
        ? h(
            "ul",
            { class: "list" },
            ...rows.map((r) =>
              h(
                "li",
                {},
                h(
                  "a",
                  { href: `#s/${r.session_id}` },
                  h("b", {}, `${r.style === "scalp" ? "단타" : "스윙"} · ${MARKET[r.market]}`),
                  h("span", { class: "muted small" }, `${PHASE[r.phase]} · ${new Date(r.created_at_utc).toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" })} 시작`),
                ),
              ),
            ),
          )
        : h("p", { class: "muted small" }, "진행 중인 판이 없습니다."),
    );
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      setToken("");
      route();
      return;
    }
    put(resume, h("p", { class: "warn small" }, message(error)));
  }
}

takeTokenFromHash();
// a #token=… link opened again in a tab that is already open only changes the hash:
// take the token out of the address bar then too (mini 12/9 D)
window.addEventListener("hashchange", () => {
  takeTokenFromHash();
  route();
});
route();
